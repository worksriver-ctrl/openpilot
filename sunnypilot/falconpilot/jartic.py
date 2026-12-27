"""FalconPilot: JARTIC traffic-regulation data lookup (desk, log-only).

Data source: 交通規制情報 (JARTIC, https://www.jartic.or.jp/service/opendata/),
processed/extracted by tools/jartic_build.py. Attribution and processing
notice are required by the source terms; see JARTIC.md.

Compact files in /data/jartic/ (built off-device, copied to device):
  stop.bin    int32 lat_e7, lon_e7 pairs      (一時停止 points)
  signal.bin  same                            (信号機 points)
  noentry.bin same                            (車両進入禁止 points)
  oneway.bin  segment polylines, (0,0) separated; point order is the
              permitted travel direction       (一方通行/通行禁止)
  speed.bin   uint8 kph + uint16 npoints + int32 pairs per segment
                                              (最高速度 segments)

This module only answers spatial questions. It never brakes and never
warns by itself; callers decide, and control use needs Task judgment
plus onroad log validation first.
"""
from __future__ import annotations

import math
import os
import struct

DATA_DIR = "/data/jartic"
_CELL = 0.01  # ~1.1 km grid cells


def _dist_m(lat1, lon1, lat2, lon2):
  dy = (lat1 - lat2) * 111320.0
  dx = (lon1 - lon2) * 111320.0 * math.cos(math.radians(lat1))
  return math.hypot(dx, dy)


