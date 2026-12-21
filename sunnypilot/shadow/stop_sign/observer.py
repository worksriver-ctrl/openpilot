"""Fail-closed observation-only StopSignShadowObserver orchestrator.

Combines optional RGB camera visual cues (Japanese inverted-triangle stop sign and
horizontal white stop line) with read-only Sunnypilot context messages (carState,
modelV2, liveMapDataSP / OSM highway=stop).

Hard fail-closed guarantees:
- NEVER writes to control messages, carControl, longitudinal/lateral planner,
  Params, or ModelDataV2.Action.shouldStop.
- NEVER emits an observation without explicit evidence_sources.
- NEVER raises uncaught exceptions on missing, stale, non-monotonic, corrupt,
  or contradictory inputs — silently emits 0 observations and increments audit
  counters.
- Accuracy is explicitly marked UNVERIFIED (offline counts only).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .context_detector import detect_stop_sign_from_context, validate_car_state
from .schema import (
    EvidenceSourceError,
    ObservationRecord,
    ShadowCounters,
    is_strict_int,
)
from .visual_detectors import detect_stop_sign_visual, detect_stop_line_visual


@dataclass(frozen=True)
class ShadowConfig:
    """Configuration for StopSignShadowObserver."""

    max_frame_age_ns: int = 500_000_000  # 500 ms freshness ceiling
    min_visual_confirm_frames: int = 2   # require 2 consecutive visual frames to suppress flicker
    max_osm_distance_m: float = 65.0
    camera_name: str = "roadCameraState"


class StopSignShadowObserver:
    """Stateful, fail-closed observation-only stop-sign & stop-line shadow observer."""

    def __init__(self, config: ShadowConfig | None = None, *, segment_id: str = "") -> None:
        self.config = config or ShadowConfig()
        self.segment_id = segment_id if isinstance(segment_id, str) else ""
        self.counters = ShadowCounters()
        self._last_ts_ns: int | None = None
        self._visual_sign_streak: int = 0
        self._visual_line_streak: int = 0

    def reset_streaks(self) -> None:
        self._visual_sign_streak = 0
        self._visual_line_streak = 0

    def _safe_emit(
        self,
        *,
        timestamp_ns: int,
        kind: str,
        confidence: float,
        evidence_sources: tuple[str, ...],
        frame_index: int | None,
        possible_false_positive: bool = False,
        false_positive_reasons: tuple[str, ...] = (),
        bbox_norm: tuple[float, float, float, float] | None = None,
        distance_m_proxy: float | None = None,
        details: dict[str, Any] | None = None,
    ) -> ObservationRecord | None:
        try:
            rec = ObservationRecord(
                timestamp_ns=timestamp_ns,
                kind=kind,
                confidence=confidence,
                evidence_sources=evidence_sources,
                segment_id=self.segment_id,
                frame_index=frame_index,
                possible_false_positive=possible_false_positive,
                false_positive_reasons=false_positive_reasons,
                bbox_norm=bbox_norm,
                distance_m_proxy=distance_m_proxy,
                details=details or {},
            )
            self.counters.record_emission(rec)
            return rec
        except EvidenceSourceError:
            self.counters.records_without_evidence_blocked += 1
            return None
        except Exception:
            self.counters.exceptions_caught += 1
            return None

    def process_frame(self, packet: Any) -> list[ObservationRecord]:
        """Process one observation packet fail-closed. Always returns list[ObservationRecord], never raises."""
        self.counters.frames_processed += 1
        try:
            if not isinstance(packet, dict):
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            ts_ns = packet.get("timestamp_ns")
            if not is_strict_int(ts_ns) or ts_ns <= 0:
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            # Monotonic timestamp check (backward or duplicate timestamp -> stale/contradictory fail-closed)
            if self._last_ts_ns is not None and ts_ns <= self._last_ts_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streaks()
                return []

            # Optional explicit clock/freshness envelope check
            now_ns = packet.get("now_ns")
            if now_ns is not None:
                if not is_strict_int(now_ns) or now_ns < ts_ns:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streaks()
                    return []
                if (now_ns - ts_ns) > self.config.max_frame_age_ns:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streaks()
                    return []

            # Optional gap check: if gap between consecutive packets exceeds max_frame_age_ns, reset streaks
            if self._last_ts_ns is not None and (ts_ns - self._last_ts_ns) > self.config.max_frame_age_ns:
                self.reset_streaks()
            self._last_ts_ns = ts_ns

            # Stream-level validity flags (fail-closed)
            if packet.get("valid") is False or packet.get("alive") is False:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streaks()
                return []

            frame_index = packet.get("frame_index")
            if frame_index is not None and (not is_strict_int(frame_index) or frame_index < 0):
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            car_state = packet.get("carState")
            model_v2 = packet.get("modelV2")
            map_data = packet.get("liveMapDataSP")
            if map_data is None:
                map_data = packet.get("osm_context")
            camera_frame = packet.get("camera_frame")

            # Validate carState globally first so contradictory vehicle state fails the entire frame closed
            _, car_err = validate_car_state(car_state)
            if car_err is not None:
                self.counters.dropped_contradictory += 1
                self.reset_streaks()
                return []

            # Validate modelV2 validity flags if present (read-only; NEVER touches shouldStop)
            if model_v2 is not None:
                if not isinstance(model_v2, dict):
                    self.counters.dropped_missing_or_malformed += 1
                    self.reset_streaks()
                    return []
                if model_v2.get("valid") is False or model_v2.get("alive") is False:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streaks()
                    return []

            # If ALL perceptual/context sources are absent, emit 0 observations cleanly
            if camera_frame is None and map_data is None:
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            emitted: list[ObservationRecord] = []

            # 1. Context-based stop sign cues (OSM highway=stop + carState)
            ctx_cues, ctx_err = detect_stop_sign_from_context(
                map_data=map_data,
                car_state=car_state,
                max_distance_m=self.config.max_osm_distance_m,
            )
            if ctx_err is not None and map_data is not None:
                if "contradictory" in ctx_err or "malformed" in ctx_err or "invalid" in ctx_err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_missing_or_malformed += 1

            # 2. Visual stop sign & stop line cues (when RGB camera frame is available)
            vis_sign_cues = []
            vis_line_cues = []
            if camera_frame is not None:
                vis_sign_cues, sign_err = detect_stop_sign_visual(
                    camera_frame, camera_name=self.config.camera_name
                )
                if sign_err is not None:
                    self.counters.dropped_visual_quality += 1
                    self._visual_sign_streak = 0
                elif vis_sign_cues:
                    self._visual_sign_streak += 1
                else:
                    self._visual_sign_streak = 0

                vis_line_cues, line_err = detect_stop_line_visual(
                    camera_frame, model_v2=model_v2, camera_name=self.config.camera_name
                )
                if line_err is not None:
                    if "contradictory" in line_err:
                        self.counters.dropped_contradictory += 1
                    else:
                        self.counters.dropped_visual_quality += 1
                    self._visual_line_streak = 0
                elif vis_line_cues:
                    self._visual_line_streak += 1
                else:
                    self._visual_line_streak = 0
            else:
                self.reset_streaks()

            # Fuse stopSign cues: visual confirmed + OSM context boosts confidence and clears map-only FP note
            vis_sign_confirmed = (
                bool(vis_sign_cues)
                and self._visual_sign_streak >= max(1, self.config.min_visual_confirm_frames)
            )

            if vis_sign_confirmed and ctx_cues:
                vc = vis_sign_cues[0]
                cc = ctx_cues[0]
                fused_sources = tuple(dict.fromkeys(vc.evidence_sources + cc.evidence_sources))
                fused_conf = min(0.95, max(vc.confidence, cc.confidence) + 0.12)
                # Keep visual FP flags only (OSM cross-street ambiguity resolved by visual confirmation)
                rec = self._safe_emit(
                    timestamp_ns=ts_ns,
                    kind="stopSign",
                    confidence=fused_conf,
                    evidence_sources=fused_sources,
                    frame_index=frame_index,
                    possible_false_positive=vc.possible_false_positive,
                    false_positive_reasons=vc.false_positive_reasons,
                    bbox_norm=vc.bbox_norm,
                    distance_m_proxy=cc.distance_m_proxy,
                    details={
                        "fusion": "visual_plus_osm",
                        "visual": vc.details or {},
                        "osm": cc.details or {},
                        "visual_streak": self._visual_sign_streak,
                    },
                )
                if rec is not None:
                    emitted.append(rec)
            elif vis_sign_confirmed:
                vc = vis_sign_cues[0]
                rec = self._safe_emit(
                    timestamp_ns=ts_ns,
                    kind="stopSign",
                    confidence=vc.confidence,
                    evidence_sources=vc.evidence_sources,
                    frame_index=frame_index,
                    possible_false_positive=vc.possible_false_positive,
                    false_positive_reasons=vc.false_positive_reasons,
                    bbox_norm=vc.bbox_norm,
                    details={
                        "fusion": "visual_only",
                        "visual": vc.details or {},
                        "visual_streak": self._visual_sign_streak,
                    },
                )
                if rec is not None:
                    emitted.append(rec)
            elif ctx_cues:
                cc = ctx_cues[0]
                rec = self._safe_emit(
                    timestamp_ns=ts_ns,
                    kind="stopSign",
                    confidence=cc.confidence,
                    evidence_sources=cc.evidence_sources,
                    frame_index=frame_index,
                    possible_false_positive=cc.possible_false_positive,
                    false_positive_reasons=cc.false_positive_reasons,
                    distance_m_proxy=cc.distance_m_proxy,
                    details={
                        "fusion": "osm_context_only",
                        "osm": cc.details or {},
                    },
                )
                if rec is not None:
                    emitted.append(rec)

            # Emit confirmed visual stopLine cue
            if vis_line_cues and self._visual_line_streak >= max(1, self.config.min_visual_confirm_frames):
                lc = vis_line_cues[0]
                rec = self._safe_emit(
                    timestamp_ns=ts_ns,
                    kind="stopLine",
                    confidence=lc.confidence,
                    evidence_sources=lc.evidence_sources,
                    frame_index=frame_index,
                    possible_false_positive=lc.possible_false_positive,
                    false_positive_reasons=lc.false_positive_reasons,
                    bbox_norm=lc.bbox_norm,
                    details={
                        "fusion": "visual_only",
                        "visual": lc.details or {},
                        "visual_streak": self._visual_line_streak,
                    },
                )
                if rec is not None:
                    emitted.append(rec)

            return emitted
        except Exception:
            self.counters.exceptions_caught += 1
            self.reset_streaks()
            return []
