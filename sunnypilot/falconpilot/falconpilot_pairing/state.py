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

The registered Param stays primary: once a rebuilt params_pyx knows the
keys, reads/writes go through Params again and the fallback file is only
consulted if the Param read fails.  All failures are fail-closed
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


def get_pairing_enabled(params) -> bool:
  """Strict True only; any failure is False (fail-closed)."""
  try:
    return params.get_bool(PARAM_ENABLED) is True
  except Exception:
    return _read_fallback(params, PARAM_ENABLED) == "1"


def set_pairing_enabled(params, state: bool) -> bool:
  """Persist the toggle; True only if the value reads back as written."""
  state = state is True
  try:
    params.put_bool(PARAM_ENABLED, state, block=True)
    return get_pairing_enabled(params) is state
  except Exception:
    return _write_fallback(params, PARAM_ENABLED, "1" if state else "0")


def get_string(params, key: str) -> Optional[str]:
  try:
    value = params.get(key)
  except Exception:
    return _read_fallback(params, key)
  return value if isinstance(value, str) and value else None


def set_string(params, key: str, value: str) -> bool:
  if not isinstance(value, str) or not value:
    return False
  try:
    params.put(key, value, block=True)
    return get_string(params, key) == value
  except Exception:
    return _write_fallback(params, key, value)


def get_bool(params, key: str, default: bool = False) -> bool:
  """Bool Param with fallback-file support for prebuilt params_pyx.

  Registered Param wins.  If the key is unknown to the compiled registry
  (UnknownKeyName on device), the fallback file decides ("1"/"0"); with
  no fallback file the caller's default applies.
  """
  try:
    return params.get_bool(key) is True
  except Exception:
    fallback = _read_fallback(params, key)
    if fallback == "1":
      return True
    if fallback == "0":
      return False
    return None if default is None else default is True


def get_int(params, key: str, default: int = 0) -> int:
  """Int Param with fallback-file support for prebuilt params_pyx."""
  try:
    value = params.get(key, return_default=True)
    return int(value)
  except Exception:
    fallback = _read_fallback(params, key)
    try:
      return int(fallback)
    except (TypeError, ValueError):
      return default
