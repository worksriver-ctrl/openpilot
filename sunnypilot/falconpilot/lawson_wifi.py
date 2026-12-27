"""FalconPilot LAWSON Free Wi-Fi auto-connect (offroad only).

Purpose (owner, 2026-12-27): Lawson is rolling out reservation-only
"RV Park" overnight parking nationwide.  When the car is parked there
overnight, the device should join LAWSON_Free_Wi-Fi by itself so
updates can be shown/done on the device display and Tailscale remote
work can reach it.  Home SSH is Buddy's job; Tailscale operation is
Sapo's.

Design constraints from Task/Buddy review:
- Registered in process_config with only_offroad, and the NM profile
  itself has autoconnect=no: this daemon is the only thing that ever
  connects to Lawson, and it only runs parked/offroad.  On SIGTERM
  (going onroad) it disconnects Lawson first.
- Lowest priority: never connects while another Wi-Fi network is
  active (home Wi-Fi / tethering win by construction).
- Metered profile, so it is not an upload path (OnroadUploads=0
  stays).  Intended use is Tailscale reachability + updates.
- First registration is manual: the owner registers the device MAC
  once (cloned-MAC PC/Android, device Wi-Fi off, at a real store,
  owner agrees to the terms).  This code never sends an email
  address; if the portal asks for one, it aborts.
- Portal auto-consent is gated: it only submits the consent form
  when the portal host is in the allowlist file captured during
  field verification (/data/lawson_wifi/portal_hosts.txt).  With no
  allowlist it connects, detects the portal, logs, and submits
  nothing.  This is the anti-evil-twin control: BSSID allowlisting
  cannot work nationwide (every store AP differs), so the portal
  domain/certificate is the identity check.
- Session budget: Lawson allows 60 min x 5/day.  Portal passes are
  counted in a state file and capped at 5/day so the budget is not
  burned by reconnect loops.

Enable switch: the smartphone app toggle "ローソンWi-Fi" (param
FalconLawsonWifiEnabled, default OFF) or /data/lawson_wifi/enabled.
Checked every poll, so toggling in the app takes effect without a
restart; turning it off disconnects Lawson.  DESK only until field verification at a real
store (signal in the parking area, portal form shape, second-store
behaviour).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser

SSID = "LAWSON_Free_Wi-Fi"
PROFILE = "falcon-lawson"
BASE_DIR = "/data/lawson_wifi"
ENABLED_FILE = os.path.join(BASE_DIR, "enabled")
ALLOWLIST_FILE = os.path.join(BASE_DIR, "portal_hosts.txt")
STATE_FILE = os.path.join(BASE_DIR, "state.json")
MIN_SIGNAL = 30          # nmcli SIGNAL is 0-100
MAX_PASSES_PER_DAY = 5   # Lawson: 60 min x 5/day
POLL_SECONDS = 20.0
MAX_CONSECUTIVE_FAILURES = 3  # dead Lawson link: release so home Wi-Fi can win
RELEASE_COOLDOWN_SECONDS = 300.0
PROBE_URL = "http://connectivitycheck.gstatic.com/generate_204"
USER_AGENT = "Mozilla/5.0 (FalconPilot; LAWSON auto-connect)"


def log(msg: str) -> None:
  print(f"lawson_wifi: {msg}", flush=True)


def run(cmd: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
  return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# --- NetworkManager profile -------------------------------------------------

def profile_add_cmd() -> list[str]:
  # autoconnect=no on purpose: only this offroad daemon connects.
  # cloned-mac-address=permanent + randomization never: the Lawson
  # registration is tied to the device MAC, it must not rotate.
  return ["nmcli", "connection", "add", "type", "wifi",
          "con-name", PROFILE, "ssid", SSID,
          "connection.autoconnect", "no",
          "connection.autoconnect-priority", "-10",
          "connection.metered", "yes",
          "802-11-wireless.cloned-mac-address", "permanent",
          "802-11-wireless.mac-address-randomization", "1"]


# Expected profile contents.  A pre-existing profile with the right name
# but wrong contents (autoconnect=yes, another SSID, rotating MAC, ...)
# must not be trusted: it would bypass every safeguard in this daemon.
PROFILE_FIELDS = ("802-11-wireless.ssid", "connection.autoconnect",
                  "connection.autoconnect-priority", "connection.metered",
                  "802-11-wireless.cloned-mac-address",
                  "802-11-wireless.mac-address-randomization")
PROFILE_EXPECTED = {
  "802-11-wireless.ssid": SSID,
  "connection.autoconnect": "no",
  "connection.autoconnect-priority": "-10",
  "connection.metered": "yes",
  "802-11-wireless.cloned-mac-address": "permanent",
  "802-11-wireless.mac-address-randomization": "1",  # never
}


def profile_mismatches(values: dict[str, str]) -> list[str]:
  return [k for k, want in PROFILE_EXPECTED.items()
          if str(values.get(k, "")).strip().lower() != want.lower()]


def read_profile() -> dict[str, str] | None:
  """Current profile values, or None if the profile does not exist."""
  r = run(["nmcli", "-g", ",".join(PROFILE_FIELDS), "connection", "show", PROFILE])
  if r.returncode != 0:
    return None
  lines = r.stdout.splitlines()
  if len(lines) < len(PROFILE_FIELDS):
    return {}
  return dict(zip(PROFILE_FIELDS, lines))


def profile_repair_cmd() -> list[str]:
  cmd = ["nmcli", "connection", "modify", PROFILE]
  for key, want in PROFILE_EXPECTED.items():
    cmd += [key, want]
  return cmd


def ensure_profile() -> bool:
  values = read_profile()
  if values is None:
    r = run(profile_add_cmd())
    if r.returncode != 0:
      log(f"profile add failed: {r.stderr.strip()}")
      return False
    log("profile created")
    return True
  bad = profile_mismatches(values)
  if not bad:
    return True
  log(f"profile contents mismatch {bad}; repairing before any use")
  if active_wifi_ssid() == SSID:
    disconnect()  # never keep using an unverified profile
  if run(profile_repair_cmd()).returncode == 0 and not profile_mismatches(read_profile() or {}):
    log("profile repaired and verified")
    return True
  # Repair did not take: rebuild from scratch rather than trust it.
  run(["nmcli", "connection", "delete", PROFILE])
  r = run(profile_add_cmd())
  if r.returncode != 0 or profile_mismatches(read_profile() or {}):
    log("profile rebuild failed; Lawson disabled this poll")
    return False
  log("profile rebuilt and verified")
  return True


def active_wifi_ssid() -> str | None:
  r = run(["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi", "list", "--rescan", "no"])
  for line in r.stdout.splitlines():
    active, _, ssid = line.partition(":")
    if active == "yes":
      return ssid
  return None


def lawson_signal() -> int | None:
  r = run(["nmcli", "-t", "-f", "SSID,SIGNAL", "device", "wifi", "list", "--rescan", "auto"])
  best = None
  for line in r.stdout.splitlines():
    ssid, _, signal_s = line.rpartition(":")
    if ssid == SSID and signal_s.isdigit():
      best = max(best or 0, int(signal_s))
  return best


def visible_ssids() -> set[str]:
  r = run(["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "no"])
  return {line.strip() for line in r.stdout.splitlines() if line.strip()}


def saved_wifi_ssids() -> set[str]:
  """SSIDs of saved Wi-Fi profiles other than Lawson (home/tethering)."""
  r = run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
  ssids = set()
  for line in r.stdout.splitlines():
    name, _, ctype = line.rpartition(":")
    if ctype != "802-11-wireless" or name == PROFILE:
      continue
    got = run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", name])
    ssid = got.stdout.strip()
    if got.returncode == 0 and ssid and ssid != SSID:
      ssids.add(ssid)
  return ssids


def should_release_lawson(consecutive_failures: int,
                          visible: set[str], saved: set[str]) -> bool:
  """Release a Lawson connection instead of sticking to it forever.

  Two cases: the link is dead (portal/internet failing repeatedly), or
  a saved network (home Wi-Fi / tethering) is now in range and should
  win.  Without this the daemon held Lawson indefinitely and home
  Wi-Fi could never take over.
  """
  if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
    return True
  return bool((visible & saved) - {SSID})


def should_connect(active_ssid: str | None, signal_strength: int | None) -> bool:
  if active_ssid is not None:
    return False  # home Wi-Fi / tethering / already on Lawson: leave it
  return signal_strength is not None and signal_strength >= MIN_SIGNAL


def connect() -> bool:
  r = run(["nmcli", "connection", "up", PROFILE], timeout=60.0)
  if r.returncode != 0:
    log(f"connect failed: {r.stderr.strip()}")
    return False
  log("connected to LAWSON_Free_Wi-Fi (portal may still block internet)")
  return True


def disconnect() -> None:
  if active_wifi_ssid() == SSID:
    run(["nmcli", "connection", "down", PROFILE])
    log("disconnected from LAWSON_Free_Wi-Fi")


# --- Captive portal ---------------------------------------------------------

@dataclass
class PortalForm:
  action: str
  method: str = "get"
  fields: dict[str, str] = field(default_factory=dict)
  has_email_field: bool = False


class _FormParser(HTMLParser):
  def __init__(self) -> None:
    super().__init__()
    self.forms: list[PortalForm] = []
    self._current: PortalForm | None = None

  def handle_starttag(self, tag, attrs):
    a = dict(attrs)
    if tag == "form":
      self._current = PortalForm(action=a.get("action", ""), method=a.get("method", "get").lower())
      self.forms.append(self._current)
    elif tag == "input" and self._current is not None:
      name = a.get("name", "")
      itype = a.get("type", "text").lower()
      if itype == "email" or "mail" in name.lower():
        self._current.has_email_field = True
      if name and itype in ("hidden", "text", "checkbox", "radio", "submit"):
        # consent checkboxes are checked; other values kept as served
        self._current.fields[name] = "on" if itype in ("checkbox", "radio") else a.get("value", "")

  def handle_endtag(self, tag):
    if tag == "form":
      self._current = None


def parse_forms(html: str) -> list[PortalForm]:
  p = _FormParser()
  p.feed(html)
  return p.forms


def load_allowlist(path: str = ALLOWLIST_FILE) -> set[str]:
  try:
    with open(path) as f:
      return {line.strip().lower() for line in f if line.strip() and not line.startswith("#")}
  except OSError:
    return set()


def portal_decision(final_url: str, forms: list[PortalForm], allowlist: set[str]) -> PortalForm | None:
  """Return the form to submit, or None to submit nothing.

  Nothing is submitted unless the portal host was allowlisted during
  field verification, and never when an email address is requested
  (first registration is manual, owner-consented, at a real store).
  """
  host = (urllib.parse.urlparse(final_url).hostname or "").lower()
  if host not in allowlist:
    log(f"portal host {host!r} not allowlisted; submitting nothing")
    return None
  for form in forms:
    action_host = (urllib.parse.urlparse(urllib.parse.urljoin(final_url, form.action)).hostname or "").lower()
    if action_host not in allowlist:
      log(f"portal form action host {action_host!r} not allowlisted; submitting nothing")
      return None
    if form.has_email_field:
      log("portal asks for email (first registration); aborting, manual registration required")
      return None
  return forms[0] if forms else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    return None


def probe_portal() -> tuple[bool, str, str]:
  """(internet_ok, final_url, html).  A 204 means no portal."""
  req = urllib.request.Request(PROBE_URL, headers={"User-Agent": USER_AGENT})
  opener = urllib.request.build_opener(_NoRedirect)
  try:
    with opener.open(req, timeout=10) as resp:
      return resp.status == 204, resp.geturl(), ""
  except urllib.error.HTTPError as e:
    location = e.headers.get("Location", "")
    if location:
      return False, location, ""
    return False, PROBE_URL, ""
  except OSError:
    return False, "", ""


def fetch(url: str, allowlist: set[str] | None = None, max_redirects: int = 5) -> tuple[str, str]:
  """Fetch a portal page, validating every redirect hop.

  urlopen's default redirect following would let an allowlisted portal
  (or a spoofed one that somehow passed) bounce us to an internal /
  non-allowlisted host (SSRF).  Each hop must stay http(s) and on an
  allowlisted host; with no allowlist given, only the initial host.
  """
  initial_host = (urllib.parse.urlparse(url).hostname or "").lower()
  allowed = allowlist if allowlist is not None else {initial_host}
  opener = urllib.request.build_opener(_NoRedirect)
  current = url
  for _ in range(max_redirects + 1):
    parsed = urllib.parse.urlparse(current)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in allowed:
      raise OSError(f"portal fetch refused non-allowlisted hop {host!r}")
    req = urllib.request.Request(current, headers={"User-Agent": USER_AGENT})
    try:
      with opener.open(req, timeout=15) as resp:
        return current, resp.read(262144).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
      location = e.headers.get("Location", "") if e.headers else ""
      if e.code not in (301, 302, 303, 307, 308) or not location:
        raise
      current = urllib.parse.urljoin(current, location)
  raise OSError("portal fetch: too many redirects")


def submit_form(base_url: str, form: PortalForm) -> bool:
  action = urllib.parse.urljoin(base_url, form.action)
  data = urllib.parse.urlencode(form.fields).encode()
  if form.method == "post":
    req = urllib.request.Request(action, data=data, headers={"User-Agent": USER_AGENT})
  else:
    req = urllib.request.Request(action + "?" + data.decode(), headers={"User-Agent": USER_AGENT})
  try:
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=15) as resp:
      return resp.status < 400
  except OSError as e:
    log(f"portal submit failed: {e}")
    return False


# --- Daily session budget ---------------------------------------------------

def load_state(path: str = STATE_FILE) -> dict:
  try:
    with open(path) as f:
      return json.load(f)
  except (OSError, ValueError):
    return {}


def passes_today(state: dict, today: str) -> int:
  if not isinstance(state, dict) or state.get("date") != today:
    return 0
  try:
    v = float(state.get("passes") or 0)
    return max(0, int(v)) if v == v and abs(v) != float("inf") else 0
  except (TypeError, ValueError, OverflowError):
    return 0


def record_pass(path: str = STATE_FILE) -> None:
  today = time.strftime("%Y-%m-%d")
  state = {"date": today, "passes": passes_today(load_state(path), today) + 1}
  os.makedirs(os.path.dirname(path), exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".",
                             prefix=".lawson-state-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w") as f:
      json.dump(state, f)
    os.replace(tmp, path)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def try_portal_pass() -> bool:
  ok, url, _ = probe_portal()
  if ok:
    return True
  if not url:
    return False
  today = time.strftime("%Y-%m-%d")
  if passes_today(load_state(), today) >= MAX_PASSES_PER_DAY:
    log("daily Lawson session budget (5) already used; not passing portal again")
    return False
  allowlist = load_allowlist()
  host = (urllib.parse.urlparse(url).hostname or "").lower()
  if urllib.parse.urlparse(url).scheme not in ("http", "https") or host not in allowlist:
    log(f"portal host {host!r} not allowlisted; fetching nothing")
    return False
  try:
    final_url, html = fetch(url, allowlist)
  except OSError as e:
    log(f"portal fetch failed: {e}")
    return False
  form = portal_decision(final_url, parse_forms(html), allowlist)
  if form is None:
    return False
  if not submit_form(final_url, form):
    return False
  record_pass()
  ok, _, _ = probe_portal()
  log(f"portal pass {'succeeded' if ok else 'submitted but internet still blocked'}")
  return ok


# --- Daemon -----------------------------------------------------------------

_params = None


def enabled() -> bool:
  """App toggle is authoritative; the enabled file is only a fallback.

  Previously the file won unconditionally, so turning the app toggle
  OFF could not stop Lawson if /data/lawson_wifi/enabled existed.
  Now an explicitly set param (ON or OFF) decides; the file applies
  only when the param was never set.  Default OFF.
  """
  global _params
  try:
    if _params is None:
      from openpilot.common.params import Params
      _params = Params()
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
  except Exception:
    # Params machinery unavailable (desk): file is the only switch.
    return os.path.exists(ENABLED_FILE)
  try:
    value = get_bool(_params, "FalconLawsonWifiEnabled", default=None)
  except Exception:
    return False  # unreadable toggle: fail closed, file must not override
  if value is not None:
    return value is True
  return os.path.exists(ENABLED_FILE)


def main() -> int:
  stopping = False

  def _stop(signum, frame):  # noqa: ARG001
    nonlocal stopping
    stopping = True

  signal.signal(signal.SIGTERM, _stop)
  signal.signal(signal.SIGINT, _stop)
  failures = 0
  cooldown_until = 0.0
  try:
    while not stopping:
     try:
      if not enabled():
        disconnect()
        failures = 0
      elif ensure_profile():  # re-verified every poll, not just once
        active = active_wifi_ssid()
        if active == SSID:
          if try_portal_pass():
            failures = 0
          else:
            failures += 1
          if should_release_lawson(failures, visible_ssids(), saved_wifi_ssids()):
            log(f"releasing Lawson (failures={failures}); letting saved networks win")
            disconnect()
            failures = 0
            cooldown_until = time.monotonic() + RELEASE_COOLDOWN_SECONDS
        elif time.monotonic() >= cooldown_until and should_connect(active, lawson_signal()):
          if connect():
            failures = 0 if try_portal_pass() else 1
     except Exception:
      pass  # 一時的な失敗でデーモンを落とさない
     for _ in range(int(POLL_SECONDS)):
        if stopping:
          break
        time.sleep(1)
  finally:
    try:
      disconnect()  # never stay on Lawson when going onroad
    except Exception:
      pass
  return 0


if __name__ == "__main__":
  sys.exit(main())
