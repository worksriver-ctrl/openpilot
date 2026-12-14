#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot curve radius and target speed calculation module.
Pure Python, no dependencies beyond standard math library.
"""

import math


def curvature_radius(points: list[tuple[float, float]] | list[list[float]]) -> float:
  """
  Calculate the radius of curvature (in meters) for a sequence of 2D points (x_m, y_m).
  Uses circumcircle of the first, midpoint, and last point.
  Returns float('inf') if collinear, degenerate, or fewer than 3 points.
  """
  if not points or len(points) < 3:
    return float('inf')

  p1 = points[0]
  p2 = points[len(points) // 2]
  p3 = points[-1]

  x1, y1 = float(p1[0]), float(p1[1])
  x2, y2 = float(p2[0]), float(p2[1])
  x3, y3 = float(p3[0]), float(p3[1])

  # Lengths of the sides of triangle p1-p2-p3
  a = math.hypot(x2 - x1, y2 - y1)
  b = math.hypot(x3 - x2, y3 - y2)
  c = math.hypot(x1 - x3, y1 - y3)

  # Twice the area of the triangle via 2D cross product
  cross = abs((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))

  # If collinear or degenerate triangle, radius is infinity (straight line)
  if cross < 1e-9 or a < 1e-9 or b < 1e-9 or c < 1e-9:
    return float('inf')

  # Circumcircle radius R = (a * b * c) / (4 * Area) = (a * b * c) / (2 * cross)
  return (a * b * c) / (2.0 * cross)


def target_speed_kph(radius_m: float, lat_accel: float = 1.5) -> float:
  """
  Compute target curve speed in km/h: 3.6 * sqrt(lat_accel * radius).
  Radius is capped within [15.0, 1000.0] meters.
  """
  r = max(15.0, min(1000.0, float(radius_m)))
  v_ms = math.sqrt(max(0.0, lat_accel * r))
  return 3.6 * v_ms


def min_radius_ahead(
  points_with_dist: list[tuple[float, float]] | list[list[float]],
) -> tuple[float | None, float | None]:
  """
  Given a list of (dist_m, radius_m), considers entries in the range [0.0, 200.0] meters.
  Returns (min_radius, dist) or (None, None) if no points fall within range.
  """
  in_range = [
    (float(r), float(d))
    for d, r in points_with_dist
    if 0.0 <= float(d) <= 200.0 and not math.isnan(r)
  ]
  if not in_range:
    return None, None

  min_r, dist = min(in_range, key=lambda item: item[0])
  return min_r, dist


if __name__ == '__main__':
  # 1. Circle test: points along circle with radius 50.0
  r_test = 50.0
  circle_pts = [
    (r_test * math.cos(math.radians(deg)), r_test * math.sin(math.radians(deg)))
    for deg in range(0, 91, 10)
  ]
  r_calc = curvature_radius(circle_pts)
  print(f"Circle (R=50) test: calculated R = {r_calc:.2f} m (diff = {abs(r_calc - 50.0):.4f} m)")
  assert abs(r_calc - 50.0) < 1.0, f"Expected ~50, got {r_calc}"

  # 2. Straight line test
  straight_pts = [(float(x), 0.0) for x in range(0, 100, 10)]
  r_straight = curvature_radius(straight_pts)
  print(f"Straight line test: calculated R = {r_straight}")
  assert math.isinf(r_straight), f"Expected inf, got {r_straight}"

  # 3. Target speed check
  spd_50 = target_speed_kph(50.0, lat_accel=1.5)
  spd_straight = target_speed_kph(float('inf'), lat_accel=1.5)
  spd_tight = target_speed_kph(10.0, lat_accel=1.5)
  print(f"Target speed R=50m (lat_accel=1.5 m/s^2): {spd_50:.2f} km/h")
  print(f"Target speed straight/inf (capped R=1000m): {spd_straight:.2f} km/h")
  print(f"Target speed R=10m (capped R=15m): {spd_tight:.2f} km/h")
  assert 31.0 < spd_50 < 32.0
  assert 139.0 < spd_straight < 140.0

  # 4. min_radius_ahead check
  sample_ahead = [(20.0, 80.0), (50.0, 45.0), (120.0, 60.0), (250.0, 25.0)]
  min_r, min_d = min_radius_ahead(sample_ahead)
  print(f"min_radius_ahead test: min_r = {min_r} m at dist = {min_d} m")
  assert min_r == 45.0 and min_d == 50.0

  print("ALL TESTS PASSED")
