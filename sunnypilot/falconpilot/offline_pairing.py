import hmac
import secrets
import time
from urllib.parse import urlencode


class OfflinePairing:
  def __init__(self, offroad, clock=time.monotonic):
    self.offroad = offroad
    self.clock = clock
    self.inactive_reason = 'session_inactive'
    self.cancel()

  def cancel(self, reason='session_inactive'):
    self.inactive_reason = reason
    self.code = None
    self.deadline = 0
    self.digest = None
    self.approved = False

  def start(self, fingerprint):
    self.cancel()
    if not self.offroad() or len(fingerprint) != 64 or any(c not in '0123456789abcdef' for c in fingerprint):
      raise ValueError('pairing unavailable')
    self.code = secrets.token_hex(16)
    self.deadline = self.clock() + 300
    return 'falconpilot://pair?' + urlencode({'code': self.code, 'sha256': fingerprint})

  def active(self):
    if not self.offroad():
      self.cancel('offroad_unavailable')
    elif self.code is not None and self.clock() >= self.deadline:
      self.cancel('session_expired')
    return self.code is not None

  def request(self, code, digest):
    if not self.active() or not isinstance(code, str) or not hmac.compare_digest(code, self.code):
      return False
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest) or self.digest not in (None, digest):
      return False
    self.digest = digest
    return True

  def approve(self, digest):
    self.approved = bool(self.active() and self.digest and self.digest == digest)
    return self.approved

  def consume(self, code, digest):
    if not self.active() or not self.approved or self.digest != digest or not isinstance(code, str) or not hmac.compare_digest(code, self.code):
      return False
    self.cancel()
    return True

  def rejection(self, op, code, digest):
    if not self.active():
      return self.inactive_reason
    if not isinstance(code, str) or not hmac.compare_digest(code, self.code):
      return 'code_mismatch'
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
      return 'invalid_csr_digest'
    if self.digest not in (None, digest):
      return 'csr_conflict'
    return 'approval_required' if op == 'consume' else 'session_rejected'
