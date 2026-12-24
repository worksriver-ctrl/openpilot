"""FalconPilot item 8: retrieve logs only (qlog/rlog) to the phone.

Product-phase design (desk only, unverified on device): the phone app
(last item) pulls only log files from the device over Wi-Fi, verifies
size + SHA-256, uploads to the driver's own Google Drive, and only
then may the phone copy be deleted.  Video must never be selected:
this module is the device-side selector/manifest and refuses anything
that is not a qlog/rlog, anything over the size cap, and any transfer
that is not on Wi-Fi (no tethering retrieval).
"""
from __future__ import annotations

import hashlib
import os
import re

LOG_BASENAMES = ("qlog", "rlog")
# openpilot route segment dirs look like 2026-12-24--16-00-00--3 or
# dongleId|2026-... ; segment files are qlog.zst / rlog.zst etc.
_LOG_RE = re.compile(r"^(qlog|rlog)(\.(zst|bz2|gz))?$")
MAX_FILE_BYTES = 200 * 1024 * 1024  # generous for one segment's rlog
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


def is_log_file(name: str) -> bool:
  return bool(_LOG_RE.match(os.path.basename(name or "")))


def select_log_files(route_dir: str) -> list[dict]:
  """Manifest of transferable log files under one route directory.

  Returns [{path, name, size}] sorted by path.  Video (fcamera/ecamera/
  dcamera), thumbnails and anything else are excluded, as are symlinks
  and files over MAX_FILE_BYTES.  Raises ValueError if the total would
  exceed MAX_TOTAL_BYTES so the caller stops instead of half-copying.
  """
  manifest = []
  total = 0
  for root, dirs, files in os.walk(route_dir):
    dirs.sort()
    for name in sorted(files):
      if not is_log_file(name):
        continue
      path = os.path.join(root, name)
      if os.path.islink(path) or not os.path.isfile(path):
        continue
      size = os.path.getsize(path)
      if size <= 0 or size > MAX_FILE_BYTES:
        continue
      total += size
      if total > MAX_TOTAL_BYTES:
        raise ValueError("log export exceeds total size cap")
      manifest.append({"path": path, "name": name, "size": size})
  return manifest


def sha256_of(path: str) -> str:
  digest = hashlib.sha256()
  with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
      digest.update(chunk)
  return digest.hexdigest()


def build_manifest(route_dir: str) -> list[dict]:
  """select_log_files + sha256 per file, for phone-side verification."""
  return [{**entry, "sha256": sha256_of(entry["path"])}
          for entry in select_log_files(route_dir)]


def transfer_allowed(*, network_type: str, metered: bool) -> bool:
  """Wi-Fi only, never tethering/metered (item 8 constraint)."""
  return network_type == "wifi" and not metered


def verify_received(entry: dict, received_size, received_sha256) -> bool:
  """Phone may delete its copy only after size + hash match exactly."""
  try:
    return (int(received_size) == int(entry["size"])
            and str(received_sha256).lower() == str(entry["sha256"]).lower())
  except (KeyError, TypeError, ValueError):
    return False
