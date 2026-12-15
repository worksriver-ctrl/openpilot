"""Fail-closed TLS transport with local first-start provisioning."""
import datetime
import fcntl
import hashlib
import os
import ssl
import tempfile
from pathlib import Path

TLS_DIR = Path(os.getenv("FALCONPILOT_TLS_DIR", "/data/falconpilot/tls"))


def provision(directory=TLS_DIR):
  from cryptography import x509
  from cryptography.hazmat.primitives import hashes, serialization
  from cryptography.hazmat.primitives.asymmetric import ec
  from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  if directory.is_symlink() or directory.stat().st_mode & 0o077:
    raise PermissionError("TLS directory must be private")
  fd = os.open(directory / ".provision.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
  with os.fdopen(fd, "rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for stem in ("client-ca", "server"):
      key_path, cert_path = directory / (stem + ".key"), directory / (stem + ".pem")
      for path in (key_path, cert_path):
        if path.is_symlink():
          raise PermissionError("symlink credential")
      if key_path.exists() != cert_path.exists():
        raise ValueError("partial credential pair; manual recovery required")
      if key_path.exists():
        if key_path.stat().st_mode & 0o077:
          raise PermissionError("insecure private key")
        key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        if key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
          raise ValueError("credential mismatch")
        continue
      key = ec.generate_private_key(ec.SECP256R1())
      name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Falcon Pilot " + stem)])
      now = datetime.datetime.now(datetime.timezone.utc)
      ca = stem == "client-ca"
      builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                 .public_key(key.public_key()).serial_number(x509.random_serial_number())
                 .not_valid_before(now - datetime.timedelta(minutes=5))
                 .not_valid_after(now + datetime.timedelta(days=3650 if ca else 825))
                 .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
                 .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True))
      if not ca:
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
      cert = builder.sign(key, hashes.SHA256())
      for path, data in ((key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())), (cert_path, cert.public_bytes(serialization.Encoding.PEM))):
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
          try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
          finally:
            os.unlink(tmp.name)
      dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
      try:
        os.fsync(dfd)
      finally:
        os.close(dfd)


def server_fingerprint(directory=TLS_DIR):
  pem = (directory / "server.pem").read_text(encoding="ascii")
  leaf = pem.split("-----END CERTIFICATE-----", 1)[0] + "-----END CERTIFICATE-----"
  return hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()


def server_context(directory=TLS_DIR):
  provision(directory)
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.minimum_version = ssl.TLSVersion.TLSv1_2
  ctx.load_cert_chain(str(directory / "server.pem"), str(directory / "server.key"))
  ctx.load_verify_locations(cafile=str(directory / "client-ca.pem"))
  ctx.verify_mode = ssl.CERT_OPTIONAL
  return ctx
