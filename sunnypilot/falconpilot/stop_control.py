"""FalconPilot items 11-12: stop sign / stop line (desk only).

There is no verified stop-sign or traffic-light detector in this tree
and OSM stop data in Japan is sparse, so this module is the stopping
state machine that consumes an external detection
{must_stop, distance_m, confidence} and produces a downward-only
target profile.  It is deliberately NOT wired into the planner until
a detection source exists and is verified on device; wiring an
unverified detector to braking would be unsafe.

Behaviour: approach with a gentle decel profile to stop STOP_OFFSET_M
before the line, hold at 0, and release only on driver gas, explicit
clear (e.g. green / sign passed), or a long hold timeout that hands
control back rather than trapping the car.  Low confidence or stale
detections never brake.  Map position alone never brakes: must_stop
must come from camera confirmation (item 12 design).
"""
from __future__ import annotations

import math

STOP_OFFSET_M = 1.5
MIN_CONFIDENCE = 0.7
APPROACH_DECEL_MS2 = 1.2
CREEP_V_MS = 0.5
STOPPED_V_MS = 0.2
HOLD_TIMEOUT_S = 180.0  # 長い赤信号でも再発進しない
MAX_DETECTION_AGE_S = 1.0


def _finite(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return value if math.isfinite(value) else None


class StopController:
  """One stop event (sign or red light).  update() per planner cycle.

  Returns {state, v_cap_ms or None}; caller applies min(v_target, cap).
  """

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.state = "idle"  # idle | approaching | holding | released
    self._hold_since = None

  def update(self, *, must_stop: bool, distance_m=None, confidence=None,
             detection_age_s=0.0, v_ego_ms=0.0, gas_pressed: bool = False,
             cleared: bool = False, long_enabled: bool = True,
             now: float = 0.0) -> dict:
    v_ego = _finite(v_ego_ms) or 0.0
    now = _finite(now) or 0.0
    if not long_enabled or gas_pressed or cleared:
      self.reset()
      return {"state": "released", "v_cap_ms": None}

    dist = _finite(distance_m)
    conf = _finite(confidence)
    age = _finite(detection_age_s)
    valid = (must_stop and dist is not None and dist >= 0
             and conf is not None and conf >= MIN_CONFIDENCE
             and age is not None and age <= MAX_DETECTION_AGE_S)

    if self.state == "holding":
      if self._hold_since is not None and now - self._hold_since >= HOLD_TIMEOUT_S:
        self.reset()
        return {"state": "released", "v_cap_ms": None}
      return {"state": "holding", "v_cap_ms": 0.0}

    if not valid:
      # No trustworthy detection: never brake on map/guess alone.
      if self.state == "approaching" and dist is not None and dist < STOP_OFFSET_M:
        pass  # keep approaching state briefly; cap below still applies
      else:
        self.state = "idle"
        return {"state": "idle", "v_cap_ms": None}

    remaining = max(dist - STOP_OFFSET_M, 0.0)
    # Gentle profile: v = sqrt(2*a*d), with a creep floor until the line.
    cap = math.sqrt(2.0 * APPROACH_DECEL_MS2 * remaining)
    if remaining > 0.3:
      cap = max(cap, CREEP_V_MS)
    if remaining <= 0.3 and v_ego <= STOPPED_V_MS:
      self.state = "holding"
      self._hold_since = now
      return {"state": "holding", "v_cap_ms": 0.0}
    self.state = "approaching"
    return {"state": "approaching", "v_cap_ms": cap}
