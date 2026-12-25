"""Counterexample tests: speed-limit link deliberate lowering + map record.

Desk only.  Run directly: python3 test_speed_limit_link.py
Proves:
- a single 1 km/h set-speed lowering (50 -> 49 at a 50 limit, or
  30 -> 29 while intent is remembered) is deliberate low-speed intent:
  the target never creeps back above the lowered set speed.
- raising the set speed again lifts that ceiling (driver's choice).
- a rise toward a map-fallback limit is recorded via warn() before
  the target rises, once per map limit value; a resolved-limit rise
  records nothing, and a later map episode records again.
- regressions: the original 30-fixed counterexample stays fixed,
  deliberate low set speed is not raised, intent memory expires.
- gpsOK is mandatory for the map fallback: a frozen map value with
  gpsOK lost neither raises the target nor lingers as a cap; a
  confirmed map cap releases by ramping up, not by jumping.
- a downward limit must persist (confirm) before it caps: one
  parallel-road sample does not brake, a sustained limit caps by
  ramping down.
"""
from __future__ import annotations

import importlib.util
import pathlib

_path = pathlib.Path(__file__).parent / "speed_policy.py"
_spec = importlib.util.spec_from_file_location("falcon_speed_policy", _path)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
SpeedLimitLink = _mod.SpeedLimitLink

KPH = 1 / 3.6


class Sim:
  def __init__(self):
    self.link = SpeedLimitLink()
    self.t = 0.0
    self.warnings = []

  def step(self, cruise_kph, limit_kph=None, map_limit_kph=None, ego_kph=None, seconds=0.1,
           gps_ok=True):
    out = None
    for _ in range(max(1, round(seconds / 0.1))):
      out, _ = self.link.update(
        v_cruise_ms=cruise_kph * KPH, other_cap_ms=1e9,
        v_ego_ms=(cruise_kph if ego_kph is None else ego_kph) * KPH,
        long_enabled=True, long_override=False, enabled=True,
        resolved_limit_ms=None if limit_kph is None else limit_kph * KPH,
        map_limit_ms=None if map_limit_kph is None else map_limit_kph * KPH,
        now=self.t, warn=self.warnings.append, gps_ok=gps_ok)
      self.t += 0.1
    return out / KPH


def test_one_kph_lower_while_following():
  s = Sim()
  assert abs(s.step(50, 50, seconds=1) - 50) < 0.01
  # The counterexample: 50 -> 49 used to creep back to 50.
  out = s.step(49, 50, seconds=10)
  assert out <= 49.01, out
  # Even a later limit rise must not lift it above the lowered set speed.
  out = s.step(49, 70, seconds=10)
  assert out <= 49.01, out


def test_one_kph_lower_during_intent_memory():
  s = Sim()
  s.step(30, 30, seconds=1)
  s.step(30, None, seconds=5)  # limit lost, intent remembered
  s.step(29, None, seconds=0.1)  # 1 km/h lowering cancels intent
  out = s.step(29, 50, seconds=20)
  assert out <= 29.01, out


def test_raise_lifts_ceiling():
  s = Sim()
  s.step(50, 50, seconds=1)
  assert s.step(49, 50, seconds=5) <= 49.01
  # Driver raises back to the limit: following may resume.
  out = s.step(50, 50, seconds=5)
  assert abs(out - 50) < 0.01, out


def test_map_fallback_rise_recorded_before_rising():
  s = Sim()
  s.step(30, None, map_limit_kph=30, seconds=1)
  assert s.warnings == []
  # First cycle toward the (possibly wrong) map limit 50: the record
  # exists before the target has meaningfully risen.
  out = s.step(30, None, map_limit_kph=50, seconds=0.1)
  assert len(s.warnings) == 1 and "map-fallback" in s.warnings[0] and "50" in s.warnings[0], s.warnings
  assert out < 31, out
  # Once per map limit value, not every cycle.
  out = s.step(30, None, map_limit_kph=50, seconds=30)
  assert len(s.warnings) == 1, s.warnings
  assert abs(out - 50) < 0.5, out
  # A resolved limit ends the episode; a new map rise records again.
  s.step(30, 30, seconds=1)
  s.step(30, None, map_limit_kph=50, seconds=0.1)
  assert len(s.warnings) == 2, s.warnings


