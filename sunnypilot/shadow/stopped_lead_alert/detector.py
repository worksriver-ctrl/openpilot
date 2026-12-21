"""Fail-closed state machine for FP-ITEM12-LEADALERT-SHADOW.

Primary definition (Assignment §2-2 — fixed verbatim):
- leadOne.status == True
- |vLead| <= 0.5 m/s
- 3.0 <= dRel <= 50.0 m
- vEgo >= 2.78 m/s (10 km/h)
- vRel <= -1.0 m/s
- Sustained >= 0.4 s (400 ms) -> starts 1 episode (records fire timestamp).
- Episode merge gap: 2.0 s (condition drop <= 2.0 s does not split an active episode
  if condition resumes before the gap expires).
- 1 approach = 1 firing: once an episode starts, the detector enters DISARMED/CONSUMED
  state for that approach. Re-arm is allowed ONLY after:
    (a) leadOne.status == False continuously for >= 1.0 s, OR
    (b) carState.standstill == True.

Sensitivity variants (A6):
- sensitivity_dRel_le_30m: max_d_rel_m = 30.0
- sensitivity_vEgo_ge_20kph: min_v_ego_mps = 5.5556 (20 km/h)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .schema import (
    EvidenceSourceError,
    LeadAlertCounters,
    StoppedLeadEpisode,
    is_finite_number,
    is_strict_int,
)


@dataclass(frozen=True)
class LeadAlertConfig:
    variant: str = "primary"
    max_abs_v_lead_mps: float = 0.5
    min_d_rel_m: float = 3.0
    max_d_rel_m: float = 50.0
    min_v_ego_mps: float = 2.78        # 10 km/h
    max_v_rel_mps: float = -1.0
    min_sustain_ns: int = 400_000_000      # 0.4 s
    merge_gap_ns: int = 2_000_000_000      # 2.0 s
    rearm_lead_lost_ns: int = 1_000_000_000  # 1.0 s
    max_frame_gap_ns: int = 1_500_000_000    # 1.5 s staleness ceiling


PRIMARY_CONFIG = LeadAlertConfig(variant="primary")
SENSITIVITY_DREL_30M_CONFIG = LeadAlertConfig(variant="sensitivity_dRel_le_30m", max_d_rel_m=30.0)
SENSITIVITY_VEGO_20KPH_CONFIG = LeadAlertConfig(variant="sensitivity_vEgo_ge_20kph", min_v_ego_mps=20.0 / 3.6)


@dataclass
class _OpenEpisode:
    fire_ts_ns: int
    last_cond_ts_ns: int
    start_dRel: float
    start_vLead: float
    start_vEgo: float
    start_vRel: float
    start_modelProb: float


def _validate_inputs(packet: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    cs = packet.get("carState")
    rs = packet.get("radarState")
    if not isinstance(cs, dict) or not isinstance(rs, dict):
        return (None, "missing_car_or_radar_state")
    if cs.get("valid") is False or cs.get("alive") is False or rs.get("valid") is False or rs.get("alive") is False:
        return (None, "invalid_or_dead_stream")
    if cs.get("canValid") is False or cs.get("canTimeout") is True:
        return (None, "invalid_or_timeout_can")

    v_ego = cs.get("vEgo")
    standstill = cs.get("standstill")
    if not is_finite_number(v_ego) or not isinstance(standstill, bool):
        return (None, "malformed_car_state_fields")
    v_ego_f = float(v_ego)
    if v_ego_f < -5.0 or v_ego_f > 80.0:
        return (None, "implausible_vEgo")
    if standstill is True and abs(v_ego_f) > 1.0:
        return (None, "contradictory_standstill_vs_vEgo")

    lead = rs.get("leadOne")
    if not isinstance(lead, dict):
        return (None, "missing_or_malformed_leadOne")
    status = lead.get("status")
    if not isinstance(status, bool):
        return (None, "malformed_leadOne_status")
    if not status:
        return ({"vEgo": v_ego_f, "standstill": standstill, "status": False}, None)

    d_rel = lead.get("dRel")
    v_lead = lead.get("vLead")
    v_rel = lead.get("vRel")
    m_prob = lead.get("modelProb", 0.0)
    if not (
        is_finite_number(d_rel)
        and is_finite_number(v_lead)
        and is_finite_number(v_rel)
        and is_finite_number(m_prob)
    ):
        return (None, "contradictory_status_true_with_missing_or_nonfinite_numbers")
    d_f, vl_f, vr_f, mp_f = float(d_rel), float(v_lead), float(v_rel), float(m_prob)
    if d_f < 0.0 or d_f > 300.0 or abs(vl_f) > 100.0 or abs(vr_f) > 120.0 or not (0.0 <= mp_f <= 1.0):
        return (None, "contradictory_implausible_leadOne_values")

    return (
        {
            "vEgo": v_ego_f,
            "standstill": standstill,
            "status": True,
            "dRel": d_f,
            "vLead": vl_f,
            "vRel": vr_f,
            "modelProb": mp_f,
        },
        None,
    )


class StoppedLeadShadowDetector:
    """Fail-closed state machine implementing FP-ITEM12 §2-2 (observation-only)."""

    def __init__(self, config: LeadAlertConfig | None = None, *, segment_id: str = "") -> None:
        self.config = config or PRIMARY_CONFIG
        self.segment_id = segment_id if isinstance(segment_id, str) else ""
        self.counters = LeadAlertCounters()
        self._last_ts_ns: int | None = None
        self._armed: bool = True
        self._cond_start_ns: int | None = None
        self._lead_lost_start_ns: int | None = None
        self._open_ep: _OpenEpisode | None = None

    @property
    def armed(self) -> bool:
        return self._armed

    def _matches_condition(self, data: dict[str, Any]) -> bool:
        if not data["status"]:
            return False
        c = self.config
        return (
            abs(data["vLead"]) <= c.max_abs_v_lead_mps
            and c.min_d_rel_m <= data["dRel"] <= c.max_d_rel_m
            and data["vEgo"] >= c.min_v_ego_mps
            and data["vRel"] <= c.max_v_rel_mps
        )

    def _finalize_episode(self, end_ts_ns: int, end_reason: str) -> StoppedLeadEpisode | None:
        ep = self._open_ep
        if ep is None:
            return None
        self._open_ep = None
        dur_s = max(0.0, (end_ts_ns - ep.fire_ts_ns) / 1e9)
        try:
            rec = StoppedLeadEpisode(
                timestamp_ns=ep.fire_ts_ns,
                start_dRel=ep.start_dRel,
                start_vLead=ep.start_vLead,
                start_vEgo=ep.start_vEgo,
                start_vRel=ep.start_vRel,
                start_modelProb=ep.start_modelProb,
                duration_s=dur_s,
                end_reason=end_reason,
                evidence_sources=("radarState:leadOne", "carState:vEgo", "carState:standstill"),
                variant=self.config.variant,
                segment_id=self.segment_id,
                ego_stopped_within_15s=(True if end_reason == "ego_stopped" and dur_s <= 15.0 else None),
            )
            self.counters.episodes_emitted += 1
            return rec
        except EvidenceSourceError:
            return None

    def flush(self, end_reason: str = "segment_end") -> list[StoppedLeadEpisode]:
        if self._open_ep is None:
            return []
        end_ts = self._last_ts_ns if self._last_ts_ns is not None else self._open_ep.last_cond_ts_ns
        rec = self._finalize_episode(end_ts, end_reason)
        return [rec] if rec is not None else []

    def process_frame(self, packet: Any) -> list[StoppedLeadEpisode]:
        """Process one telemetry packet fail-closed. Emits finalized episodes; never raises."""
        self.counters.frames_processed += 1
        emitted: list[StoppedLeadEpisode] = []
        try:
            if not isinstance(packet, dict):
                self.counters.dropped_missing_or_malformed += 1
                self._cond_start_ns = None
                return []

            ts_ns = packet.get("timestamp_ns")
            if not is_strict_int(ts_ns) or ts_ns <= 0:
                self.counters.dropped_missing_or_malformed += 1
                self._cond_start_ns = None
                return []

            if self._last_ts_ns is not None and ts_ns <= self._last_ts_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self._cond_start_ns = None
                return []

            # Staleness gap check (radarState/carState reception interval anomaly -> fail-closed)
            if self._last_ts_ns is not None and (ts_ns - self._last_ts_ns) > self.config.max_frame_gap_ns:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self._cond_start_ns = None
                self._lead_lost_start_ns = None
                if self._open_ep is not None and (ts_ns - self._open_ep.last_cond_ts_ns) > self.config.merge_gap_ns:
                    rec = self._finalize_episode(self._open_ep.last_cond_ts_ns, "condition_cleared")
                    if rec is not None:
                        emitted.append(rec)
                self._last_ts_ns = ts_ns
                return emitted
            self._last_ts_ns = ts_ns

            if packet.get("valid") is False or packet.get("alive") is False:
                self.counters.dropped_stale_or_nonmonotonic += 1
                self._cond_start_ns = None
                return emitted

            data, err = _validate_inputs(packet)
            if err is not None or data is None:
                if err and "contradictory" in err:
                    self.counters.dropped_contradictory += 1
                else:
                    self.counters.dropped_missing_or_malformed += 1
                self._cond_start_ns = None
                return emitted

            # Track continuous lead-lost duration for re-arming (>= 1.0 s)
            if not data["status"]:
                if self._lead_lost_start_ns is None:
                    self._lead_lost_start_ns = ts_ns
            else:
                self._lead_lost_start_ns = None

            cond_now = self._matches_condition(data)

            # Check open episode termination / merge gap
            if self._open_ep is not None:
                if cond_now:
                    self._open_ep.last_cond_ts_ns = ts_ns
                elif data["standstill"]:
                    rec = self._finalize_episode(ts_ns, "ego_stopped")
                    if rec is not None:
                        emitted.append(rec)
                elif not data["status"] and self._lead_lost_start_ns is not None and (ts_ns - self._lead_lost_start_ns) >= self.config.rearm_lead_lost_ns:
                    rec = self._finalize_episode(ts_ns, "lead_lost")
                    if rec is not None:
                        emitted.append(rec)
                elif (ts_ns - self._open_ep.last_cond_ts_ns) > self.config.merge_gap_ns:
                    rec = self._finalize_episode(self._open_ep.last_cond_ts_ns, "condition_cleared")
                    if rec is not None:
                        emitted.append(rec)

            # Re-arming rules when disarmed (1 approach = 1 firing):
            # Re-arm ONLY after leadOne.status == False for >= 1.0 s OR carState.standstill == True.
            if not self._armed and self._open_ep is None:
                if data["standstill"]:
                    self._armed = True
                    self.counters.rearms_by_standstill += 1
                    self._cond_start_ns = None
                elif (
                    not data["status"]
                    and self._lead_lost_start_ns is not None
                    and (ts_ns - self._lead_lost_start_ns) >= self.config.rearm_lead_lost_ns
                ):
                    self._armed = True
                    self.counters.rearms_by_lead_lost += 1
                    self._cond_start_ns = None

            # Evaluate new episode start when armed
            if self._armed and self._open_ep is None:
                if cond_now:
                    if self._cond_start_ns is None:
                        self._cond_start_ns = ts_ns
                    elif (ts_ns - self._cond_start_ns) >= self.config.min_sustain_ns:
                        self._open_ep = _OpenEpisode(
                            fire_ts_ns=ts_ns,
                            last_cond_ts_ns=ts_ns,
                            start_dRel=data["dRel"],
                            start_vLead=data["vLead"],
                            start_vEgo=data["vEgo"],
                            start_vRel=data["vRel"],
                            start_modelProb=data["modelProb"],
                        )
                        self._armed = False
                        self._cond_start_ns = None
                else:
                    self._cond_start_ns = None

            return emitted
        except Exception:
            self.counters.exceptions_caught += 1
            self._cond_start_ns = None
            return emitted
