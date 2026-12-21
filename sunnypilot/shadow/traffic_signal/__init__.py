"""Falcon Pilot FP-TRAFFIC-SIGNAL-SHADOW Candidate C1 — Observation-only shadow package.

STRICT SCOPE INVARIANTS:
- Observation-only shadow perception for traffic-signal color/position and stop lines.
- ZERO control intervention: does NOT import, modify, or write to any vehicle
  control, longitudinal/lateral planner, carControl, Params, or shouldStop pathway.
- JSONL observation log output only.
- Fail-closed: missing, stale, corrupt, glare/blackout, or contradictory inputs
  emit 0 observations and raise 0 uncaught exceptions.
- Accuracy is strictly UNVERIFIED without human-labeled ground truth.
"""

OBSERVATION_ONLY = True
CONTROL_INTERVENTION = False
ACCURACY_STATUS = "UNVERIFIED"
SCHEMA_VERSION = "fp-traffic-signal-shadow-v1"
CANDIDATE_ID = "FP-TRAFFIC-SIGNAL-SHADOW-C1"

from .schema import (  # noqa: E402
    VALID_COLORS,
    VALID_KINDS,
    VALID_ORIENTATIONS,
    EvidenceSourceError,
    ObservationRecord,
    SegmentReport,
    ShadowCounters,
    write_observations_jsonl,
)
from .shadow_pipeline import ShadowConfig, TrafficSignalShadowPipeline  # noqa: E402

__all__ = [
    "OBSERVATION_ONLY",
    "CONTROL_INTERVENTION",
    "ACCURACY_STATUS",
    "SCHEMA_VERSION",
    "CANDIDATE_ID",
    "VALID_KINDS",
    "VALID_COLORS",
    "VALID_ORIENTATIONS",
    "EvidenceSourceError",
    "ObservationRecord",
    "SegmentReport",
    "ShadowCounters",
    "ShadowConfig",
    "TrafficSignalShadowPipeline",
    "write_observations_jsonl",
]
