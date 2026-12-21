"""Falcon Pilot FP-ITEM9-STOPSIGN-SHADOW — Observation-only shadow detector package.

STRICT SCOPE INVARIANTS:
- Observation-only shadow perception for Japanese stop signs (逆三角形「止まれ」)
  and horizontal white stop lines.
- ZERO control intervention: does NOT import, modify, or publish to any vehicle
  control, longitudinal/lateral planner, carControl, or ModelDataV2.Action.shouldStop
  pathway.
- Fail-closed: missing, stale, corrupt, or contradictory inputs emit 0 observations
  and raise 0 uncaught exceptions.
- Accuracy is UNVERIFIED until evaluated against human-labeled ground truth.
"""

OBSERVATION_ONLY = True
CONTROL_INTERVENTION = False
ACCURACY_STATUS = "UNVERIFIED"
SCHEMA_VERSION = "fp-item9-stop-shadow-v1"
CANDIDATE_ID = "FP-ITEM9-STOPSIGN-SHADOW-C1"

from .schema import (  # noqa: E402
    VALID_KINDS,
    EvidenceSourceError,
    ObservationRecord,
    SegmentReport,
    ShadowCounters,
    write_observations_jsonl,
)
from .observer import ShadowConfig, StopSignShadowObserver  # noqa: E402

__all__ = [
    "OBSERVATION_ONLY",
    "CONTROL_INTERVENTION",
    "ACCURACY_STATUS",
    "SCHEMA_VERSION",
    "CANDIDATE_ID",
    "VALID_KINDS",
    "EvidenceSourceError",
    "ObservationRecord",
    "SegmentReport",
    "ShadowCounters",
    "ShadowConfig",
    "StopSignShadowObserver",
    "write_observations_jsonl",
]
