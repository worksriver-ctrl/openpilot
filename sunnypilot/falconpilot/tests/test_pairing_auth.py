import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pairing_auth import PairingAuth, PAIRING_CODE_TTL_S


class FakeClock:
  def __init__(self):
    self.now = 1000.0

  def __call__(self):
    return self.now


class TestPairingAuth(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.clock = FakeClock()
    self.store = Path(self.tmp.name) / "auth" / "paired_devices.json"
    self.auth = PairingAuth(self.store, clock=self.clock)

  def tearDown(self):
    self.tmp.cleanup()

  def test_claim_and_verify(self):
    code = self.auth.start_pairing()
    result = self.auth.claim(code, "Boss Phone")
    self.assertIsNotNone(result)
    device = self.auth.verify(result["token"])
    self.assertEqual(device["device_id"], result["device_id"])
    self.assertEqual(device["device_name"], "Boss Phone")

  def test_code_is_single_use(self):
    code = self.auth.start_pairing()
    self.assertIsNotNone(self.auth.claim(code))
    self.assertIsNone(self.auth.claim(code))

  def test_code_expires(self):
    code = self.auth.start_pairing()
    self.clock.now += PAIRING_CODE_TTL_S + 1
    self.assertIsNone(self.auth.claim(code))

  def test_wrong_code_and_attempt_limit(self):
    code = self.auth.start_pairing()
    for _ in range(5):
      self.assertIsNone(self.auth.claim("wrong-code"))
    # Pending code is burned after too many attempts.
    self.assertIsNone(self.auth.claim(code))

  def test_revoke(self):
    code = self.auth.start_pairing()
    result = self.auth.claim(code)
    self.assertTrue(self.auth.revoke(result["device_id"]))
    self.assertIsNone(self.auth.verify(result["token"]))
    self.assertFalse(self.auth.revoke(result["device_id"]))

  def test_token_not_stored_in_plaintext(self):
    code = self.auth.start_pairing()
    result = self.auth.claim(code)
    stored = self.store.read_text(encoding="utf-8")
    self.assertNotIn(result["token"], stored)
    self.assertNotIn(code, stored)
    if os.name == "posix":
      self.assertEqual(oct(self.store.stat().st_mode & 0o777), "0o600")

  def test_persistence_across_instances(self):
    code = self.auth.start_pairing()
    # QR dialog (UI process) and API process share the store file.
    other = PairingAuth(self.store, clock=self.clock)
    result = other.claim(code)
    self.assertIsNotNone(result)
    self.assertIsNotNone(self.auth.verify(result["token"]))

  def test_cancel_pairing(self):
    code = self.auth.start_pairing()
    self.auth.cancel_pairing()
    self.assertIsNone(self.auth.claim(code))

  def test_wall_clock_rollback_does_not_extend_code(self):
    code = self.auth.start_pairing()
    self.clock.now -= 3600  # clock stepped back an hour
    self.assertIsNone(self.auth.claim(code))

  def test_small_clock_correction_still_valid(self):
    code = self.auth.start_pairing()
    self.clock.now -= 2  # within rollback tolerance
    self.assertIsNotNone(self.auth.claim(code))

  def test_monotonic_deadline_expires_code(self):
    mono = FakeClock()
    auth = PairingAuth(self.store, clock=self.clock, monotonic_clock=mono)
    code = auth.start_pairing()
    mono.now += PAIRING_CODE_TTL_S + 1  # wall clock unchanged
    self.assertIsNone(auth.claim(code))



def _concurrent_worker(store_path, n, errors):
  try:
    auth = PairingAuth(store_path)
    for _ in range(30):
      code = auth.start_pairing()
      auth.claim(code, f"device-{n}")
      auth.list_devices()
      auth.cancel_pairing()
  except Exception as e:  # noqa: BLE001 - reported to parent
    errors.put(f"{type(e).__name__}: {e}")


class TestConcurrentProcesses(unittest.TestCase):
  def test_no_race_across_processes(self):
    import multiprocessing as mp
    with tempfile.TemporaryDirectory() as tmp:
      store = str(Path(tmp) / "auth" / "paired_devices.json")
      errors = mp.Queue()
      procs = [mp.Process(target=_concurrent_worker, args=(store, i, errors)) for i in range(6)]
      for proc in procs:
        proc.start()
      for proc in procs:
        proc.join(60)
        self.assertEqual(proc.exitcode, 0)
      collected = []
      while not errors.empty():
        collected.append(errors.get())
      self.assertEqual(collected, [])
      # Store must remain valid and within the device cap.
      self.assertLessEqual(len(PairingAuth(store).list_devices()), 5)


if __name__ == "__main__":
  unittest.main()
