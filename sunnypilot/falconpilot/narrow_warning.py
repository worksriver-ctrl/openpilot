#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot narrow road and oncoming obstacle warning module.
Pure Python.
"""


def narrow_warning(
  road_width_m: float,
  obstacle_width_m: float = 0.0,
  oncoming_present: bool = False,
) -> dict[str, bool | float | int | None]:
  """
  Calculates passable width and speed advisory for narrow road / obstacle passage.
  - passable = road_width - obstacle_width
  - warn if passable < 2.5
  - slow_target_kph: 10 if passable < 2.5 else 20 if passable < 3.5 else None
  - auto_avoid_allowed: False always (driver must steer)
  """
  passable = float(road_width_m) - float(obstacle_width_m)
  warn = passable < 2.5

  if passable < 2.5:
    slow_target_kph = 10
  elif passable < 3.5:
    slow_target_kph = 20
  else:
    slow_target_kph = None

  return {
    "passable": passable,
    "passable_m": passable,
    "warn": warn,
    "slow_target_kph": slow_target_kph,
    "auto_avoid_allowed": False,
    "oncoming_present": bool(oncoming_present),
  }


if __name__ == "__main__":
  # 1. Very narrow road (< 2.5m)
  res1 = narrow_warning(3.0, 1.0, oncoming_present=True)
  assert res1["passable"] == 2.0
  assert res1["warn"] is True
  assert res1["slow_target_kph"] == 10
  assert res1["auto_avoid_allowed"] is False
  assert res1["oncoming_present"] is True

  # 2. Borderline narrow road (2.5m <= passable < 3.5m)
  res2 = narrow_warning(4.5, 1.5, oncoming_present=False)
  assert res2["passable"] == 3.0
  assert res2["warn"] is False
  assert res2["slow_target_kph"] == 20
  assert res2["auto_avoid_allowed"] is False
  assert res2["oncoming_present"] is False

  # 3. Wide road (>= 3.5m)
  res3 = narrow_warning(5.0, 0.0, oncoming_present=False)
  assert res3["passable"] == 5.0
  assert res3["warn"] is False
  assert res3["slow_target_kph"] is None
  assert res3["auto_avoid_allowed"] is False

  # 4. Threshold exactly at 2.5m
  res4 = narrow_warning(2.5, 0.0, oncoming_present=True)
  assert res4["passable"] == 2.5
  assert res4["warn"] is False
  assert res4["slow_target_kph"] == 20

  # 5. Threshold exactly at 3.5m
  res5 = narrow_warning(3.5, 0.0, oncoming_present=False)
  assert res5["passable"] == 3.5
  assert res5["warn"] is False
  assert res5["slow_target_kph"] is None

  print("ALL TESTS PASSED")
