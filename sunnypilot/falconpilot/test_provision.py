import ssl
import tempfile
import unittest
from pathlib import Path
from secure_transport import server_context, server_fingerprint

class TestProvision(unittest.TestCase):
  def test_first_start_and_preserve(self):
    with tempfile.TemporaryDirectory() as d:
      p = Path(d)
      self.assertEqual(server_context(p).verify_mode, ssl.CERT_OPTIONAL)
      before = {f.name: f.read_bytes() for f in p.glob('*') if f.is_file()}
      self.assertEqual(len(server_fingerprint(p)), 64)
      server_context(p)
      self.assertEqual(before, {f.name: f.read_bytes() for f in p.glob('*') if f.is_file()})
      self.assertEqual((p / 'server.key').stat().st_mode & 0o777, 0o600)
      self.assertEqual((p / 'client-ca.key').stat().st_mode & 0o777, 0o600)

  def test_partial_rejected(self):
    with tempfile.TemporaryDirectory() as d:
      p = Path(d)
      (p / 'client-ca.key').write_text('existing')
      with self.assertRaises(ValueError):
        server_context(p)
      self.assertEqual((p / 'client-ca.key').read_text(), 'existing')

  def test_insecure_directory(self):
    with tempfile.TemporaryDirectory() as d:
      p = Path(d)
      p.chmod(0o755)
      with self.assertRaises(PermissionError):
        server_context(p)

  def test_corrupt_existing(self):
    with tempfile.TemporaryDirectory() as d:
      p = Path(d)
      server_context(p)
      (p / 'server.pem').write_text('bad')
      with self.assertRaises(ValueError):
        server_context(p)

if __name__ == '__main__':
  unittest.main()
