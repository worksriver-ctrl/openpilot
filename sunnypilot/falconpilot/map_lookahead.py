from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any
import urllib.parse
import urllib.request

POI_PATH = Path(os.getenv("FALCONPILOT_POI_PATH", "/data/falconpilot_poi.json"))
OVERPASS_URLS = (
  "https://overpass-api.de/api/interpreter",
  "https://overpass.kumi.systems/api/interpreter",
  "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)

EARTH_R = 6371000.0
POI_MAX_AGE_S = 30 * 24 * 3600  # 古いPOIで減速準備しない
POI_SCHEMA = 1
CELL_DEG = 0.01  # ~1.1 km spatial bucket


@dataclass(frozen=True)
class LookaheadHit:
  kind: str          # "stop" | "traffic_signals"
  distance_m: float
  bearing_diff_deg: float
  ttc_s: float
  lat: float
  lon: float

  def to_dict(self) -> dict[str, Any]:
    return {
      "kind": self.kind,
      "distance_m": round(self.distance_m, 1),
      "bearing_diff_deg": round(self.bearing_diff_deg, 1),
      "ttc_s": round(self.ttc_s, 1),
      "lat": self.lat,
      "lon": self.lon,
    }


def _haversine_and_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
  """Return (distance_m, initial_bearing_deg in [0, 360))."""
  p1 = math.radians(lat1)
  p2 = math.radians(lat2)
  dp = math.radians(lat2 - lat1)
  dl = math.radians(lon2 - lon1)

  a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
  dist = 2.0 * EARTH_R * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))

  y = math.sin(dl) * math.cos(p2)
  x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
  brng = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
  return dist, brng


def _angle_diff_deg(a: float, b: float) -> float:
  d = (a - b + 180.0) % 360.0 - 180.0
  return abs(d)


def _cell_key(lat: float, lon: float) -> tuple[int, int]:
  return (int(math.floor(lat / CELL_DEG)), int(math.floor(lon / CELL_DEG)))


def fetch_osm_pois(lat: float, lon: float, radius_m: int = 20000, out_path: Path | None = None, should_save=None) -> dict[str, Any]:
  """Fetch highway=stop and highway=traffic_signals nodes around (lat, lon) via Overpass API."""
  radius_m = max(1000, min(int(radius_m), 50000))
  query = (
    f"[out:json][timeout:25];"
    f"(node[\"highway\"=\"stop\"](around:{radius_m},{lat:.6f},{lon:.6f});"
    f"node[\"highway\"=\"traffic_signals\"](around:{radius_m},{lat:.6f},{lon:.6f});"
    f"node[\"railway\"=\"level_crossing\"](around:{radius_m},{lat:.6f},{lon:.6f}););"
    f"out body;"
  )
  body = urllib.parse.urlencode({"data": query}).encode("utf-8")
  raw = None
  last_err: Exception | None = None
  for url in OVERPASS_URLS:
    try:
      req = urllib.request.Request(
        url,
        data=body,
        headers={"User-Agent": "Falconpilot/1.0 (+https://github.com/worksriver-ctrl/sunnypilot)"},
      )
      with urllib.request.urlopen(req, timeout=30) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
      break
    except Exception as e:
      last_err = e
      continue
  if raw is None:
    raise RuntimeError(f"all_overpass_mirrors_failed: {last_err}")

  stops: list[list[float]] = []
  signals: list[list[float]] = []
  rail_crossings: list[list[float]] = []
  for el in raw.get("elements", []):
    if el.get("type") != "node":
      continue
    elat = el.get("lat")
    elon = el.get("lon")
    tags = el.get("tags") or {}
    hw = tags.get("highway")
    rw = tags.get("railway")
    if elat is None or elon is None:
      continue
    if rw == "level_crossing":
      rail_crossings.append([round(float(elat), 6), round(float(elon), 6)])
    elif hw == "stop":
      stops.append([round(float(elat), 6), round(float(elon), 6)])
    elif hw == "traffic_signals":
      signals.append([round(float(elat), 6), round(float(elon), 6)])

  payload = {
    "schema": POI_SCHEMA,
    "fetched_at": int(time.time()),
    "center": {"lat": round(lat, 6), "lon": round(lon, 6)},
    "radius_m": radius_m,
    "stops": stops,
    "signals": signals,
    "rail_crossings": rail_crossings,
  }
  if should_save is not None and not should_save():
    raise RuntimeError("vehicle_is_onroad")  # TOCTOU: became onroad during fetch; do not save
  target = out_path or POI_PATH
  target.parent.mkdir(parents=True, exist_ok=True)
  fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".poi-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
      fh.write(json.dumps(payload, separators=(",", ":")))
    os.replace(tmp, target)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise
  return {
    "saved_to": str(target),
    "center": payload["center"],
    "radius_m": radius_m,
    "stop_count": len(stops),
    "signal_count": len(signals),
    "rail_crossing_count": len(rail_crossings),
  }


