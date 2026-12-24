"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.common.constants import CV

MIN_V = 20 * CV.KPH_TO_MS  # Do not operate under 20 km/h


# FalconPilot item 3: curve target speed offset.
# Slider range is -10..0 km/h in 1 km/h steps; positive values are never
# honoured, so this can only lower a curve target, never raise it.
CURVE_OFFSET_MIN_KPH = -10
CURVE_OFFSET_MAX_KPH = 0


def clamp_curve_offset_kph(value) -> int:
  try:
    offset = int(value)
  except (TypeError, ValueError):
    return 0
  return max(CURVE_OFFSET_MIN_KPH, min(CURVE_OFFSET_MAX_KPH, offset))


def apply_curve_offset(v_target_ms: float, offset_kph) -> float:
  """Lower a curve target (m/s) by the clamped offset, floored at MIN_V."""
  return max(v_target_ms + clamp_curve_offset_kph(offset_kph) * CV.KPH_TO_MS, MIN_V)
