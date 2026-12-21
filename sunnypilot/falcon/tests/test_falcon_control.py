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
    lead = {"status": True, "dRel": 15.0, "vLead": 3.0, "yRel": 0.5}  # planner always supplies yRel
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
    lead = {"status": True, "dRel": 40.0, "vLead": -8.0, "yRel": 0.0}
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

  def test_wrong_way_no_false_on_adjacent_lane_oncoming(self):
    c = FalconController()
    lead = {"status": True, "dRel": 40.0, "vLead": -8.0, "yRel": 3.0}
    for _ in range(10):
      o = c.update(**base(v_ego=10.0, lead_one=lead))
    self.assertNotIn("falconWrongWayAlert", o.alerts)
    self.assertEqual(o.a_cap, math.inf)

  def test_wrong_way_missing_yrel_fails_safe(self):
    c = FalconController()
    lead = {"status": True, "dRel": 40.0, "vLead": -8.0}
    for _ in range(10):
      o = c.update(**base(v_ego=10.0, lead_one=lead))
    self.assertNotIn("falconWrongWayAlert", o.alerts)

  def test_wrong_way_alerts_at_low_ego_speed(self):
    # Stopped/creeping ego must still be warned about an oncoming vehicle
    # in its path; the decel cap applies only while actually moving.
    lead = {"status": True, "dRel": 40.0, "vLead": -8.0, "yRel": 0.0}
    for v, expect_cap in ((0.0, math.inf), (1.0, -0.8), (2.0, -0.8)):
      c = FalconController()
      alerts, dets = [], []
      for _ in range(10):
        o = c.update(**base(v_ego=v, standstill=(v == 0.0), lead_one=lead))
        alerts += o.alerts; dets += o.detections
      self.assertIn("falconWrongWayAlert", alerts)
      self.assertIn("wrong_way_oncoming", dets)
      self.assertEqual(o.a_cap, expect_cap)

  def test_bicycle_lead_two_not_reset_by_lead_one(self):
    c = FalconController()
    slow = {"status": True, "dRel": 15.0, "vLead": 3.0, "yRel": 0.0}
    fast = {"status": True, "dRel": 30.0, "vLead": 9.0, "yRel": 0.0}
    alerts = []
    for _ in range(12):
      o = c.update(**base(v_ego=8.0, lead_one=fast, lead_two=slow))
      alerts += o.alerts
    self.assertIn("falconBicycleAlert", alerts)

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

  def test_override_before_activation_suppresses_stop(self):
    c = FalconController()
    c.update(**base(model_should_stop=True))
    c.update(**base(model_should_stop=True, gas_pressed=True))
    for _ in range(10):
      o = c.update(**base(model_should_stop=True))
    self.assertFalse(o.should_stop)
    self.assertEqual(o.a_cap, math.inf)

  def test_disable_resets_stale_streaks(self):
    c = FalconController()
    lead = {"status": True, "dRel": 15.0, "vLead": 0.0, "yRel": 0.0}
    for _ in range(7):
      c.update(**base(v_ego=10.0, lead_one=lead))
    c.update(**base(enabled=False, v_ego=10.0, lead_one=lead))
    o = c.update(**base(v_ego=10.0, lead_one=lead))
    self.assertEqual(o.a_cap, math.inf)  # streak re-earned, not resumed

  def test_oncoming_not_bicycle_proxy(self):
    c = FalconController()
    lead = {"status": True, "dRel": 15.0, "vLead": -8.0, "yRel": 3.0}
    alerts = []
    for _ in range(15):
      o = c.update(**base(v_ego=10.0, lead_one=lead))
      alerts += o.alerts
    self.assertNotIn("falconBicycleAlert", alerts)
    self.assertEqual(o.a_cap, math.inf)


  def test_standstill_release_no_rebrake_on_creep(self):
    c = FalconController()
    for _ in range(3):
      c.update(**base(model_should_stop=True))
    for _ in range(45):
      c.update(**base(v_ego=0.0, standstill=True, model_should_stop=True))
    for _ in range(20):  # creep past same sign, model still says stop
      o = c.update(**base(v_ego=1.0, model_should_stop=True))
    self.assertEqual(o.a_cap, math.inf)
    self.assertFalse(o.should_stop)
    # sign gone long enough -> next stop can engage again
    for _ in range(10):
      c.update(**base(model_should_stop=False))
    for _ in range(3):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)

  def test_invalid_lead_breaks_streak(self):
    c = FalconController()
    lead = {"status": True, "dRel": 15.0, "vLead": 0.0, "yRel": 0.0}
    for _ in range(7):
      c.update(**base(lead_one=lead))
    for _ in range(100):  # lead absent 5s
      c.update(**base(lead_one=None))
    o = c.update(**base(lead_one=lead))
    self.assertEqual(o.a_cap, math.inf)  # persistence re-earned from zero
    self.assertNotIn("falconLeadAlert", o.alerts)


  def test_res30_hysteresis_until_near_limit(self):
    c = FalconController()
    lim = 30.0 / 3.6
    for _ in range(25):
      o = c.update(**base(v_ego=11.0, map_speed_limit=lim, map_speed_limit_valid=True))
    self.assertEqual(o.a_cap, -0.8)
    # 9.0 m/s = 32.4 km/h: below trigger but still over limit -> keep cap
    o = c.update(**base(v_ego=9.0, map_speed_limit=lim, map_speed_limit_valid=True))
    self.assertEqual(o.a_cap, -0.8)
    # near limit -> release
    o = c.update(**base(v_ego=8.5, map_speed_limit=lim, map_speed_limit_valid=True))
    self.assertEqual(o.a_cap, math.inf)

  def test_stop_latch_clears_after_leaving_at_speed(self):
    c = FalconController()
    for _ in range(3):
      c.update(**base(model_should_stop=True))
    for _ in range(45):
      c.update(**base(v_ego=0.0, standstill=True, model_should_stop=True))
    for _ in range(20):  # left intersection at speed; shouldStop never absent
      c.update(**base(v_ego=8.0, model_should_stop=True))
    for _ in range(10):  # next stop sign
      o = c.update(**base(v_ego=5.0, model_should_stop=True))
    self.assertTrue(o.should_stop)


  def test_stop_flicker_releases(self):
    c = FalconController()
    for _ in range(3):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)
    for _ in range(4):
      for _ in range(9):
        o = c.update(**base(model_should_stop=False))
      o = c.update(**base(model_should_stop=True))
    self.assertFalse(o.should_stop)
    self.assertEqual(o.a_cap, math.inf)

  def test_bicycle_adjacent_lane_no_cap(self):
    c = FalconController()
    lead = {"status": True, "dRel": 15.0, "vLead": 3.0, "yRel": 3.0}
    for _ in range(12):
      o = c.update(**base(lead_two=lead))
    self.assertEqual(o.a_cap, math.inf)

  def test_res30_stale_streak_no_instant_engage(self):
    c = FalconController()
    lim = 30.0 / 3.6
    for _ in range(19):  # 19/20 persistence frames, not yet active
      c.update(**base(v_ego=11.0, map_speed_limit=lim, map_speed_limit_valid=True))
    for _ in range(200):  # 10s in middle band: streak must not survive
      c.update(**base(v_ego=8.9, map_speed_limit=lim, map_speed_limit_valid=True))
    o = c.update(**base(v_ego=11.0, map_speed_limit=lim, map_speed_limit_valid=True))
    self.assertEqual(o.a_cap, math.inf)  # persistence re-earned from zero
    self.assertNotIn("falconResidential30", o.alerts)

  def test_stop_latch_survives_gas_creep(self):
    c = FalconController()
    for _ in range(5):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)
    for _ in range(45):  # standstill release, latch set
      c.update(**base(v_ego=0.0, standstill=True, model_should_stop=True))
    c.update(**base(v_ego=1.0, gas_pressed=True, model_should_stop=True))
    for _ in range(140):  # pedal released, slow creep, sign still seen
      o = c.update(**base(v_ego=1.0, model_should_stop=True))
      self.assertFalse(o.should_stop)
    self.assertEqual(o.a_cap, math.inf)

  def test_stop_latch_survives_disable_toggle(self):
    c = FalconController()
    for _ in range(5):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)
    for _ in range(45):  # standstill release, latch set
      c.update(**base(v_ego=0.0, standstill=True, model_should_stop=True))
    # One disabled frame (cruise toggle) while the same sign is still seen
    c.update(**base(enabled=False, v_ego=1.0, model_should_stop=True))
    for _ in range(140):  # re-enabled creep past the same sign: no re-brake
      o = c.update(**base(v_ego=1.0, model_should_stop=True))
      self.assertFalse(o.should_stop)
    self.assertEqual(o.a_cap, math.inf)
    # Sign gone while disabled clears the latch: next stop may engage
    for _ in range(15):
      c.update(**base(enabled=False, v_ego=5.0, model_should_stop=False))
    for _ in range(5):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)

  def test_prior_standstill_does_not_release_new_stop(self):
    c = FalconController()
    for _ in range(60):  # long standstill, no sign (queue/jam)
      c.update(**base(v_ego=0.0, standstill=True, model_should_stop=False))
    for _ in range(5):  # creeping, new stop sign, standstill flag still set
      o = c.update(**base(v_ego=0.5, standstill=True, model_should_stop=True))
    self.assertTrue(o.should_stop)
    self.assertLess(o.a_cap, 0.0)
    for _ in range(10):  # faster, sign still seen: braking must persist
      o = c.update(**base(v_ego=3.0, model_should_stop=True))
      self.assertTrue(o.should_stop)


  def test_stop_hysteresis_after_long_no_sign(self):
    c = FalconController()
    for _ in range(2000):  # long driving with no sign: absent saturates
      c.update(**base(model_should_stop=False))
    for _ in range(3):
      o = c.update(**base(model_should_stop=True))
    self.assertTrue(o.should_stop)
    for _ in range(9):  # flicker/absent frames within hysteresis: still braking
      o = c.update(**base(model_should_stop=False))
      self.assertTrue(o.should_stop)
    o = c.update(**base(model_should_stop=False))  # 10th absent: release
    self.assertFalse(o.should_stop)
    self.assertEqual(o.a_cap, math.inf)


  def test_close_range_lead_and_oncoming_no_dropout(self):
    # Stopped lead below the old 3m lower bound kept shouldStop + hard cap.
    c = FalconController()
    for _ in range(10):
      o = c.update(**base(lead_one={"status": True, "dRel": 10.0, "vLead": 0.0, "yRel": 0.0}))
    self.assertTrue(o.should_stop)
    o = c.update(**base(lead_one={"status": True, "dRel": 2.5, "vLead": 0.0, "yRel": 0.0}))
    self.assertTrue(o.should_stop)
    self.assertLessEqual(o.a_cap, -1.0)
    # Oncoming below the old 5m lower bound kept alert streak + cap.
    c = FalconController()
    for _ in range(8):
      o = c.update(**base(lead_one={"status": True, "dRel": 40.0, "vLead": -8.0, "yRel": 0.0}))
    self.assertLessEqual(o.a_cap, -0.8)
    o = c.update(**base(lead_one={"status": True, "dRel": 4.0, "vLead": -8.0, "yRel": 0.0}))
    self.assertLessEqual(o.a_cap, -0.8)


if __name__ == "__main__":
  unittest.main()
