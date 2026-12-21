"""Fail-closed OSM / map & kinematic context shadow detector for stop signs.

Reads ONLY already-available Sunnypilot/openpilot context messages (read-only):
- liveMapDataSP / osm_context (e.g., highway=stop nodes, distance ahead, heading)
- carState (vEgo, standstill, gearShifter, canValid, canTimeout)
- modelV2 (read-only lane/road-edge geometry; NEVER drives or modifies shouldStop)

Strict fail-closed rules:
- Missing, stale, NaN/Inf, invalid-CAN, reverse-gear, or contradictory vehicle state
  produces 0 cues and 0 exceptions.
- An OSM stop-sign observation is NEVER emitted without an explicit OSM highway=stop
  (or stop_sign) node evidence tag and positive ahead distance within [0, max_distance_m].
- Note: OSM highway=stop alone has map-alignment and direction ambiguity, so map-only
  cues without direction/heading confirmation are flagged as possible_false_positive.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from .schema import is_finite_number


@dataclass(frozen=True)
class ContextCue:
    kind: str  # "stopSign"
    confidence: float
    evidence_sources: tuple[str, ...]
    distance_m_proxy: float
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


def validate_car_state(car_state: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Validate carState dict fail-closed. Returns (clean_state, reject_reason)."""
    if car_state is None:
        return (None, None)  # absent carState is allowed for visual-only frames when explicitly missing
    if not isinstance(car_state, dict):
        return (None, "malformed_car_state")

    if car_state.get("valid") is False or car_state.get("alive") is False:
        return (None, "invalid_or_dead_car_state")
    if car_state.get("canValid") is False or car_state.get("canTimeout") is True:
        return (None, "invalid_or_timeout_can")

    v_ego = car_state.get("vEgo")
    if v_ego is None or not is_finite_number(v_ego):
        return (None, "missing_or_nonfinite_vEgo")
    v_ego_f = float(v_ego)
    if v_ego_f < -5.0 or v_ego_f > 80.0:
        return (None, "implausible_vEgo")

    standstill = car_state.get("standstill")
    if standstill is not None and not isinstance(standstill, bool):
        return (None, "malformed_standstill")
    # Contradiction check: claiming standstill=True while moving > 1.0 m/s
    if standstill is True and abs(v_ego_f) > 1.0:
        return (None, "contradictory_standstill_vs_vEgo")

    gear = car_state.get("gearShifter")
    if gear is not None and not isinstance(gear, str):
        return (None, "malformed_gearShifter")
    if isinstance(gear, str):
        g_low = gear.strip().lower()
        if g_low == "park" and abs(v_ego_f) > 0.5:
            return (None, "contradictory_park_vs_vEgo")
        if g_low == "reverse" and v_ego_f > 0.5:
            return (None, "contradictory_reverse_vs_positive_vEgo")

    return (
        {
            "vEgo": v_ego_f,
            "standstill": standstill,
            "gearShifter": gear.strip().lower() if isinstance(gear, str) else None,
        },
        None,
    )


def _extract_osm_stop_nodes(map_data: Any) -> list[dict[str, Any]] | None:
    """Extract upcoming OSM highway=stop nodes from liveMapDataSP / osm_context dict.

    Returns None if map_data is malformed/contradictory, or list of valid stop-node dicts.
    """
    if map_data is None:
        return []
    if not isinstance(map_data, dict):
        return None
    if map_data.get("valid") is False or map_data.get("alive") is False:
        return None
    if map_data.get("dataValid") is False:
        return None

    nodes: list[dict[str, Any]] = []
    # Pattern 1: explicit list of osmStopNodes / stopSigns / roadSigns
    for key in ("osmStopNodes", "stopSigns", "upcomingStopSigns"):
        raw_list = map_data.get(key)
        if raw_list is None:
            continue
        if not isinstance(raw_list, (list, tuple)):
            return None
        for item in raw_list:
            if not isinstance(item, dict):
                return None
            tag = str(item.get("highway") or item.get("tag") or item.get("type") or "").strip().lower()
            if tag not in ("stop", "highway=stop", "stop_sign", "stop_all"):
                continue
            dist = item.get("distance_m")
            if dist is None:
                dist = item.get("distanceAhead")
            if not is_finite_number(dist):
                return None
            nodes.append(
                {
                    "tag": tag,
                    "distance_m": float(dist),
                    "heading_diff_deg": item.get("heading_diff_deg"),
                    "direction_confirmed": item.get("direction_confirmed"),
                    "node_id": item.get("node_id"),
                }
            )

    # Pattern 2: flat fields on liveMapDataSP-like dict (e.g. nextStopSignDistance + highwayStop)
    if map_data.get("highwayStop") is True or str(map_data.get("osmHighwayTag", "")).lower() == "stop":
        dist = map_data.get("nextStopSignDistance")
        if dist is None:
            dist = map_data.get("stopDistanceM")
        if not is_finite_number(dist):
            return None
        nodes.append(
            {
                "tag": "highway=stop",
                "distance_m": float(dist),
                "heading_diff_deg": map_data.get("stopHeadingDiffDeg"),
                "direction_confirmed": map_data.get("stopDirectionConfirmed"),
                "node_id": map_data.get("stopNodeId"),
            }
        )

    return nodes


