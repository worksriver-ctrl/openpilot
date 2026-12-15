"""QR pairing authentication for Falcon Pilot API.

Flow: the device UI shows a QR code containing a one-time pairing code
(valid 120 seconds, single use). The phone app posts the code to
POST /pair/claim and receives a long-lived device token. Only the
SHA-256 hash of each token is stored on the device.

Standard library only. No vehicle-control code here.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_STORE_PATH = Path(os.getenv("FALCONPILOT_AUTH_PATH", "/data/falconpilot/auth/paired_devices.json"))
PAIRING_CODE_TTL_S = 120.0
MAX_CLAIM_ATTEMPTS = 5
MAX_DEVICES = 5
# Wall-clock rollback tolerance: small NTP corrections are fine, a
# larger step backwards must not extend a pairing code's life.
CLOCK_ROLLBACK_TOLERANCE_S = 5.0


def _boot_id() -> str:
  try:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
  except Exception:
    return ""


def _hash(value: str) -> str:
  return hashlib.sha256(value.encode("utf-8")).hexdigest()


class PairingAuth:
  """Pairing-code issuance/claim and device-token store.

  The pending pairing code is persisted (hashed) in the same store file
  because the QR dialog runs in the UI process while /pair/claim is
  handled by the API process.
  """

  def __init__(self, store_path: Path | str = DEFAULT_STORE_PATH,
               clock: Callable[[], float] = time.time,
               monotonic_clock: Callable[[], float] = time.monotonic) -> None:
    self.store_path = Path(store_path)
    self._clock = clock
    self._monotonic = monotonic_clock
    self._lock = threading.Lock()

  # -- store -----------------------------------------------------------
  @contextlib.contextmanager
  def _locked(self):
    """Thread + inter-process exclusive lock.

    The QR dialog (UI process) and /pair/claim (API process) share the
    store file, so threading.Lock alone is not enough: flock on a
    sibling lock file serializes read-modify-write across processes.
    """
    with self._lock:
      parent = self.store_path.parent
      parent.mkdir(parents=True, exist_ok=True)
      try:
        os.chmod(parent, 0o700)
      except OSError:
        pass
      lock_path = self.store_path.with_suffix(".lock")
      with open(lock_path, "a+") as lock_file:
        try:
          os.chmod(lock_path, 0o600)
        except OSError:
          pass
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
          yield
        finally:
          fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

  def _load(self) -> dict[str, Any]:
    try:
      data = json.loads(self.store_path.read_text(encoding="utf-8"))
      if isinstance(data, dict):
        data.setdefault("devices", [])
        data.setdefault("pending", None)
        return data
    except Exception:
      pass
    return {"devices": [], "pending": None}

  def _save(self, data: dict[str, Any]) -> None:
    parent = self.store_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
      os.chmod(parent, 0o700)
    except OSError:
      pass
    # Unique temp name per writer: a shared ".tmp" name races across
    # processes (one writer's replace() removes the other's temp file,
    # raising FileNotFoundError). flock should prevent this, but the
    # unique name keeps _save safe even if called without the lock.
    tmp_path = parent / f".{self.store_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
      fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
      tmp_path.replace(self.store_path)
    finally:
      try:
        tmp_path.unlink()
      except OSError:
        pass
    try:
      os.chmod(self.store_path, 0o600)
    except OSError:
      pass

  # -- pairing code ----------------------------------------------------
  def start_pairing(self) -> str:
    """Create a one-time pairing code (for the QR dialog). Returns the code."""
    code = secrets.token_urlsafe(24)
    with self._locked():
      data = self._load()
      now = self._clock()
      data["pending"] = {
        "code_hash": _hash(code),
        "issued_at": now,
        "expires_at": now + PAIRING_CODE_TTL_S,
        # CLOCK_MONOTONIC is system-wide, so this deadline is valid
        # across the UI/API processes and immune to wall-clock steps.
        # It resets on reboot, hence the boot id: a mismatch means
        # the code predates a reboot and is treated as expired.
        "monotonic_deadline": self._monotonic() + PAIRING_CODE_TTL_S,
        "boot_id": _boot_id(),
        "attempts": 0,
      }
      self._save(data)
    return code

  def cancel_pairing(self) -> None:
    with self._locked():
      data = self._load()
      if data.get("pending") is not None:
        data["pending"] = None
        self._save(data)

  def _pending_expired(self, pending: dict[str, Any]) -> bool:
    """Expiry check that a wall-clock rollback cannot extend."""
    now = self._clock()
    try:
      expires_at = float(pending.get("expires_at", 0))
    except (TypeError, ValueError):
      return True
    if now > expires_at:
      return True
    # Remaining life longer than the TTL is impossible unless the
    # wall clock stepped backwards (or the record was tampered with).
    if expires_at - now > PAIRING_CODE_TTL_S + CLOCK_ROLLBACK_TOLERANCE_S:
      return True
    issued_at = pending.get("issued_at")
    if issued_at is not None:
      try:
        if float(issued_at) - now > CLOCK_ROLLBACK_TOLERANCE_S:
          return True
      except (TypeError, ValueError):
        return True
    deadline = pending.get("monotonic_deadline")
    if deadline is not None:
      if str(pending.get("boot_id", "")) != _boot_id():
        return True  # issued before a reboot; monotonic clock reset
      try:
        if self._monotonic() > float(deadline):
          return True
      except (TypeError, ValueError):
        return True
    return False

  def enrollment_request(self, code, digest):
    with self._locked():
      data = self._load()
      p = data.get("pending")
      if not p or self._pending_expired(p) or not hmac.compare_digest(p["code_hash"], _hash(code)):
        return False
      if p.get("csr_id") not in (None, digest):
        return False
      p["csr_id"] = digest
      self._save(data)
      return True

  def pending_csr(self, code):
    with self._locked():
      p = self._load().get("pending")
      if p and not self._pending_expired(p) and hmac.compare_digest(p["code_hash"], _hash(code)):
        return p.get("csr_id")
      return None

  def approve_pairing(self, code: str, digest: str = "") -> bool:
    """Local UI only: approve exactly the currently displayed QR."""
    with self._locked():
      data = self._load()
      pending = data.get("pending")
      if not pending or self._pending_expired(pending):
        return False
      if not hmac.compare_digest(str(pending.get("code_hash", "")), _hash(code)):
        return False
      if not digest or pending.get("csr_id") != digest:
        return False
      pending["approved"] = digest
      self._save(data)
      return True

  def claim(self, code: str, device_name: str = "", digest="", signer=None, offroad=lambda: False) -> dict[str, Any] | None:
    """Exchange a pairing code for a device token. None if invalid/expired."""
    if not code or not isinstance(code, str):
      return None
    with self._locked():
      data = self._load()
      pending = data.get("pending")
      if not pending:
        return None
      if self._pending_expired(pending):
        data["pending"] = None
        self._save(data)
        return None
      if not hmac.compare_digest(str(pending.get("code_hash", "")), _hash(code)):
        pending["attempts"] = int(pending.get("attempts", 0)) + 1
        if pending["attempts"] >= MAX_CLAIM_ATTEMPTS:
          data["pending"] = None
        self._save(data)
        return None
      if not digest or pending.get("approved") != digest or pending.get("csr_id") != digest or signer is None or not offroad():
        return None
      # Correct code: single use, consume it even if registration fails.
      data["pending"] = None
      devices = [d for d in data.get("devices", []) if isinstance(d, dict)]
      if len(devices) >= MAX_DEVICES:
        self._save(data)
        return None
      certificate, fingerprint = signer()
      if not offroad() or self._pending_expired(pending):
        return None
      token = secrets.token_urlsafe(32)
      device = {
        "device_id": secrets.token_hex(8),
        "device_name": str(device_name or "")[:64],
        "token_hash": _hash(token),
        "cert_sha256": fingerprint,
        "created_at": self._clock(),
      }
      devices.append(device)
      data["devices"] = devices
      self._save(data)
      return {"token": token, "device_id": device["device_id"], "certificate": certificate}

  # -- tokens ----------------------------------------------------------
  def verify(self, token: str, fingerprint=None) -> dict[str, Any] | None:
    if not token or not isinstance(token, str):
      return None
    token_hash = _hash(token)
    with self._locked():
      data = self._load()
    for device in data.get("devices", []):
      if isinstance(device, dict) and fingerprint and device.get("cert_sha256") == fingerprint and hmac.compare_digest(str(device.get("token_hash", "")), token_hash):
        return {"device_id": device.get("device_id"), "device_name": device.get("device_name", "")}
    return None

  def revoke(self, device_id: str) -> bool:
    with self._locked():
      data = self._load()
      devices = data.get("devices", [])
      kept = [d for d in devices if not (isinstance(d, dict) and d.get("device_id") == device_id)]
      if len(kept) == len(devices):
        return False
      data["devices"] = kept
      self._save(data)
      return True

  def list_devices(self) -> list[dict[str, Any]]:
    with self._locked():
      data = self._load()
    return [
      {"device_id": d.get("device_id"), "device_name": d.get("device_name", ""), "created_at": d.get("created_at")}
      for d in data.get("devices", []) if isinstance(d, dict)
    ]
