"""FalconPilot item 9: hill rollback prevention (desk only).

Detection + downward-only decision.  While longitudinal control is
engaged and the driver is not pressing the gas, backward roll
(v_ego clearly negative) or a stopped car on a grade that starts
creeping back must not be answered with a positive target: cap the
target at 0 and request brake hold.  Actual brake-hold actuation
(carControl) is NOT wired here; that needs on-device verification and
Task PM safety judgement.  This module never raises any target and
does nothing while the driver presses gas/brake or control is off.
"""
from __future__ import annotations

import math

ROLLBACK_V_MS = -0.15      # clearly rolling backward
CREEP_V_MS = -0.05         # stopped-on-grade creep threshold
STOPPED_V_MS = 0.3
# Grade estimate from longitudinal accel at standstill (gravity comp.
# residual); only used as a supporting signal, never alone.
GRADE_ACCEL_MS2 = 0.5


def _finite(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return value if math.isfinite(value) else None


class HillHold:
  """Stateful rollback detector; call update() once per cycle."""

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.holding = False
    self._was_stopped = False

  def update(self, *, v_ego_ms, a_ego_ms2=None, long_enabled: bool,
             gas_pressed: bool, brake_pressed: bool,
             enabled: bool = True) -> dict:
    """Returns {holding, v_cap_ms or None, brake_hold_request}."""
    v_ego = _finite(v_ego_ms)
    if (not enabled or not long_enabled or gas_pressed or brake_pressed
        or v_ego is None):
      self.reset()
      return {"holding": False, "v_cap_ms": None, "brake_hold_request": False}

    if abs(v_ego) <= STOPPED_V_MS:
      self._was_stopped = True
    elif v_ego > 1.0:
      self._was_stopped = False
      self.holding = False

    a_ego = _finite(a_ego_ms2)
    on_grade = a_ego is not None and a_ego <= -GRADE_ACCEL_MS2
    rolling_back = v_ego <= ROLLBACK_V_MS
    creeping_back = self._was_stopped and v_ego <= CREEP_V_MS and on_grade

    if rolling_back or creeping_back:
      self.holding = True
    elif v_ego >= 0.0 and not on_grade:
      self.holding = False

    if self.holding:
      return {"holding": True, "v_cap_ms": 0.0, "brake_hold_request": True}
    return {"holding": False, "v_cap_ms": None, "brake_hold_request": False}
