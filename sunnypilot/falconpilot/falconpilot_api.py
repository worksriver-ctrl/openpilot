#!/usr/bin/env python3
from __future__ import annotations
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import threading
import time
import urllib.request
import hmac
import hashlib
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
  from openpilot.sunnypilot.falconpilot.secure_transport import server_context, TLS_DIR
  from openpilot.sunnypilot.falconpilot.enrollment import csr_id, sign_csr
  from openpilot.sunnypilot.falconpilot.pairing_auth import PairingAuth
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
  from secure_transport import server_context, TLS_DIR  # type: ignore
  from enrollment import csr_id, sign_csr
  from pairing_auth import PairingAuth  # type: ignore

_poi_lookahead = MapPoiLookahead()
_pairing_auth = PairingAuth()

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
  # Legacy fixed token: disabled by default. It only works when the
  # owner explicitly opts in for migration; QR pairing is the norm.
  if os.getenv("FALCONPILOT_ALLOW_LEGACY_TOKEN") != "1":
    return None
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
  return _onroad_state() is True


# deviceState is published at 2 Hz (cereal/services.py); a message
# older than this is stale and must not confirm offroad.
DEVICE_STATE_MAX_AGE_S = 3.0
_device_sm: Any = None
_cereal_missing = False
_device_sm_lock = threading.Lock()


def _load_messaging() -> Any:
  from cereal import messaging
  return messaging


def _fresh_device_started() -> tuple[bool, bool | None]:
  """(subscription available, started) from a fresh deviceState.

  IsOnroad/IsOffroad params are only rewritten by manager on a
  started transition, so a dead manager/thermald can leave a stale
  "offroad" behind. deviceState.started is the live signal manager
  itself derives those params from, so subscribe to it directly and
  require a recent message.

  The params-only fallback (available=False) is strictly limited to
  a PC/dev environment where the top-level cereal package does not
  exist at all. On a real device cereal is importable, so any
  subscription failure -- broken messaging module, SubMaster
  creation/update/read error, missing or stale message -- reports
  available with started=None, which the caller treats as unknown
  and blocks changes. There is deliberately no environment-variable
  switch to disable this freshness check.
  """
  global _device_sm, _cereal_missing
  with _device_sm_lock:
    if _cereal_missing:
      return (False, None)
    try:
      if _device_sm is None:
        try:
          messaging = _load_messaging()
        except ModuleNotFoundError as e:
          if e.name != "cereal":
            # cereal exists but is broken (missing submodule or
            # dependency): that is a device-side failure, not a PC.
            return (True, None)
          _cereal_missing = True
          return (False, None)
        _device_sm = messaging.SubMaster(["deviceState"], poll="deviceState")
      _device_sm.update(0)
      if not _device_sm.seen["deviceState"] or not _device_sm.valid["deviceState"]:
        return (True, None)
      if time.monotonic() - _device_sm.recv_time["deviceState"] > DEVICE_STATE_MAX_AGE_S:
        return (True, None)
      return (True, bool(_device_sm["deviceState"].started))
    except Exception:
      # Subscription broke on a device where cereal exists: unknown,
      # never silently trust possibly-stale params. Do not cache the
      # failure, so a recovered subscription is picked up again.
      return (True, None)


def _onroad_state(params: Any = None, device: tuple[bool, bool | None] | None = None) -> bool | None:
  """True = onroad, False = offroad, None = unknown.

  Fail-safe: a missing/unreadable IsOnroad must NOT read as offroad
  (get_bool defaults to False for absent keys). Offroad is only
  confirmed when IsOnroad exists and is False AND IsOffroad is True
  (manager writes both together) AND a fresh deviceState agrees
  started is False; anything else is unknown/onroad, which blocks
  change operations. A stale or missing deviceState therefore
  blocks changes instead of trusting possibly-stale params. The
  only exception is a PC/dev environment without the cereal
  package at all, where no live signal exists to subscribe to and
  params alone decide (see _fresh_device_started).
  """
  if params is None:
    params = _get_params()
  params_state: bool | None = None
  if params is not None:
    try:
      if params.get("IsOnroad") is not None:
        if params.get_bool("IsOnroad"):
          params_state = True
        elif params.get("IsOffroad") is not None and params.get_bool("IsOffroad"):
          params_state = False
    except Exception:
      params_state = None
  if params_state is True:
    return True
  available, started = device if device is not None else _fresh_device_started()
  if not available:
    return params_state
  if started is None:
    return None  # stale/missing live signal: unknown, block changes
  if started:
    return True
  # Fresh deviceState says not started; still require the params
  # confirmation so a disagreement blocks instead of allowing.
  return False if params_state is False else None


# Paths reachable without a paired-device token. The UI page itself is
# public; every /api/ endpoint requires authentication.
PUBLIC_PATHS = {"/", "/index.html", "/health", "/pair/claim", "/pair/enroll"}

# Allowed while onroad (or when the onroad state is unknown): navigation
# intake and status only. Everything else needs confirmed offroad.
ONROAD_ALLOWED = {("GET", "/api/nav"), ("POST", "/api/nav"), ("GET", "/api/status")}


def is_access_allowed(method: str, path: str, onroad: bool | None) -> bool:
  if (method, path) in ONROAD_ALLOWED:
    return True
  if path in PUBLIC_PATHS and method in ("GET", "POST"):
    # Pairing is offroad-only; the rest of the public paths are read-only.
    return path not in ("/pair/claim", "/pair/enroll") or onroad is False
  return onroad is False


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
    if _onroad_state() is not False:
      raise PermissionError("vehicle_is_onroad")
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
  # The fetch can take seconds; re-check immediately before writing.
  if _onroad_state() is not False:
    raise PermissionError("vehicle_is_onroad")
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


