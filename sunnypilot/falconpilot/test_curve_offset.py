"""Counterexample tests: curve offset floor + read-failure handling.

Desk only.  Run directly: python3 test_curve_offset.py
Proves:
- the MIN_V floor never raises a valid target (15 km/h stays 15, not 20),
  while normal lowering and the floor still work above it.
- a read failure keeps the previous offset (never silently drops to 0)
  and warns once per failure streak; success resets the warning.
- clamp handles positive / -999 / garbage / inf without raising.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

# Stub openpilot.common.constants so the module loads standalone.
for _name in ("openpilot", "openpilot.common", "openpilot.common.constants"):
  sys.modules.setdefault(_name, types.ModuleType(_name))
sys.modules["openpilot.common.constants"].CV = types.SimpleNamespace(KPH_TO_MS=1 / 3.6)

_path = (pathlib.Path(__file__).parent.parent / "selfdrive" / "controls" / "lib" /
         "smart_cruise_control" / "__init__.py")
_spec = importlib.util.spec_from_file_location("falcon_scc", _path)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
apply_curve_offset = _mod.apply_curve_offset
clamp_curve_offset_kph = _mod.clamp_curve_offset_kph
read_curve_offset_kph = _mod.read_curve_offset_kph

KPH = 1 / 3.6


def kph(v_ms):
  return v_ms / KPH


def approx(a, b, tol=1e-6):
  return abs(a - b) <= tol


def test_floor_never_raises():
  # The counterexample: target below the 20 km/h floor must not be lifted.
  assert approx(kph(apply_curve_offset(15 * KPH, -5)), 15)
  assert approx(kph(apply_curve_offset(19.9 * KPH, -10)), 19.9)
  assert approx(kph(apply_curve_offset(20 * KPH, -5)), 20)
  # Sweep: output never exceeds input for any valid target / offset.
  for target_kph in [1, 5, 10, 15, 19, 20, 21, 22, 25, 30, 40, 60, 100]:
    for offset in [-10, -5, -1, 0, 5]:
      out = kph(apply_curve_offset(target_kph * KPH, offset))
      assert out <= target_kph + 1e-9, (target_kph, offset, out)


def test_lowering_and_floor():
  assert approx(kph(apply_curve_offset(60 * KPH, -5)), 55)
  assert approx(kph(apply_curve_offset(25 * KPH, -5)), 20)
  assert approx(kph(apply_curve_offset(22 * KPH, -5)), 20)  # floor, still below input
  assert approx(kph(apply_curve_offset(60 * KPH, 0)), 60)
  assert approx(kph(apply_curve_offset(60 * KPH, 5)), 60)  # positive never honoured


def test_clamp():
  assert clamp_curve_offset_kph(5) == 0
  assert clamp_curve_offset_kph(-999) == -10
  assert clamp_curve_offset_kph("-5") == -5
  assert clamp_curve_offset_kph("garbage") == 0
  assert clamp_curve_offset_kph(None) == 0
  assert clamp_curve_offset_kph(float("inf")) == 0
  assert clamp_curve_offset_kph(float("-inf")) == -10
  assert clamp_curve_offset_kph(float("nan")) == 0


def test_read_failure_keeps_previous_and_warns_once():
  warnings = []

  def boom():
    raise RuntimeError("params unavailable")

  value, warned = read_curve_offset_kph(boom, -5, False, warnings.append)
  assert value == -5 and warned and len(warnings) == 1  # kept, not dropped to 0
  value, warned = read_curve_offset_kph(boom, value, warned, warnings.append)
  assert value == -5 and warned and len(warnings) == 1  # no repeat spam
  value, warned = read_curve_offset_kph(lambda: -7, value, warned, warnings.append)
  assert value == -7 and not warned  # success resets
  value, warned = read_curve_offset_kph(boom, value, warned, warnings.append)
  assert value == -7 and warned and len(warnings) == 2  # new streak warns again


if __name__ == "__main__":
  test_floor_never_raises()
  test_lowering_and_floor()
  test_clamp()
  test_read_failure_keeps_previous_and_warns_once()
  print("test_curve_offset: 4/4 PASS")
