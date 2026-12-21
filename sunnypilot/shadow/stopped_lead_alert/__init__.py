"""Falcon Pilot FP-ITEM12-LEADALERT-SHADOW Candidate C1 — Observation-only stopped-lead shadow detector.

STRICT INVARIANTS:
- Observation-only shadow detector. ZERO audible alerts, ZERO soundd/AudibleAlert/alertSound
  changes, ZERO EVENTS/EVENTS_SP changes, ZERO new Params, ZERO control intervention.
- Exact primary definition (Assignment §2-2):
    leadOne.status == True AND |vLead| <= 0.5 m/s AND 3.0 <= dRel <= 50.0 m
    AND vEgo >= 2.78 m/s (10 km/h) AND vRel <= -1.0 m/s, sustained >= 0.4 s.
    Episode merge gap: 2.0 s. One firing per approach; re-arm ONLY after
    leadOne.status == False for >= 1.0 s OR carState.standstill == True.
- Also evaluates the 2 A6 sensitivity variants simultaneously (dRel <= 30 m; vEgo >= 20 km/h).
- Fail-closed: missing, stale, or contradictory inputs emit 0 observations & 0 exceptions.
- Accuracy is UNVERIFIED.
"""

OBSERVATION_ONLY = True
CONTROL_INTERVENTION = False
AUDIBLE_ALERT_OUTPUT = False
ACCURACY_STATUS = "UNVERIFIED"
SCHEMA_VERSION = "fp-item12-stopped-lead-shadow-v1"
CANDIDATE_ID = "FP-ITEM12-LEADALERT-SHADOW-C1"

from .detector import (  # noqa: E402
    PRIMARY_CONFIG,
    SENSITIVITY_DREL_30M_CONFIG,
    SENSITIVITY_VEGO_20KPH_CONFIG,
    LeadAlertConfig,
    StoppedLeadShadowDetector,
)
from .schema import (  # noqa: E402
    VALID_END_REASONS,
    EvidenceSourceError,
    LeadAlertCounters,
    StoppedLeadEpisode,
    write_observations_jsonl,
)

__all__ = [
    "OBSERVATION_ONLY",
    "CONTROL_INTERVENTION",
    "AUDIBLE_ALERT_OUTPUT",
    "ACCURACY_STATUS",
    "SCHEMA_VERSION",
    "CANDIDATE_ID",
    "PRIMARY_CONFIG",
    "SENSITIVITY_DREL_30M_CONFIG",
    "SENSITIVITY_VEGO_20KPH_CONFIG",
    "LeadAlertConfig",
    "StoppedLeadShadowDetector",
    "VALID_END_REASONS",
    "EvidenceSourceError",
    "LeadAlertCounters",
    "StoppedLeadEpisode",
    "write_observations_jsonl",
]
