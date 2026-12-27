"""FalconPilot pairing state storage (desk implementation).

Why this module exists: the installed release-mici build ships a prebuilt
``common/params_pyx.so`` whose compiled-in key registry predates the
FalconPilot keys added to ``common/params_keys.h``.  On device,
``Params.get_bool("FalconPilotPairingEnabled")`` / ``put_bool(...)`` raise
``UnknownKeyName`` until the native module is rebuilt, so the settings
toggle flipped and immediately reverted to OFF (grey pill, no reaction).

Until that rebuild exists, fall back to a small state file next to the
params directory (``<params>/../falconpilot_<key>``).  It must NOT live
inside the params ``d/`` directory: ``Params.clearAll`` deletes files that
are not in the compiled registry on manager start and on onroad/offroad
transitions.  The sibling location survives those sweeps.

The registered Param stays primary once it holds a value.  But a
registered-yet-unset Param must not silently revert to its registry
default and discard a fallback value written while the key was unknown
(e.g. Tailscale OFF -> ON after a params rebuild / params reset):
``Params.get(key)`` without ``return_default`` returns None when unset,
so unset + fallback present means the fallback decides and is migrated
back into the Param.  All failures are fail-closed
(enabled=False / value=None / write=False).
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional

PARAM_ENABLED = "FalconPilotPairingEnabled"
PARAM_PAIRED_FINGERPRINT = "FalconPilotPairedFingerprint"
PARAM_ENDPOINT = "FalconPilotPairingEndpoint"


def _fallback_path(params, key: str) -> Optional[Path]:
  try:
    base = params.get_param_path()
  except Exception:
    return None
  if not isinstance(base, str) or not base:
    return None
  # get_param_path() -> "<params>/d"; store beside it, not inside it.
  return Path(base).parent / f"falconpilot_{key}"


def _read_fallback(params, key: str) -> Optional[str]:
  path = _fallback_path(params, key)
  if path is None:
    return None
  try:
    value = path.read_text(encoding="utf-8").strip()
  except Exception:
    return None
  return value or None


def _write_fallback(params, key: str, value: str) -> bool:
  path = _fallback_path(params, key)
  if path is None:
    return False
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".falconpilot_")
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
      os.replace(tmp, path)
    except Exception:
      try:
        os.unlink(tmp)
      except Exception:
        pass
      raise
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
      os.fsync(dir_fd)
    finally:
      os.close(dir_fd)
  except Exception:
    return False
  return _read_fallback(params, key) == value


def _param_unset_value(params, key):
  """(is_registered, value_or_None_if_unset).

  Raises only via caller handling; unknown key -> (False, None).
  """
  try:
    return True, params.get(key)
  except Exception:
    return False, None


def get_pairing_enabled(params) -> bool:
  """Strict True only; any failure is False (fail-closed)."""
  registered, value = _param_unset_value(params, PARAM_ENABLED)
  if registered and value is not None:
    return value is True
  fallback = _read_fallback(params, PARAM_ENABLED)
  if fallback in ("1", "0"):
    enabled = fallback == "1"
    if registered:
      try:
        params.put_bool(PARAM_ENABLED, enabled, block=True)
      except Exception:
        pass
    return enabled
  if registered:
    try:
      return params.get_bool(PARAM_ENABLED) is True
    except Exception:
      return False
  return False


def set_pairing_enabled(params, state: bool) -> bool:
  """Persist the toggle; True only if the value reads back as written."""
  state = state is True
  # Always record the fallback too, so a later params reset/rebuild
  # cannot silently revert the toggle to the registry default.
  _write_fallback(params, PARAM_ENABLED, "1" if state else "0")
  try:
    params.put_bool(PARAM_ENABLED, state, block=True)
    return get_pairing_enabled(params) is state
  except Exception:
    return _read_fallback(params, PARAM_ENABLED) == ("1" if state else "0")


def get_string(params, key: str) -> Optional[str]:
  registered, value = _param_unset_value(params, key)
  if registered and isinstance(value, str) and value:
    return value
  fallback = _read_fallback(params, key)
  if fallback:
    if registered and value is None:
      try:
        params.put(key, fallback, block=True)
      except Exception:
        pass
    return fallback
  return value if isinstance(value, str) and value else None


def set_string(params, key: str, value: str) -> bool:
  if not isinstance(value, str) or not value:
    return False
  _write_fallback(params, key, value)
  try:
    params.put(key, value, block=True)
    return get_string(params, key) == value
  except Exception:
    return _read_fallback(params, key) == value


def get_bool(params, key: str, default: bool = False) -> bool:
  """Bool Param with fallback-file support for prebuilt params_pyx.

  A set Param wins.  A registered-but-unset Param (params rebuild /
  reset) does NOT win over a fallback value: the fallback decides and
  is migrated back into the Param, so toggles never silently revert
  to the registry default.  With neither, the caller's default applies
  (None default -> None, for unset detection by settings_daemon).
  """
  registered, value = _param_unset_value(params, key)
  if registered and value is not None:
    return value is True
  fallback = _read_fallback(params, key)
  if fallback in ("1", "0"):
    result = fallback == "1"
    if registered:
      try:
        params.put_bool(key, result, block=True)
      except Exception:
        pass
    return result
  if registered and default is not None:
    # No fallback: registry default is the intended value.
    try:
      return params.get_bool(key) is True
    except Exception:
      pass
  return None if default is None else default is True


def get_int(params, key: str, default: int = 0) -> int:
  """Int Param with fallback-file support; unset Param + fallback migrates."""
  registered, value = _param_unset_value(params, key)
  if registered and value is not None:
    try:
      return int(value)
    except (TypeError, ValueError):
      pass
  fallback = _read_fallback(params, key)
  try:
    result = int(fallback)
  except (TypeError, ValueError):
    result = None
  if result is not None:
    if registered:
      try:
        params.put(key, str(result), block=True)
      except Exception:
        pass
    return result
  if registered and default is not None:
    try:
      return int(params.get(key, return_default=True))
    except Exception:
      pass
  return default
