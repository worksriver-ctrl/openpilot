"""Fail-closed WrongWayShadowObserver (FP-ITEM10-WRONGWAY-SHADOW).

Trigger rules (fixed per Assignment §2-3):
- Vehicle speed vEgo >= 3.0 m/s continuously for >= min_sustained_s (default 1.0 s)
  AND >= min_confirm_frames (default 2).
- Angular difference between vehicle travel bearing and matched OSM oneway road
  direction >= 150.0 degrees.
- Unique, unambiguous position match within max_match_distance_m (default 15.0 m)
  to a directed OSM oneway segment (explicit osm_way_id required).
- Reads ONLY liveLocationKalman, gpsLocationExternal, carState + offline reference.
- Zero control output, zero driver warning/sound, strict fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from .osm_reference import OnewayReferenceIndex, angular_diff_deg, normalize_deg
from .schema import (
    EvidenceSourceError,
    WrongWayCounters,
    WrongWayObservation,
    is_finite_number,
    is_strict_int,
)


@dataclass(frozen=True)
class WrongWayConfig:
    min_speed_mps: float = 3.0
    min_angle_diff_deg: float = 150.0
    min_sustained_s: float = 1.0
    min_confirm_frames: int = 2
    max_frame_age_ns: int = 1_000_000_000  # 1.0 s
    max_match_distance_m: float = 15.0
    ambiguity_margin_m: float = 4.0
    max_bearing_disagreement_deg: float = 45.0


def _extract_speed_and_validate_car(car_state: Any) -> tuple[float | None, str | None]:
    if not isinstance(car_state, dict):
        return (None, "missing_or_malformed_car_state")
    if car_state.get("valid") is False or car_state.get("alive") is False:
        return (None, "invalid_or_dead_car_state")
    if car_state.get("canValid") is False or car_state.get("canTimeout") is True:
        return (None, "invalid_or_timeout_can")
    v = car_state.get("vEgo")
    if not is_finite_number(v):
        return (None, "missing_or_nonfinite_vEgo")
    vf = float(v)
    if vf < -5.0 or vf > 80.0:
        return (None, "implausible_vEgo")
    standstill = car_state.get("standstill")
    if standstill is not None and not isinstance(standstill, bool):
        return (None, "malformed_standstill")
    if standstill is True and abs(vf) > 1.0:
        return (None, "contradictory_standstill_vs_vEgo")
    gear = car_state.get("gearShifter")
    if isinstance(gear, str) and gear.strip().lower() in ("park", "reverse") and vf > 0.5:
        return (None, "contradictory_gear_vs_positive_vEgo")
    return (vf, None)


def _extract_pose_and_bearing(
    kalman: Any,
    gps: Any,
    *,
    max_disagreement_deg: float = 45.0,
) -> tuple[tuple[float, float, float, tuple[str, ...]] | None, str | None]:
    """Extract (lat, lon, bearing_deg, evidence_sources) from liveLocationKalman and/or gpsLocationExternal.

    Returns (None, reason) on missing, invalid, or contradictory pose/bearing.
    """
    lat = lon = None
    k_bearing = None
    g_bearing = None
    sources: list[str] = []

    if kalman is not None:
        if not isinstance(kalman, dict):
            return (None, "malformed_liveLocationKalman")
        if kalman.get("valid") is False or kalman.get("alive") is False:
            return (None, "invalid_liveLocationKalman")
        status = str(kalman.get("status") or "valid").strip().lower()
        if status not in ("valid", "uninitialized", ""):
            return (None, "bad_kalman_status")
        if kalman.get("gpsOK") is True and status == "valid":
            pos = kalman.get("positionGeodetic")
            if isinstance(pos, dict) and isinstance(pos.get("value"), (list, tuple)) and len(pos["value"]) >= 2:
                if is_finite_number(pos["value"][0]) and is_finite_number(pos["value"][1]):
                    lat, lon = float(pos["value"][0]), float(pos["value"][1])
                    sources.append("liveLocationKalman:positionGeodetic")
            vel_ned = kalman.get("velocityNED")
            if isinstance(vel_ned, dict) and isinstance(vel_ned.get("value"), (list, tuple)) and len(vel_ned["value"]) >= 2:
                vn, ve = vel_ned["value"][0], vel_ned["value"][1]
                if is_finite_number(vn) and is_finite_number(ve) and math.hypot(float(vn), float(ve)) >= 2.0:
                    k_bearing = normalize_deg(math.degrees(math.atan2(float(ve), float(vn))))
                    sources.append("liveLocationKalman:velocityNED")
            if k_bearing is None:
                ori = kalman.get("calibratedOrientationNED")
                if isinstance(ori, dict) and isinstance(ori.get("value"), (list, tuple)) and len(ori["value"]) >= 3:
                    yaw_rad = ori["value"][2]
                    if is_finite_number(yaw_rad):
                        k_bearing = normalize_deg(math.degrees(float(yaw_rad)))
                        sources.append("liveLocationKalman:calibratedOrientationNED")

    if gps is not None:
        if not isinstance(gps, dict):
            return (None, "malformed_gpsLocationExternal")
        if gps.get("valid") is False or gps.get("alive") is False:
            return (None, "invalid_gpsLocationExternal")
        if gps.get("hasFix") is True:
            if lat is None and is_finite_number(gps.get("latitude")) and is_finite_number(gps.get("longitude")):
                lat, lon = float(gps["latitude"]), float(gps["longitude"])
                sources.append("gpsLocationExternal:latLon")
            bd = gps.get("bearingDeg")
            if is_finite_number(bd):
                g_bearing = normalize_deg(float(bd))
                sources.append("gpsLocationExternal:bearingDeg")

    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return (None, "missing_valid_position")

    if k_bearing is not None and g_bearing is not None:
        if angular_diff_deg(k_bearing, g_bearing) > max_disagreement_deg:
            return (None, "contradictory_kalman_vs_gps_bearing")
        bearing = k_bearing
    elif k_bearing is not None:
        bearing = k_bearing
    elif g_bearing is not None:
        bearing = g_bearing
    else:
        return (None, "missing_valid_bearing")

    return ((lat, lon, bearing, tuple(sources)), None)


class WrongWayShadowObserver:
    """Stateful, fail-closed observation-only wrong-way shadow checker."""

    def __init__(
        self,
        reference: OnewayReferenceIndex,
        config: WrongWayConfig | None = None,
        *,
        segment_id: str = "",
    ) -> None:
        self.reference = reference
        self.config = config or WrongWayConfig()
        self.segment_id = segment_id if isinstance(segment_id, str) else ""
        self.counters = WrongWayCounters()
        self._last_ts_ns: int | None = None
        self._active_way_id: str | None = None
        self._streak_start_ns: int | None = None
        self._streak_frames: int = 0

    def reset_streak(self) -> None:
        self._active_way_id = None
        self._streak_start_ns = None
        self._streak_frames = 0

    def process_frame(self, packet: Any) -> list[WrongWayObservation]:
        """Process one telemetry packet fail-closed. Always returns list, never raises."""
        self.counters.frames_processed += 1
        try:
            if not isinstance(packet, dict):
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streak()
                return []

            ts_ns = packet.get("timestamp_ns")
            if not is_strict_int(ts_ns) or ts_ns <= 0:
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streak()
                return []

            if self._last_ts_ns is not None and ts_ns <= self._last_ts_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streak()
                return []

            now_ns = packet.get("now_ns")
            if now_ns is not None:
                if not is_strict_int(now_ns) or now_ns < ts_ns or (now_ns - ts_ns) > self.config.max_frame_age_ns:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streak()
                    return []

            if self._last_ts_ns is not None and (ts_ns - self._last_ts_ns) > self.config.max_frame_age_ns:
                self.reset_streak()
            self._last_ts_ns = ts_ns

            if packet.get("valid") is False or packet.get("alive") is False:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streak()
                return []

            frame_index = packet.get("frame_index")
            if frame_index is not None and (not is_strict_int(frame_index) or frame_index < 0):
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streak()
                return []

            speed_mps, car_err = _extract_speed_and_validate_car(packet.get("carState"))
            if car_err is not None or speed_mps is None:
                if car_err and "contradictory" in car_err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_missing_or_malformed += 1
                self.reset_streak()
                return []

            if speed_mps < self.config.min_speed_mps:
                self.counters.dropped_below_speed_threshold += 1
                self.reset_streak()
                return []

            pose, pose_err = _extract_pose_and_bearing(
                packet.get("liveLocationKalman"),
                packet.get("gpsLocationExternal"),
                max_disagreement_deg=self.config.max_bearing_disagreement_deg,
            )
            if pose_err is not None or pose is None:
                if pose_err and "contradictory" in pose_err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_missing_or_malformed += 1
                self.reset_streak()
                return []

            self.counters.frames_with_valid_pose += 1
            lat, lon, veh_bearing, pose_sources = pose

            match = self.reference.match(
                lat,
                lon,
                max_distance_m=self.config.max_match_distance_m,
                ambiguity_margin_m=self.config.ambiguity_margin_m,
            )
            if match.ambiguous:
                self.counters.frames_ambiguous_match += 1
                self.reset_streak()
                return []
            if match.outside_coverage or match.segment is None:
                self.counters.frames_outside_reference += 1
                self.reset_streak()
                return []

            self.counters.frames_matched_to_reference += 1
            seg = match.segment
            angle_diff = angular_diff_deg(veh_bearing, seg.allowed_bearing_deg)
            if angle_diff < self.config.min_angle_diff_deg:
                self.reset_streak()
                return []

            if self._active_way_id != seg.osm_way_id:
                self._active_way_id = seg.osm_way_id
                self._streak_start_ns = ts_ns
                self._streak_frames = 1
            else:
                self._streak_frames += 1

            sustained_s = (ts_ns - (self._streak_start_ns or ts_ns)) / 1e9
            if self._streak_frames < self.config.min_confirm_frames or sustained_s < self.config.min_sustained_s:
                return []

            sources = pose_sources + ("carState:vEgo", "osm_offline_reference:oneway")
            try:
                rec = WrongWayObservation(
                    timestamp_ns=ts_ns,
                    angle_diff_deg=angle_diff,
                    speed_mps=speed_mps,
                    evidence_sources=sources,
                    osm_way_id=seg.osm_way_id,
                    segment_id=self.segment_id,
                    frame_index=frame_index,
                    vehicle_bearing_deg=round(veh_bearing, 3),
                    road_bearing_deg=round(seg.allowed_bearing_deg, 3),
                    match_distance_m=match.distance_m,
                    sustained_s=round(sustained_s, 3),
                    details={
                        "oneway_tag": seg.oneway_tag,
                        "highway": seg.highway,
                        "road_name": seg.name,
                        "confirm_frames": self._streak_frames,
                    },
                )
            except EvidenceSourceError:
                self.counters.records_blocked_missing_evidence += 1
                return []

            self.counters.observations_emitted += 1
            return [rec]
        except Exception:
            self.counters.exceptions_caught += 1
            self.reset_streak()
            return []
