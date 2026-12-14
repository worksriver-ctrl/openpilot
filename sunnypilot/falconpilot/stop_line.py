#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot stop-line locking and distance tracking module.
Pure Python, math only.
"""

import math


def lock_distance(dist_m: float) -> float | None:
  """Return dist if 8 <= dist <= 15 else None."""
  if 8.0 <= float(dist_m) <= 15.0:
    return float(dist_m)
  return None


def remaining_after_travel(locked_dist_m: float, travelled_m: float) -> float:
  """Return max(locked - travelled, 0)."""
  return max(float(locked_dist_m) - float(travelled_m), 0.0)


def should_stop(dist_to_line_m: float, speed_kph: float) -> bool:
  """Return True if dist <= 2.0 (stop zone), else False."""
  return float(dist_to_line_m) <= 2.0


def overshoot_ok(final_dist_m: float) -> bool:
  """Return True if 0 <= final <= 2.0."""
  return 0.0 <= float(final_dist_m) <= 2.0


if __name__ == '__main__':
  # 1. lock_distance tests
  assert lock_distance(12.0) == 12.0
  assert lock_distance(8.0) == 8.0
  assert lock_distance(15.0) == 15.0
  assert lock_distance(7.9) is None
  assert lock_distance(15.1) is None
  assert lock_distance(3.0) is None
  assert lock_distance(25.0) is None

  # 2. remaining_after_travel tests
  assert remaining_after_travel(12.0, 4.0) == 8.0
  assert remaining_after_travel(10.0, 10.0) == 0.0
  assert remaining_after_travel(10.0, 12.5) == 0.0
  assert remaining_after_travel(15.0, 0.0) == 15.0

  # 3. should_stop tests
  assert should_stop(1.5, 5.0) is True
  assert should_stop(2.0, 0.0) is True
  assert should_stop(0.0, 0.0) is True
  assert should_stop(-0.5, 0.0) is True
  assert should_stop(2.1, 10.0) is False
  assert should_stop(10.0, 30.0) is False

  # 4. overshoot_ok tests
  assert overshoot_ok(0.0) is True
  assert overshoot_ok(1.2) is True
  assert overshoot_ok(2.0) is True
  assert overshoot_ok(-0.1) is False
  assert overshoot_ok(2.1) is False

  print("ALL TESTS PASSED")
