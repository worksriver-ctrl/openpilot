import ssl
import tempfile
import unittest
from pathlib import Path
from openpilot.sunnypilot.falconpilot.secure_transport import server_context, server_fingerprint

class TestSecureTransport(unittest.TestCase):
  def test_missing_credentials_fail_closed(self):
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaises(OSError):
        server_context(Path(directory))
      with self.assertRaises(OSError):
        server_fingerprint(Path(directory))

  def test_insecure_key_rejected(self):
    with tempfile.TemporaryDirectory() as directory:
      key = Path(directory) / "server.key"
      key.write_text("invalid")
      key.chmod(0o644)
      with self.assertRaises(PermissionError):
        server_context(Path(directory))
