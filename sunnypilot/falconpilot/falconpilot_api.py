#!/usr/bin/env python3
import ipaddress
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:
  from openpilot.sunnypilot.falconpilot.config import (
    get_curve_profile,
    get_residential_limit_profile,
    get_stop_smooth_profile,
    get_traffic_light_profile,
    validate_falconpilot_config,
  )
  from openpilot.sunnypilot.falconpilot.map_lookahead import MapPoiLookahead, fetch_osm_pois
  from openpilot.sunnypilot.falconpilot import pairing
except Exception:
  from config import (  # type: ignore
    get_curve_profile,
    get_residential_limit_profile,
    get_stop_smooth_profile,
    get_traffic_light_profile,
    validate_falconpilot_config,
  )
  from map_lookahead import MapPoiLookahead, fetch_osm_pois  # type: ignore
  import pairing  # type: ignore

_poi_lookahead = MapPoiLookahead()

HOST = os.getenv("FALCONPILOT_API_HOST", "0.0.0.0")
PORT = int(os.getenv("FALCONPILOT_API_PORT", "8765"))
DISCOVERY_PORT = int(os.getenv("FALCONPILOT_DISCOVERY_PORT", "8766"))
CONFIG_PATH = Path(os.getenv("FALCONPILOT_CONFIG_PATH", "/data/falconpilot_config.json"))
UI_HTML_PATH = Path(__file__).with_name("index.html")

INFO_PARAMS = ("DongleId", "HardwareSerial", "Version", "GitBranch")

# --- Security hardening ---
# RFC1918 private LAN and CGNAT (100.64/10) are NOT trusted by default: on public Wi-Fi
# (e.g. Lawson free Wi-Fi) every other customer is also on a private LAN, and CGNAT is
# shared ISP space, so allowing those ranges exposes this API (pairing endpoint included)
# to strangers. Default is loopback only. To deliberately expose the API on a trusted
# network, set FALCONPILOT_ALLOWED_CLIENT_NETS to a comma-separated list of CIDRs
# (e.g. "192.168.1.0/24" for the home LAN, or the Tailscale range "100.64.0.0/10").
# Invalid entries are ignored (fail closed).
def _allowed_client_nets() -> tuple:
  nets = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]
  for entry in os.getenv("FALCONPILOT_ALLOWED_CLIENT_NETS", "").split(","):
    entry = entry.strip()
    if not entry:
      continue
    try:
      nets.append(ipaddress.ip_network(entry, strict=False))
    except ValueError:
      continue
  return tuple(nets)


ALLOWED_CLIENT_NETS = _allowed_client_nets()
# Extra browser origins allowed to call the API cross-origin (comma separated), e.g. the APK's bundled UI.
# Default: none -> only the UI served by this API itself (same origin) can call it from a browser.
EXTRA_ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in os.getenv("FALCONPILOT_ALLOWED_ORIGINS", "").split(",") if o.strip()}

BOOL_PARAMS = (
  "ExperimentalMode",
  "IsMetric",
  "IsLdwEnabled",
  "AlwaysOnDM",
  "RecordFront",
  "RecordAudio",
  "OpenpilotEnabledToggle",
  "OffroadMode",
  "GsmRoaming",
  "GsmMetered",
  # SshEnabled / AdbEnabled removed: remote-access switches are changed on the Comma 4 screen only.
  "ShowDebugInfo",
  "DisableUpdates",
  "SunnylinkEnabled",
  "EnableSunnylinkUploader",
)

INT_PARAMS: dict[str, tuple[int, int]] = {
  "LongitudinalPersonality": (0, 2),
  "SpeedLimitMode": (0, 3),
  "SpeedLimitPolicy": (0, 4),
  "SpeedLimitOffsetType": (0, 2),
  "SpeedLimitValueOffset": (-10, 9),
}

STR_PARAMS = (
  "LanguageSetting",
  "GsmApn",
  # GithubUsername removed: SSH key import is done on the Comma 4 screen only.
)

ALLOWED_LANGUAGES = {"ja", "en"}

