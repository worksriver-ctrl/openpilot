"""Fail-closed TLS transport for Falcon Pilot. Provision credentials locally."""
import hashlib
import os
import ssl
from pathlib import Path

TLS_DIR = Path(os.getenv("FALCONPILOT_TLS_DIR", "/data/falconpilot/tls"))

def server_fingerprint(directory=TLS_DIR):
  pem = (directory / "server.pem").read_text(encoding="ascii")
  leaf = pem.split("-----END CERTIFICATE-----", 1)[0] + "-----END CERTIFICATE-----"
  return hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()

def server_context(directory=TLS_DIR):
  key = directory / "server.key"
  if key.stat().st_mode & 0o077:
    raise PermissionError("TLS private key must not be accessible to group/others")
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  ctx.load_cert_chain(str(directory / "server.pem"), str(key))
  ctx.load_verify_locations(cafile=str(directory / "client-ca.pem"))
  ctx.verify_mode = ssl.CERT_OPTIONAL
  return ctx