class MutualTLSServer(ReusableThreadingHTTPServer):
  def __init__(self, address, handler, context):
    self.tls_context = context
    super().__init__(address, handler)

  def process_request_thread(self, request, client_address):
    # Handshake in the worker, not the accept loop.
    try:
      request.settimeout(5.0)
      with self.tls_context.wrap_socket(request, server_side=True) as secure:
        super().process_request_thread(secure, client_address)
    except (OSError, ssl.SSLError):
      self.shutdown_request(request)


class FalconPilotHandler(BaseHTTPRequestHandler):
  def log_message(self, format: str, *args: Any) -> None:
    # Keep logs quiet during normal operation to avoid unnecessary I/O on Comma 4
    return

  def _send_cors_headers(self) -> None:
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Falcon-Token")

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
    if not self._check_auth(self.path.split("?", 1)[0]):
      return
    self.send_response(204)
    self._send_cors_headers()
    self.end_headers()


  def _check_auth(self, path: str) -> bool:
    if self.command == "POST" and path in ("/pair/enroll", "/pair/claim"):
      return True
    peer = self.connection.getpeercert(binary_form=True) if isinstance(self.connection, ssl.SSLSocket) else None
    provided = self.headers.get("X-Falcon-Token", "")
    if peer and _pairing_auth.verify(provided, hashlib.sha256(peer).hexdigest()) is not None:
      return True
    self._send_json(401, {"status": "error", "error": "unauthorized"})
    return False

  def _check_access(self, method: str, path: str) -> bool:
    if is_access_allowed(method, path, _onroad_state()):
      return True
    self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
    return False

  def _recheck_offroad(self) -> bool:
    """Re-verify offroad immediately before a change operation.

    _check_access runs at request start, but body parsing/validation
    (and, for some actions, network fetches) happens in between; the
    vehicle may have started moving since. Unknown state also blocks.
    """
    if _onroad_state() is False:
      return True
    self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
    return False

  def do_GET(self) -> None:
    path = self.path.split("?", 1)[0]
    if not self._check_auth(path):
      return
    if not self._check_access("GET", path):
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

    if path == "/api/auth/devices":
      self._send_json(200, {"status": "ok", "devices": _pairing_auth.list_devices()})
      return

    self._send_json(404, {"status": "error", "error": "not_found"})

  def do_POST(self) -> None:
    path = self.path.split("?", 1)[0]
    if not self._check_auth(path):
      return
    if not self._check_access("POST", path):
      return

    if path in ("/pair/enroll", "/pair/claim"):
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        if not self._recheck_offroad():
          return
        code = str(payload.get("code", ""))
        pem = payload.get("csr")
        digest = csr_id(pem)
        if path == "/pair/enroll":
          if not _pairing_auth.enrollment_request(code, digest):
            self._send_json(403, {"status": "error"})
          else:
            self._send_json(202, {"status": "pending_approval", "csr_sha256": digest})
          return
        result = _pairing_auth.claim(code, str(payload.get("device_name", "")), digest,
                                    lambda: sign_csr(pem, TLS_DIR), lambda: _onroad_state() is False)
        if result is None:
          self._send_json(401, {"status": "error", "error": "invalid_or_expired_pairing_code"})
          return
        self._send_json(200, {"status": "ok", **result})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": "enrollment_failed"})
      return

    if path == "/api/auth/revoke":
      try:
        payload = self._read_json_body()
        device_id = str(payload.get("device_id", "")) if isinstance(payload, dict) else ""
        if not self._recheck_offroad():
          return
        if not _pairing_auth.revoke(device_id):
          self._send_json(404, {"status": "error", "error": "device_not_found"})
          return
        self._send_json(200, {"status": "ok", "revoked": device_id})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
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
        if not self._recheck_offroad():
          return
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
        if not self._recheck_offroad():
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
        self._send_json(503, {"status": "error", "error": str(e)})
      except Exception as e:
        self._send_json(400, {"status": "error", "error": str(e)})
      return

    if path == "/api/sunny":
      try:
        payload = self._read_json_body()
        if not isinstance(payload, dict):
          raise ValueError("JSON object required")
        if not self._recheck_offroad():
          return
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
        if not self._recheck_offroad():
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
      except PermissionError:
        self._send_json(409, {"status": "error", "error": "vehicle_is_onroad"})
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
        if not self._recheck_offroad():
          return

        res = fetch_osm_pois(float(lat), float(lon), radius_m=radius_m)
        _poi_lookahead.reload_if_changed()
        self._send_json(200, {"status": "ok", **res})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    if path == "/api/sync":
      if not self._recheck_offroad():
        return
      try:
        # Trigger sunnypilot's built-in updater check safely (offroad only)
        subprocess.run(["pkill", "-SIGUSR1", "-f", "system.updated.updated"], check=False)
        self._send_json(200, {"status": "ok", "action": "updater_check_triggered"})
      except Exception as e:
        self._send_json(500, {"status": "error", "error": str(e)})
      return

    if path == "/api/reboot":
      params = _get_params()
      if params is None:
        self._send_json(503, {"status": "error", "error": "params_unavailable"})
        return
      if not self._recheck_offroad():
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
    reply = json.dumps({"service": "falconpilot_api", "port": PORT, "scheme": "https", "mtls": True}).encode("utf-8")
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
  if _get_api_token() is None and not _pairing_auth.list_devices():
    print("No paired devices yet. Pair a phone via the Falcon Pairing QR code on the device.")
  try:
    context = server_context()
  except Exception as exc:
    print(f"Falcon Pilot TLS unavailable: {type(exc).__name__}", flush=True)
    # Isolated optional process: stay idle rather than crash-loop or bind plaintext.
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    stop.wait()
    return
  server = MutualTLSServer((HOST, PORT), FalconPilotHandler, context)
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
