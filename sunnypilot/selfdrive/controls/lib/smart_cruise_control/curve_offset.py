"""Falcon Pilot curve slider C2. Integer km/h reductions, SI speeds inside SCC."""
import math

from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control import MIN_V

KEY = "CurveSpeedOffsetKph"
LOW_KPH, HIGH_KPH = -10, 0


def normalize(value: object) -> int:
  # Corrupt or legacy positive values must never select a reduction.
  # Reject bool even though Python treats it as an int subclass.
  return value if type(value) is int and LOW_KPH <= value <= HIGH_KPH else 0


def read_offset(params) -> int:
  try:
    return normalize(params.get(KEY))
  except Exception:
    # Unavailable, unregistered or undecodable preference leaves stock unchanged.
    return 0


def requested_target(stock_mps: float, offset_kph: int) -> float:
  """Adjust one active curve basis without raising a stock subfloor value."""
  delta = normalize(offset_kph)
  if not delta or stock_mps <= MIN_V or stock_mps == V_CRUISE_UNSET or not math.isfinite(stock_mps):
    return stock_mps
  return max(MIN_V, stock_mps + delta * CV.KPH_TO_MS)


def bounded_target(stock_mps: float, offset_kph: int) -> float:
  # Preserve the exact unadjusted value in the stock lookahead pass.
  if type(offset_kph) is int and offset_kph == 0:
    return stock_mps
  return min(stock_mps, requested_target(stock_mps, offset_kph))
