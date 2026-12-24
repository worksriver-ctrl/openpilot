"""FalconPilot items 10 & 13: warning-only detection (desk only).

Item 10 (narrow road / parked cars) and item 13 (wrong-way, bicycle,
lead detection) have no verified classifier in this tree, so this
module only turns existing lead data (radarState leadOne/leadTwo:
dRel, yRel, vLead) into conservative warnings.  It never touches
steering or speed.  Labels are honest about uncertainty: a slow,
laterally offset lead is "slow obstacle" (could be a bicycle, could
be a parked car), not a claimed bicycle detection.  UI/alert wiring
needs a new event type and on-device checks; not done here.
"""
from __future__ import annotations

import math

# Item 10: parked/slow vehicle close beside the path on a narrow road.
PARKED_MAX_V_MS = 1.0
PARKED_MAX_DREL_M = 40.0
PARKED_YREL_RANGE_M = (0.8, 3.5)   # beside, not dead ahead (lead handles that)
NARROW_MAX_V_EGO_MS = 50.0 / 3.6   # warnings only at general-road speeds

# Item 13: oncoming vehicle in/near our path = possible wrong-way.
ONCOMING_VLEAD_MS = -3.0
ONCOMING_MAX_DREL_M = 120.0
ONCOMING_MAX_YREL_M = 2.0
# Slow obstacle ahead-offset (bicycle-like): caution, no classification.
SLOW_OBSTACLE_MAX_V_MS = 8.0
SLOW_OBSTACLE_MAX_DREL_M = 50.0
SLOW_OBSTACLE_YREL_RANGE_M = (0.5, 2.5)


def _finite(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return value if math.isfinite(value) else None


def _lead(lead):
  if not lead:
    return None
  d_rel = _finite(lead.get("d_rel_m"))
  y_rel = _finite(lead.get("y_rel_m"))
  v_lead = _finite(lead.get("v_lead_ms"))
  if d_rel is None or y_rel is None or v_lead is None or d_rel <= 0:
    return None
  return d_rel, y_rel, v_lead


def evaluate_warnings(*, v_ego_ms, leads) -> list[dict]:
  """leads: iterable of {d_rel_m, y_rel_m, v_lead_ms} (either may be None).

  Returns [{kind, side, d_rel_m}] with kind in
  {"parked_vehicle", "possible_wrong_way", "slow_obstacle"}.
  """
  v_ego = _finite(v_ego_ms)
  if v_ego is None or v_ego < 0:
    return []
  warnings = []
  for lead in leads or []:
    parsed = _lead(lead)
    if parsed is None:
      continue
    d_rel, y_rel, v_lead = parsed
    side = "left" if y_rel > 0 else "right"  # yRel + = left in openpilot
    if (v_lead <= ONCOMING_VLEAD_MS and d_rel <= ONCOMING_MAX_DREL_M
        and abs(y_rel) <= ONCOMING_MAX_YREL_M):
      warnings.append({"kind": "possible_wrong_way", "side": side, "d_rel_m": d_rel})
    elif (v_ego <= NARROW_MAX_V_EGO_MS and abs(v_lead) <= PARKED_MAX_V_MS
          and d_rel <= PARKED_MAX_DREL_M
          and PARKED_YREL_RANGE_M[0] <= abs(y_rel) <= PARKED_YREL_RANGE_M[1]):
      warnings.append({"kind": "parked_vehicle", "side": side, "d_rel_m": d_rel})
    elif (0 <= v_lead <= SLOW_OBSTACLE_MAX_V_MS
          and d_rel <= SLOW_OBSTACLE_MAX_DREL_M
          and SLOW_OBSTACLE_YREL_RANGE_M[0] <= abs(y_rel) <= SLOW_OBSTACLE_YREL_RANGE_M[1]
          and v_ego > v_lead + 2.0):
      warnings.append({"kind": "slow_obstacle", "side": side, "d_rel_m": d_rel})
  return warnings
