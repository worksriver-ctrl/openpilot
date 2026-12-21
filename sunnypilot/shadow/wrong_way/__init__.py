"""Falcon Pilot FP-ITEM10-WRONGWAY-SHADOW Candidate C1 — Observation-only wrong-way shadow module.

STRICT INVARIANTS:
- Observation-only shadow detector. ZERO control intervention, ZERO driver alerts/sounds/UI.
- Reads ONLY existing messages: liveLocationKalman, gpsLocationExternal, carState,
  plus an offline OSM oneway reference dataset bundled separately from stock code.
- Mandatory record fields: timestamp_ns, angle_diff_deg, speed_mps, evidence_sources, osm_way_id.
- Fail-closed: missing, stale, out-of-reference-coverage, ambiguous match, or contradictory
  inputs emit 0 observations and raise 0 uncaught exceptions.
- Accuracy is UNVERIFIED (no ground truth; recall MUST NOT be claimed).
"""

OBSERVATION_ONLY = True
CONTROL_INTERVENTION = False
DRIVER_WARNING_OUTPUT = False
ACCURACY_STATUS = "UNVERIFIED"
SCHEMA_VERSION = "fp-item10-wrongway-shadow-v1"
CANDIDATE_ID = "FP-ITEM10-WRONGWAY-SHADOW-C1"

from .observer import WrongWayConfig, WrongWayShadowObserver  # noqa: E402
from .osm_reference import OnewaySegment, OnewayReferenceIndex  # noqa: E402
from .schema import (  # noqa: E402
    EvidenceSourceError,
    WrongWayObservation,
    WrongWayCounters,
    write_observations_jsonl,
)

__all__ = [
    "OBSERVATION_ONLY",
    "CONTROL_INTERVENTION",
    "DRIVER_WARNING_OUTPUT",
    "ACCURACY_STATUS",
    "SCHEMA_VERSION",
    "CANDIDATE_ID",
    "WrongWayConfig",
    "WrongWayShadowObserver",
    "OnewaySegment",
    "OnewayReferenceIndex",
    "EvidenceSourceError",
    "WrongWayObservation",
    "WrongWayCounters",
    "write_observations_jsonl",
]
