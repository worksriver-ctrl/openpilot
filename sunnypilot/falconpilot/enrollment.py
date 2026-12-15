import datetime
import hashlib
import os
import stat
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID


def parse(pem):
  if not isinstance(pem, str) or len(pem) > 16384:
    raise ValueError('invalid CSR')
  csr = x509.load_pem_x509_csr(pem.encode('ascii'))
  key = csr.public_key()
  if not csr.is_signature_valid or not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != 'secp256r1':
    raise ValueError('invalid CSR')
  return csr, hashlib.sha256(csr.public_bytes(serialization.Encoding.DER)).hexdigest()


def read_private(directory, name):
  fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
  with os.fdopen(fd, 'rb') as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
      raise ValueError('unsafe credential')
    data = stream.read(65537)
  if len(data) > 65536:
    raise ValueError('oversized credential')
  return data


def enroll(session, code, pem, directory):
  csr, digest = parse(pem)
  if not session.consume(code, digest):
    raise PermissionError('approval required')
  ca = x509.load_pem_x509_certificate(read_private(directory, 'client-ca.pem'))
  key = serialization.load_pem_private_key(read_private(directory, 'client-ca.key'), None)
  now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
  if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or not ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign or not ca.not_valid_before <= now < ca.not_valid_after:
    raise ValueError('invalid CA')
  if key.public_key().public_numbers() != ca.public_key().public_numbers():
    raise ValueError('CA mismatch')
  cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Falcon phone')]))
          .issuer_name(ca.subject).public_key(csr.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(max(now - datetime.timedelta(minutes=5), ca.not_valid_before)).not_valid_after(min(now + datetime.timedelta(days=365), ca.not_valid_after))
          .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
          .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
          .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(csr.public_key()), critical=False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False)
          .sign(key, hashes.SHA256()))
  if not session.offroad():
    raise PermissionError('offroad required')
  return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')
