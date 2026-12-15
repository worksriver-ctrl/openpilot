"""Standalone Falcon Pilot boot test diagnostic; no automatic execution."""


def load_config(path):
  import json
  try:
    with path.open('rb') as stream:
      raw = stream.read(4097)
    if len(raw) > 4096:
      return 'invalid'
    data = json.loads(raw)
    if type(data) is not dict or data != {'enabled': False} or data.get('enabled') is not False:
      return 'invalid'
    return 'valid_disabled'
  except FileNotFoundError:
    return 'missing'
  except (OSError, ValueError, RecursionError):
    return 'invalid'


def initialize_config(path):
  import os
  import stat
  import tempfile
  try:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
      return 'unsafe_directory'
    if os.path.lexists(path):
      return 'preserved'
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
      with os.fdopen(fd, 'wb') as stream:
        stream.write(b'{"enabled": false}\n')
        stream.flush()
        os.fsync(stream.fileno())
      os.link(temporary, path)
      return 'created'
    finally:
      os.unlink(temporary)
  except FileExistsError:
    return 'preserved'
  except OSError:
    return 'unavailable'


def dispatch(method, route):
  if route != '/api/status':
    return 404, {'error': 'not_found'}
  if method != 'GET':
    return 405, {'error': 'method_not_allowed'}
  return 200, {'enabled': False, 'transport': 'offline'}


def build_tls_context():
  import ssl
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.verify_mode = ssl.CERT_REQUIRED
  return context


def load_tls_credentials(directory):
  import ssl
  import stat
  import os
  try:
    for name in ('server.pem', 'server.key', 'client-ca.pem'):
      info = (directory / name).lstat()
      if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        return 'unsafe'
      if name == 'server.key' and info.st_mode & 0o077:
        return 'unsafe'
    context = build_tls_context()
    context.load_cert_chain(str(directory / 'server.pem'), str(directory / 'server.key'), password=b'')
    context.load_verify_locations(cafile=str(directory / 'client-ca.pem'))
    return 'loaded'
  except FileNotFoundError:
    return 'missing'
  except (OSError, ValueError, ssl.SSLError):
    return 'invalid'


def provision_tls(directory):
  import os
  import stat
  import fcntl
  import tempfile
  import datetime
  from cryptography import x509
  from cryptography.hazmat.primitives import hashes, serialization
  from cryptography.hazmat.primitives.asymmetric import ec
  from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

  directory.mkdir(mode=0o700, exist_ok=True)
  info = directory.lstat()
  if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
    raise PermissionError('unsafe TLS directory')
  fd = os.open(directory / '.provision.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
  with os.fdopen(fd, 'rb') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    paths = [directory / (stem + suffix) for stem in ('client-ca', 'server') for suffix in ('.key', '.pem')]
    if any(os.path.lexists(p) for p in paths):
      return 'preserved' if all(os.path.lexists(p) for p in paths) else 'partial'
    for stem in ('client-ca', 'server'):
      key = ec.generate_private_key(ec.SECP256R1())
      name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Falcon Pilot ' + stem)])
      now = datetime.datetime.now(datetime.timezone.utc)
      ca = stem == 'client-ca'
      builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                 .public_key(key.public_key()).serial_number(x509.random_serial_number())
                 .not_valid_before(now - datetime.timedelta(minutes=5))
                 .not_valid_after(now + datetime.timedelta(days=3650 if ca else 825))
                 .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
                 .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True))
      if not ca:
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
      cert = builder.sign(key, hashes.SHA256())
      for suffix, data in (('.key', key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())), ('.pem', cert.public_bytes(serialization.Encoding.PEM))):
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
          try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, directory / (stem + suffix))
          finally:
            os.unlink(tmp.name)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
      os.fsync(dfd)
    finally:
      os.close(dfd)
    return 'created'


def server_fingerprint(directory):
  import os
  import stat
  import hashlib
  from cryptography import x509
  from cryptography.hazmat.primitives import serialization
  fd = os.open(directory / 'server.pem', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
  with os.fdopen(fd, 'rb') as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
      raise ValueError('unsafe certificate')
    raw = stream.read(65537)
  if len(raw) > 65536:
    raise ValueError('oversized certificate')
  cert = x509.load_pem_x509_certificate(raw)
  return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def generate_pairing_code():
  import secrets
  import time
  return secrets.token_hex(16), time.monotonic() + 300


def main():
  from openpilot.common.swaglog import cloudlog
  cloudlog.info("Falcon Pilot boot test 04: diagnostic initialized")
  from pathlib import Path
  cloudlog.info("Falcon Pilot boot test 05: config present=%s", Path("/data/falconpilot/config.json").is_file())
  cloudlog.info("Falcon Pilot boot test 06: directory present=%s", Path("/data/falconpilot").is_dir())
  cloudlog.info("Falcon Pilot boot test 07: core mode=disabled")
  cloudlog.info("Falcon Pilot boot test 09: storage status=%s", initialize_config(Path("/data/falconpilot/config.json")))
  cloudlog.info("Falcon Pilot boot test 08: config status=%s", load_config(Path("/data/falconpilot/config.json")))
  cloudlog.info("Falcon Pilot boot test 10: offline status=%s", dispatch('GET', '/api/status'))
  context = build_tls_context()
  cloudlog.info("Falcon Pilot boot test 11: offline TLS policy=%s", context.minimum_version.name)
  cloudlog.info("Falcon Pilot boot test 13: provisioning=%s", provision_tls(Path("/data/falconpilot/tls")))
  status = load_tls_credentials(Path("/data/falconpilot/tls"))
  cloudlog.info("Falcon Pilot boot test 12: credentials=%s", status)
  if status == "loaded":
    cloudlog.info("Falcon Pilot boot test 14: server fingerprint=%s", server_fingerprint(Path("/data/falconpilot/tls")))
    code, expires = generate_pairing_code()
    cloudlog.info("Falcon Pilot boot test 15: pairing code generated=%s", len(code) == 32 and expires > 0)


if __name__ == "__main__":
  main()
