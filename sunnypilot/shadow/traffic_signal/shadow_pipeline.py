"""Fail-closed observation-only TrafficSignalShadowPipeline orchestrator.

Combines a pluggable SignalDetectorBackend (default: ClassicalSignalDetector)
and visual stop-line detector with read-only Sunnypilot context validation
(carState, modelV2).

Hard fail-closed invariants:
- ZERO control intervention: never writes to carControl, planners, Params,
  or ModelDataV2.Action.shouldStop.
- Emits 0 observations and raises 0 uncaught exceptions on missing, corrupt,
  stale, non-monotonic, glare/blackout, or contradictory inputs.
- Enforces multi-frame temporal confirmation (default 2 consecutive consistent
  frames) to suppress single-frame LED PWM flicker or noise.
- Every emitted record carries explicit non-empty evidence_sources and
  accuracy_status="UNVERIFIED".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .detectors import (
    ClassicalSignalDetector,
    SignalDetectorBackend,
    detect_stop_line_visual,
)
from .schema import (
    EvidenceSourceError,
    ObservationRecord,
    ShadowCounters,
    is_finite_number,
    is_strict_int,
)


@dataclass(frozen=True)
class ShadowConfig:
    max_frame_age_ns: int = 500_000_000
    min_signal_confirm_frames: int = 2
    min_line_confirm_frames: int = 2
    camera_name: str = "roadCameraState"


def _validate_car_state(car_state: Any) -> str | None:
    """Validate optional carState fail-closed. Returns error string or None if valid/absent."""
    if car_state is None:
        return None
    if not isinstance(car_state, dict):
        return "malformed_car_state"
    if car_state.get("valid") is False or car_state.get("alive") is False:
        return "invalid_or_dead_car_state"
    if car_state.get("canValid") is False or car_state.get("canTimeout") is True:
        return "invalid_or_timeout_can"
    v_ego = car_state.get("vEgo")
    if v_ego is None or not is_finite_number(v_ego):
        return "missing_or_nonfinite_vEgo"
    v_f = float(v_ego)
    if v_f < -5.0 or v_f > 80.0:
        return "implausible_vEgo"
    standstill = car_state.get("standstill")
    if standstill is not None and not isinstance(standstill, bool):
        return "malformed_standstill"
    if standstill is True and abs(v_f) > 1.0:
        return "contradictory_standstill_vs_vEgo"
    gear = car_state.get("gearShifter")
    if gear is not None and not isinstance(gear, str):
        return "malformed_gearShifter"
    if isinstance(gear, str):
        g = gear.strip().lower()
        if g == "park" and abs(v_f) > 0.5:
            return "contradictory_park_vs_vEgo"
        if g == "reverse" and v_f > 0.5:
            return "contradictory_reverse_vs_positive_vEgo"
    return None


class TrafficSignalShadowPipeline:
    """Stateful, fail-closed observation-only traffic-signal & stop-line shadow observer."""

    def __init__(
        self,
        config: ShadowConfig | None = None,
        *,
        signal_backend: SignalDetectorBackend | None = None,
        segment_id: str = "",
    ) -> None:
        self.config = config or ShadowConfig()
        self.signal_backend: SignalDetectorBackend = signal_backend or ClassicalSignalDetector()
        self.segment_id = segment_id if isinstance(segment_id, str) else ""
        self.counters = ShadowCounters()
        self._last_ts_ns: int | None = None
        self._last_signal_color: str | None = None
        self._signal_streak: int = 0
        self._line_streak: int = 0

    def reset_streaks(self) -> None:
        self._last_signal_color = None
        self._signal_streak = 0
        self._line_streak = 0

    def _safe_emit(self, **kwargs: Any) -> ObservationRecord | None:
        try:
            rec = ObservationRecord(**kwargs)
            self.counters.record_emission(rec)
            return rec
        except EvidenceSourceError:
            self.counters.records_without_evidence_blocked += 1
            return None
        except Exception:
            self.counters.exceptions_caught += 1
            return None

    def process_frame(self, packet: Any) -> list[ObservationRecord]:
        """Process one observation packet fail-closed. Never raises."""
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

            if self._last_ts_ns is not None and ts_ns <= self._last_ts_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streaks()
                return []

            now_ns = packet.get("now_ns")
            if now_ns is not None:
                if not is_strict_int(now_ns) or now_ns < ts_ns or (now_ns - ts_ns) > self.config.max_frame_age_ns:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streaks()
                    return []

            if self._last_ts_ns is not None and (ts_ns - self._last_ts_ns) > self.config.max_frame_age_ns:
                self.reset_streaks()
            self._last_ts_ns = ts_ns

            if packet.get("valid") is False or packet.get("alive") is False:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self.reset_streaks()
                return []

            frame_index = packet.get("frame_index")
            if frame_index is not None and (not is_strict_int(frame_index) or frame_index < 0):
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            camera_name = packet.get("camera") or self.config.camera_name
            if not isinstance(camera_name, str) or not camera_name.strip():
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            car_err = _validate_car_state(packet.get("carState"))
            if car_err is not None:
                self.counters.dropped_contradictory += 1
                self.reset_streaks()
                return []

            model_v2 = packet.get("modelV2")
            if model_v2 is not None:
                if not isinstance(model_v2, dict):
                    self.counters.dropped_missing_or_malformed += 1
                    self.reset_streaks()
                    return []
                if model_v2.get("valid") is False or model_v2.get("alive") is False:
                    self.counters.dropped_stale_or_nonmonotonic += 1
                    self.reset_streaks()
                    return []

            camera_frame = packet.get("camera_frame")
            if camera_frame is None:
                self.counters.dropped_missing_or_malformed += 1
                self.reset_streaks()
                return []

            emitted: list[ObservationRecord] = []

            # 1. Traffic signal color & position detection
            sig_cues, sig_err = self.signal_backend.detect(camera_frame, camera_name=camera_name)
            if sig_err is not None:
                self.counters.dropped_visual_quality += 1
                self._last_signal_color = None
                self._signal_streak = 0
            elif sig_cues:
                primary = sig_cues[0]
                if primary.color == self._last_signal_color:
                    self._signal_streak += 1
                else:
                    self._last_signal_color = primary.color
                    self._signal_streak = 1

                if self._signal_streak >= max(1, self.config.min_signal_confirm_frames):
                    for cue in sig_cues:
                        details = dict(cue.details or {})
                        details["temporal_streak"] = self._signal_streak
                        rec = self._safe_emit(
                            timestamp_ns=ts_ns,
                            kind="trafficSignal",
                            color=cue.color,
                            orientation=cue.orientation,
                            arrow_candidate=cue.arrow_candidate,
                            confidence=cue.confidence,
                            evidence_sources=cue.evidence_sources,
                            bbox_norm=cue.bbox_norm,
                            camera=camera_name,
                            segment_id=self.segment_id,
                            frame_index=frame_index,
                            possible_false_positive=cue.possible_false_positive,
                            false_positive_reasons=cue.false_positive_reasons,
                            details=details,
                        )
                        if rec is not None:
                            emitted.append(rec)
            else:
                self._last_signal_color = None
                self._signal_streak = 0

            # 2. Stop line detection (only if frame passed signal quality or independently checked)
            line_cues, line_err = detect_stop_line_visual(
                camera_frame, model_v2=model_v2, camera_name=camera_name
            )
            if line_err is not None:
                if "contradictory" in line_err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_visual_quality += 1
                self._line_streak = 0
            elif line_cues:
                self._line_streak += 1
                if self._line_streak >= max(1, self.config.min_line_confirm_frames):
                    lc = line_cues[0]
                    details = dict(lc.details or {})
                    details["temporal_streak"] = self._line_streak
                    rec = self._safe_emit(
                        timestamp_ns=ts_ns,
                        kind="stopLine",
                        confidence=lc.confidence,
                        evidence_sources=lc.evidence_sources,
                        bbox_norm=lc.bbox_norm,
                        camera=camera_name,
                        segment_id=self.segment_id,
                        frame_index=frame_index,
                        possible_false_positive=lc.possible_false_positive,
                        false_positive_reasons=lc.false_positive_reasons,
                        details=details,
                    )
                    if rec is not None:
                        emitted.append(rec)
            else:
                self._line_streak = 0

            return emitted
        except Exception:
            self.counters.exceptions_caught += 1
            self.reset_streaks()
            return []
