import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from sunnypilot.falcon.falcon_control import FalconController, MAX_DECEL


def base(**kw):
  d = dict(enabled=True, v_ego=10.0, gas_pressed=False, brake_pressed=False,
           standstill=False, model_should_stop=False, lead_one=None, lead_two=None)
  d.update(kw)
  return d


class TestFalcon(unittest.TestCase):
  def test_no_detection_no_effect(self):
    o = FalconController().update(**base())
    self.assertEqual(o.a_cap, math.inf)
    self.assertFalse(o.should_stop)
    self.assertEqual(o.alerts, [])

  def test_disabled_no_effect(self):
    c = FalconController()
    for _ in range(5):
      o = c.update(**base(enabled=False, model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)

  def test_stop_persistence_and_cap(self):
    c = FalconController()
    o = c.update(**base(model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)  # 1 frame not enough
    for _ in range(2):
      o = c.update(**base(model_should_stop=True))
    self.assertLessEqual(o.a_cap, -1.5)
    self.assertGreaterEqual(o.a_cap, MAX_DECEL)
    self.assertTrue(o.should_stop)
    self.assertIn("falconStop", o.alerts)

  def test_stop_low_speed_gentle(self):
    c = FalconController()
    for _ in range(3):
      o = c.update(**base(v_ego=5.0, model_should_stop=True))
    self.assertEqual(o.a_cap, -1.0)

  def test_gas_override_cancels(self):
    c = FalconController()
    for _ in range(3):
      c.update(**base(model_should_stop=True))
    o = c.update(**base(model_should_stop=True, gas_pressed=True))
    self.assertEqual(o.a_cap, math.inf)
    for _ in range(3):  # override timer blocks re-engage
      o = c.update(**base(model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)

  def test_stop_release_after_absent(self):
    c = FalconController()
    for _ in range(3):
      c.update(**base(model_should_stop=True))
    for _ in range(10):
      o = c.update(**base(model_should_stop=False))
    self.assertEqual(o.a_cap, math.inf)
    self.assertFalse(o.should_stop)

  def test_standstill_release(self):
    c = FalconController()
    for _ in range(3):
      c.update(**base(model_should_stop=True))
    for _ in range(45):
      o = c.update(**base(v_ego=0.0, standstill=True, model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)

  def test_stopped_lead_cap_and_alert_cooldown(self):
    c = FalconController()
    lead = {"status": True, "dRel": 20.0, "vLead": 0.0}
    alerts = []
    for _ in range(20):
      o = c.update(**base(lead_one=lead))
      alerts += o.alerts
    self.assertLess(o.a_cap, 0.0)
    self.assertGreaterEqual(o.a_cap, MAX_DECEL)
    self.assertEqual(alerts.count("falconLeadAlert"), 1)

  def test_bicycle_no_accel(self):
    c = FalconController()
    lead = {"status": True, "dRel": 15.0, "vLead": 3.0}
    alerts = []
    for _ in range(12):
      o = c.update(**base(v_ego=8.0, lead_one=lead))
      alerts += o.alerts
    self.assertLessEqual(o.a_cap, 0.0)
    self.assertIn("falconBicycleAlert", alerts)

  def test_invalid_input_failsafe(self):
    c = FalconController()
    o = c.update(**base(v_ego=float("nan"), model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)
    o = c.update(**base(lead_one={"status": True, "dRel": "x", "vLead": None}))
    self.assertEqual(o.a_cap, math.inf)

  def test_wrong_way_oncoming_alert_and_cap(self):
    c = FalconController()
    lead = {"status": True, "dRel": 40.0, "vLead": -8.0}
    alerts, dets = [], []
    for _ in range(10):
      o = c.update(**base(v_ego=10.0, lead_one=lead))
      alerts += o.alerts; dets += o.detections
    self.assertIn("falconWrongWayAlert", alerts)
    self.assertIn("wrong_way_oncoming", dets)
    self.assertLessEqual(o.a_cap, -0.8)
    self.assertGreaterEqual(o.a_cap, MAX_DECEL)

  def test_wrong_way_no_false_on_slow_lead(self):
    c = FalconController()
    lead = {"status": True, "dRel": 40.0, "vLead": 5.0}
    for _ in range(10):
      o = c.update(**base(v_ego=10.0, lead_one=lead))
    self.assertNotIn("falconWrongWayAlert", o.alerts)

  def test_residential30_gentle_cap_and_record(self):
    c = FalconController()
    alerts, dets = [], []
    for _ in range(25):
      o = c.update(**base(v_ego=12.0, map_speed_limit=30/3.6, map_speed_limit_valid=True))
      alerts += o.alerts; dets += o.detections
    self.assertEqual(o.a_cap, -0.8)
    self.assertIn("falconResidential30", alerts)
    self.assertIn("residential_30", dets)

  def test_residential30_no_effect_at_limit_or_invalid(self):
    c = FalconController()
    for _ in range(25):
      o = c.update(**base(v_ego=8.0, map_speed_limit=30/3.6, map_speed_limit_valid=True))
    self.assertEqual(o.a_cap, math.inf)
    c = FalconController()
    for _ in range(25):
      o = c.update(**base(v_ego=12.0, map_speed_limit=30/3.6, map_speed_limit_valid=False))
    self.assertEqual(o.a_cap, math.inf)

  def test_detection_recorded_once_per_transition(self):
    c = FalconController()
    dets = []
    for _ in range(30):
      o = c.update(**base(v_ego=12.0, map_speed_limit=30/3.6, map_speed_limit_valid=True))
      dets += o.detections
    self.assertEqual(dets.count("residential_30"), 1)


if __name__ == "__main__":
  unittest.main()
