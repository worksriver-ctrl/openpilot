"""Strict fail-closed schema for FP-ITEM11 lowSpeedCloseLeadProxy observations.

Mandatory fields (Assignment §2-3):
- timestamp_ns (non-negative int)
- kind == "lowSpeedCloseLeadProxy" (explicitly forbids "bicycle")
- slot in {"leadOne", "leadTwo"}
- dRel, vLead, vEgo, modelProb (finite numbers)
- radarTrackId (int or None when unavailable)
- evidence_sources (non-empty tuple of source identifiers)
- applied_thresholds (non-empty dict documenting exact thresholds applied)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "fp-item11-lowspeed-close-lead-proxy-v1"
VALID_SLOTS = frozenset({"leadOne", "leadTwo"})
FORBIDDEN_KIND_SUBSTRINGS = ("bicycle", "cyclist", "bike", "pedestrian", "vru")


class EvidenceSourceError(ValueError):
    """Raised when a proxy record violates mandatory evidence or naming invariants."""


def is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


@dataclass(frozen=True)
class ProxyEpisodeObservation:
    timestamp_ns: int
    slot: str
    dRel: float
    vLead: float
    vEgo: float
    modelProb: float
    radarTrackId: int | None
    evidence_sources: tuple[str, ...]
    applied_thresholds: dict[str, Any]
    duration_s: float
    start_vEgo: float
    min_vLead: float
    max_vLead: float
    min_dRel: float
    under_20m: bool = True
    under_10m: bool = False
    under_5m: bool = False
    duplicate_track_across_slots: bool = False
    segment_id: str = ""
    sample_count: int = 1
    end_reason: str = "condition_cleared"
    kind: str = "lowSpeedCloseLeadProxy"
    schema_version: str = SCHEMA_VERSION
    accuracy_status: str = "UNVERIFIED"
    control_intervention: bool = False

    def __post_init__(self) -> None:
        if not is_strict_int(self.timestamp_ns) or self.timestamp_ns < 0:
            raise EvidenceSourceError("timestamp_ns must be non-negative int")
        if not isinstance(self.kind, str) or self.kind != "lowSpeedCloseLeadProxy":
            raise EvidenceSourceError("kind MUST be strictly 'lowSpeedCloseLeadProxy'")
        if any(bad in self.kind.lower() for bad in FORBIDDEN_KIND_SUBSTRINGS):
            raise EvidenceSourceError("kind must not claim bicycle/VRU class")
        if self.slot not in VALID_SLOTS:
            raise EvidenceSourceError(f"slot must be in {sorted(VALID_SLOTS)}")
        for fname in ("dRel", "vLead", "vEgo", "modelProb", "duration_s", "start_vEgo", "min_vLead", "max_vLead", "min_dRel"):
            val = getattr(self, fname)
            if not is_finite_number(val):
                raise EvidenceSourceError(f"{fname} must be a finite number")
            object.__setattr__(self, fname, round(float(val), 4))
        if self.dRel < 0.0 or self.min_dRel < 0.0 or self.duration_s < 0.0:
            raise EvidenceSourceError("dRel/min_dRel/duration_s must be non-negative")
        if not (0.0 <= self.modelProb <= 1.0):
            raise EvidenceSourceError("modelProb must be in [0, 1]")
        if self.radarTrackId is not None and not is_strict_int(self.radarTrackId):
            raise EvidenceSourceError("radarTrackId must be int or None")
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
        if not isinstance(self.applied_thresholds, dict) or len(self.applied_thresholds) == 0:
            raise EvidenceSourceError("applied_thresholds must be a non-empty dict")
        if not isinstance(self.duplicate_track_across_slots, bool):
            raise EvidenceSourceError("duplicate_track_across_slots must be bool")
        if self.control_intervention is not False:
            raise EvidenceSourceError("control_intervention MUST remain False")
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
class ProxyCounters:
    frames_processed: int = 0
    raw_matching_samples_leadOne: int = 0
    raw_matching_samples_leadTwo: int = 0
    raw_episodes_leadOne: int = 0
    raw_episodes_leadTwo: int = 0
    sustained_episodes_leadOne: int = 0
    sustained_episodes_leadTwo: int = 0
    duplicate_track_frames: int = 0
    dropped_missing_or_malformed: int = 0
    dropped_stale_or_nonmonotonic: int = 0
    dropped_contradictory: int = 0
    exceptions_caught: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def write_observations_jsonl(path: str | Path, records: Iterable[ProxyEpisodeObservation]) -> int:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            if not isinstance(rec, ProxyEpisodeObservation) or not rec.evidence_sources:
                raise EvidenceSourceError("Refusing to write unvalidated/sourceless proxy observation")
            fh.write(rec.to_json() + "\n")
            n += 1
    return n