# --- Navigation guidance from the phone (Claude 2026-12-06) ---
# The phone reads Yahoo!カーナビ and sends "distance + direction". Display only: nothing here touches control.
NAV_PATH = Path(os.getenv("FALCONPILOT_NAV_PATH", "/dev/shm/falcon_nav.json"))
NAV_MAX_DISTANCE_M = 500_000
NAV_MAX_TEXT = 32
# Order matters: the more specific words first.
NAV_CODES = (
  ("Uターン", "uturn"), ("右斜め", "slight_right"), ("斜め右", "slight_right"), ("左斜め", "slight_left"),
  ("斜め左", "slight_left"), ("右折", "right"), ("右方向", "right"), ("左折", "left"), ("左方向", "left"),
  ("右側", "keep_right"), ("左側", "keep_left"), ("直進", "straight"), ("道なり", "straight"),
  ("目的地", "destination"), ("経由地", "waypoint"), ("出口", "exit"), ("入口", "entrance"), ("合流", "merge"),
  ("分岐", "fork"), ("料金所", "toll"),
)


def nav_code(text: str) -> str:
  t = unicodedata.normalize("NFKC", text or "")
  for word, code in NAV_CODES:
    if unicodedata.normalize("NFKC", word) in t:
      return code
  return "unknown"


def sanitize_nav(payload: Any) -> dict[str, Any]:
  """Check and tidy what the phone sent. Raises ValueError on anything unexpected."""
  if not isinstance(payload, dict):
    raise ValueError("not_an_object")
  active = payload.get("active") is True
  if not active:
    return {"active": False, "t": time.time()}
  d = payload.get("distance_m")
  if isinstance(d, bool) or not isinstance(d, (int, float)) or not (0 <= d <= NAV_MAX_DISTANCE_M):
    raise ValueError("bad_distance")
  text = payload.get("direction")
  if not isinstance(text, str):
    raise ValueError("bad_direction")
  text = "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch)[0] != "C")[:NAV_MAX_TEXT].strip()
  return {
    "active": True,
    "distance_m": int(round(d)),
    "direction_text": text,
    "code": nav_code(text),
    "has_next": payload.get("has_next") is True,
    "t": time.time(),
  }


def write_nav(nav: dict[str, Any]) -> None:
  # Unique tmp per writer: concurrent threads must not share one file.
  NAV_PATH.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=str(NAV_PATH.parent), prefix=".nav-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
      fh.write(json.dumps(nav, ensure_ascii=False))
    os.replace(tmp, NAV_PATH)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _get_params():
  try:
    from openpilot.common.params import Params
    return Params()
  except Exception:
    return None


def _decode_str(val: Any, default: str = "") -> str:
  if val is None:
    return default
  if isinstance(val, bytes):
    return val.decode("utf-8", errors="ignore")
  return str(val)


def _is_onroad() -> bool:
  """Fail closed: if the onroad state cannot be read, treat the car as onroad (writes are refused)."""
  params = _get_params()
  if params is None:
    return True
  try:
    return bool(params.get_bool("IsOnroad"))
  except Exception:
    return True


def _host_without_port(host: str) -> str:
  host = host.strip()
  if host.startswith("["):  # [ipv6]:port
    return host[1:host.find("]")] if "]" in host else host
  if host.count(":") == 1:
    return host.rsplit(":", 1)[0]
  return host


def _is_allowed_host(host_header: str | None) -> bool:
  """Block DNS rebinding: the Host header must be an IP literal, localhost, a MagicDNS short name or *.ts.net."""
  if not host_header:
    return False
  host = _host_without_port(host_header).lower().rstrip(".")
  try:
    ipaddress.ip_address(host)
    return True
  except ValueError:
    pass
  return host == "localhost" or "." not in host or host.endswith(".ts.net")


def _is_allowed_client(ip: str) -> bool:
  try:
    addr = ipaddress.ip_address(ip)
  except ValueError:
    return False
  if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
    addr = addr.ipv4_mapped
  return any(addr in net for net in ALLOWED_CLIENT_NETS)


def _get_git_branch() -> str:
  params = _get_params()
  if params is not None:
    try:
      b = params.get("GitBranch")
      if b:
        return _decode_str(b, "unknown")
    except Exception:
      pass
  return "unknown"


