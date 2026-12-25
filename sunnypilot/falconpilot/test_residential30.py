"""Counterexample tests: residential 30 cap (item 5).

Desk only.  Run directly: python3 test_residential30.py
Proves (desk check 2026-12-25 counterexamples):
- gpsOK is required: no cap engages without it, and losing gpsOK
  releases an engaged cap (ramped) instead of leaving a frozen-map
  cap in place.
- a candidate must persist before engaging (single parallel-road
  sample does not brake), and the cap ramps down from current speed
  (no instant target jump 50 -> 20).
- detection threshold (30) is separate from the cap value: cap 20
  still detects a 30 road and caps at 20; cap 40 does not detect a
  40 road.
- leaving the section does not accelerate past a set speed at/below
  the residential limit (set 30 in a 30 section, limit rises to 50).
- regressions: normal engage/release, brief dropout bridged,
  override resets.
"""
from __future__ import annotations

import importlib.util
import pathlib

_path = pathlib.Path(__file__).parent / "speed_policy.py"
_spec = importlib.util.spec_from_file_location("falcon_speed_policy", _path)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
ResidentialCap = _mod.ResidentialCap
SpeedLimitLink = _mod.SpeedLimitLink
residential_cap_ms = _mod.residential_cap_ms

KPH = 1 / 3.6


class Sim:
  def __init__(self, cap_kph=30):
    self.cap = ResidentialCap()
    self.cap_kph = cap_kph
    self.t = 0.0

  def step(self, ego_kph, map_kph=None, gps_ok=True, cruise_kph=50,
           override=False, seconds=0.1):
    out = None
    for _ in range(max(1, round(seconds / 0.1))):
      out = self.cap.update(
        v_ego_ms=ego_kph * KPH, v_target_ms=cruise_kph * KPH,
        long_enabled=True, long_override=override, enabled=True,
        gps_ok=gps_ok, cap_kph=self.cap_kph,
        map_limit_ms=None if map_kph is None else map_kph * KPH,
        now=self.t)
      self.t += 0.1
    return None if out is None else out / KPH


def test_gps_required_and_release():
  sim = Sim()
  # Frozen map value without gpsOK never engages.
  assert sim.step(50, map_kph=30, gps_ok=False, seconds=5) is None
  # Engage with gpsOK, settle at 30.
  assert sim.step(50, map_kph=30, seconds=3) is not None
  cap = sim.step(30, map_kph=30, seconds=5)
  assert cap is not None and abs(cap - 30) < 0.1, cap
  # GPS loss with frozen 30 value: cap releases (ramps up, then gone),
  # it does not linger at 30.
  cap = sim.step(30, map_kph=30, gps_ok=False, seconds=5)
  assert cap is not None and cap > 32, cap
  assert sim.step(30, map_kph=30, gps_ok=False, seconds=60) is None
  # Stateless helper also requires gpsOK.
  assert residential_cap_ms(v_ego_ms=50 * KPH, map_limit_ms=30 * KPH) is None
  assert residential_cap_ms(v_ego_ms=50 * KPH, map_limit_ms=30 * KPH,
                            gps_ok=True) == 30 * KPH


def test_confirm_and_down_ramp():
  sim = Sim()
  # Single-sample parallel-road match does not engage.
  assert sim.step(50, map_kph=20, seconds=0.5) is None
  assert sim.step(50, map_kph=50, seconds=1) is None
  # Persistent candidate engages starting at ego speed, no jump.
  cap = sim.step(50, map_kph=20, seconds=2.1)
  assert cap is not None and cap > 49, cap
  # Ramps down at ~1 m/s^2, reaching 20 only after ~8 s.
  cap = sim.step(50, map_kph=20, seconds=4)
  assert 30 < cap < 40, cap
  cap = sim.step(20, map_kph=20, seconds=10)
  assert abs(cap - 20) < 0.1, cap


def test_threshold_separation():
  # Cap 20: 30 road still detected, capped at 20.
  sim = Sim(cap_kph=20)
  sim.step(50, map_kph=30, seconds=3)
  cap = sim.step(20, map_kph=30, seconds=15)
  assert cap is not None and abs(cap - 20) < 0.1, cap
  # Cap 40: 40 road is not residential, never engages.
  sim = Sim(cap_kph=40)
  assert sim.step(50, map_kph=40, seconds=10) is None
  # Cap 40 on a 30 road caps at 30 (map limit), not 40.
  sim.step(50, map_kph=30, seconds=3)
  cap = sim.step(30, map_kph=30, seconds=10)
  assert cap is not None and abs(cap - 30) < 0.1, cap


def test_exit_no_unintended_accel():
  # Set 30 inside a 30 section (residential active), limit rises to
  # 50 on exit: target stays at the 30 set speed.
  for cruise in (30, 31):
    link = SpeedLimitLink()
    t = 0.0
    out = None
    for limit, active, seconds in ((30, True, 5), (50, False, 20)):
      for _ in range(round(seconds / 0.1)):
        out, _ = link.update(
          v_cruise_ms=cruise * KPH, other_cap_ms=1e9,
          v_ego_ms=cruise * KPH, long_enabled=True, long_override=False,
          enabled=True, resolved_limit_ms=limit * KPH, now=t,
          residential_active=active)
        t += 0.1
    assert out / KPH <= cruise + 0.1, (cruise, out / KPH)
  # Without residential cap active, plain 30 -> 50 following still
  # rises (item 6 original 30-fixed fix, regression guard).
  link = SpeedLimitLink()
  t = 0.0
  out = None
  for limit, seconds in ((30, 5), (50, 20)):
    for _ in range(round(seconds / 0.1)):
      out, _ = link.update(
        v_cruise_ms=30 * KPH, other_cap_ms=1e9, v_ego_ms=30 * KPH,
        long_enabled=True, long_override=False, enabled=True,
        resolved_limit_ms=limit * KPH, now=t)
      t += 0.1
  assert out / KPH > 45, out / KPH
  # Set 50 through a 30 section: exit accel toward 50 is intended.
  link = SpeedLimitLink()
  t = 0.0
  out = None
  for limit, active, seconds in ((30, True, 5), (50, False, 20)):
    for _ in range(round(seconds / 0.1)):
      out, _ = link.update(
        v_cruise_ms=50 * KPH, other_cap_ms=1e9, v_ego_ms=30 * KPH,
        long_enabled=True, long_override=False, enabled=True,
        resolved_limit_ms=limit * KPH, now=t, residential_active=active)
      t += 0.1
  assert out / KPH > 45, out / KPH


def test_regressions():
  sim = Sim()
  sim.step(50, map_kph=30, seconds=3)
  cap = sim.step(30, map_kph=30, seconds=10)
  assert abs(cap - 30) < 0.1, cap
  # Brief map dropout with gpsOK is bridged (cap holds).
  cap = sim.step(30, map_kph=None, seconds=1)
  assert cap is not None and abs(cap - 30) < 0.1, cap
  # Section ends (limit 50): cap ramps up and releases.
  cap = sim.step(30, map_kph=50, seconds=5)
  assert cap is not None and cap > 32, cap
  assert sim.step(50, map_kph=50, seconds=60) is None
  # Override resets immediately.
  sim.step(50, map_kph=30, seconds=3)
  assert sim.cap.active
  assert sim.step(30, map_kph=30, override=True) is None
  assert not sim.cap.active


if __name__ == "__main__":
  tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
  for test in tests:
    test()
    print(f"PASS {test.__name__}")
  print(f"{len(tests)}/{len(tests)} PASS")
