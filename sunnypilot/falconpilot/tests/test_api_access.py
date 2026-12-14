import os
import sys
import tempfile
import unittest
from pathlib import Path

# Keep the API module away from /data paths during tests.
_tmp = tempfile.mkdtemp()
os.environ.setdefault("FALCONPILOT_AUTH_PATH", str(Path(_tmp) / "paired_devices.json"))
os.environ.setdefault("FALCONPILOT_CONFIG_PATH", str(Path(_tmp) / "config.json"))
os.environ.setdefault("FALCONPILOT_NAV_PATH", str(Path(_tmp) / "nav.json"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from falconpilot_api import is_access_allowed


class TestAccessControl(unittest.TestCase):
  def test_onroad_allows_nav_and_status_only(self):
    self.assertTrue(is_access_allowed("POST", "/api/nav", True))
    self.assertTrue(is_access_allowed("GET", "/api/nav", True))
    self.assertTrue(is_access_allowed("GET", "/api/status", True))
    for method, path in [
      ("POST", "/api/config"), ("POST", "/api/device"), ("POST", "/api/sunny"),
      ("POST", "/api/device/action"), ("POST", "/api/poi/update"),
      ("POST", "/api/sync"), ("POST", "/api/reboot"), ("POST", "/pair/claim"),
      ("POST", "/api/auth/revoke"), ("GET", "/api/config"),
      ("GET", "/api/device"), ("GET", "/api/sunny"), ("GET", "/api/auth/devices"),
    ]:
      self.assertFalse(is_access_allowed(method, path, True), f"{method} {path}")

  def test_unknown_state_behaves_like_onroad(self):
    self.assertTrue(is_access_allowed("POST", "/api/nav", None))
    self.assertTrue(is_access_allowed("GET", "/api/status", None))
    self.assertFalse(is_access_allowed("POST", "/api/config", None))
    self.assertFalse(is_access_allowed("POST", "/pair/claim", None))
    self.assertFalse(is_access_allowed("POST", "/api/reboot", None))

  def test_offroad_allows_everything(self):
    for method, path in [
      ("POST", "/api/nav"), ("POST", "/api/config"), ("POST", "/pair/claim"),
      ("POST", "/api/reboot"), ("GET", "/api/config"), ("GET", "/api/auth/devices"),
    ]:
      self.assertTrue(is_access_allowed(method, path, False), f"{method} {path}")

  def test_public_readonly_paths(self):
    for onroad in (True, False, None):
      self.assertTrue(is_access_allowed("GET", "/health", onroad))
      self.assertTrue(is_access_allowed("GET", "/", onroad))



class _FakeParams:
  def __init__(self, values):
    self._values = values
  def get(self, key):
    return self._values.get(key)
  def get_bool(self, key):
    return self._values.get(key) in (b"1", "1", True)


class TestOnroadState(unittest.TestCase):
  def test_missing_is_unknown_not_offroad(self):
    from falconpilot_api import _onroad_state
    no_device = (False, None)  # PC/dev without cereal: params only
    self.assertIsNone(_onroad_state(_FakeParams({}), device=no_device))
    self.assertIsNone(_onroad_state(_FakeParams({"IsOnroad": b"0"}), device=no_device))  # no IsOffroad confirmation
    self.assertIs(_onroad_state(_FakeParams({"IsOnroad": b"0", "IsOffroad": b"1"}), device=no_device), False)
    self.assertIs(_onroad_state(_FakeParams({"IsOnroad": b"1", "IsOffroad": b"0"}), device=no_device), True)
    self.assertIs(_onroad_state(_FakeParams({"IsOnroad": b"1", "IsOffroad": b"1"}), device=no_device), True)

  def test_fresh_device_state_required_when_available(self):
    from falconpilot_api import _onroad_state
    offroad_params = _FakeParams({"IsOnroad": b"0", "IsOffroad": b"1"})
    # Fresh deviceState agrees: offroad confirmed.
    self.assertIs(_onroad_state(offroad_params, device=(True, False)), False)
    # Stale/missing deviceState: stale params must not confirm offroad.
    self.assertIsNone(_onroad_state(offroad_params, device=(True, None)))
    # Fresh deviceState says started: onroad even if params lag behind.
    self.assertIs(_onroad_state(offroad_params, device=(True, True)), True)
    # Disagreement the other way also blocks (unknown, not offroad).
    self.assertIsNone(_onroad_state(_FakeParams({}), device=(True, False)))


class _FakeSubMaster:
  def __init__(self, started=False, age_s=0.0, seen=True, valid=True, update_error=None):
    import time as _time
    self.seen = {"deviceState": seen}
    self.valid = {"deviceState": valid}
    self.recv_time = {"deviceState": _time.monotonic() - age_s}
    self._started = started
    self._update_error = update_error
  def update(self, timeout):
    if self._update_error is not None:
      raise self._update_error
  def __getitem__(self, key):
    class _Msg:
      pass
    msg = _Msg()
    msg.started = self._started
    return msg


class TestFreshDeviceStarted(unittest.TestCase):
  def setUp(self):
    import falconpilot_api
    self.api = falconpilot_api
    self._saved = (falconpilot_api._device_sm, falconpilot_api._cereal_missing)
    falconpilot_api._device_sm = None
    falconpilot_api._cereal_missing = False

  def tearDown(self):
    self.api._device_sm, self.api._cereal_missing = self._saved

  def _messaging(self, sm=None, create_error=None):
    from unittest import mock
    messaging = mock.MagicMock()
    if create_error is not None:
      messaging.SubMaster.side_effect = create_error
    else:
      messaging.SubMaster.return_value = sm
    return messaging

  def test_env_var_cannot_disable_freshness_check(self):
    from unittest import mock
    # Even with the old env switch set, a working subscription is used.
    messaging = self._messaging(_FakeSubMaster(started=False))
    with mock.patch.dict(os.environ, {"FALCONPILOT_DISABLE_DEVICE_STATE": "1"}), \
         mock.patch.object(self.api, "_load_messaging", return_value=messaging):
      self.assertEqual(self.api._fresh_device_started(), (True, False))
    # And with a broken subscription it is unknown, not params-only.
    self.api._device_sm = None
    messaging = self._messaging(create_error=RuntimeError("no bus"))
    with mock.patch.dict(os.environ, {"FALCONPILOT_DISABLE_DEVICE_STATE": "1"}), \
         mock.patch.object(self.api, "_load_messaging", return_value=messaging):
      self.assertEqual(self.api._fresh_device_started(), (True, None))
      offroad_params = _FakeParams({"IsOnroad": b"0", "IsOffroad": b"1"})
      self.assertIsNone(self.api._onroad_state(offroad_params))

  def test_params_fallback_only_when_cereal_package_absent(self):
    from unittest import mock
    err = ModuleNotFoundError("No module named 'cereal'", name="cereal")
    with mock.patch.object(self.api, "_load_messaging", side_effect=err) as load:
      self.assertEqual(self.api._fresh_device_started(), (False, None))
      # Cached: no repeated import attempts on a PC.
      self.assertEqual(self.api._fresh_device_started(), (False, None))
      self.assertEqual(load.call_count, 1)
    offroad_params = _FakeParams({"IsOnroad": b"0", "IsOffroad": b"1"})
    self.assertIs(self.api._onroad_state(offroad_params), False)

  def test_broken_cereal_is_unknown_not_fallback(self):
    from unittest import mock
    for name in ("cereal.messaging", "capnp"):
      self.api._device_sm = None
      self.api._cereal_missing = False
      err = ModuleNotFoundError(f"No module named '{name}'", name=name)
      with mock.patch.object(self.api, "_load_messaging", side_effect=err):
        self.assertEqual(self.api._fresh_device_started(), (True, None), name)
      self.assertFalse(self.api._cereal_missing)

  def test_subscription_failure_is_unknown_and_recovers(self):
    from unittest import mock
    messaging = self._messaging(create_error=RuntimeError("no bus"))
    with mock.patch.object(self.api, "_load_messaging", return_value=messaging):
      self.assertEqual(self.api._fresh_device_started(), (True, None))
    # Failure is not cached: a recovered subscription works again.
    messaging = self._messaging(_FakeSubMaster(started=True))
    with mock.patch.object(self.api, "_load_messaging", return_value=messaging):
      self.assertEqual(self.api._fresh_device_started(), (True, True))

  def test_update_failure_and_stale_message_are_unknown(self):
    from unittest import mock
    for sm in (_FakeSubMaster(update_error=RuntimeError("bus died")),
               _FakeSubMaster(age_s=self.api.DEVICE_STATE_MAX_AGE_S + 1),
               _FakeSubMaster(seen=False),
               _FakeSubMaster(valid=False)):
      self.api._device_sm = None
      messaging = self._messaging(sm)
      with mock.patch.object(self.api, "_load_messaging", return_value=messaging):
        self.assertEqual(self.api._fresh_device_started(), (True, None))


class TestLegacyToken(unittest.TestCase):
  def test_disabled_by_default(self):
    from unittest import mock
    import falconpilot_api
    with mock.patch.dict(os.environ, {"FALCONPILOT_API_TOKEN": "legacy-secret"}, clear=False):
      os.environ.pop("FALCONPILOT_ALLOW_LEGACY_TOKEN", None)
      self.assertIsNone(falconpilot_api._get_api_token())
    with mock.patch.dict(os.environ, {"FALCONPILOT_API_TOKEN": "legacy-secret",
                                      "FALCONPILOT_ALLOW_LEGACY_TOKEN": "1"}, clear=False):
      self.assertEqual(falconpilot_api._get_api_token(), "legacy-secret")

class TestRecheckBeforeMutation(unittest.TestCase):
  def test_fetch_ssh_keys_rechecks_onroad_after_network(self):
    from unittest import mock
    import falconpilot_api

    class Params:
      def __init__(self):
        self.written = {}
      def get(self, key):
        return None
      def put(self, key, val):
        self.written[key] = val
      def remove(self, key):
        self.written.pop(key, None)

    params = Params()
    resp = mock.MagicMock()
    resp.read.return_value = b"ssh-ed25519 AAAA test"
    resp.__enter__ = mock.Mock(return_value=resp)
    resp.__exit__ = mock.Mock(return_value=False)
    with mock.patch.object(falconpilot_api, "_get_params", return_value=params), \
         mock.patch.object(falconpilot_api.urllib.request, "urlopen", return_value=resp), \
         mock.patch.object(falconpilot_api, "_onroad_state", return_value=True):
      with self.assertRaises(PermissionError):
        falconpilot_api._fetch_github_ssh_keys("someuser")
    self.assertEqual(params.written, {})

  def test_handler_recheck_blocks_when_onroad_or_unknown(self):
    from unittest import mock
    import falconpilot_api
    handler = object.__new__(falconpilot_api.FalconPilotHandler)
    sent = []
    handler._send_json = lambda code, payload: sent.append(code)
    for state, expected in [(False, True), (True, False), (None, False)]:
      with mock.patch.object(falconpilot_api, "_onroad_state", return_value=state):
        self.assertIs(handler._recheck_offroad(), expected)
    self.assertEqual(sent, [409, 409])


if __name__ == "__main__":
  unittest.main()