def _read_device_state() -> tuple[dict[str, str], dict[str, Any]]:
  params = _get_params()
  info: dict[str, str] = {}
  values: dict[str, Any] = {}
  if params is None:
    return info, values

  for k in INFO_PARAMS:
    try:
      info[k] = _decode_str(params.get(k), "N/A")
    except Exception:
      info[k] = "N/A"

  for k in BOOL_PARAMS:
    try:
      values[k] = bool(params.get_bool(k))
    except Exception:
      values[k] = False

  for k, (lo, hi) in INT_PARAMS.items():
    try:
      raw = params.get(k)
      iv = int(raw) if raw is not None else 1
      values[k] = max(lo, min(hi, iv))
    except Exception:
      values[k] = 1

  for k in STR_PARAMS:
    try:
      values[k] = _decode_str(params.get(k), "")
    except Exception:
      values[k] = ""

  return info, values


def _validate_device_params(payload: dict[str, Any]) -> list[tuple[str, Any]]:
  """Validate every key/value before anything is written (no partial apply)."""
  if not isinstance(payload, dict) or not payload:
    raise ValueError("JSON object required")
  ops: list[tuple[str, Any]] = []
  for key, val in payload.items():
    if key in BOOL_PARAMS:
      if not isinstance(val, bool):
        raise ValueError(f"{key} must be boolean")
      ops.append((key, val))
    elif key in INT_PARAMS:
      lo, hi = INT_PARAMS[key]
      if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ValueError(f"{key} must be integer in [{lo}, {hi}]")
      ops.append((key, val))
    elif key in STR_PARAMS:
      if not isinstance(val, str):
        raise ValueError(f"{key} must be string")
      sval = val.strip()
      if key == "LanguageSetting":
        if sval not in ALLOWED_LANGUAGES:
          raise ValueError(f"LanguageSetting must be one of {sorted(ALLOWED_LANGUAGES)}")
      elif key == "GsmApn":
        if sval and (len(sval) > 100 or not all(c.isalnum() or c in ".-_" for c in sval)):
          raise ValueError("GsmApn must be <=100 chars of [A-Za-z0-9.-_]")
      ops.append((key, sval))
    else:
      raise ValueError(f"unsupported_param: {key}")
  return ops


def _apply_device_params(payload: dict[str, Any]) -> list[str]:
  ops = _validate_device_params(payload)  # all validation before any write
  params = _get_params()
  if params is None:
    raise RuntimeError("params_unavailable")
  # Snapshot old values so a mid-write failure can be rolled back.
  old: dict[str, Any] = {}
  for key, _ in ops:
    try:
      old[key] = params.get_bool(key) if key in BOOL_PARAMS else params.get(key)
    except Exception:
      old[key] = None
  updated: list[str] = []
  try:
    for key, val in ops:
      if _is_onroad():  # re-check immediately before each write (TOCTOU)
        raise RuntimeError("vehicle_is_onroad")
      if key in BOOL_PARAMS:
        params.put_bool(key, val)
      elif key in INT_PARAMS:
        params.put(key, val)
      elif val == "":
        params.remove(key)
      else:
        params.put(key, val)
      updated.append(key)
  except Exception:
    for key in reversed(updated):
      try:
        if key in BOOL_PARAMS:
          params.put_bool(key, bool(old[key]))
        elif old[key] is None:
          params.remove(key)
        else:
          params.put(key, old[key])
      except Exception:
        pass
    raise
  return updated


def _load_config() -> dict[str, Any]:
  if CONFIG_PATH.exists():
    try:
      data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
      return data if isinstance(data, dict) else {}
    except Exception:
      pass
  return {}


def _save_config(data: dict[str, Any]) -> dict[str, Any]:
  data = validate_falconpilot_config(data)  # raises before any write
  if _is_onroad():  # re-check immediately before writing (TOCTOU)
    raise RuntimeError("vehicle_is_onroad")
  CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=str(CONFIG_PATH.parent), prefix=".config-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
      fh.write(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, CONFIG_PATH)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise
  return data


