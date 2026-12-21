"""Strict fail-closed schema for FP-ITEM12 stopped-lead shadow episodes.

Mandatory fields (Assignment §2-4):
- timestamp_ns (alert-would-have-fired / episode start timestamp)
- start_dRel, start_vLead, start_vEgo, start_vRel, start_modelProb (finite numbers)
- duration_s (finite >= 0.0)
- end_reason in {"lead_lost", "ego_stopped", "condition_cleared", "segment_end"}
- evidence_sources (non-empty tuple of canonical source names)
- audible_alert_emitted == False, control_intervention == False, accuracy_status == "UNVERIFIED"
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "fp-item12-stopped-lead-shadow-v1"
VALID_END_REASONS = frozenset({"lead_lost", "ego_stopped", "condition_cleared", "segment_end"})
VALID_VARIANTS = frozenset({"primary", "sensitivity_dRel_le_30m", "sensitivity_vEgo_ge_20kph"})


class EvidenceSourceError(ValueError):
    """Raised when an episode record violates mandatory evidence or safety invariants."""


def is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


@dataclass(frozen=True)
class StoppedLeadEpisode:
    timestamp_ns: int
    start_dRel: float
    start_vLead: float
    start_vEgo: float
    start_vRel: float
    start_modelProb: float
    duration_s: float
    end_reason: str
    evidence_sources: tuple[str, ...]
    variant: str = "primary"
    segment_id: str = ""
    ego_stopped_within_15s: bool | None = None
    kind: str = "stoppedLeadApproachShadow"
    schema_version: str = SCHEMA_VERSION
    accuracy_status: str = "UNVERIFIED"
    control_intervention: bool = False
    audible_alert_emitted: bool = False

    def __post_init__(self) -> None:
        if not is_strict_int(self.timestamp_ns) or self.timestamp_ns < 0:
            raise EvidenceSourceError("timestamp_ns must be non-negative int")
        for fname in ("start_dRel", "start_vLead", "start_vEgo", "start_vRel", "start_modelProb", "duration_s"):
            val = getattr(self, fname)
            if not is_finite_number(val):
                raise EvidenceSourceError(f"{fname} must be finite")
            object.__setattr__(self, fname, round(float(val), 4))
        if self.start_dRel < 0.0 or self.duration_s < 0.0:
            raise EvidenceSourceError("start_dRel and duration_s must be non-negative")
        if not (0.0 <= self.start_modelProb <= 1.0):
            raise EvidenceSourceError("start_modelProb must be in [0, 1]")
        if self.end_reason not in VALID_END_REASONS:
            raise EvidenceSourceError(f"end_reason must be in {sorted(VALID_END_REASONS)}")
        if self.variant not in VALID_VARIANTS:
            raise EvidenceSourceError(f"variant must be in {sorted(VALID_VARIANTS)}")
        if not isinstance(self.evidence_sources, (tuple, list)) or len(self.evidence_sources) == 0:
            raise EvidenceSourceError("evidence_sources must be non-empty")
        cleaned = []
        for s in self.evidence_sources:
            if not isinstance(s, str) or not s.strip():
                raise EvidenceSourceError("evidence_sources entries must be non-empty strings")
            st = s.strip()
            if st not in cleaned:
                cleaned.append(st)
        object.__setattr__(self, "evidence_sources", tuple(cleaned))
        if self.control_intervention is not False:
            raise EvidenceSourceError("control_intervention MUST remain False")
        if self.audible_alert_emitted is not False:
            raise EvidenceSourceError("audible_alert_emitted MUST remain False")
        if self.accuracy_status != "UNVERIFIED":
            raise EvidenceSourceError("accuracy_status MUST remain UNVERIFIED")
        if self.schema_version != SCHEMA_VERSION:
            raise EvidenceSourceError(f"schema_version must be {SCHEMA_VERSION}")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["timestamp_s"] = round(self.timestamp_ns / 1e9, 6)
        d["evidence_sources"] = list(self.evidence_sources)
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@dataclass
class LeadAlertCounters:
    frames_processed: int = 0
    episodes_emitted: int = 0
    rearms_by_lead_lost: int = 0
    rearms_by_standstill: int = 0
    dropped_missing_or_malformed: int = 0
    dropped_stale_or_nonmonotonic: int = 0
    dropped_contradictory: int = 0
    exceptions_caught: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def write_observations_jsonl(path: str | Path, records: Iterable[StoppedLeadEpisode]) -> int:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            if not isinstance(rec, StoppedLeadEpisode) or not rec.evidence_sources:
                raise EvidenceSourceError("Refusing to write unvalidated/sourceless episode")
            fh.write(rec.to_json() + "\n")
            n += 1
    return n
