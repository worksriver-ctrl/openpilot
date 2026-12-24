"""FalconPilot items 5-6: residential 30 km/h cap + speed-limit link.

Item 5 (life/residential roads, 30 km/h): when the map reports a current
or approaching limit of 30 km/h or less, cap the longitudinal target at
that limit (never above 30 km/h), starting early enough to slow down
before the section.  The map feed (liveMapDataSP) carries no road-class
field, so a residential road whose map limit is missing or above
30 km/h cannot be detected here; that case is left untouched rather
than guessed.

Item 6 (speed-limit link): cap the longitudinal target at the resolved
speed limit (sign recognition / map, per the existing resolver policy).

Both items only ever lower the target (``min``): a deliberately lower
driver set speed is never raised, and lower targets from a lead car,
curve control, or any other source always win.  Invalid or implausible
limits are ignored (fail-open to the existing targets), and nothing is
applied while longitudinal control is off or the driver is overriding.
"""
from __future__ import annotations

import math

KPH_TO_MS = 1.0 / 3.6

RESIDENTIAL_LIMIT_KPH = 30.0
# Plausible Japanese posted limits; anything outside is treated as bad data.
MIN_PLAUSIBLE_LIMIT_KPH = 20.0
MAX_PLAUSIBLE_LIMIT_KPH = 120.0
# Gentle approach deceleration used only to decide when to start capping
# for an approaching low-limit section.
APPROACH_DECEL_MS2 = 1.0
APPROACH_MARGIN_M = 10.0

PARAM_RESIDENTIAL_30 = "FalconResidential30Enabled"
PARAM_SPEED_LIMIT_LINK = "FalconSpeedLimitLinkEnabled"


def _plausible_limit_ms(value) -> float | None:
  try:
    limit = float(value)
  except (TypeError, ValueError):
    return None
  if not math.isfinite(limit) or limit <= 0:
    return None
  kph = limit / KPH_TO_MS
  if kph < MIN_PLAUSIBLE_LIMIT_KPH or kph > MAX_PLAUSIBLE_LIMIT_KPH:
    return None
  return limit


def approach_distance_m(v_ego_ms: float, target_ms: float) -> float:
  """Distance needed to slow from v_ego to target at APPROACH_DECEL_MS2."""
  try:
    v_ego = float(v_ego_ms)
  except (TypeError, ValueError):
    return 0.0
  if not math.isfinite(v_ego) or v_ego <= target_ms:
    return APPROACH_MARGIN_M
  return (v_ego ** 2 - target_ms ** 2) / (2.0 * APPROACH_DECEL_MS2) + APPROACH_MARGIN_M


def apply_speed_caps(v_target_ms: float, *, v_ego_ms: float,
                     long_enabled: bool, long_override: bool,
                     residential_enabled: bool, speed_limit_link_enabled: bool,
                     resolved_limit_ms=None,
                     map_limit_ms=None, map_limit_ahead_ms=None,
                     map_limit_ahead_distance_m=None) -> float:
  """Return v_target capped by items 5-6; never higher than the input."""
  try:
    v_target = float(v_target_ms)
  except (TypeError, ValueError):
    return v_target_ms
  if not math.isfinite(v_target) or v_target <= 0:
    return v_target_ms
  if not long_enabled or long_override:
    return v_target

  cap = v_target

  # Item 6: follow the resolved speed limit, downward only.
  if speed_limit_link_enabled:
    limit = _plausible_limit_ms(resolved_limit_ms)
    if limit is not None:
      cap = min(cap, limit)

  # Item 5: residential / low-limit sections, 30 km/h ceiling.
  if residential_enabled:
    residential_cap = RESIDENTIAL_LIMIT_KPH * KPH_TO_MS
    current = _plausible_limit_ms(map_limit_ms)
    if current is not None and current <= residential_cap + 1e-6:
      cap = min(cap, current)
    ahead = _plausible_limit_ms(map_limit_ahead_ms)
    if ahead is not None and ahead <= residential_cap + 1e-6:
      try:
        distance = float(map_limit_ahead_distance_m)
      except (TypeError, ValueError):
        distance = None
      if distance is not None and math.isfinite(distance) and distance >= 0:
        if distance <= approach_distance_m(v_ego_ms, min(ahead, residential_cap)):
          cap = min(cap, ahead)

  return min(v_target, cap)
