"""Observation-only record schema and fail-closed validation for FP-ITEM9-STOPSIGN-SHADOW.

Every emitted observation MUST contain:
- timestamp_ns (non-negative int)
- kind ("stopSign" or "stopLine")
- confidence (finite float strictly in (0.0, 1.0])
- evidence_sources (non-empty tuple of non-empty canonical source identifiers)

Any record missing source evidence or failing strict typing is rejected (fail-closed).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "fp-item9-stop-shadow-v1"
VALID_KINDS = frozenset({"stopSign", "stopLine"})


class EvidenceSourceError(ValueError):
    """Raised internally when an observation record fails mandatory evidence or schema rules."""


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_bbox(bbox: Any) -> tuple[float, float, float, float] | None:
    if bbox is None:
        return None
    if not isinstance(bbox, (tuple, list)) or len(bbox) != 4:
        raise EvidenceSourceError("bbox_norm must be None or a 4-tuple (x0, y0, x1, y1)")
    vals = []
    for v in bbox:
        if not is_finite_number(v):
            raise EvidenceSourceError("bbox_norm entries must be finite numbers")
        fv = float(v)
        if not (0.0 <= fv <= 1.0):
            raise EvidenceSourceError("bbox_norm entries must lie within [0.0, 1.0]")
        vals.append(round(fv, 4))
    x0, y0, x1, y1 = vals
    if x1 <= x0 or y1 <= y0:
        raise EvidenceSourceError("bbox_norm must satisfy x1 > x0 and y1 > y0")
    return (x0, y0, x1, y1)


@dataclass(frozen=True)
class ObservationRecord:
    """Immutable observation-only record for stopSign or stopLine cues."""

    timestamp_ns: int
    kind: str
    confidence: float
    evidence_sources: tuple[str, ...]
    segment_id: str = ""
    frame_index: int | None = None
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
    bbox_norm: tuple[float, float, float, float] | None = None
    distance_m_proxy: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    accuracy_status: str = "UNVERIFIED"
    control_intervention: bool = False

    def __post_init__(self) -> None:
        if not is_strict_int(self.timestamp_ns) or self.timestamp_ns < 0:
            raise EvidenceSourceError("timestamp_ns must be a non-negative integer")
        if not isinstance(self.kind, str) or self.kind not in VALID_KINDS:
            raise EvidenceSourceError(f"kind must be one of {sorted(VALID_KINDS)}")
        if not is_finite_number(self.confidence):
            raise EvidenceSourceError("confidence must be a finite float")
        conf = float(self.confidence)
        if not (0.0 < conf <= 1.0):
            raise EvidenceSourceError("confidence must be strictly in (0.0, 1.0]")
        object.__setattr__(self, "confidence", round(conf, 4))

        # Mandatory source attribution: observations without explicit evidence are forbidden.
        if not isinstance(self.evidence_sources, (tuple, list)) or len(self.evidence_sources) == 0:
            raise EvidenceSourceError("evidence_sources must be non-empty")
        cleaned_sources: list[str] = []
        for src in self.evidence_sources:
            if not isinstance(src, str) or not src.strip():
                raise EvidenceSourceError("every evidence_sources entry must be a non-empty string")
            s = src.strip()
            if s not in cleaned_sources:
                cleaned_sources.append(s)
        object.__setattr__(self, "evidence_sources", tuple(cleaned_sources))

        if not isinstance(self.segment_id, str):
            raise EvidenceSourceError("segment_id must be a string")
        if self.frame_index is not None and (not is_strict_int(self.frame_index) or self.frame_index < 0):
            raise EvidenceSourceError("frame_index must be None or a non-negative int")
        if not isinstance(self.possible_false_positive, bool):
            raise EvidenceSourceError("possible_false_positive must be a bool")

        if not isinstance(self.false_positive_reasons, (tuple, list)):
            raise EvidenceSourceError("false_positive_reasons must be a tuple/list of strings")
        fp_reasons: list[str] = []
        for r in self.false_positive_reasons:
            if not isinstance(r, str) or not r.strip():
                raise EvidenceSourceError("false_positive_reasons entries must be non-empty strings")
            fp_reasons.append(r.strip())
        object.__setattr__(self, "false_positive_reasons", tuple(fp_reasons))
        if fp_reasons and not self.possible_false_positive:
            object.__setattr__(self, "possible_false_positive", True)

        object.__setattr__(self, "bbox_norm", _validate_bbox(self.bbox_norm))

        if self.distance_m_proxy is not None:
            if not is_finite_number(self.distance_m_proxy) or float(self.distance_m_proxy) < 0.0:
                raise EvidenceSourceError("distance_m_proxy must be None or a finite non-negative number")
            object.__setattr__(self, "distance_m_proxy", round(float(self.distance_m_proxy), 3))

        if not isinstance(self.details, dict):
            raise EvidenceSourceError("details must be a dict")
        if self.control_intervention is not False:
            raise EvidenceSourceError("control_intervention MUST remain False (observation-only)")
        if self.accuracy_status != "UNVERIFIED":
            raise EvidenceSourceError("accuracy_status MUST remain UNVERIFIED")
        if self.schema_version != SCHEMA_VERSION:
            raise EvidenceSourceError(f"schema_version must be {SCHEMA_VERSION}")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["timestamp_s"] = round(self.timestamp_ns / 1e9, 6)
        d["evidence_sources"] = list(self.evidence_sources)
        d["false_positive_reasons"] = list(self.false_positive_reasons)
        if d["bbox_norm"] is not None:
            d["bbox_norm"] = list(d["bbox_norm"])
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@dataclass
class ShadowCounters:
    """Audit counters for fail-closed behavior and observation accounting."""

    frames_processed: int = 0
    observations_emitted: int = 0
    stop_sign_total: int = 0
    stop_sign_possible_fp: int = 0
    stop_line_total: int = 0
    stop_line_possible_fp: int = 0
    records_without_evidence_blocked: int = 0
    dropped_missing_or_malformed: int = 0
    dropped_stale_or_nonmonotonic: int = 0
    dropped_contradictory: int = 0
    dropped_visual_quality: int = 0
    exceptions_caught: int = 0

    def record_emission(self, rec: ObservationRecord) -> None:
        self.observations_emitted += 1
        if rec.kind == "stopSign":
            self.stop_sign_total += 1
            if rec.possible_false_positive:
                self.stop_sign_possible_fp += 1
        elif rec.kind == "stopLine":
            self.stop_line_total += 1
            if rec.possible_false_positive:
                self.stop_line_possible_fp += 1

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass
class SegmentReport:
    """Per-segment offline replay report (A1 / A5 accounting)."""

    segment_id: str
    completed: bool
    crashed: bool
    counters: dict[str, int]
    observations_without_evidence: int = 0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def write_observations_jsonl(path: str | Path, records: Iterable[ObservationRecord]) -> int:
    """Write validated ObservationRecord items to a JSONL file. Never touches control channels."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            if not isinstance(rec, ObservationRecord) or not rec.evidence_sources:
                raise EvidenceSourceError("Refusing to write unvalidated or sourceless observation")
            fh.write(rec.to_json() + "\n")
            count += 1
    return count
