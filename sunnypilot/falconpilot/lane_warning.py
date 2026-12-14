#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot lane warning module for turn preparation.
Pure Python.
"""


def lane_warning(
  turn_direction: str | None,
  dist_m: float,
  current_lane: int,
  lane_count: int,
) -> dict[str, bool | int | str | None]:
  """
  Determines if a lane change warning is needed for upcoming turns.
  Lanes are 0-indexed left to right (0 = leftmost, lane_count - 1 = rightmost).
  Warns only if 50.0 <= dist_m <= 300.0 and current_lane is not the edge lane for the turn.
  Returns: {"warn": bool, "target_lane": int | None, "reason": str}
  """
  if turn_direction not in ("left", "right"):
    return {"warn": False, "target_lane": None, "reason": "no_turn"}

  if lane_count <= 1:
    return {"warn": False, "target_lane": None, "reason": "single_lane"}

  target_lane = 0 if turn_direction == "left" else (lane_count - 1)

  if current_lane == target_lane:
    return {"warn": False, "target_lane": target_lane, "reason": "already_in_target_lane"}

  if not (50.0 <= float(dist_m) <= 300.0):
    return {"warn": False, "target_lane": target_lane, "reason": "distance_out_of_range"}

  return {
    "warn": True,
    "target_lane": target_lane,
    "reason": f"lane_change_needed_for_{turn_direction}_turn",
  }


if __name__ == "__main__":
  # 1. Left turn in 3-lane road (lane 0 is left, lane 2 is right)
  # In lane 1, 150m out -> should warn, target 0
  res = lane_warning("left", 150.0, 1, 3)
  assert res["warn"] is True
  assert res["target_lane"] == 0

  # Already in lane 0 -> no warn
  res = lane_warning("left", 150.0, 0, 3)
  assert res["warn"] is False
  assert res["target_lane"] == 0

  # 2. Right turn in 3-lane road
  # In lane 0, 200m out -> should warn, target 2
  res = lane_warning("right", 200.0, 0, 3)
  assert res["warn"] is True
  assert res["target_lane"] == 2

  # In lane 2, 200m out -> already in target lane
  res = lane_warning("right", 200.0, 2, 3)
  assert res["warn"] is False
  assert res["target_lane"] == 2

  # 3. Distance bounds check (50m - 300m)
  # Exactly 50m -> warn
  assert lane_warning("left", 50.0, 1, 3)["warn"] is True
  # Exactly 300m -> warn
  assert lane_warning("left", 300.0, 1, 3)["warn"] is True
  # Too close (<50m, e.g. 40m) -> no warn
  assert lane_warning("left", 40.0, 1, 3)["warn"] is False
  # Too far (>300m, e.g. 350m) -> no warn
  assert lane_warning("left", 350.0, 1, 3)["warn"] is False

  # 4. No turn or None
  assert lane_warning(None, 100.0, 1, 3)["warn"] is False
  assert lane_warning(None, 100.0, 1, 3)["target_lane"] is None

  # 5. Single lane road
  assert lane_warning("left", 100.0, 0, 1)["warn"] is False

  print("ALL TESTS PASSED")
