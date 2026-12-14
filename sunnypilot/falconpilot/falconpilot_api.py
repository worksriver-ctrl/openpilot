#!/usr/bin/env python3
import json
import os
import re
import signal
import socket
import subprocess
import threading
import urllib.request
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:
  from openpilot.sunnypilot.falconpilot.config import (
    get_curve_profile,
    get_intersection_slowdown_profile,
    get_limit_speed_follow_profile,
    get_residential_limit_profile,
    get_stop_smooth_profile,
    get_traffic_light_profile,
    get_uphill_assist_profile,
  )
  from openpilot.sunnypilot.falconpilot.map_lookahead import MapPoiLookahead, fetch_osm_pois
except Exception:
  from config import (  # type: ignore
    get_curve_profile,
    get_intersection_slowdown_profile,
    get_limit_speed_follow_profile,
    get_residential_limit_profile,
    get_stop_smooth_profile,
    get_traffic_light_profile,
    get_uphill_assist_profile,
  )
  from map_lookahead import MapPoiLookahead, fetch_osm_pois  # type: ignore

_poi_lookahead = MapPoiLookahead()

HOST = os.getenv("FALCONPILOT_API_HOST", "0.0.0.0")
PORT = int(os.getenv("FALCONPILOT_API_PORT", "8765"))
DISCOVERY_PORT = int(os.getenv("FALCONPILOT_DISCOVERY_PORT", "8766"))
CONFIG_PATH = Path(os.getenv("FALCONPILOT_CONFIG_PATH", "/data/falconpilot_config.json"))
NAV_PATH = Path(os.getenv("FALCONPILOT_NAV_PATH", "/data/falconpilot_nav.json"))
UI_HTML_PATH = Path(__file__).with_name("index.html")

_nav_state: dict[str, Any] = {
  "turn_direction": None,
  "dist_m": 0.0,
  "road_name": "",
  "announcement": "",
}


def _load_nav_state() -> dict[str, Any]:
  global _nav_state
  if NAV_PATH.exists():
    try:
      data = json.loads(NAV_PATH.read_text(encoding="utf-8"))
      if isinstance(data, dict):
        _nav_state = data
    except Exception:
      pass
  return _nav_state


def _save_nav_state(state: dict[str, Any]) -> None:
  global _nav_state
  _nav_state = dict(state)
  try:
    NAV_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = NAV_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(_nav_state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(NAV_PATH)
  except Exception:
    pass

INFO_PARAMS = ("DongleId", "HardwareSerial", "Version", "GitBranch")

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
  "SshEnabled",
  "AdbEnabled",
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
  "GithubUsername",
  "GithubSshKeys",
  "FalconPilotApiToken",
)

ALLOWED_LANGUAGES = {"ja", "en"}


def _get_params():
  try:
    from openpilot.common.params import Params
    return Params()
  except Exception:
    return None



def _get_api_token() -> str | None:
  env_token = os.getenv("FALCONPILOT_API_TOKEN")
  if env_token:
    return env_token
  params = _get_params()
  if params is not None:
    try:
      param_token = params.get("FalconPilotApiToken")
      if param_token:
        return _decode_str(param_token)
    except Exception:
      pass
  return None

def _decode_str(val: Any, default: str = "") -> str:
  if val is None:
    return default
  if isinstance(val, bytes):
    return val.decode("utf-8", errors="ignore")
  return str(val)


def _is_onroad() -> bool:
  params = _get_params()
  if params is None:
    return False
  try:
    return bool(params.get_bool("IsOnroad"))
  except Exception:
    return False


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


def _apply_device_params(payload: dict[str, Any]) -> list[str]:
  params = _get_params()
  if params is None:
    raise RuntimeError("params_unavailable")

  updated: list[str] = []
  for key, val in payload.items():
    if key in BOOL_PARAMS:
      if not isinstance(val, bool):
        raise ValueError(f"{key} must be boolean")
      params.put_bool(key, val)
      updated.append(key)
    elif key in INT_PARAMS:
      lo, hi = INT_PARAMS[key]
      if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
        raise ValueError(f"{key} must be integer in [{lo}, {hi}]")
      params.put(key, val)
      updated.append(key)
    elif key in STR_PARAMS:
      if not isinstance(val, str):
        raise ValueError(f"{key} must be string")
      sval = val.strip()
      if key == "LanguageSetting":
        if sval not in ALLOWED_LANGUAGES:
          raise ValueError(f"LanguageSetting must be one of {sorted(ALLOWED_LANGUAGES)}")
        params.put(key, sval)
      elif sval == "":
        params.remove(key)
      else:
        params.put(key, sval)
      updated.append(key)
    else:
      raise ValueError(f"unsupported_param: {key}")
  return updated


