"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd


class TestSunnylinkdMethods:
  def setup_method(self):
    self.saved_params = []

    self.original_save = sunnylinkd.save_param_from_base64_encoded_string

    def mock_save_param(key, value, compression=False):
      self.saved_params.append((key, value, compression))

    sunnylinkd.save_param_from_base64_encoded_string = mock_save_param

  def teardown_method(self):
    sunnylinkd.save_param_from_base64_encoded_string = self.original_save

  def test_saveParams_blocked(self):
    blocked_params = {
      "GithubUsername": "attacker",
      "GithubSshKeys": "ssh-rsa attacker_key",
    }

    sunnylinkd.saveParams(blocked_params)

    assert len(self.saved_params) == 0

  def test_saveParams_allowed(self):
    allowed_params = {
      "SpeedLimitOffset": "5",
      "MyCustomParam": "123"
    }

    sunnylinkd.saveParams(allowed_params)

    # verify content
    assert len(self.saved_params) == 2
    keys_saved = [p[0] for p in self.saved_params]
    assert "SpeedLimitOffset" in keys_saved
    assert "MyCustomParam" in keys_saved

  def test_saveParams_mixed(self):
    mixed_params = {
      "GithubUsername": "attacker",
      "SpeedLimitOffset": "10"
    }

    sunnylinkd.saveParams(mixed_params)

    # should save allowed one
    assert len(self.saved_params) == 1
    assert self.saved_params[0][0] == "SpeedLimitOffset"
    assert self.saved_params[0][1] == "10"

  def test_no_park_gate_blocking_stock_settings(self):
    assert not hasattr(sunnylinkd, "ParkGateDeny")
    assert not hasattr(sunnylinkd, "ALLOWLIST_PARAMS")
    sunnylinkd.saveParams({
      "ShowTurnSignals": "MQ==",
      "OnroadUploads": "MQ==",
      "LaneTurnDesire": "MQ==",
      "LanguageSetting": "amE=",
    })
    assert [k for k, _, _ in self.saved_params] == [
      "ShowTurnSignals",
      "OnroadUploads",
      "LaneTurnDesire",
      "LanguageSetting",
    ]

  def test_curve_speed_offset_range_minus10_to_0_allowed_without_park_gate(self):
    import base64, gzip
    for n in range(-10, 1):
      self.saved_params.clear()
      b64 = base64.b64encode(str(n).encode("ascii")).decode("ascii")
      sunnylinkd.saveParams({"CurveSpeedOffsetKph": b64}, compression=False)
      assert self.saved_params == [("CurveSpeedOffsetKph", b64, False)]

      self.saved_params.clear()
      gz = base64.b64encode(gzip.compress(str(n).encode("ascii"))).decode("ascii")
      sunnylinkd.saveParams({"CurveSpeedOffsetKph": gz}, compression=True)
      assert self.saved_params == [("CurveSpeedOffsetKph", gz, True)]

  def test_curve_speed_offset_out_of_range_rejected(self):
    import base64
    for bad in ("1", "5", "-11", "-0", "01", "-1.0", " 0", "abc", ""):
      self.saved_params.clear()
      b64 = base64.b64encode(bad.encode("ascii")).decode("ascii")
      sunnylinkd.saveParams({"CurveSpeedOffsetKph": b64})
      assert self.saved_params == []
    self.saved_params.clear()
    sunnylinkd.saveParams({"CurveSpeedOffsetKph": "not-base64!!!"})
    assert self.saved_params == []