class MapPoiLookahead:
  """Spatial-indexed offline lookahead for Japanese OSM stop signs & traffic signals."""

  def __init__(self, path: Path | None = None):
    self._path = path or POI_PATH
    self._stat_key: tuple[int, int] | None = None
    self._grid: dict[tuple[int, int], list[tuple[str, float, float]]] = {}
    self.stop_count = 0
    self.signal_count = 0
    self.rail_crossing_count = 0
    self._center = None
    self._radius_m = None
    self._fetched_at = None
    self.reload_if_changed()

  def reload_if_changed(self) -> None:
    try:
      st = self._path.stat()
      key = (st.st_mtime_ns, st.st_size)
      if key == self._stat_key:
        return
      data = json.loads(self._path.read_text(encoding="utf-8"))
      grid: dict[tuple[int, int], list[tuple[str, float, float]]] = {}
      stops = data.get("stops") or []
      signals = data.get("signals") or []
      rail_crossings = data.get("rail_crossings") or []
      for lat, lon in stops:
        grid.setdefault(_cell_key(lat, lon), []).append(("stop", float(lat), float(lon)))
      for lat, lon in signals:
        grid.setdefault(_cell_key(lat, lon), []).append(("traffic_signals", float(lat), float(lon)))
      for lat, lon in rail_crossings:
        grid.setdefault(_cell_key(lat, lon), []).append(("rail_crossing", float(lat), float(lon)))
      center = data.get("center") if isinstance(data, dict) else None
      self._center = (float(center["lat"]), float(center["lon"])) \
        if isinstance(center, dict) and center.get("lat") is not None and center.get("lon") is not None else None
      radius = data.get("radius_m") if isinstance(data, dict) else None
      self._radius_m = float(radius) if isinstance(radius, (int, float)) and not isinstance(radius, bool) else None
      fetched = data.get("fetched_at") if isinstance(data, dict) else None
      self._fetched_at = float(fetched) if isinstance(fetched, (int, float)) and not isinstance(fetched, bool) else None
      self._grid = grid
      self.stop_count = len(stops)
      self.signal_count = len(signals)
      self.rail_crossing_count = len(rail_crossings)
      self._stat_key = key
    except FileNotFoundError:
      self._center = self._radius_m = self._fetched_at = None
      self._grid = {}
      self.stop_count = 0
      self.signal_count = 0
      self.rail_crossing_count = 0
      self._stat_key = None
    except Exception:
      pass

  def query_ahead(
    self,
    lat: float,
    lon: float,
    bearing_deg: float | None,
    v_ego: float,
    min_dist_m: float = 12.0,
    max_dist_m: float = 110.0,
    max_bearing_diff_deg: float = 35.0,
  ) -> LookaheadHit | None:
    """Return nearest stop/traffic_signals ahead along heading, or None."""
    if not self._grid or bearing_deg is None:
      return None
    # 鮮度・範囲判定: 取得時刻不明/30日超/未来時刻/取得範囲外では使わない
    if self._fetched_at is None or not math.isfinite(self._fetched_at):
      return None
    age_s = time.time() - self._fetched_at
    if age_s < -300 or age_s > POI_MAX_AGE_S:
      return None
    if self._center is None or self._radius_m is None or not math.isfinite(self._radius_m):
      return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
      return None
    center_dist, _ = _haversine_and_bearing(lat, lon, self._center[0], self._center[1])
    if center_dist > self._radius_m:
      return None

    cx, cy = _cell_key(lat, lon)
    best: LookaheadHit | None = None
    v_safe = max(v_ego, 1.0)

    for dx in (-1, 0, 1):
      for dy in (-1, 0, 1):
        for kind, plat, plon in self._grid.get((cx + dx, cy + dy), ()):
          dist, brng = _haversine_and_bearing(lat, lon, plat, plon)
          if not (min_dist_m <= dist <= max_dist_m):
            continue
          bdiff = _angle_diff_deg(bearing_deg, brng)
          if bdiff > max_bearing_diff_deg:
            continue
          if best is None or dist < best.distance_m:
            best = LookaheadHit(
              kind=kind,
              distance_m=dist,
              bearing_diff_deg=bdiff,
              ttc_s=dist / v_safe,
              lat=plat,
              lon=plon,
            )
    return best

  def summary(self) -> dict[str, Any]:
    self.reload_if_changed()
    return {
      "exists": self._path.exists(),
      "stop_count": self.stop_count,
      "signal_count": self.signal_count,
      "rail_crossing_count": self.rail_crossing_count,
      "fetched_at": self._fetched_at,
      "age_days": round((time.time() - self._fetched_at) / 86400, 1) if self._fetched_at else None,
      "center": {"lat": self._center[0], "lon": self._center[1]} if self._center else None,
      "radius_m": self._radius_m,
    }