def detect_stop_sign_from_context(
    *,
    map_data: Any,
    car_state: Any,
    max_distance_m: float = 65.0,
) -> tuple[list[ContextCue], str | None]:
    """Detect upcoming OSM highway=stop context fail-closed.

    Returns (cues, reject_reason). Never raises.
    """
    try:
        clean_car, car_err = validate_car_state(car_state)
        if car_err is not None:
            return ([], car_err)

        nodes = _extract_osm_stop_nodes(map_data)
        if nodes is None:
            return ([], "malformed_or_invalid_map_data")
        if not nodes:
            return ([], None)

        # Require valid non-reverse carState to emit map-based upcoming stop cues
        if clean_car is None:
            return ([], "missing_car_state_for_osm_context")
        if clean_car["gearShifter"] in ("reverse", "park"):
            return ([], "non_forward_gear_for_osm_stop")

        cues: list[ContextCue] = []
        for node in nodes:
            dist = node["distance_m"]
            if dist < 0.0:
                return ([], "contradictory_negative_stop_distance")
            if dist > max_distance_m:
                continue

            heading_diff = node.get("heading_diff_deg")
            direction_confirmed = node.get("direction_confirmed")
            fp_reasons: list[str] = []

            if heading_diff is not None:
                if not is_finite_number(heading_diff):
                    return ([], "malformed_heading_diff")
                hd = abs(float(heading_diff))
                if hd > 180.0:
                    return ([], "contradictory_heading_diff_gt_180")
                if hd > 35.0:
                    continue  # stop node belongs to cross-street or opposite direction
            else:
                fp_reasons.append("osm_heading_unverified_possible_cross_street")

            if direction_confirmed is not None:
                if not isinstance(direction_confirmed, bool):
                    return ([], "malformed_direction_confirmed")
                if not direction_confirmed:
                    fp_reasons.append("osm_stop_direction_unconfirmed")
            elif "osm_heading_unverified_possible_cross_street" not in fp_reasons:
                fp_reasons.append("osm_stop_direction_unconfirmed")

            # Confidence increases smoothly as ego approaches within [0, max_distance_m],
            # capped conservatively because OSM alone lacks visual verification.
            proximity = 1.0 - (dist / max(1.0, max_distance_m))
            conf = 0.40 + 0.30 * proximity
            if not fp_reasons:
                conf += 0.10
            conf = max(0.35, min(0.80, conf))

            cues.append(
                ContextCue(
                    kind="stopSign",
                    confidence=conf,
                    evidence_sources=("osm:liveMapDataSP:highway=stop", "carState:vEgo"),
                    distance_m_proxy=dist,
                    possible_false_positive=bool(fp_reasons),
                    false_positive_reasons=tuple(fp_reasons),
                    details={
                        "osm_tag": node["tag"],
                        "node_id": node.get("node_id"),
                        "vEgo_mps": round(clean_car["vEgo"], 3),
                        "heading_diff_deg": heading_diff,
                    },
                )
            )

        cues.sort(key=lambda c: c.distance_m_proxy)
        return (cues[:1], None)
    except Exception:
        return ([], "context_detector_exception_fail_closed")