# DoS bounds: ThreadingHTTPServer spawns an unbounded thread per
# connection, and without a socket timeout a client that never
# finishes its headers (slowloris) holds that thread forever.
MAX_CONCURRENT_CONNECTIONS = 16
CONNECTION_TIMEOUT_S = 15


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
  allow_reuse_address = True
  daemon_threads = True
  request_queue_size = 32

  def __init__(self, *args, **kwargs):
    self._connection_slots = threading.BoundedSemaphore(MAX_CONCURRENT_CONNECTIONS)
    super().__init__(*args, **kwargs)

  def process_request(self, request, client_address):
    if not self._connection_slots.acquire(blocking=False):
      # At capacity: refuse immediately instead of spawning a thread.
      try:
        request.sendall(b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n")
      except OSError:
        pass
      self.shutdown_request(request)
      return
    try:
      super().process_request(request, client_address)
    except Exception:
      self._connection_slots.release()
      raise

  def process_request_thread(self, request, client_address):
    try:
      super().process_request_thread(request, client_address)
    finally:
      self._connection_slots.release()

  def handle_error(self, request, client_address):
    # Client disconnects / slowloris timeouts are expected noise;
    # don't let them flood the log.  Real handler bugs still surface.
    import sys
    exc = sys.exc_info()[1]
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout)):
      return
    super().handle_error(request, client_address)