def _bearing_deg(lat1, lon1, lat2, lon2):
  dy = (lat2 - lat1) * 111320.0
  dx = (lon2 - lon1) * 111320.0 * math.cos(math.radians(lat1))
  return (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0


def _angle_diff(a, b):
  d = abs(a - b) % 360.0
  return min(d, 360.0 - d)


class _PointIndex:
  def __init__(self, path):
    self.grid = {}
    try:
      with open(path, "rb") as f:
        raw = f.read()
    except OSError:
      return
    for lat_e7, lon_e7 in struct.iter_unpack("<ii", raw[:len(raw) // 8 * 8]):
      lat, lon = lat_e7 / 1e7, lon_e7 / 1e7
      self.grid.setdefault((int(lat / _CELL), int(lon / _CELL)), []).append((lat, lon))

  def nearest_ahead(self, lat, lon, heading_deg, max_dist_m, max_angle_deg=45.0):
    try:
      lat, lon, heading_deg = float(lat), float(lon), float(heading_deg)
    except (TypeError, ValueError):
      return None
    if not all(v == v and abs(v) != float("inf") for v in (lat, lon, heading_deg)):
      return None
    """Closest point within max_dist_m and roughly ahead of heading."""
    best = None
    r = int(max_dist_m / 111320.0 / _CELL) + 1
    ci, cj = int(lat / _CELL), int(lon / _CELL)
    for i in range(ci - r, ci + r + 1):
      for j in range(cj - r, cj + r + 1):
        for plat, plon in self.grid.get((i, j), ()):
          d = _dist_m(lat, lon, plat, plon)
          if d > max_dist_m or d < 1.0:
            continue
          if _angle_diff(_bearing_deg(lat, lon, plat, plon), heading_deg) > max_angle_deg:
            continue
          if best is None or d < best[0]:
            best = (d, plat, plon)
    return best


class _SegmentIndex:
  """Polylines stored per grid cell by their vertices."""

  def __init__(self, path, with_speed=False):
    self.grid = {}
    self.with_speed = with_speed
    try:
      with open(path, "rb") as f:
        raw = f.read()
    except OSError:
      return
    segments = []
    if with_speed:
      off = 0
      while off + 3 <= len(raw):
        kph, n = struct.unpack_from("<BH", raw, off)
        off += 3
        if off + 8 * n > len(raw):
          break  # 破損データはそこで打ち切り、落ちない
        pts = [struct.unpack_from("<ii", raw, off + 8 * k) for k in range(n)]
        off += 8 * n
        segments.append((kph, [(a / 1e7, b / 1e7) for a, b in pts]))
    else:
      cur = []
      for lat_e7, lon_e7 in struct.iter_unpack("<ii", raw[:len(raw) // 8 * 8]):
        if lat_e7 == 0 and lon_e7 == 0:
          if len(cur) >= 2:
            segments.append((None, cur))
          cur = []
        else:
          cur.append((lat_e7 / 1e7, lon_e7 / 1e7))
    for seg in segments:
      cells = set()
      pts = seg[1]
      for (la1, lo1), (la2, lo2) in zip(pts, pts[1:]):
        steps = max(1, int(max(abs(la2 - la1), abs(lo2 - lo1)) / (_CELL / 2)) + 1)
        for k in range(steps + 1):
          lat = la1 + (la2 - la1) * k / steps
          lon = lo1 + (lo2 - lo1) * k / steps
          cells.add((int(lat / _CELL), int(lon / _CELL)))
      if len(pts) == 1:
        cells.add((int(pts[0][0] / _CELL), int(pts[0][1] / _CELL)))
      for cell in cells:
        self.grid.setdefault(cell, []).append(seg)

  def nearest_segment(self, lat, lon, max_dist_m=30.0):
    try:
      lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
      return None
    if not all(v == v and abs(v) != float("inf") for v in (lat, lon)):
      return None
    """(dist_m, direction_deg, value) of closest segment edge, or None.
    direction is the polyline order direction of that edge."""
    best = None
    ci, cj = int(lat / _CELL), int(lon / _CELL)
    seen = set()
    for i in (ci - 1, ci, ci + 1):
      for j in (cj - 1, cj, cj + 1):
        for seg in self.grid.get((i, j), ()):
          if id(seg) in seen:
            continue
          seen.add(id(seg))
          value, pts = seg
          for (alat, alon), (blat, blon) in zip(pts, pts[1:]):
            # distance from point to segment, local flat approximation
            kx = 111320.0 * math.cos(math.radians(lat))
            ax, ay = (alon - lon) * kx, (alat - lat) * 111320.0
            bx, by = (blon - lon) * kx, (blat - lat) * 111320.0
            dx, dy = bx - ax, by - ay
            length2 = dx * dx + dy * dy
            t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
            d = math.hypot(ax + t * dx, ay + t * dy)
            if d <= max_dist_m and (best is None or d < best[0]):
              best = (d, _bearing_deg(alat, alon, blat, blon), value)
    return best


class JarticData:
  def __init__(self, data_dir=DATA_DIR):
    self.stop = _PointIndex(os.path.join(data_dir, "stop.bin"))
    self.signal = _PointIndex(os.path.join(data_dir, "signal.bin"))
    self.noentry = _PointIndex(os.path.join(data_dir, "noentry.bin"))
    self.oneway = _SegmentIndex(os.path.join(data_dir, "oneway.bin"))
    self.speed = _SegmentIndex(os.path.join(data_dir, "speed.bin"), with_speed=True)

  @property
  def available(self):
    return bool(self.stop.grid or self.signal.grid or self.oneway.grid)

  def stop_ahead_m(self, lat, lon, heading_deg, max_dist_m=150.0):
    hit = self.stop.nearest_ahead(lat, lon, heading_deg, max_dist_m)
    return hit[0] if hit else None

  def signal_ahead_m(self, lat, lon, heading_deg, max_dist_m=200.0):
    hit = self.signal.nearest_ahead(lat, lon, heading_deg, max_dist_m)
    return hit[0] if hit else None

  def noentry_ahead_m(self, lat, lon, heading_deg, max_dist_m=80.0):
    hit = self.noentry.nearest_ahead(lat, lon, heading_deg, max_dist_m)
    return hit[0] if hit else None

  def wrong_way(self, lat, lon, heading_deg, max_dist_m=25.0):
    """True only when on a one-way segment travelling against its
    permitted direction. None when no segment is close enough."""
    if heading_deg != heading_deg or abs(heading_deg) == float("inf"):
      return None
    hit = self.oneway.nearest_segment(lat, lon, max_dist_m)
    if hit is None:
      return None
    return _angle_diff(hit[1], heading_deg) > 120.0

  def speed_limit_kph(self, lat, lon, heading_deg, max_dist_m=30.0):
    if heading_deg != heading_deg or abs(heading_deg) == float("inf"):
      return None
    hit = self.speed.nearest_segment(lat, lon, max_dist_m)
    if hit is None or _angle_diff(hit[1], heading_deg) > 60.0:
      return None
    return hit[2]
