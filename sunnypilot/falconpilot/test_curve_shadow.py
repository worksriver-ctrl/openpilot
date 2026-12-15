import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from .curve_shadow import advisory_speed, record


class TestCurveShadow(unittest.TestCase):
  def test_advisory(self):
    self.assertAlmostEqual(advisory_speed(0.01, 3), 45.5368, places=3)
    self.assertEqual(advisory_speed(-0.01, 3), advisory_speed(0.01, 3))
    self.assertLess(advisory_speed(0.01, 5), advisory_speed(0.01, 1))
    for value in (0, float("nan"), float("inf"), None):
      self.assertIsNone(advisory_speed(value, 3))
    self.assertIsNone(advisory_speed(0.01, 6))

  def test_settings_gate(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / "settings.json"
      with patch("sunnypilot.falconpilot.curve_shadow.LOG") as log:
        record(0.01, path)
        for settings in ({}, {"enabled": True, "curve_slowdown": True},
                         {"enabled": False, "curve_slowdown": False}):
          path.write_text(json.dumps(settings))
          record(0.01, path)
        log.info.assert_not_called()
        path.write_text(json.dumps({"enabled": False, "curve_slowdown": True, "curve_strength": 3}))
        record(0.01, path)
        log.info.assert_called_once()


if __name__ == "__main__":
  unittest.main()
