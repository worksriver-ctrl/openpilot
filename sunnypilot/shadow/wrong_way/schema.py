"""Strict fail-closed schema for FP-ITEM10-WRONGWAY-SHADOW observation records.

Mandatory fields on every emitted observation (Assignment §2-5):
- timestamp_ns (non-negative int)
- angle_diff_deg (finite float in [150.0, 180.0])
- speed_mps (finite float >= 3.0)
- evidence_sources (non-empty tuple of canonical source strings)
- osm_way_id (non-empty OSM way identifier string)
- control_intervention == False, driver_warning == False, accuracy_status == "UNVERIFIED"
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "fp-item10-wrongway-shadow-v1"


class EvidenceSourceError(ValueError):
    """Raised internally when a record lacks mandatory evidence, way ID, or schema bounds."""


def is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


@dataclass(frozen=True)
class WrongWayObservation:
    timestamp_ns: int
    angle_diff_deg: float
    speed_mps: float
    evidence_sources: tuple[str, ...]
    osm_way_id: str
    segment_id: str = ""
    frame_index: int | None = None
    vehicle_bearing_deg: float | None = None
    road_bearing_deg: float | None = None
    match_distance_m: float | None = None
    sustained_s: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    kind: str = "possibleWrongWay"
    schema_version: str = SCHEMA_VERSION
    accuracy_status: str = "UNVERIFIED"
    control_intervention: bool = False
    driver_warning: bool = False

    def __post_init__(self) -> None:
        if not is_strict_int(self.timestamp_ns) or self.timestamp_ns < 0:
            raise EvidenceSourceError("timestamp_ns must be a non-negative int")
        if not is_finite_number(self.angle_diff_deg):
            raise EvidenceSourceError("angle_diff_deg must be finite")
        ad = float(self.angle_diff_deg)
        if not (0.0 <= ad <= 180.0):
            raise EvidenceSourceError("angle_diff_deg must be within [0, 180]")
        object.__setattr__(self, "angle_diff_deg", round(ad, 3))

        if not is_finite_number(self.speed_mps) or float(self.speed_mps) < 0.0:
            raise EvidenceSourceError("speed_mps must be finite non-negative")
        object.__setattr__(self, "speed_mps", round(float(self.speed_mps), 3))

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

        if not isinstance(self.osm_way_id, str) or not self.osm_way_id.strip():
            raise EvidenceSourceError("osm_way_id must be a non-empty string")
        object.__setattr__(self, "osm_way_id", self.osm_way_id.strip())

        if self.kind != "possibleWrongWay":
            raise EvidenceSourceError("kind must be 'possibleWrongWay'")
        if self.control_intervention is not False:
            raise EvidenceSourceError("control_intervention MUST remain False")
        if self.driver_warning is not False:
            raise EvidenceSourceError("driver_warning MUST remain False")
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
class WrongWayCounters:
    frames_processed: int = 0
    frames_with_valid_pose: int = 0
    frames_matched_to_reference: int = 0
    frames_outside_reference: int = 0
    frames_ambiguous_match: int = 0
    observations_emitted: int = 0
    records_blocked_missing_evidence: int = 0
    dropped_missing_or_malformed: int = 0
    dropped_stale_or_nonmonotonic: int = 0
    dropped_contradictory: int = 0
    dropped_below_speed_threshold: int = 0
    exceptions_caught: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def write_observations_jsonl(path: str | Path, records: Iterable[WrongWayObservation]) -> int:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            if not isinstance(rec, WrongWayObservation) or not rec.evidence_sources or not rec.osm_way_id:
                raise EvidenceSourceError("Refusing to write record missing evidence_sources or osm_way_id")
            fh.write(rec.to_json() + "\n")
            n += 1
    return n
