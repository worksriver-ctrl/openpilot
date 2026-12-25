"""Counterexample tests: turn slowdown (item 7), 8 cases from the desk check.

Desk only.  Run directly: python3 test_turn_slowdown.py
Handling of the 8 counterexamples in
falcon-pilot-turn-slowdown-check-2026-12-25.md:
1. Late blinker: residual limitation, proved as-is (cap ramp is
   1.8 m/s^2; ~45 m needed from 50 km/h).  Signal earlier.
2. Low speed: cap never exceeds ego speed while signalling, so a
   10 km/h crawl / standstill is never accelerated toward 20 km/h.
3. Forgotten blinker: 30 s cap on signal time at/near turn speed,
   then gentle release and no re-engage until signal off/on.
   Waiting stopped (ego below turn speed) does not burn the timer.
4. Auto-cancel mid-turn: 2 s release hold before the cap ramps up.
5. Urban lane change: still slows (cannot distinguish); bounded by
   the case-3 timeout, driver cancels by switching the signal off.
6. Signal switched on above 60 km/h: no late engage when speed
   drops; must switch off/on at general-road speed.
7. Speed rises while active: cap keeps ramping down (safe side).
8. Override / cruise off: immediate reset; re-engage afterwards
   starts the cap at ego speed (no target jump).
"""
from __future__ import annotations

import importlib.util
import pathlib

_path = pathlib.Path(__file__).parent / "speed_policy.py"
_spec = importlib.util.spec_from_file_location("falcon_speed_policy", _path)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
TurnSlowdown = _mod.TurnSlowdown

KPH = 1 / 3.6


class Sim:
  def __init__(self, turn_kph=20):
    self.turn = TurnSlowdown()
    self.t = 0.0
    self.turn_kph = turn_kph

  def step(self, ego_kph, target_kph=50, left=True, right=False,
           seconds=0.1, override=False, long_enabled=True):
    out = None
    for _ in range(max(1, round(seconds / 0.1))):
      cap = self.turn.update(
        left_blinker=left, right_blinker=right,
        v_ego_ms=ego_kph * KPH, v_target_ms=target_kph * KPH,
        long_enabled=long_enabled, long_override=override, enabled=True,
        turn_speed_kph=self.turn_kph, now=self.t)
      out = None if cap is None else cap / KPH
      self.t += 0.1
    return out


def test_case2_low_speed_never_accelerates():
  s = Sim()
  # Crawl at 10 km/h, cruise target 50: cap must stay at/below ego.
  for _ in range(50):
    cap = s.step(10, seconds=0.1)
    assert cap is not None and cap <= 10.01, cap
  # Standstill waiting to turn: cap 0, no creep toward 20.
  s = Sim()
  for _ in range(50):
    cap = s.step(0, seconds=0.1)
    assert cap is not None and cap <= 0.01, cap
  # Ego drops below the cap mid-approach (lead braking): cap follows
  # ego down instead of allowing re-acceleration toward the old cap.
  s = Sim()
  s.step(50, seconds=1)
  cap = s.step(25, seconds=0.1)
  assert cap <= 25.01, cap


def test_case3_forgotten_blinker_times_out():
  s = Sim()
  ego = 50.0
  cap = None
  # Approach: ego follows the cap down to 20, then signal forgotten.
  for _ in range(700):  # 70 s: 30 s timeout + gentle release ramp
    cap = s.step(ego, seconds=0.1)
    if cap is not None:
      ego = min(ego, cap)
  assert cap is None, cap  # released, not pinned at 20
  # No re-engage while the forgotten signal stays on.
  for _ in range(50):
    assert s.step(40, seconds=0.1) is None
  # Off/on re-arms it.
  s.step(40, left=False, seconds=0.5)
  cap = s.step(40, seconds=0.1)
  assert cap is not None and cap <= 40.01, cap


def test_case3_waiting_stopped_does_not_burn_timer():
  s = Sim()
  # 60 s stopped with signal on (red light): still capped at ego.
  for _ in range(600):
    cap = s.step(0, seconds=0.1)
    assert cap is not None and cap <= 0.01, cap


def test_case4_autocancel_release_hold():
  s = Sim()
  ego = 50.0
  for _ in range(100):
    cap = s.step(ego, seconds=0.1)
    ego = min(ego, cap)
  assert abs(cap - 20) < 0.1, cap
  # Signal auto-cancels mid-turn: cap holds for 2 s, then ramps up.
  cap = s.step(20, left=False, seconds=1.5)
  assert cap is not None and cap <= 20.01, cap
  cap = s.step(20, left=False, seconds=3)
  assert cap is not None and cap > 21, cap


def test_case6_no_late_engage_from_highway_speed():
  s = Sim()
  assert s.step(65, seconds=1) is None
  # Dropping to 55 with the same signal still on: no sudden engage.
  assert s.step(55, seconds=2) is None
  # Off/on at general-road speed engages, starting at ego.
  s.step(55, left=False, seconds=0.5)
  cap = s.step(55, seconds=0.1)
  assert cap is not None and cap <= 55.01, cap


def test_case7_speed_rise_while_active_keeps_slowing():
  s = Sim()
  s.step(50, seconds=1)
  cap = s.step(70, seconds=5)  # downhill, ego rises above engage max
  assert cap is not None and cap <= 21, cap


def test_case8_override_reset_and_reengage_no_jump():
  s = Sim()
  s.step(50, seconds=2)
  assert s.step(50, override=True, seconds=0.5) is None
  cap = s.step(45, seconds=0.1)  # re-engage starts at ego, no jump
  assert cap is not None and abs(cap - 45) < 0.01, cap
  assert s.step(45, long_enabled=False, seconds=0.5) is None
  cap = s.step(45, seconds=0.1)
  assert cap is not None and abs(cap - 45) < 0.01, cap


def test_case1_and_5_known_limitations():
  # Case 1 residual: from 50 km/h the cap needs ~4.65 s (about 45 m)
  # to reach 20; a blinker 30 m before the junction is too late.
  s = Sim()
  cap = s.step(50, seconds=2.2)  # ~30 m at ~50 km/h, ego not yet slowed
  assert cap > 30, cap
  cap = s.step(50, seconds=2.6)
  assert abs(cap - 20) < 0.5, cap
  # Case 5 known spec: urban lane-change signal also slows down.
  s = Sim()
  cap = s.step(40, seconds=3)
  assert cap is not None and cap < 30, cap


def test_regressions():
  # Hazards and >60 km/h onset never engage.
  s = Sim()
  assert s.step(40, left=True, right=True, seconds=1) is None
  s = Sim()
  assert s.step(61, seconds=1) is None
  # Normal approach reaches the chosen turn speed and holds it.
  s = Sim(turn_kph=15)
  ego = 50.0
  for _ in range(100):
    cap = s.step(ego, seconds=0.1)
    ego = min(ego, cap)
  assert abs(cap - 15) < 0.1, cap
  # Signal off after the turn: gentle release back to cruise target.
  cap = s.step(15, left=False, target_kph=38, seconds=15)
  assert cap is None, cap


if __name__ == "__main__":
  tests = [(n, f) for n, f in sorted(globals().items())
           if n.startswith("test_") and callable(f)]
  for name, fn in tests:
    fn()
    print(f"PASS {name}")
  print(f"{len(tests)}/{len(tests)} PASS")