def test_resolved_rise_records_nothing():
  s = Sim()
  s.step(30, 30, seconds=1)
  out = s.step(30, 50, seconds=30)
  assert s.warnings == [], s.warnings
  assert abs(out - 50) < 0.5, out


def test_regressions():
  # Original counterexample: 30 fixed after limit loss + reappear at 50.
  s = Sim()
  s.step(30, 30, seconds=1)
  s.step(30, None, seconds=10)
  assert s.step(30, 50, seconds=30) > 45
  # Deliberate low set speed from the start is never raised.
  s = Sim()
  assert s.step(30, 50, seconds=10) <= 30.01
  # Intent memory expires after 60 s.
  s = Sim()
  s.step(30, 30, seconds=1)
  s.step(30, None, seconds=70)
  assert s.step(30, 50, seconds=10) <= 30.01
  # Limit decrease caps after the downward confirm + ramp, not
  # on the first sample (see test_downward_cap_needs_confirm).
  s = Sim()
  s.step(50, 50, seconds=1)
  assert s.step(50, 30, seconds=10) <= 30.01


def test_downward_cap_needs_confirm():
  # One parallel-road sample at 30 must not brake from 50.
  s = Sim()
  s.step(50, 50, seconds=1)
  assert s.step(50, 30, seconds=0.1) > 45
  assert s.step(50, 50, seconds=5) > 45
  # A sustained 30 limit confirms and ramps the target down to 30.
  s = Sim()
  s.step(50, 50, seconds=1)
  assert s.step(50, 30, seconds=1) > 45  # still confirming
  assert s.step(50, 30, seconds=15) <= 30.01
  # Flicker 30/50 never confirms, never caps.
  s = Sim()
  s.step(50, 50, seconds=1)
  for _ in range(10):
    out = s.step(50, 30, seconds=0.5)
    out = s.step(50, 50, seconds=0.5)
  assert out > 45, out


def test_map_fallback_requires_gps_ok():
  # Frozen high map value with gpsOK lost must not raise the target
  # even while following intent is remembered.
  s = Sim()
  s.step(30, None, map_limit_kph=30, seconds=1)
  s.step(30, None, seconds=5)
  out = s.step(30, None, map_limit_kph=50, seconds=30, gps_ok=False)
  assert out <= 30.01, out
  # Frozen low map value with gpsOK lost must not cap either.
  s = Sim()
  out = s.step(50, None, map_limit_kph=30, seconds=30, gps_ok=False)
  assert out > 45, out


def test_frozen_map_cap_releases_without_lingering_or_jumping():
  s = Sim()
  # Confirmed map cap at 30 (gpsOK present).
  assert s.step(50, None, map_limit_kph=30, seconds=15) <= 30.01
  # gpsOK lost, map value frozen at 30: cap releases by ramping up.
  out = s.step(50, None, map_limit_kph=30, seconds=1, gps_ok=False)
  assert 30 < out < 40, out  # releasing, no jump to 50
  out = s.step(50, None, map_limit_kph=30, seconds=30, gps_ok=False)
  assert out > 45, out  # not lingering


def test_down_cap_release_on_limit_rise_is_gentle():
  s = Sim()
  assert s.step(50, 30, seconds=15) <= 30.01
  out = s.step(50, 50, seconds=1)
  assert out < 40, out  # ramps back up, no jump
  assert s.step(50, 50, seconds=30) > 45


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
  for test in tests:
    test()
    print(f"PASS {test.__name__}")
  print(f"{len(tests)}/{len(tests)} PASS")
