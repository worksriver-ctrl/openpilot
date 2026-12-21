"""Falcon Pilot FP-ITEM11-BICYCLE-SHADOW Candidate C1 — Low-speed close-lead proxy shadow observer.

STRICT INVARIANTS:
- Observation-only proxy shadow module. ZERO control intervention.
- NEVER claims to detect bicycles (kind is strictly "lowSpeedCloseLeadProxy";
  "bicycle" naming is forbidden in records because radarState/modelV2 carry
  zero object-class labels and cannot distinguish bicycles from slow/stopped cars).
- Reads ONLY existing messages: radarState (leadOne/leadTwo), optional modelV2
  (leadsV3), and carState (vEgo).
- Fail-closed: missing, stale, non-monotonic, or contradictory inputs emit 0
  observations and raise 0 uncaught exceptions; duplicate radarTrackId across
  leadOne/leadTwo is explicitly flagged.
- Accuracy is UNVERIFIED.
"""

OBSERVATION_ONLY = True
CONTROL_INTERVENTION = False
CLAIMS_BICYCLE_DETECTION = False
ACCURACY_STATUS = "UNVERIFIED"
SCHEMA_VERSION = "fp-item11-lowspeed-close-lead-proxy-v1"
CANDIDATE_ID = "FP-ITEM11-BICYCLE-SHADOW-C1"

from .observer import ProxyConfig, LowSpeedCloseLeadProxyObserver  # noqa: E402
from .schema import (  # noqa: E402
    EvidenceSourceError,
    ProxyCounters,
    ProxyEpisodeObservation,
    write_observations_jsonl,
)

__all__ = [
    "OBSERVATION_ONLY",
    "CONTROL_INTERVENTION",
    "CLAIMS_BICYCLE_DETECTION",
    "ACCURACY_STATUS",
    "SCHEMA_VERSION",
    "CANDIDATE_ID",
    "ProxyConfig",
    "LowSpeedCloseLeadProxyObserver",
    "EvidenceSourceError",
    "ProxyCounters",
    "ProxyEpisodeObservation",
    "write_observations_jsonl",
]