def _fetch_github_ssh_keys(username: str) -> dict[str, Any]:
  params = _get_params()
  if params is None:
    raise RuntimeError("params_unavailable")
  uname = username.strip()
  if not uname:
    params.remove("GithubUsername")
    params.remove("GithubSshKeys")
    return {"action": "ssh_keys_cleared"}
  if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", uname):
    raise ValueError("invalid_github_username")

  url = f"https://github.com/{uname}.keys"
  req = urllib.request.Request(url, headers={"User-Agent": "FalconPilot/1.0"})
  with urllib.request.urlopen(req, timeout=8) as resp:
    keys_text = resp.read().decode("utf-8", errors="ignore").strip()
  if not keys_text:
    raise ValueError("no_ssh_keys_found_for_user")
  params.put("GithubUsername", uname)
  params.put("GithubSshKeys", keys_text)
  return {"action": "ssh_keys_updated", "username": uname, "key_count": len(keys_text.splitlines())}


def _load_config() -> dict[str, Any]:
  if CONFIG_PATH.exists():
    try:
      return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
      pass
  return {}


def _save_config(data: dict[str, Any]) -> None:
  CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
  tmp_path = CONFIG_PATH.with_suffix(".tmp")
  tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
  tmp_path.replace(CONFIG_PATH)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
  allow_reuse_address = True
  daemon_threads = True


