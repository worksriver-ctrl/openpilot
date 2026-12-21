"""Strict fail-closed schema for FP-TRAFFIC-SIGNAL-SHADOW observation-only records.

Mandatory fields on every emitted record:
- timestamp_ns (non-negative int)
- kind ("trafficSignal" or "stopLine")
- confidence (finite float strictly in (0.0, 1.0])
- evidence_sources (non-empty tuple of canonical source strings)
- bbox_norm (4-tuple (x0, y0, x1, y1) within [0, 1], x1 > x0, y1 > y0)
- For kind == "trafficSignal": color in {"red", "yellow", "green", "unknown"}
- control_intervention == False (invariant)
- accuracy_status == "UNVERIFIED" (invariant)
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "fp-traffic-signal-shadow-v1"
VALID_KINDS = frozenset({"trafficSignal", "stopLine"})
VALID_COLORS = frozenset({"red", "yellow", "green", "unknown"})
VALID_ORIENTATIONS = frozenset({"horizontal", "vertical", "unknown"})


class EvidenceSourceError(ValueError):
    """Raised internally when a record violates mandatory source or schema invariants."""


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def validate_bbox(bbox: Any) -> tuple[float, float, float, float]:
    if not isinstance(bbox, (tuple, list)) or len(bbox) != 4:
        raise EvidenceSourceError("bbox_norm must be a 4-tuple (x0, y0, x1, y1)")
    vals: list[float] = []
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


def position_zone_from_bbox(bbox: tuple[float, float, float, float]) -> str:
    cx = 0.5 * (bbox[0] + bbox[2])
    cy = 0.5 * (bbox[1] + bbox[3])
    h_zone = "left" if cx < 0.36 else ("right" if cx > 0.64 else "center")
    v_zone = "upper" if cy < 0.38 else ("mid" if cy < 0.66 else "lower")
    return f"{v_zone}_{h_zone}"


@dataclass(frozen=True)
class ObservationRecord:
    """Immutable observation-only record for trafficSignal or stopLine detections."""

    timestamp_ns: int
    kind: str
    confidence: float
    evidence_sources: tuple[str, ...]
    bbox_norm: tuple[float, float, float, float]
    color: str | None = None
    orientation: str | None = None
    arrow_candidate: bool = False
    camera: str = "roadCameraState"
    segment_id: str = ""
    frame_index: int | None = None
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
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
            raise EvidenceSourceError("confidence must be a finite number")
        conf = float(self.confidence)
        if not (0.0 < conf <= 1.0):
            raise EvidenceSourceError("confidence must lie strictly in (0.0, 1.0]")
        object.__setattr__(self, "confidence", round(conf, 4))

        if not isinstance(self.evidence_sources, (tuple, list)) or len(self.evidence_sources) == 0:
            raise EvidenceSourceError("evidence_sources must be non-empty")
        cleaned: list[str] = []
        for s in self.evidence_sources:
            if not isinstance(s, str) or not s.strip():
                raise EvidenceSourceError("every evidence_sources entry must be a non-empty string")
            st = s.strip()
            if st not in cleaned:
                cleaned.append(st)
        object.__setattr__(self, "evidence_sources", tuple(cleaned))

        bbox = validate_bbox(self.bbox_norm)
        object.__setattr__(self, "bbox_norm", bbox)

        if self.kind == "trafficSignal":
            if not isinstance(self.color, str) or self.color not in VALID_COLORS:
                raise EvidenceSourceError(f"trafficSignal color must be in {sorted(VALID_COLORS)}")
            orient = self.orientation if self.orientation is not None else "unknown"
            if not isinstance(orient, str) or orient not in VALID_ORIENTATIONS:
                raise EvidenceSourceError(f"orientation must be in {sorted(VALID_ORIENTATIONS)}")
            object.__setattr__(self, "orientation", orient)
        else:
            if self.color is not None:
                raise EvidenceSourceError("stopLine must have color=None")
            if self.orientation is not None:
                raise EvidenceSourceError("stopLine must have orientation=None")
            if self.arrow_candidate is not False:
                raise EvidenceSourceError("stopLine must have arrow_candidate=False")

        if not isinstance(self.arrow_candidate, bool):
            raise EvidenceSourceError("arrow_candidate must be a bool")
        if not isinstance(self.camera, str) or not self.camera.strip():
            raise EvidenceSourceError("camera must be a non-empty string")
        if not isinstance(self.segment_id, str):
            raise EvidenceSourceError("segment_id must be a string")
        if self.frame_index is not None and (not is_strict_int(self.frame_index) or self.frame_index < 0):
            raise EvidenceSourceError("frame_index must be None or a non-negative int")
        if not isinstance(self.possible_false_positive, bool):
            raise EvidenceSourceError("possible_false_positive must be a bool")

        if not isinstance(self.false_positive_reasons, (tuple, list)):
            raise EvidenceSourceError("false_positive_reasons must be a tuple/list")
        fp_clean: list[str] = []
        for r in self.false_positive_reasons:
            if not isinstance(r, str) or not r.strip():
                raise EvidenceSourceError("false_positive_reasons entries must be non-empty strings")
            fp_clean.append(r.strip())
        object.__setattr__(self, "false_positive_reasons", tuple(fp_clean))
        if fp_clean and not self.possible_false_positive:
            object.__setattr__(self, "possible_false_positive", True)

        if not isinstance(self.details, dict):
            raise EvidenceSourceError("details must be a dict")
        if self.control_intervention is not False:
            raise EvidenceSourceError("control_intervention MUST remain False")
        if self.accuracy_status != "UNVERIFIED":
            raise EvidenceSourceError("accuracy_status MUST remain UNVERIFIED")
        if self.schema_version != SCHEMA_VERSION:
            raise EvidenceSourceError(f"schema_version must be {SCHEMA_VERSION}")

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["timestamp_s"] = round(self.timestamp_ns / 1e9, 6)
        d["position_zone"] = position_zone_from_bbox(self.bbox_norm)
        d["bbox_norm"] = list(self.bbox_norm)
        d["evidence_sources"] = list(self.evidence_sources)
        d["false_positive_reasons"] = list(self.false_positive_reasons)
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@dataclass
class ShadowCounters:
    frames_processed: int = 0
    observations_emitted: int = 0
    signal_total: int = 0
    signal_red: int = 0
    signal_yellow: int = 0
    signal_green: int = 0
    signal_unknown: int = 0
    signal_arrow_candidates: int = 0
    signal_possible_fp: int = 0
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
        if rec.kind == "trafficSignal":
            self.signal_total += 1
            if rec.color == "red":
                self.signal_red += 1
            elif rec.color == "yellow":
                self.signal_yellow += 1
            elif rec.color == "green":
                self.signal_green += 1
            else:
                self.signal_unknown += 1
            if rec.arrow_candidate:
                self.signal_arrow_candidates += 1
            if rec.possible_false_positive:
                self.signal_possible_fp += 1
        elif rec.kind == "stopLine":
            self.stop_line_total += 1
            if rec.possible_false_positive:
                self.stop_line_possible_fp += 1

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass
class SegmentReport:
    segment_id: str
    completed: bool
    crashed: bool
    counters: dict[str, int]
    observations_without_evidence: int = 0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def write_observations_jsonl(path: str | Path, records: Iterable[ObservationRecord]) -> int:
    """Write validated ObservationRecord items to a standalone JSONL file."""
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
