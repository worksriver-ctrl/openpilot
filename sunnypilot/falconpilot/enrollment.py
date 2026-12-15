"""Local CA signing; never copy requested CSR extensions."""
import datetime
import hashlib
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

def parse_csr(pem):
  if not isinstance(pem, str) or len(pem) > 16384:
    raise ValueError("invalid CSR")
  csr = x509.load_pem_x509_csr(pem.encode("ascii"))
  key = csr.public_key()
  if not csr.is_signature_valid or not (
      isinstance(key, ec.EllipticCurvePublicKey) and key.curve.name in ("secp256r1", "secp384r1")
      or isinstance(key, rsa.RSAPublicKey) and 2048 <= key.key_size <= 4096):
    raise ValueError("invalid CSR key or signature")
  return csr

def csr_id(pem):
  return hashlib.sha256(parse_csr(pem).public_bytes(serialization.Encoding.DER)).hexdigest()

def sign_csr(pem, directory):
  csr = parse_csr(pem)
  path = directory / "client-ca.key"
  if path.stat().st_mode & 0o077:
    raise PermissionError("insecure CA key permissions")
  ca = x509.load_pem_x509_certificate((directory / "client-ca.pem").read_bytes())
  key = serialization.load_pem_private_key(path.read_bytes(), password=None)
  if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
    raise ValueError("not a CA")
  if key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != ca.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
    raise ValueError("CA key mismatch")
  now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
  if not ca.not_valid_before <= now < ca.not_valid_after:
    raise ValueError("CA expired or not yet valid")
  cert = (x509.CertificateBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Falcon phone")]))
    .issuer_name(ca.subject).public_key(csr.public_key()).serial_number(x509.random_serial_number())
    .not_valid_before(now).not_valid_after(min(now + datetime.timedelta(days=365), ca.not_valid_after))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
    .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    .sign(key, hashes.SHA256()))
  return cert.public_bytes(serialization.Encoding.PEM).decode("ascii"), cert.fingerprint(hashes.SHA256()).hex()