class FalconPilotHandler(BaseHTTPRequestHandler):
  # StreamRequestHandler applies this to the socket in setup(), so it
  # also bounds reading the request line/headers (slowloris), not just
  # the body.  Previously only do_POST set a timeout, after headers.
  timeout = CONNECTION_TIMEOUT_S

  def log_message(self, format: str, *args: Any) -> None:
    # Keep logs quiet during normal operation to avoid unnecessary I/O on Comma 4
    return

  def _same_origin(self) -> str | None:
    host = self.headers.get("Host")
    return f"http://{host}" if host else None

  def _origin_allowed(self, origin: str | None) -> bool:
    if origin is None:
      return True  # native app / curl: no browser origin to check
    origin = origin.rstrip("/")
    return origin == self._same_origin() or origin in EXTRA_ALLOWED_ORIGINS

  def _send_cors_headers(self) -> None:
    # Never "*". Only echo back an explicitly allowed cross origin (same-origin requests need no CORS headers).
    origin = self.headers.get("Origin")
    if origin and origin.rstrip("/") in EXTRA_ALLOWED_ORIGINS:
      self.send_header("Access-Control-Allow-Origin", origin.rstrip("/"))
      self.send_header("Vary", "Origin")
      self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
      self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Falcon-Token")

  # Paths that work before pairing: the UI page itself, the reachability probe and the pairing call.
  # /api/whoami requires a valid token: unauthenticated proofs were an oracle that let any
  # reachable stranger fingerprint the device and learn how many phones are paired.
  _NO_AUTH_PATHS = {("GET", "/"), ("GET", "/index.html"), ("GET", "/health"), ("POST", "/api/pair")}

  def _authorized(self, method: str, path: str) -> bool:
    """Pairing gate (Claude 2026-12-05): every other request needs the token issued at pairing."""
    if (method, path) in self._NO_AUTH_PATHS:
      return True
    token = pairing.token_from_headers(self.headers.get("Cookie"), self.headers.get("X-Falcon-Token"))
    if pairing.is_valid_token(token):
      return True
    self._send_json(401, {"status": "error", "error": "pairing_required"})
    return False

  def _recheck_before_write(self, path: str) -> bool:
    """TOCTOU guard: body reading can take time (slow-body), so re-verify
    offroad state and token validity immediately before any side effect."""
    if _is_onroad():
      self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
      return False
    if ("POST", path) not in self._NO_AUTH_PATHS:
      token = pairing.token_from_headers(self.headers.get("Cookie"), self.headers.get("X-Falcon-Token"))
      if not pairing.is_valid_token(token):
        self._send_json(401, {"status": "error", "error": "pairing_required"})
        return False
    return True

  def _gate(self) -> bool:
    """Common checks for every request. Returns False (after replying) when the request must be refused."""
    if not _is_allowed_client(self.client_address[0]):
      self._send_json(403, {"status": "error", "error": "client_not_allowed"})
      return False
    if not _is_allowed_host(self.headers.get("Host")):
      self._send_json(403, {"status": "error", "error": "host_not_allowed"})
      return False
    if not self._origin_allowed(self.headers.get("Origin")):
      self._send_json(403, {"status": "error", "error": "origin_not_allowed"})
      return False
    return True

  def _send_json(self, code: int, payload: dict[str, Any], extra_headers: list[tuple[str, str]] | None = None) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    self.send_response(code)
    self._send_cors_headers()
    for k, v in extra_headers or []:
      self.send_header(k, v)
    self.send_header("Cache-Control", "no-store")
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def _send_html(self, code: int, html_bytes: bytes) -> None:
    self.send_response(code)
    self._send_cors_headers()
    self.send_header("Content-Type", "text/html; charset=utf-8")
    self.send_header("Content-Length", str(len(html_bytes)))
    self.end_headers()
    self.wfile.write(html_bytes)

  def _read_json_body(self) -> dict[str, Any]:
    # Only application/json: a cross-site page can send text/plain or form bodies without a CORS preflight.
    ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
      raise ValueError("content_type_must_be_application_json")
    try:
      length = int(self.headers.get("Content-Length", "0"))
    except ValueError:
      raise ValueError("bad_content_length")
    if length < 0 or length > 1024 * 1024:
      raise ValueError("body_too_large")
    if length == 0:
      return {}
    raw = self.rfile.read(length)
    if len(raw) != length:
      raise ValueError("incomplete_body")
    return json.loads(raw.decode("utf-8"))

  def do_OPTIONS(self) -> None:
    if not self._gate():
      return
    self.send_response(204)
    self._send_cors_headers()
    self.end_headers()

  def do_GET(self) -> None:
    if not self._gate():
      return
    path = self.path.split("?", 1)[0]
    if not self._authorized("GET", path):
      return

    if path in ("/", "/index.html"):
      if UI_HTML_PATH.exists():
        self._send_html(200, UI_HTML_PATH.read_bytes())
      else:
        self._send_json(200, {"status": "ok", "service": "falconpilot_api", "ui": "not_found"})
      return

    if path == "/health":
      self._send_json(200, {"status": "ok", "service": "falconpilot_api", "port": PORT})
      return

    if path == "/api/whoami":
      query = self.path.split("?", 1)[1] if "?" in self.path else ""
      nonce_hex = ""
      for part in query.split("&"):
        if part.startswith("n="):
          nonce_hex = part[2:]
      try:
        nonce = bytes.fromhex(nonce_hex)
      except ValueError:
        nonce = b""
      if not (16 <= len(nonce) <= 64):
        self._send_json(400, {"status": "error", "error": "bad_nonce"})
        return
      # Authenticated above; answer only the proof for the caller's own token,
      # never proofs for other paired phones.
      token = pairing.token_from_headers(self.headers.get("Cookie"), self.headers.get("X-Falcon-Token"))
      proof = pairing.proof_for_token(token, nonce)
      if proof is None:
        self._send_json(401, {"status": "error", "error": "pairing_required"})
        return
      self._send_json(200, {"status": "ok", "service": "falconpilot_api", "proofs": [proof]})
      return

    if path == "/api/status":
      self._send_json(200, {
        "status": "ok",
        "service": "falconpilot_api",
        "port": PORT,
        "onroad": _is_onroad(),
        "branch": _get_git_branch(),
        "config_exists": CONFIG_PATH.exists(),
        "curve_profile": get_curve_profile(CONFIG_PATH).to_dict(),
        "traffic_light_profile": get_traffic_light_profile(CONFIG_PATH).to_dict(),
        "stop_smooth_profile": get_stop_smooth_profile(CONFIG_PATH).to_dict(),
        "residential_limit_profile": get_residential_limit_profile(CONFIG_PATH).to_dict(),
        "poi_lookahead": _poi_lookahead.summary(),
      })
      return

    if path == "/api/config":
      self._send_json(200, {
        "status": "ok",
        "config": _load_config(),
        "curve_profile": get_curve_profile(CONFIG_PATH).to_dict(),
        "traffic_light_profile": get_traffic_light_profile(CONFIG_PATH).to_dict(),
        "stop_smooth_profile": get_stop_smooth_profile(CONFIG_PATH).to_dict(),
        "residential_limit_profile": get_residential_limit_profile(CONFIG_PATH).to_dict(),
        "poi_lookahead": _poi_lookahead.summary(),
      })
      return

    if path == "/api/device":
      info, values = _read_device_state()
      self._send_json(200, {
        "status": "ok",
        "onroad": _is_onroad(),
        "info": info,
        "params": values,
      })
      return

    self._send_json(404, {"status": "error", "error": "not_found"})

  def do_POST(self) -> None:
    try:
      self.connection.settimeout(15)
    except Exception:
      pass
    if not self._gate():
      return
    path = self.path.split("?", 1)[0]

    # Every POST must be application/json (also bodyless ones such as /api/sync and /api/reboot).
    ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
      self._send_json(415, {"status": "error", "error": "content_type_must_be_application_json"})
      return

    if not self._authorized("POST", path):
      return

    if path == "/api/nav":
      # Navigation guidance from the paired phone. Accepted while driving because it changes no setting:
      # it only updates what the Comma 4 screen shows (Claude 2026-12-06).
      try:
        write_nav(sanitize_nav(self._read_json_body()))
        self._send_json(200, {"status": "ok"})
      except Exception:
        self._send_json(400, {"status": "error", "error": "bad_request"})
      return

    if _is_onroad():
      self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
      return

    if path == "/api/pair":
      try:
        payload = self._read_json_body()
        code = payload.get("code") if isinstance(payload, dict) else None
        label = (self.headers.get("User-Agent") or "")[:80]
        if not self._recheck_before_write(path):
          return
        result, token, remaining = pairing.try_pair(code, label)
        if result == "ok" and token:
          self._send_json(200, {"status": "ok", "paired": True},
                          extra_headers=[("Set-Cookie", pairing.cookie_header(token))])
        else:
          self._send_json(403, {"status": "error", "error": result, "remaining": remaining})
      except Exception:
        self._send_json(400, {"status": "error", "error": "bad_request"})
      return

    if path == "/api/config":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        payload = validate_falconpilot_config(payload)
        if not self._recheck_before_write(path):
          return
        payload = _save_config(payload)
        self._send_json(200, {
          "status": "ok",
          "saved_to": str(CONFIG_PATH),
          "config": payload,
          "curve_profile": get_curve_profile(CONFIG_PATH).to_dict(),
          "traffic_light_profile": get_traffic_light_profile(CONFIG_PATH).to_dict(),
          "stop_smooth_profile": get_stop_smooth_profile(CONFIG_PATH).to_dict(),
          "residential_limit_profile": get_residential_limit_profile(CONFIG_PATH).to_dict(),
        })
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/device":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        _validate_device_params(payload)
        if not self._recheck_before_write(path):
          return
        updated = _apply_device_params(payload)
        info, values = _read_device_state()
        self._send_json(200, {
          "status": "ok",
          "updated": updated,
          "info": info,
          "params": values,
        })
      except RuntimeError as e:
        code = 409 if str(e) == "vehicle_is_onroad" else 503
        self._send_json(code, {"status": "error", "error": str(e)})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/device/action":
      try:
        payload = self._read_json_body()
        action = payload.get("action") if isinstance(payload, dict) else None
        params = _get_params()
        if params is None:
          self._send_json(503, {"status": "error", "error": "params_unavailable"})
          return

        # reset_calibration and fetch_ssh_keys removed: done on the Comma 4 screen only.

        if action not in ("reboot", "power_off"):
          self._send_json(400, {"status": "error", "error": f"unknown_action: {action}"})
          return
        if not self._recheck_before_write(path):
          return
        if action == "reboot":
          params.put_bool("DoReboot", True)
          self._send_json(200, {"status": "ok", "action": "reboot_scheduled"})
          return

        if action == "power_off":
          params.put_bool("DoShutdown", True)
          self._send_json(200, {"status": "ok", "action": "shutdown_scheduled"})
          return

        self._send_json(400, {"status": "error", "error": f"unknown_action: {action}"})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/poi/update":
      try:
        payload = self._read_json_body()
        lat = payload.get("lat") if isinstance(payload, dict) else None
        lon = payload.get("lon") if isinstance(payload, dict) else None
        radius_m = int(payload.get("radius_m", 20000)) if isinstance(payload, dict) else 20000

        if lat is None or lon is None:
          gps_raw = None
          try:
            from openpilot.common.params import Params
            gps_raw = Params("/dev/shm/params").get("LastGPSPosition")
          except Exception:
            pass
          if isinstance(gps_raw, bytes):
            gps_raw = gps_raw.decode("utf-8", errors="ignore")
          if isinstance(gps_raw, str) and gps_raw:
            gps = json.loads(gps_raw)
            lat = gps.get("latitude")
            lon = gps.get("longitude")
          elif isinstance(gps_raw, dict):
            lat = gps_raw.get("latitude")
            lon = gps_raw.get("longitude")

        if lat is None or lon is None:
          self._send_json(400, {"status": "error", "error": "gps_position_unavailable"})
          return

        if not self._recheck_before_write(path):
          return
        res = fetch_osm_pois(float(lat), float(lon), radius_m=radius_m,
                             should_save=lambda: not _is_onroad())
        _poi_lookahead.reload_if_changed()
        self._send_json(200, {"status": "ok", **res})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    if path == "/api/sync":
      if not self._recheck_before_write(path):
        return
      try:
        # Trigger sunnypilot's built-in updater check safely (offroad only)
        subprocess.run(["pkill", "-SIGUSR1", "-f", "openpilot.system.updated.updated"], check=False)
        self._send_json(200, {"status": "ok", "action": "updater_check_triggered"})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    if path == "/api/reboot":
      params = _get_params()
      if params is None:
        self._send_json(503, {"status": "error", "error": "params_unavailable"})
        return
      if not self._recheck_before_write(path):
        return
      try:
        params.put_bool("DoReboot", True)
        self._send_json(200, {"status": "ok", "action": "reboot_scheduled"})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    self._send_json(404, {"status": "error", "error": "not_found"})