class FalconPilotHandler(BaseHTTPRequestHandler):
  def log_message(self, format: str, *args: Any) -> None:
    # Keep logs quiet during normal operation to avoid unnecessary I/O on Comma 4
    return

  def _send_cors_headers(self) -> None:
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type")

  def _send_json(self, code: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    self.send_response(code)
    self._send_cors_headers()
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
    length = int(self.headers.get("Content-Length", "0"))
    if length <= 0:
      return {}
    raw = self.rfile.read(min(length, 1024 * 1024))
    return json.loads(raw.decode("utf-8"))

  def do_OPTIONS(self) -> None:
    self.send_response(204)
    self._send_cors_headers()
    self.end_headers()


  def _check_auth(self, path: str) -> bool:
    if not path.startswith("/api/"):
      return True
    expected = _get_api_token()
    if not expected:
      return True
    provided = self.headers.get("X-Falcon-Token", "")
    if not hmac.compare_digest(expected, provided):
      self._send_json(401, {"status": "error", "error": "unauthorized"})
      return False
    return True

  def do_GET(self) -> None:
    path = self.path.split("?", 1)[0]
    if not self._check_auth(path):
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

    if path == "/api/nav":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")

        turn_dir = payload.get("turn_direction")
        if turn_dir not in ("left", "right", None):
          raise ValueError("turn_direction must be 'left', 'right', or null")

        dist_m = payload.get("dist_m")
        if not isinstance(dist_m, (int, float)) or isinstance(dist_m, bool):
          raise ValueError("dist_m must be a number")
        dist_m = float(dist_m)
        if dist_m < 0.0:
          raise ValueError("dist_m must be >= 0")

        road_name = payload.get("road_name")
        if road_name is None:
          road_name = ""
        elif not isinstance(road_name, str):
          raise ValueError("road_name must be a string")

        announcement = payload.get("announcement")
        if announcement is None:
          announcement = ""
        elif not isinstance(announcement, str):
          raise ValueError("announcement must be a string")

        nav_data = {
          "turn_direction": turn_dir,
          "dist_m": round(dist_m, 1),
          "road_name": road_name.strip(),
          "announcement": announcement.strip(),
        }
        _save_nav_state(nav_data)
        self._send_json(200, {
          "status": "ok",
          "nav": nav_data,
        })
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/config":
      self._send_json(200, {
        "status": "ok",
        "config": _load_config(),
        "curve_profile": get_curve_profile(CONFIG_PATH).to_dict(),
        "traffic_light_profile": get_traffic_light_profile(CONFIG_PATH).to_dict(),
        "stop_smooth_profile": get_stop_smooth_profile(CONFIG_PATH).to_dict(),
        "residential_limit_profile": get_residential_limit_profile(CONFIG_PATH).to_dict(),
        "limit_speed_follow_profile": get_limit_speed_follow_profile(CONFIG_PATH).to_dict(),
        "intersection_slowdown_profile": get_intersection_slowdown_profile(CONFIG_PATH).to_dict(),
        "uphill_assist_profile": get_uphill_assist_profile(CONFIG_PATH).to_dict(),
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

    if path == "/api/sunny":
      info, values = _read_device_state()
      self._send_json(200, {
        "status": "ok",
        "service": "sunnypilot",
        "onroad": _is_onroad(),
        "info": info,
        "params": values,
      })
      return

    if path == "/api/nav":
      self._send_json(200, {
        "status": "ok",
        "nav": _load_nav_state(),
      })
      return

    self._send_json(404, {"status": "error", "error": "not_found"})

  def do_POST(self) -> None:
    path = self.path.split("?", 1)[0]
    if not self._check_auth(path):
      return

    if path != "/api/nav" and _is_onroad():
      self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
      return

    if path == "/api/nav":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")

        turn_dir = payload.get("turn_direction")
        if turn_dir not in ("left", "right", None):
          raise ValueError("turn_direction must be 'left', 'right', or null")

        dist_m = payload.get("dist_m")
        if not isinstance(dist_m, (int, float)) or isinstance(dist_m, bool):
          raise ValueError("dist_m must be a number")
        dist_m = float(dist_m)
        if dist_m < 0.0:
          raise ValueError("dist_m must be >= 0")

        road_name = payload.get("road_name")
        if road_name is None:
          road_name = ""
        elif not isinstance(road_name, str):
          raise ValueError("road_name must be a string")

        announcement = payload.get("announcement")
        if announcement is None:
          announcement = ""
        elif not isinstance(announcement, str):
          raise ValueError("announcement must be a string")

        nav_data = {
          "turn_direction": turn_dir,
          "dist_m": round(dist_m, 1),
          "road_name": road_name.strip(),
          "announcement": announcement.strip(),
        }
        _save_nav_state(nav_data)
        self._send_json(200, {
          "status": "ok",
          "nav": nav_data,
        })
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/config":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        _save_config(payload)
        self._send_json(200, {
          "status": "ok",
          "saved_to": str(CONFIG_PATH),
          "config": payload,
          "curve_profile": get_curve_profile(CONFIG_PATH).to_dict(),
          "traffic_light_profile": get_traffic_light_profile(CONFIG_PATH).to_dict(),
          "stop_smooth_profile": get_stop_smooth_profile(CONFIG_PATH).to_dict(),
          "residential_limit_profile": get_residential_limit_profile(CONFIG_PATH).to_dict(),
          "limit_speed_follow_profile": get_limit_speed_follow_profile(CONFIG_PATH).to_dict(),
          "intersection_slowdown_profile": get_intersection_slowdown_profile(CONFIG_PATH).to_dict(),
          "uphill_assist_profile": get_uphill_assist_profile(CONFIG_PATH).to_dict(),
        })
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/device":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        updated = _apply_device_params(payload)
        info, values = _read_device_state()
        self._send_json(200, {
          "status": "ok",
          "updated": updated,
          "info": info,
          "params": values,
        })
      except RuntimeError as e:
        self._send_json(503, {"status": "error", "error": str(e)})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/sunny":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        updated = _apply_device_params(payload)
        info, values = _read_device_state()
        self._send_json(200, {
          "status": "ok",
          "service": "sunnypilot",
          "updated": updated,
          "info": info,
          "params": values,
        })
      except RuntimeError as e:
        self._send_json(503, {"status": "error", "error": str(e)})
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

        if action == "reset_calibration":
          for k in ("CalibrationParams", "LiveTorqueParameters", "LiveParameters", "LiveParametersV2", "LiveDelay"):
            params.remove(k)
          params.put_bool("OnroadCycleRequested", True)
          self._send_json(200, {"status": "ok", "action": "calibration_reset"})
          return

        if action == "reboot":
          params.put_bool("DoReboot", True)
          self._send_json(200, {"status": "ok", "action": "reboot_scheduled"})
          return

        if action == "power_off":
          params.put_bool("DoShutdown", True)
          self._send_json(200, {"status": "ok", "action": "shutdown_scheduled"})
          return

        if action == "fetch_ssh_keys":
          res = _fetch_github_ssh_keys(str(payload.get("username", "")))
          self._send_json(200, {"status": "ok", **res})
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

        res = fetch_osm_pois(float(lat), float(lon), radius_m=radius_m)
        _poi_lookahead.reload_if_changed()
        self._send_json(200, {"status": "ok", **res})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    if path == "/api/sync":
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
      try:
        params.put_bool("DoReboot", True)
        self._send_json(200, {"status": "ok", "action": "reboot_scheduled"})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    self._send_json(404, {"status": "error", "error": "not_found"})


def _run_udp_discovery_responder(stop_event: threading.Event) -> None:
  """Reply to LAN/tethering UDP broadcast 'FALCONPILOT_DISCOVER' so apps find Comma 4 with zero IP setup."""
  sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
  try:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", DISCOVERY_PORT))
    sock.settimeout(1.0)
    reply = json.dumps({"service": "falconpilot_api", "port": PORT}).encode("utf-8")
    while not stop_event.is_set():
      try:
        data, addr = sock.recvfrom(256)
        if data.strip() == b"FALCONPILOT_DISCOVER":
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
  if _get_api_token() is None:
    print("WARNING: No FALCONPILOT_API_TOKEN or FalconPilotApiToken configured. API is unprotected!")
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
