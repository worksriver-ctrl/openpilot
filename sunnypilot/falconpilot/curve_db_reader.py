#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot offline curve database reader.
Pure Python standard library (sqlite3, math).
"""

import math
import os
import sqlite3

EARTH_R = 6371000.0


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  p1, p2 = math.radians(lat1), math.radians(lat2)
  dp = math.radians(lat2 - lat1)
  dl = math.radians(lon2 - lon1)
  a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
  return 2.0 * EARTH_R * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _heading_diff_deg(a: float, b: float) -> float:
  return abs((a - b + 180.0) % 360.0 - 180.0)


def nearest_radius(
  db_path: str,
  lat: float,
  lon: float,
  heading_deg: float,
  max_dist_m: float = 150.0,
  max_heading_diff_deg: float = 45.0,
) -> dict[str, float] | None:
  """
  Query SQLite curve database for nearest curve sample along heading within max_dist_m.
  Filters candidates using a spatial bounding box and road heading difference <= max_heading_diff_deg.
  Returns {"radius_m": float, "dist_m": float, "bearing": float} or None.
  """
  if not os.path.exists(db_path):
    return None

  lat_rad = math.radians(lat)
  cos_lat = max(0.05, math.cos(lat_rad))
  delta_lat = (max_dist_m * 1.2) / 111139.0
  delta_lon = (max_dist_m * 1.2) / (111139.0 * cos_lat)

  min_lat, max_lat = lat - delta_lat, lat + delta_lat
  min_lon, max_lon = lon - delta_lon, lon + delta_lon

  try:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cursor = conn.cursor()
    cursor.execute("""
      SELECT lat, lon, bearing_deg, radius_m FROM curve_samples
      WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?;
    """, (min_lat, max_lat, min_lon, max_lon))
    rows = cursor.fetchall()
    conn.close()
  except Exception:
    return None

  best_match = None
  best_dist = float('inf')

  for r_lat, r_lon, r_bearing, r_radius in rows:
    h_diff = _heading_diff_deg(heading_deg, r_bearing)
    if h_diff > max_heading_diff_deg:
      continue
    dist = _haversine(lat, lon, r_lat, r_lon)
    if dist <= max_dist_m and dist < best_dist:
      best_dist = dist
      best_match = {
        "radius_m": float(r_radius),
        "dist_m": round(dist, 1),
        "bearing": float(r_bearing),
      }

  return best_match


if __name__ == '__main__':
  # Create synthetic test database in temp
  test_db = "/tmp/test_curve_reader.db"
  if os.path.exists(test_db):
    os.remove(test_db)

  conn = sqlite3.connect(test_db)
  cur = conn.cursor()
  cur.execute("""
    CREATE TABLE curve_samples (
      way_id INTEGER,
      seq INTEGER,
      lat REAL,
      lon REAL,
      bearing_deg REAL,
      radius_m REAL
    );
  """)

  # Reference point at Tokyo (35.6812, 139.7671), heading 90 deg (East), radius 75m
  # Second point 40m East (35.6812, 139.7675), heading 95 deg, radius 60m
  # Third point heading 270 deg (West, opposite direction)
  # Fourth point 500m away (far)
  samples = [
    (1, 0, 35.681200, 139.767100, 90.0, 75.0),
    (1, 1, 35.681200, 139.767500, 95.0, 60.0),
    (2, 0, 35.681200, 139.767150, 270.0, 40.0),
    (3, 0, 35.686000, 139.767100, 90.0, 100.0),
  ]
  cur.executemany("INSERT INTO curve_samples VALUES (?, ?, ?, ?, ?, ?);", samples)
  conn.commit()
  conn.close()

  # Test 1: Near reference point, heading 90 deg -> should match point 1 (dist < 5m)
  res1 = nearest_radius(test_db, 35.681200, 139.767100, 90.0)
  assert res1 is not None
  assert res1["radius_m"] == 75.0
  assert res1["dist_m"] < 1.0
  assert res1["bearing"] == 90.0

  # Test 2: Heading 85 deg (within 45 deg) near point 2 -> should match point 2
  res2 = nearest_radius(test_db, 35.681200, 139.767490, 85.0)
  assert res2 is not None
  assert res2["radius_m"] == 60.0

  # Test 3: Heading 265 deg (West) near point 1 -> should match point 3 (bearing 270)
  res3 = nearest_radius(test_db, 35.681200, 139.767150, 265.0)
  assert res3 is not None
  assert res3["radius_m"] == 40.0
  assert res3["bearing"] == 270.0

  # Test 4: Heading 180 deg (South) -> no match because diff to 90 is 90 (>45) and to 270 is 90 (>45)
  res4 = nearest_radius(test_db, 35.681200, 139.767100, 180.0)
  assert res4 is None

  # Test 5: Far away location -> no match (out of max_dist_m)
  res5 = nearest_radius(test_db, 35.690000, 139.767100, 90.0)
  assert res5 is None

  # Test 6: Non-existent db path -> returns None
  assert nearest_radius("/tmp/nonexistent_db_12345.db", 35.0, 139.0, 0.0) is None

  # Clean up temp db
  if os.path.exists(test_db):
    os.remove(test_db)

  print("ALL TESTS PASSED")