DISCOVERY_MIN_INTERVAL_S = 5.0   # per source IP
DISCOVERY_MAX_SOURCES = 64       # bound the rate-limit table


def _discovery_reply_allowed(addr: tuple, last_reply: dict, now: float) -> bool:
  """Validate a UDP discovery source before replying.

  The source must be an allowed client (same allowlist as HTTP: loopback by default,
  private LAN / CGNAT only when explicitly configured), must not be unspecified,
  broadcast or multicast (spoofed-source reflection), and is rate-limited per IP.
  Updates last_reply when a reply is allowed."""
  try:
    ip = ipaddress.ip_address(addr[0])
  except (ValueError, IndexError, TypeError):
    return False
  if ip.is_unspecified or ip.is_multicast or str(ip) == "255.255.255.255":
    return False
  if not _is_allowed_client(str(ip)):
    return False
  key = str(ip)
  if now - last_reply.get(key, float("-inf")) < DISCOVERY_MIN_INTERVAL_S:
    return False
  if len(last_reply) >= DISCOVERY_MAX_SOURCES and key not in last_reply:
    oldest = min(last_reply, key=last_reply.get)
    del last_reply[oldest]
  last_reply[key] = now
  return True


def _run_udp_discovery_responder(stop_event: threading.Event) -> None:
  """Reply to UDP 'FALCONPILOT_DISCOVER' from allowed clients only (see _discovery_reply_allowed)."""
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", DISCOVERY_PORT))
    sock.settimeout(1.0)
    reply = json.dumps({"service": "falconpilot_api", "port": PORT}).encode("utf-8")
    last_reply: dict[str, float] = {}
    while not stop_event.is_set():
      try:
        data, addr = sock.recvfrom(256)
        if data.strip() == b"FALCONPILOT_DISCOVER" and _discovery_reply_allowed(addr, last_reply, time.monotonic()):
          sock.sendto(reply, addr)
      except socket.timeout:
        continue
      except Exception:
        continue
  except Exception:
    pass
  finally:
    sock.close()


def main() -> None:
  server = ReusableThreadingHTTPServer((HOST, PORT), FalconPilotHandler)
  stop_event = threading.Event()
  udp_thread = threading.Thread(target=_run_udp_discovery_responder, args=(stop_event,), daemon=True)
  udp_thread.start()

  def _handle_signal(signum: int, frame: Any) -> None:
    stop_event.set()
    threading.Thread(target=server.shutdown, daemon=True).start()

  signal.signal(signal.SIGINT, _handle_signal)
  signal.signal(signal.SIGTERM, _handle_signal)

  try:
    server.serve_forever(poll_interval=0.5)
  finally:
    stop_event.set()
    server.server_close()


if __name__ == "__main__":
  main()
