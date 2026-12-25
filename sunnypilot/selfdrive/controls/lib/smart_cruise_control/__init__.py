"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import math

from openpilot.common.constants import CV

MIN_V = 20 * CV.KPH_TO_MS  # Do not operate under 20 km/h


# FalconPilot item 3: curve target speed offset.
# Slider range is -10..0 km/h in 1 km/h steps; positive values are never
# honoured, so this can only lower a curve target, never raise it.
CURVE_OFFSET_MIN_KPH = -10
CURVE_OFFSET_MAX_KPH = 0
CURVE_OFFSET_DEFAULT_KPH = -5


def clamp_curve_offset_kph(value) -> int:
  try:
    offset = int(value)
  except OverflowError:
    # int(inf) / int(-inf): clamp by sign instead of propagating.
    return CURVE_OFFSET_MAX_KPH if value > 0 else CURVE_OFFSET_MIN_KPH
  except (TypeError, ValueError):
    return 0
  return max(CURVE_OFFSET_MIN_KPH, min(CURVE_OFFSET_MAX_KPH, offset))


def apply_curve_offset(v_target_ms: float, offset_kph) -> float:
  """Lower a curve target (m/s) by the clamped offset, floored at MIN_V.

  The floor must never raise the target: a valid target below MIN_V is
  returned unchanged, not lifted to MIN_V. A non-positive or non-finite
  value is not a valid target (active SCC always has a positive target),
  so it falls back to MIN_V rather than emitting a stop cap.
  """
  if not math.isfinite(v_target_ms) or v_target_ms <= 0:
    return MIN_V
  lowered = max(v_target_ms + clamp_curve_offset_kph(offset_kph) * CV.KPH_TO_MS, MIN_V)
  return min(v_target_ms, lowered)


def read_curve_offset_kph(get_value, previous_kph, already_warned, warn):
  """Read the offset via get_value(); on failure keep the previous value.

  Returns (offset_kph, warned). A read failure must not silently drop the
  offset to 0: the last known value is kept and warn(message) is called
  once per failure streak (already_warned suppresses repeats; a successful
  read resets it).
  """
  try:
    return clamp_curve_offset_kph(get_value()), False
  except Exception as e:
    if not already_warned:
      warn(f"FalconPilot curve offset read failed, keeping {previous_kph} km/h: {e!r}")
    return previous_kph, True
