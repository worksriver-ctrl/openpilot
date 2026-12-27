#!/usr/bin/env python3
"""Falconpilot phone pairing (stdlib only).

A one-time 6-digit pairing code can only be created by someone with a shell on the Comma 4
(SSH from the owner's Mac). The phone UI exchanges the code for a long random token, which the
API keeps as an HttpOnly cookie. Only SHA-256 hashes of tokens and codes are stored on disk.

CLI (run on the Comma 4):
  python3 pairing.py new-code      # prints a new 6-digit code (valid 10 min, 5 wrong tries)
  python3 pairing.py list          # how many phones are paired
  python3 pairing.py revoke-all    # forget every paired phone
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

TOKENS_PATH = Path(os.getenv("FALCONPILOT_TOKENS_PATH", "/data/falconpilot_tokens.json"))
PAIR_PATH = Path(os.getenv("FALCONPILOT_PAIR_PATH", "/data/falconpilot_pair.json"))
COOKIE_NAME = "falcon_token"
CODE_TTL_S = 10 * 60
MAX_WRONG = 5
MAX_USES = 4          # one code can pair a few browsers (e.g. Chrome + app, Wi-Fi + Tailscale address)
MAX_TOKENS = 20
# Short-lived on purpose: the token travels over plaintext HTTP on the LAN, so a captured
# token must not stay valid for a year. Re-pairing (new code via shell) renews it.
TOKEN_MAX_AGE_S = 30 * 24 * 3600

_lock = threading.Lock()
_cache: dict = {"key": None, "hashes": frozenset()}


def _sha(s: str) -> str:
  return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _read_json(path: Path, default):
  try:
    return json.loads(path.read_text(encoding="utf-8"))
  except Exception:
    return default


def _write_json(path: Path, data) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  # Unique tmp (mkstemp is 0o600): CLI and API writers must not collide.
  fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".pairing-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
      json.dump(data, fh)
    os.replace(tmp, path)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def _token_hashes() -> frozenset:
  try:
    st = TOKENS_PATH.stat()
    key = (st.st_mtime_ns, st.st_size)
  except FileNotFoundError:
    _cache.update(key=None, hashes=frozenset())
    return frozenset()
  if key != _cache["key"]:
    data = _read_json(TOKENS_PATH, {"tokens": []})
    now = time.time()
    toks = data.get("tokens", []) if isinstance(data, dict) else []
    if not isinstance(toks, list):
      toks = []
    entries = frozenset((t["sha256"], float(t["created"])) for t in toks
                        if isinstance(t, dict) and isinstance(t.get("sha256"), str)
                        and isinstance(t.get("created"), (int, float)) and not isinstance(t.get("created"), bool)
                        and t["created"] == t["created"] and abs(t["created"]) != float("inf") and t["created"] <= now + 300)
    _cache.update(key=key, hashes=entries)
  now = time.time()
  return frozenset(h for h, created in _cache["hashes"] if now - created < TOKEN_MAX_AGE_S)


def is_valid_token(token: str | None) -> bool:
  if not token or len(token) > 200:
    return False
  h = _sha(token)
  ok = False
  for known in _token_hashes():
    ok |= hmac.compare_digest(h, known)
  return ok


def proof_for_token(token: str | None, nonce: bytes) -> str | None:
  """Proof for the caller's own token only: HMAC-SHA256(key = sha256(token), message = nonce).

  Returns None unless the presented token is a currently valid paired token. The previous
  unauthenticated proofs() answered for every paired token, letting any reachable stranger
  fingerprint the device and count paired phones; that oracle is removed."""
  if not is_valid_token(token):
    return None
  return hmac.new(bytes.fromhex(_sha(token)), nonce, hashlib.sha256).hexdigest()


def token_from_headers(cookie_header: str | None, token_header: str | None) -> str | None:
  if token_header:
    return token_header.strip()
  if not cookie_header:
    return None
  for part in cookie_header.split(";"):
    name, _, value = part.strip().partition("=")
    if name == COOKIE_NAME and value:
      return value
  return None


def new_code() -> str:
  code = f"{secrets.randbelow(10 ** 6):06d}"
  with _lock:
    _write_json(PAIR_PATH, {"code_sha256": _sha(code), "expires": time.time() + CODE_TTL_S, "wrong": 0, "uses": 0})
  return code


def try_pair(code: str, label: str = "") -> tuple[str, str | None, int]:
  """Returns (result, token, remaining_tries). result: ok | no_code | expired | wrong | locked | bad_format."""
  if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
    return "bad_format", None, -1
  with _lock:
    st = _read_json(PAIR_PATH, None)
    if not isinstance(st, dict) or "code_sha256" not in st:
      return "no_code", None, 0
    try:
      expires = float(st.get("expires", 0)); uses = int(st.get("uses", 0)); wrong = int(st.get("wrong", 0))
    except (TypeError, ValueError, OverflowError):
      PAIR_PATH.unlink(missing_ok=True)
      return "expired", None, 0
    if expires != expires or abs(expires) == float("inf") or not isinstance(st.get("code_sha256"), str):
      PAIR_PATH.unlink(missing_ok=True)
      return "expired", None, 0
    if time.time() > expires or uses >= MAX_USES:
      PAIR_PATH.unlink(missing_ok=True)
      return "expired", None, 0
    if not hmac.compare_digest(_sha(code), st["code_sha256"]):
      st["wrong"] = wrong + 1
      remaining = MAX_WRONG - st["wrong"]
      if remaining <= 0:
        PAIR_PATH.unlink(missing_ok=True)
        return "locked", None, 0
      _write_json(PAIR_PATH, st)
      return "wrong", None, remaining
    st["uses"] = uses + 1
    _write_json(PAIR_PATH, st)
    token = secrets.token_urlsafe(32)
    data = _read_json(TOKENS_PATH, {"tokens": []})
    raw = data.get("tokens", []) if isinstance(data, dict) else []
    now = time.time()
    toks = [t for t in raw if isinstance(t, dict) and isinstance(t.get("created"), (int, float))
            and not isinstance(t.get("created"), bool) and now - float(t["created"]) < TOKEN_MAX_AGE_S] \
      if isinstance(raw, list) else []
    toks.append({"sha256": _sha(token), "created": now, "label": str(label or "")[:80]})
    _write_json(TOKENS_PATH, {"tokens": toks[-MAX_TOKENS:]})
    return "ok", token, MAX_WRONG - wrong


def cookie_header(token: str) -> str:
  return f"{COOKIE_NAME}={token}; Max-Age={TOKEN_MAX_AGE_S}; Path=/; HttpOnly; SameSite=Strict"


def paired_count() -> int:
  return len(_token_hashes())


def revoke_all() -> None:
  with _lock:
    TOKENS_PATH.unlink(missing_ok=True)
    PAIR_PATH.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
  cmd = argv[1] if len(argv) > 1 else ""
  if cmd == "new-code":
    print(new_code())
    return 0
  if cmd == "list":
    print(paired_count())
    return 0
  if cmd == "revoke-all":
    revoke_all()
    print("revoked")
    return 0
  print(__doc__)
  return 2


if __name__ == "__main__":
  sys.exit(main(sys.argv))
