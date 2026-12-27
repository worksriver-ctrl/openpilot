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
import time

ROLLBACK_V_MS = -0.15      # clearly rolling backward
CREEP_V_MS = -0.05         # stopped-on-grade creep threshold
STOPPED_V_MS = 0.3
# Grade estimate from longitudinal accel at standstill (gravity comp.
# residual); only used as a supporting signal, never alone.
GRADE_ACCEL_MS2 = 0.5
# Anti-stick release: holding must never latch forever.  The grade
# signal can stay true indefinitely (parked on a slope, or an a_ego
# bias), so release is driven by the absence of backward motion, not
# by the grade signal clearing.
RELEASE_S = 1.0            # no backward motion this long -> release
MAX_HOLD_S = 20.0          # absolute cap unless clearly rolling back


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
    self._hold_since = None
    self._no_rollback_since = None
    # After a MAX_HOLD_S release, creep-only re-engagement is latched
    # off until backward motion clearly stops; a clear rollback
    # (<= ROLLBACK_V_MS) always re-engages immediately.
    self._creep_latched_off = False

  def update(self, *, v_ego_ms, a_ego_ms2=None, long_enabled: bool,
             gas_pressed: bool, brake_pressed: bool,
             enabled: bool = True, now=None) -> dict:
    """Returns {holding, v_cap_ms or None, brake_hold_request}."""
    if now is None:
      now = time.monotonic()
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
      self._hold_since = None

    a_ego = _finite(a_ego_ms2)
    on_grade = a_ego is not None and a_ego <= -GRADE_ACCEL_MS2
    rolling_back = v_ego <= ROLLBACK_V_MS
    creeping_back = (self._was_stopped and v_ego <= CREEP_V_MS and on_grade
                     and not self._creep_latched_off)

    if v_ego > CREEP_V_MS:
      # Backward motion has stopped: clear the creep latch and start
      # (or continue) the release timer.
      self._creep_latched_off = False
      if self._no_rollback_since is None:
        self._no_rollback_since = now
    else:
      self._no_rollback_since = None

    held_too_long = (
      self.holding and self._hold_since is not None
      and now - self._hold_since >= MAX_HOLD_S
      and not rolling_back)
    if held_too_long:
      # Checked before (re-)engagement: creep alone must not extend
      # the hold past MAX_HOLD_S.  Clear rollback still wins above
      # via the `not rolling_back` condition.
      self.holding = False
      self._hold_since = None
      if v_ego <= CREEP_V_MS:
        self._creep_latched_off = True
    elif rolling_back or creeping_back:
      if not self.holding:
        self._hold_since = now
      self.holding = True
    elif self.holding:
      no_rollback_long_enough = (
        self._no_rollback_since is not None
        and now - self._no_rollback_since >= RELEASE_S)
      if no_rollback_long_enough:
        self.holding = False
        self._hold_since = None

    if self.holding:
      return {"holding": True, "v_cap_ms": 0.0, "brake_hold_request": True}
    return {"holding": False, "v_cap_ms": None, "brake_hold_request": False}
