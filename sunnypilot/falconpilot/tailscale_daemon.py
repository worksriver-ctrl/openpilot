"""FalconPilot Tailscale daemon wrapper (offroad only).

Registered in process_config with only_offroad, so the process manager
stops it before driving; this wrapper also terminates the tailscaled
child on SIGTERM/SIGINT so no orphan keeps running onroad.  Remote
fixes are therefore a parked-car-only operation by construction.

Userspace networking: no TUN device, no iptables, no route changes,
so vehicle networking is untouched.  Tailscale SSH (built into
tailscaled) still works in this mode; plain OpenSSH inbound does not.

No auth key is stored in the repo.  First run: `tailscale up` prints a
login URL, which is captured to /data/tailscale/login-url.txt for the
owner to approve in a browser.  State persists under /data/tailscale
(survives reinstalls that keep /data; otherwise approve again).

Binary placement (one-time, parked, on Wi-Fi) -- see
sunnypilot/falconpilot/TAILSCALE.md.  DESK only, unverified on device.
"""
from __future__ import annotations

import os
import select
import signal
import subprocess
import tempfile
import sys
import time

BASE_DIR = "/data/tailscale"
TAILSCALED = os.path.join(BASE_DIR, "tailscaled")
TAILSCALE = os.path.join(BASE_DIR, "tailscale")
STATE_FILE = os.path.join(BASE_DIR, "tailscaled.state")
SOCKET_FILE = os.path.join(BASE_DIR, "tailscaled.sock")
LOGIN_URL_FILE = os.path.join(BASE_DIR, "login-url.txt")
HOSTNAME = "falcon-pilot"


def tailscaled_cmd() -> list[str]:
  return [TAILSCALED,
          "--tun=userspace-networking",
          f"--state={STATE_FILE}",
          f"--socket={SOCKET_FILE}"]


def tailscale_up_cmd() -> list[str]:
  # SSH on; never an exit node, never accept/advertise routes.
  return [TAILSCALE, f"--socket={SOCKET_FILE}", "up",
          "--ssh",
          f"--hostname={HOSTNAME}",
          "--accept-routes=false",
          "--advertise-exit-node=false",
          "--advertise-routes="]


def _write_login_url(text: str) -> None:
  try:
    _write_login_url_inner(text)
  except OSError:
    pass


def _write_login_url_inner(text: str) -> None:
  for token in text.split():
    if token.startswith("https://login.tailscale.com/"):
      fd, tmp = tempfile.mkstemp(dir=os.path.dirname(LOGIN_URL_FILE) or ".",
                                 prefix=".login-url-", suffix=".tmp")
      try:
        with os.fdopen(fd, "w") as f:
          f.write(token + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, LOGIN_URL_FILE)
      except BaseException:
        try:
          os.unlink(tmp)
        except OSError:
          pass
        raise
      return


_params = None


def enabled() -> bool:
  """App toggle FalconTailscaleEnabled.  Default ON."""
  global _params
  try:
    if _params is None:
      from openpilot.common.params import Params
      _params = Params()
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
    return get_bool(_params, "FalconTailscaleEnabled", default=True)
  except Exception:
    return True


def main() -> int:
  if not enabled():
    print("tailscale_daemon: disabled by app toggle", flush=True)
    # Stay alive offroad so toggling back ON in the app takes effect
    # on the next offroad start without a manager restart loop.
    while not enabled():
      time.sleep(5)
  if not (os.path.isfile(TAILSCALED) and os.access(TAILSCALED, os.X_OK)):
    print("tailscale_daemon: binary missing, see TAILSCALE.md", flush=True)
    return 0  # fail quiet; process_config only registers us if present
  os.makedirs(BASE_DIR, exist_ok=True)

  child = subprocess.Popen(tailscaled_cmd())
  stopping = False

  def _stop(signum, frame):  # noqa: ARG001
    nonlocal stopping
    stopping = True
    if child.poll() is None:
      child.terminate()

  signal.signal(signal.SIGTERM, _stop)
  signal.signal(signal.SIGINT, _stop)

  # Wait for the control socket, then bring the node up.  On first run
  # this blocks printing a login URL until the owner approves it; that
  # is fine offroad, and SIGTERM still tears everything down.
  up = None
  deadline = time.monotonic() + 30.0
  while not stopping and child.poll() is None and time.monotonic() < deadline:
    if os.path.exists(SOCKET_FILE):
      up = subprocess.Popen(tailscale_up_cmd(),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
      break
    time.sleep(0.2)

  next_up_retry = time.monotonic() + 10.0
  try:
    while not stopping and child.poll() is None:
      if up is None and os.path.exists(SOCKET_FILE) and time.monotonic() >= next_up_retry:
        try:
          up = subprocess.Popen(tailscale_up_cmd(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except OSError as e:
          print(f"tailscale_daemon: up retry failed: {e}", flush=True)
        next_up_retry = time.monotonic() + 60.0
      if not enabled():
        print("tailscale_daemon: disabled by app toggle, stopping", flush=True)
        break
      if up is not None and up.poll() is None and up.stdout:
        ready, _, _ = select.select([up.stdout], [], [], 0.5)
        if ready:
          line = up.stdout.readline()
          if line:
            print(f"tailscale up: {line.rstrip()}", flush=True)
            _write_login_url(line)
        continue
      if up is not None and up.poll() is not None:
        rest = up.stdout.read() if up.stdout else ""
        if rest:
          print(f"tailscale up: {rest.rstrip()}", flush=True)
          _write_login_url(rest)
        up = None
      time.sleep(0.5)
  finally:
    if up is not None and up.poll() is None:
      up.terminate()
    if child.poll() is None:
      child.terminate()
      try:
        child.wait(timeout=5)
      except subprocess.TimeoutExpired:
        child.kill()
  return 0


if __name__ == "__main__":
  sys.exit(main())
