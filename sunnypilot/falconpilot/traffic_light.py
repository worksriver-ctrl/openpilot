"""FalconPilot: traffic-light recognition -> stop at the stop line.

Sunnypilot's experimental (e2e) mode stops by estimating the distance
to the *light*.  That distance varies per intersection (light beyond
the crossing, near side, offset), so the car stops short or long.
This module instead stops at the white stop *line* in front of the
light:

- The light colour must come from camera recognition (red / yellow /
  green with confidence).  Map position alone never brakes.
- The stop position must come from the detected stop line distance.
  The distance to the light itself is never used as the stop point;
  without a trustworthy stop-line distance there is no braking.
- Red must be confirmed over consecutive frames before braking
  (flicker / a red tail light in one frame must not stop the car).
- Yellow means stop only when it can be done gently; too close /
  too fast to stop comfortably means proceed (no panic braking).
- Green (confident) releases immediately.
- Near the line the light leaves the camera field of view, so the
  last confirmed red is held while approaching/holding; losing the
  detection far from the line releases instead of trapping the car.
- Low confidence or stale detections never brake.  Driver gas,
  override, or longitudinal control off releases immediately.
- Downward only: the output is a speed cap for the planner's min().

There is no verified traffic-light / stop-line detector in this tree
yet, so the planner wiring currently feeds no detection and this
never brakes on device.  The toggle defaults OFF until a detector
exists and is verified on device (DESK only, unverified).
"""
from __future__ import annotations

import math

try:
  from openpilot.sunnypilot.falconpilot.stop_control import StopController, STOP_OFFSET_M
except ImportError:  # desk tests load this file directly
  import importlib.util as _ilu
  import pathlib as _pl
  _spec = _ilu.spec_from_file_location("falcon_stop_control", _pl.Path(__file__).with_name("stop_control.py"))
  _mod = _ilu.module_from_spec(_spec)
  _spec.loader.exec_module(_mod)
  StopController, STOP_OFFSET_M = _mod.StopController, _mod.STOP_OFFSET_M

PARAM_TRAFFIC_LIGHT_STOP = "FalconTrafficLightStopEnabled"

MIN_COLOR_CONFIDENCE = 0.7
MIN_LINE_CONFIDENCE = 0.7
MAX_DETECTION_AGE_S = 1.0
# Consecutive red frames required before braking.
RED_CONFIRM_FRAMES = 3
# Within this distance of the line the light may leave the FOV;
# hold the last confirmed red instead of releasing.
COLOR_HOLD_DISTANCE_M = 15.0
# Yellow: stop only if gentle decel can stop before the line.
YELLOW_DECEL_MS2 = 1.2
YELLOW_MARGIN_M = 3.0
# Plausible stop-line distance range; outside is bad data.
MIN_LINE_DISTANCE_M = 0.0
MAX_LINE_DISTANCE_M = 120.0


def _finite(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return value if math.isfinite(value) else None


class TrafficLightStop:
  """update() per planner cycle -> {state, v_cap_ms or None}."""

  def __init__(self):
    self._stop = StopController()
    self.reset()

  def reset(self) -> None:
    self._stop.reset()
    self._red_frames = 0
    self._confirmed_red = False
    self.state = "idle"

  def update(self, *, color=None, color_confidence=None,
             stop_line_distance_m=None, stop_line_confidence=None,
             detection_age_s=0.0, v_ego_ms=0.0, gas_pressed: bool = False,
             long_enabled: bool = True, long_override: bool = False,
             enabled: bool = True, now: float = 0.0) -> dict:
    if not enabled or not long_enabled or long_override or gas_pressed:
      self.reset()
      return {"state": "released", "v_cap_ms": None}

    age = _finite(detection_age_s)
    fresh = age is not None and age <= MAX_DETECTION_AGE_S
    conf = _finite(color_confidence)
    color_ok = fresh and conf is not None and conf >= MIN_COLOR_CONFIDENCE
    line_dist = _finite(stop_line_distance_m)
    line_conf = _finite(stop_line_confidence)
    line_ok = (fresh and line_dist is not None
               and MIN_LINE_DISTANCE_M <= line_dist <= MAX_LINE_DISTANCE_M
               and line_conf is not None and line_conf >= MIN_LINE_CONFIDENCE)
    v_ego = _finite(v_ego_ms) or 0.0

    if color_ok and color == "green":
      self.reset()
      return {"state": "released", "v_cap_ms": None}

    if color_ok and color == "red":
      self._red_frames += 1
      if self._red_frames >= RED_CONFIRM_FRAMES:
        self._confirmed_red = True
    elif color_ok and color == "yellow":
      # Stop on yellow only when a gentle stop before the line is
      # still possible; otherwise proceed through.
      remaining = (line_dist - STOP_OFFSET_M) if line_ok else None
      need = v_ego * v_ego / (2.0 * YELLOW_DECEL_MS2) + YELLOW_MARGIN_M
      if remaining is not None and remaining >= need:
        self._confirmed_red = True
        self._red_frames = RED_CONFIRM_FRAMES
      elif not self._confirmed_red:
        self._red_frames = 0
        self.state = "idle"
        return {"state": "idle", "v_cap_ms": None}
    elif color_ok:
      # Confident non-red/yellow/green (unknown): do not brake.
      self._red_frames = 0
      if not self._confirmed_red:
        self.state = "idle"
        return {"state": "idle", "v_cap_ms": None}

    if not self._confirmed_red:
      self.state = "confirming" if self._red_frames else "idle"
      return {"state": self.state, "v_cap_ms": None}

    # Confirmed red: brake only toward a trustworthy stop line.
    # Never substitute the distance to the light.
    if not line_ok:
      near = self._stop.state in ("approaching", "holding")
      if near:
        # Light/line may have left the FOV at the line: keep holding
        # via the stop controller's last state.
        out = self._stop.update(must_stop=True, distance_m=STOP_OFFSET_M,
                                confidence=1.0, detection_age_s=0.0,
                                v_ego_ms=v_ego, now=now)
        self.state = out["state"]
        return out
      # Confirmed red but no stop line known and not yet approaching:
      # do not guess a stop point.
      self.state = "waiting_line"
      return {"state": self.state, "v_cap_ms": None}

    # Losing the colour far from the line (e.g. it was not our light)
    # releases; near the line the confirmed red is held (FOV loss).
    if not color_ok and line_dist > COLOR_HOLD_DISTANCE_M and self._stop.state == "idle":
      self.reset()
      return {"state": "released", "v_cap_ms": None}

    out = self._stop.update(must_stop=True, distance_m=line_dist,
                            confidence=min(conf or 1.0, line_conf),
                            detection_age_s=age or 0.0,
                            v_ego_ms=v_ego, now=now)
    if out["state"] == "released":
      self.reset()
    self.state = out["state"]
    return out
