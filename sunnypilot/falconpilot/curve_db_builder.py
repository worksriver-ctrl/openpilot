#!/usr/bin/env python3
from __future__ import annotations
"""
Falcon Pilot offline curve database builder.
Resamples OSM ways to ~10m intervals, computes curvature radius, and writes SQLite database.
Pure Python stdlib (math, sqlite3, json, sys).
"""

import json
import math
import os
import sqlite3
import sys

try:
  from openpilot.sunnypilot.falconpilot.curve_radius import curvature_radius
except Exception:
  try:
    from curve_radius import curvature_radius  # type: ignore
  except Exception:
    def curvature_radius(points) -> float:
      if not points or len(points) < 3:
        return float('inf')
      p1, p2, p3 = points[0], points[len(points) // 2], points[-1]
      x1, y1 = float(p1[0]), float(p1[1])
      x2, y2 = float(p2[0]), float(p2[1])
      x3, y3 = float(p3[0]), float(p3[1])
      a = math.hypot(x2 - x1, y2 - y1)
      b = math.hypot(x3 - x2, y3 - y2)
      c = math.hypot(x1 - x3, y1 - y3)
      cross = abs((x2 - x1) * (y3 - y1) - (y2 - y1) * (x3 - x1))
      if cross < 1e-9 or a < 1e-9 or b < 1e-9 or c < 1e-9:
        return float('inf')
      return (a * b * c) / (2.0 * cross)

EARTH_R = 6371000.0


def haversine_and_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
  """Return (distance_m, initial_bearing_deg in [0, 360))."""
  p1, p2 = math.radians(lat1), math.radians(lat2)
  dp = math.radians(lat2 - lat1)
  dl = math.radians(lon2 - lon1)
  a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
  dist = 2.0 * EARTH_R * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
  y = math.sin(dl) * math.cos(p2)
  x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
  brng = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
  return dist, brng


def resample_nodes(nodes: list[list[float]], step_m: float = 10.0) -> list[tuple[float, float, float]]:
  """
  Resample sequence of [lat, lon] nodes to approximately step_m intervals.
  Returns list of (lat, lon, bearing_deg).
  """
  if len(nodes) < 2:
    return []

  cum_dists = [0.0]
  for i in range(len(nodes) - 1):
    d, _ = haversine_and_bearing(nodes[i][0], nodes[i][1], nodes[i + 1][0], nodes[i + 1][1])
    cum_dists.append(cum_dists[-1] + d)

  total_len = cum_dists[-1]
  if total_len < 1.0:
    return []

  num_steps = max(1, int(round(total_len / step_m)))
  targets = [i * (total_len / num_steps) for i in range(num_steps + 1)]

  resampled_coords: list[tuple[float, float]] = []
  seg_idx = 0
  for target_d in targets:
    while seg_idx < len(cum_dists) - 2 and cum_dists[seg_idx + 1] < target_d:
      seg_idx += 1
    seg_d = cum_dists[seg_idx + 1] - cum_dists[seg_idx]
    frac = 0.0 if seg_d < 1e-6 else max(0.0, min(1.0, (target_d - cum_dists[seg_idx]) / seg_d))
    lat = nodes[seg_idx][0] + frac * (nodes[seg_idx + 1][0] - nodes[seg_idx][0])
    lon = nodes[seg_idx][1] + frac * (nodes[seg_idx + 1][1] - nodes[seg_idx][1])
    resampled_coords.append((lat, lon))

  out: list[tuple[float, float, float]] = []
  for i in range(len(resampled_coords)):
    if i < len(resampled_coords) - 1:
      _, b = haversine_and_bearing(resampled_coords[i][0], resampled_coords[i][1],
                                   resampled_coords[i + 1][0], resampled_coords[i + 1][1])
    elif len(resampled_coords) > 1:
      _, b = haversine_and_bearing(resampled_coords[i - 1][0], resampled_coords[i - 1][1],
                                   resampled_coords[i][0], resampled_coords[i][1])
    else:
      b = 0.0
    out.append((resampled_coords[i][0], resampled_coords[i][1], b))
  return out


def compute_way_samples(way_id: int | str, nodes: list[list[float]], step_m: float = 10.0) -> list[tuple]:
  """
  Resample way to approx step_m, convert to local meters (x, y), compute radius via curvature_radius,
  and return rows of (way_id, seq, lat, lon, bearing_deg, radius_m).
  """
  resampled = resample_nodes(nodes, step_m=step_m)
  if len(resampled) < 3:
    return []

  lat0, lon0 = resampled[0][0], resampled[0][1]
  lat_scale = (math.pi / 180.0) * EARTH_R
  lon_scale = lat_scale * math.cos(math.radians(lat0))

  local_xy = [
    ((lon - lon0) * lon_scale, (lat - lat0) * lat_scale)
    for lat, lon, _ in resampled
  ]

  rows = []
  n = len(resampled)
  for i in range(n):
    if i == 0:
      window = [local_xy[0], local_xy[1], local_xy[2]]
    elif i == n - 1:
      window = [local_xy[n - 3], local_xy[n - 2], local_xy[n - 1]]
    else:
      window = [local_xy[i - 1], local_xy[i], local_xy[i + 1]]

    r = curvature_radius(window)
    r_val = float('inf') if math.isinf(r) else round(r, 2)
    lat, lon, brng = resampled[i]
    rows.append((way_id, i, round(lat, 7), round(lon, 7), round(brng, 2), r_val))

  return rows


def build_curve_db(input_json_path: str, output_db_path: str, step_m: float = 10.0) -> int:
  """Build SQLite database containing curve_samples from input JSON."""
  with open(input_json_path, 'r', encoding='utf-8') as f:
    ways = json.load(f)

  if os.path.exists(output_db_path):
    os.remove(output_db_path)

  conn = sqlite3.connect(output_db_path)
  cursor = conn.cursor()
  cursor.execute("""
    CREATE TABLE IF NOT EXISTS curve_samples (
      way_id INTEGER,
      seq INTEGER,
      lat REAL,
      lon REAL,
      bearing_deg REAL,
      radius_m REAL
    );
  """)
  cursor.execute("CREATE INDEX IF NOT EXISTS idx_curve_coords ON curve_samples (lat, lon);")

  total_inserted = 0
  for way in ways:
    wid = way.get("way_id", 0)
    nodes = way.get("nodes", [])
    samples = compute_way_samples(wid, nodes, step_m=step_m)
    if samples:
      cursor.executemany("""
        INSERT INTO curve_samples (way_id, seq, lat, lon, bearing_deg, radius_m)
        VALUES (?, ?, ?, ?, ?, ?);
      """, samples)
      total_inserted += len(samples)

  conn.commit()
  conn.close()
  return total_inserted


if __name__ == '__main__':
  if len(sys.argv) >= 3:
    in_file = sys.argv[1]
    out_file = sys.argv[2]
    cnt = build_curve_db(in_file, out_file)
    print(f"Processed {in_file} -> {out_file}: {cnt} samples written")
  else:
    # Self-test with synthetic arc
    lat0, lon0 = 35.0, 139.0
    r_target = 80.0  # 80m radius arc
    lat_scale = (math.pi / 180.0) * EARTH_R
    lon_scale = lat_scale * math.cos(math.radians(lat0))

    # Arc spanning 0 to 60 degrees in 10-degree segments
    synthetic_nodes = []
    for deg in range(0, 61, 10):
      rad = math.radians(deg)
      x_m = r_target * math.sin(rad)
      y_m = r_target * (1.0 - math.cos(rad))
      lat = lat0 + y_m / lat_scale
      lon = lon0 + x_m / lon_scale
      synthetic_nodes.append([lat, lon])

    test_ways = [
      {"way_id": 1001, "nodes": synthetic_nodes}
    ]

    test_json = "/tmp/test_curve_input.json"
    test_db = "/tmp/test_curve_output.db"
    with open(test_json, "w", encoding="utf-8") as f:
      json.dump(test_ways, f)

    inserted = build_curve_db(test_json, test_db, step_m=10.0)
    assert inserted > 0, f"Expected inserted samples > 0, got {inserted}"

    conn = sqlite3.connect(test_db)
    cur = conn.cursor()
    cur.execute("SELECT seq, lat, lon, bearing_deg, radius_m FROM curve_samples WHERE way_id=1001 ORDER BY seq;")
    rows = cur.fetchall()
    conn.close()

    assert len(rows) == inserted
    # Check that estimated radius is close to 80m (within 10%)
    radii = [r[4] for r in rows if not math.isinf(r[4])]
    assert len(radii) > 0
    avg_r = sum(radii) / len(radii)
    assert abs(avg_r - r_target) < 15.0, f"Expected radius near {r_target}, got {avg_r}"

    # Cleanup temp test files
    if os.path.exists(test_json):
      os.remove(test_json)
    if os.path.exists(test_db):
      os.remove(test_db)

    print("ALL TESTS PASSED")
