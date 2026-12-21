"""Offline OSM oneway road reference loader and geometric point-to-way matcher.

Strictly offline: NEVER performs network requests.
Reads a versioned JSON reference file containing OSM ways with explicit `oneway`
attributes (`"yes"` or `"-1"`). Non-oneway roads (`"no"`, empty, unknown) are
excluded so bidirectional roads can NEVER trigger a wrong-way observation.

Geometry math uses local equirectangular projection (valid for short matching
distances <= 50 m) with exact spherical initial bearing in [0, 360).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any

from .schema import is_finite_number

EARTH_RADIUS_M = 6_371_000.0


def normalize_deg(deg: float) -> float:
    return float(deg) % 360.0


def angular_diff_deg(a_deg: float, b_deg: float) -> float:
    """Smallest undirected angular difference in [0.0, 180.0]."""
    d = (normalize_deg(a_deg) - normalize_deg(b_deg) + 180.0) % 360.0 - 180.0
    return abs(d)


def segment_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Forward azimuth from (lat1, lon1) to (lat2, lon2) in degrees [0, 360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return normalize_deg(math.degrees(math.atan2(y, x)))


def _point_to_segment_m(
    lat: float, lon: float, lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Distance in meters from (lat, lon) to geodesic segment [(lat1,lon1),(lat2,lon2)]."""
    ref_lat_rad = math.radians(lat)
    cos_lat = math.cos(ref_lat_rad)
    m_per_deg_lat = math.radians(1.0) * EARTH_RADIUS_M
    m_per_deg_lon = m_per_deg_lat * cos_lat

    x1 = (lon1 - lon) * m_per_deg_lon
    y1 = (lat1 - lat) * m_per_deg_lat
    x2 = (lon2 - lon) * m_per_deg_lon
    y2 = (lat2 - lat) * m_per_deg_lat

    dx = x2 - x1
    dy = y2 - y1
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-9:
        return math.hypot(x1, y1)
    t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / seg_len2))
    px = x1 + t * dx
    py = y1 + t * dy
    return math.hypot(px, py)


@dataclass(frozen=True)
class OnewaySegment:
    osm_way_id: str
    lat1: float
    lon1: float
    lat2: float
    lon2: float
    allowed_bearing_deg: float
    oneway_tag: str
    highway: str = ""
    name: str = ""


@dataclass(frozen=True)
class MatchResult:
    segment: OnewaySegment | None
    distance_m: float | None
    ambiguous: bool = False
    outside_coverage: bool = False


class OnewayReferenceIndex:
    """In-memory offline index of directed OSM oneway segments."""

    def __init__(
        self,
        segments: list[OnewaySegment],
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.segments = list(segments)
        self.metadata = dict(metadata or {})

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "OnewayReferenceIndex":
        if not isinstance(payload, dict):
            return cls([], metadata={"error": "invalid_reference_payload"})
        ways = payload.get("ways")
        if not isinstance(ways, list):
            return cls([], metadata=payload.get("metadata") or {})

        segs: list[OnewaySegment] = []
        for way in ways:
            if not isinstance(way, dict):
                continue
            way_id = str(way.get("osm_way_id") or way.get("id") or "").strip()
            if not way_id:
                continue
            oneway = str(way.get("oneway") or "").strip().lower()
            if oneway not in ("yes", "1", "true", "-1", "reverse"):
                continue  # ignore bidirectional or untagged ways
            coords = way.get("coords")
            if not isinstance(coords, list) or len(coords) < 2:
                continue
            pts: list[tuple[float, float]] = []
            valid_pts = True
            for pt in coords:
                if (
                    isinstance(pt, (list, tuple))
                    and len(pt) == 2
                    and is_finite_number(pt[0])
                    and is_finite_number(pt[1])
                ):
                    lat, lon = float(pt[0]), float(pt[1])
                    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                        pts.append((lat, lon))
                        continue
                valid_pts = False
                break
            if not valid_pts or len(pts) < 2:
                continue
            if oneway in ("-1", "reverse"):
                pts = list(reversed(pts))

            hw = str(way.get("highway") or "")
            name = str(way.get("name") or "")
            for i in range(len(pts) - 1):
                lat1, lon1 = pts[i]
                lat2, lon2 = pts[i + 1]
                if abs(lat2 - lat1) < 1e-9 and abs(lon2 - lon1) < 1e-9:
                    continue
                brg = segment_bearing_deg(lat1, lon1, lat2, lon2)
                segs.append(
                    OnewaySegment(
                        osm_way_id=way_id,
                        lat1=lat1,
                        lon1=lon1,
                        lat2=lat2,
                        lon2=lon2,
                        allowed_bearing_deg=brg,
                        oneway_tag=oneway,
                        highway=hw,
                        name=name,
                    )
                )
        return cls(segs, metadata=payload.get("metadata") or {})

    @classmethod
    def from_json_file(cls, path: str | Path) -> "OnewayReferenceIndex":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)

    def match(
        self,
        lat: float,
        lon: float,
        *,
        max_distance_m: float = 15.0,
        ambiguity_margin_m: float = 4.0,
        ambiguity_angle_deg: float = 30.0,
    ) -> MatchResult:
        """Find unique nearest oneway segment within max_distance_m. Fail-closed on ambiguity."""
        if not self.segments:
            return MatchResult(segment=None, distance_m=None, outside_coverage=True)
        if not (is_finite_number(lat) and is_finite_number(lon)):
            return MatchResult(segment=None, distance_m=None, outside_coverage=True)
        lat_f, lon_f = float(lat), float(lon)
        if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
            return MatchResult(segment=None, distance_m=None, outside_coverage=True)

        candidates: list[tuple[float, OnewaySegment]] = []
        for seg in self.segments:
            # Coarse bbox reject (~0.002 deg ~ 220m)
            if (
                lat_f < min(seg.lat1, seg.lat2) - 0.002
                or lat_f > max(seg.lat1, seg.lat2) + 0.002
                or lon_f < min(seg.lon1, seg.lon2) - 0.002
                or lon_f > max(seg.lon1, seg.lon2) + 0.002
            ):
                continue
            d = _point_to_segment_m(lat_f, lon_f, seg.lat1, seg.lon1, seg.lat2, seg.lon2)
            if d <= max_distance_m:
                candidates.append((d, seg))

        if not candidates:
            return MatchResult(segment=None, distance_m=None, outside_coverage=True)

        candidates.sort(key=lambda pair: pair[0])
        best_d, best_seg = candidates[0]

        # Fail-closed ambiguity check: if a DIFFERENT oneway way with conflicting direction
        # (e.g. parallel opposite carriageway or overpass/ramp) is almost as close, refuse to match.
        for d, seg in candidates[1:]:
            if d - best_d > ambiguity_margin_m:
                break
            if seg.osm_way_id != best_seg.osm_way_id:
                if angular_diff_deg(seg.allowed_bearing_deg, best_seg.allowed_bearing_deg) >= ambiguity_angle_deg:
                    return MatchResult(segment=None, distance_m=best_d, ambiguous=True)

        return MatchResult(segment=best_seg, distance_m=round(best_d, 3))
