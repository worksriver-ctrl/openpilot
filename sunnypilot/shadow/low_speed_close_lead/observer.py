"""Fail-closed LowSpeedCloseLeadProxyObserver (FP-ITEM11-BICYCLE-SHADOW).

Fixed thresholds (Assignment §2-1):
- status == True
- vLead < 4.17 m/s (15 km/h)
- dRel < 20.0 m (and non-negative)
- Sustained duration >= 0.5 s for emitted ProxyEpisodeObservation records.

Also tracks raw matching sample counts and raw episode counts (before the 0.5 s
duration filter) per slot so Buddy/Task can directly reconcile against Buddy's
baseline A2 counts (leadOne: 8,087 samples / 211 episodes; leadTwo: 5,663 / 99)
and see exact numeric delta attributable to duration filtering or gap rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .schema import (
    EvidenceSourceError,
    ProxyCounters,
    ProxyEpisodeObservation,
    is_finite_number,
    is_strict_int,
)


@dataclass(frozen=True)
class ProxyConfig:
    max_v_lead_mps: float = 4.17      # 15 km/h
    max_d_rel_m: float = 20.0
    min_duration_s: float = 0.5
    max_frame_gap_ns: int = 1_000_000_000  # 1.0 s gap breaks episode fail-closed

    def as_thresholds_dict(self) -> dict[str, Any]:
        return {
            "status_required": True,
            "vLead_lt_mps": self.max_v_lead_mps,
            "dRel_lt_m": self.max_d_rel_m,
            "min_duration_s": self.min_duration_s,
            "max_frame_gap_s": self.max_frame_gap_ns / 1e9,
        }


@dataclass
class _ActiveEpisode:
    slot: str
    start_ts_ns: int
    last_ts_ns: int
    start_dRel: float
    start_vLead: float
    start_vEgo: float
    start_modelProb: float
    radarTrackId: int | None
    min_vLead: float
    max_vLead: float
    min_dRel: float
    sample_count: int = 1
    duplicate_track_seen: bool = False
    has_model_v2_context: bool = False


def _validate_lead(lead: Any) -> tuple[dict[str, Any] | None, str | None]:
    if lead is None:
        return (None, None)
    if not isinstance(lead, dict):
        return (None, "malformed_lead")
    status = lead.get("status")
    if not isinstance(status, bool):
        return (None, "malformed_lead_status")
    if not status:
        return ({"status": False}, None)

    d_rel = lead.get("dRel")
    v_lead = lead.get("vLead")
    m_prob = lead.get("modelProb", 0.0)
    if not (is_finite_number(d_rel) and is_finite_number(v_lead) and is_finite_number(m_prob)):
        return (None, "contradictory_status_true_with_missing_or_nonfinite_numbers")
    d_f = float(d_rel)
    v_f = float(v_lead)
    p_f = float(m_prob)
    if d_f < 0.0 or d_f > 300.0 or abs(v_f) > 100.0 or not (0.0 <= p_f <= 1.0):
        return (None, "contradictory_implausible_lead_values")

    track_id = lead.get("radarTrackId")
    if track_id is not None and not is_strict_int(track_id):
        return (None, "malformed_radarTrackId")
    # In openpilot, negative trackId (e.g. -1) means vision-only / untracked radar
    if track_id is not None and track_id < 0:
        track_id = None

    return (
        {
            "status": True,
            "dRel": d_f,
            "vLead": v_f,
            "modelProb": p_f,
            "radarTrackId": track_id,
        },
        None,
    )


def _validate_car_v_ego(car_state: Any) -> tuple[float | None, str | None]:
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
    if car_state.get("standstill") is True and abs(vf) > 1.0:
        return (None, "contradictory_standstill_vs_vEgo")
    return (vf, None)


class LowSpeedCloseLeadProxyObserver:
    """Stateful, fail-closed observation-only low-speed close-lead proxy observer."""

    def __init__(self, config: ProxyConfig | None = None, *, segment_id: str = "") -> None:
        self.config = config or ProxyConfig()
        self.segment_id = segment_id if isinstance(segment_id, str) else ""
        self.counters = ProxyCounters()
        self._last_ts_ns: int | None = None
        self._active: dict[str, _ActiveEpisode | None] = {"leadOne": None, "leadTwo": None}

    def _close_slot(self, slot: str, end_reason: str) -> ProxyEpisodeObservation | None:
        ep = self._active.get(slot)
        if ep is None:
            return None
        self._active[slot] = None

        if slot == "leadOne":
            self.counters.raw_episodes_leadOne += 1
        else:
            self.counters.raw_episodes_leadTwo += 1

        dur_s = (ep.last_ts_ns - ep.start_ts_ns) / 1e9
        if dur_s < self.config.min_duration_s:
            return None

        sources = [f"radarState:{slot}", "carState:vEgo"]
        if ep.has_model_v2_context:
            sources.append("modelV2:leadsV3")
        try:
            rec = ProxyEpisodeObservation(
                timestamp_ns=ep.start_ts_ns,
                slot=slot,
                dRel=ep.start_dRel,
                vLead=ep.start_vLead,
                vEgo=ep.start_vEgo,
                modelProb=ep.start_modelProb,
                radarTrackId=ep.radarTrackId,
                evidence_sources=tuple(sources),
                applied_thresholds=self.config.as_thresholds_dict(),
                duration_s=dur_s,
                start_vEgo=ep.start_vEgo,
                min_vLead=ep.min_vLead,
                max_vLead=ep.max_vLead,
                min_dRel=ep.min_dRel,
                under_20m=ep.min_dRel < 20.0,
                under_10m=ep.min_dRel < 10.0,
                under_5m=ep.min_dRel < 5.0,
                duplicate_track_across_slots=ep.duplicate_track_seen,
                segment_id=self.segment_id,
                sample_count=ep.sample_count,
                end_reason=end_reason,
            )
            if slot == "leadOne":
                self.counters.sustained_episodes_leadOne += 1
            else:
                self.counters.sustained_episodes_leadTwo += 1
            return rec
        except EvidenceSourceError:
            return None

    def flush(self, end_reason: str = "segment_end") -> list[ProxyEpisodeObservation]:
        out: list[ProxyEpisodeObservation] = []
        for slot in ("leadOne", "leadTwo"):
            rec = self._close_slot(slot, end_reason)
            if rec is not None:
                out.append(rec)
        return out

    def process_frame(self, packet: Any) -> list[ProxyEpisodeObservation]:
        """Process one telemetry frame fail-closed. Emits finalized episodes cleanly; never raises."""
        self.counters.frames_processed += 1
        emitted: list[ProxyEpisodeObservation] = []
        try:
            if not isinstance(packet, dict):
                self.counters.dropped_missing_or_malformed += 1
                return self.flush("malformed_packet")

            ts_ns = packet.get("timestamp_ns")
            if not is_strict_int(ts_ns) or ts_ns <= 0:
                self.counters.dropped_missing_or_malformed += 1
                return self.flush("invalid_timestamp")

            if self._last_ts_ns is not None and ts_ns <= self._last_ts_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                return self.flush("nonmonotonic_timestamp")

            if self._last_ts_ns is not None and (ts_ns - self._last_ts_ns) > self.config.max_frame_gap_ns:
                emitted.extend(self.flush("stale_gap"))
            self._last_ts_ns = ts_ns

            if packet.get("valid") is False or packet.get("alive") is False:
                self.counters.dropped_stale_or_nonmonotonic += 1
                emitted.extend(self.flush("invalid_stream"))
                return emitted

            v_ego, car_err = _validate_car_v_ego(packet.get("carState"))
            if car_err is not None or v_ego is None:
                if car_err and "contradictory" in car_err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_missing_or_malformed += 1
                emitted.extend(self.flush("invalid_car_state"))
                return emitted

            rs = packet.get("radarState")
            if not isinstance(rs, dict) or rs.get("valid") is False or rs.get("alive") is False:
                self.counters.dropped_missing_or_malformed += 1
                emitted.extend(self.flush("invalid_radar_state"))
                return emitted

            mv2 = packet.get("modelV2")
            has_mv2 = isinstance(mv2, dict) and mv2.get("valid") is not False and isinstance(mv2.get("leadsV3"), list)

            l1, err1 = _validate_lead(rs.get("leadOne"))
            l2, err2 = _validate_lead(rs.get("leadTwo"))
            if err1 is not None or err2 is not None:
                self.counters.dropped_contradictory += 1
                emitted.extend(self.flush("contradictory_lead"))
                return emitted

            # Detect duplicate radarTrackId across leadOne & leadTwo in the same frame (§2-4)
            dup_track = False
            if (
                l1 is not None and l1.get("status") is True
                and l2 is not None and l2.get("status") is True
                and l1["radarTrackId"] is not None
                and l1["radarTrackId"] == l2["radarTrackId"]
            ):
                dup_track = True
                self.counters.duplicate_track_frames += 1

            for slot, lead in (("leadOne", l1), ("leadTwo", l2)):
                matches = (
                    lead is not None
                    and lead.get("status") is True
                    and lead["vLead"] < self.config.max_v_lead_mps
                    and lead["dRel"] < self.config.max_d_rel_m
                )
                if matches:
                    if slot == "leadOne":
                        self.counters.raw_matching_samples_leadOne += 1
                    else:
                        self.counters.raw_matching_samples_leadTwo += 1

                    ep = self._active[slot]
                    if ep is None:
                        self._active[slot] = _ActiveEpisode(
                            slot=slot,
                            start_ts_ns=ts_ns,
                            last_ts_ns=ts_ns,
                            start_dRel=lead["dRel"],
                            start_vLead=lead["vLead"],
                            start_vEgo=v_ego,
                            start_modelProb=lead["modelProb"],
                            radarTrackId=lead["radarTrackId"],
                            min_vLead=lead["vLead"],
                            max_vLead=lead["vLead"],
                            min_dRel=lead["dRel"],
                            sample_count=1,
                            duplicate_track_seen=dup_track,
                            has_model_v2_context=has_mv2,
                        )
                    else:
                        ep.last_ts_ns = ts_ns
                        ep.sample_count += 1
                        ep.min_vLead = min(ep.min_vLead, lead["vLead"])
                        ep.max_vLead = max(ep.max_vLead, lead["vLead"])
                        ep.min_dRel = min(ep.min_dRel, lead["dRel"])
                        if dup_track:
                            ep.duplicate_track_seen = True
                        if has_mv2:
                            ep.has_model_v2_context = True
                else:
                    rec = self._close_slot(slot, "condition_cleared")
                    if rec is not None:
                        emitted.append(rec)

            return emitted
        except Exception:
            self.counters.exceptions_caught += 1
            return emitted + self.flush("internal_exception_fail_closed")
