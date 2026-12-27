"""FalconPilot items 5-7: residential 30 cap, speed-limit link, turn slowdown.

Item 7 (slow down before a right/left turn): steering through an
intersection or T-junction is the driver's job; this only lowers the
longitudinal target to a driver-chosen speed of at most 20 km/h
(``FalconTurnSpeedKph``, clamped 5-20, default 20) while exactly one
turn signal is on.  Both signals (hazards) do nothing.  To avoid
braking for a highway lane change, it only engages when the signal
is switched on at or below 60 km/h (switching it on faster never
engages late when speed drops); an urban lane change below that
speed will also slow down, which the driver can cancel by switching
the signal off or overriding.  The cap ramps down gently from
current speed (no target jump) and ramps back up gently after the
signal goes off, following a short hold so a mid-turn auto-cancel
does not start accelerating inside the intersection.  While
signalling the cap never exceeds ego speed, so crawling or waiting
to turn is never accelerated up toward the turn speed.  A forgotten
signal is bounded: after ``TURN_MAX_SIGNAL_S`` of signal time at or
near turn speed (waiting stopped does not count) the cap releases
gently and does not re-engage until the signal is switched off and
on again.  It never raises the target above what the rest of the
planner already chose.  A late signal still cannot make the car
reach turn speed by the junction (about 45 m is needed from
50 km/h); that remains the driver's timing.


Item 5 (life/residential roads, 30 km/h): when the map reports a current
or approaching limit of 30 km/h or less, cap the longitudinal target at
that limit (never above 30 km/h), starting early enough to slow down
before the section.  The map feed (liveMapDataSP) carries no road-class
field, so a residential road whose map limit is missing or above
30 km/h cannot be detected here; that case is left untouched rather
than guessed.  Detection requires gpsOK (the liveMapDataSP message
valid flag): without it the map values may be frozen at the last fix,
so no cap engages and an engaged cap releases instead of lingering.
A candidate must persist (``RESIDENTIAL_CONFIRM_S``) before engaging,
so a single parallel-road map match cannot brake the car, and the cap
ramps down from current speed instead of jumping the target.  The
detection threshold is fixed at 30 km/h and separate from the
driver-chosen cap value: setting the cap to 20 still detects a
30 km/h road (and caps at 20), and setting it to 40 does not pull
40 km/h general roads in.  Leaving the section never accelerates
past a set speed at or below the residential limit (item 6 guard).

Item 6 (speed-limit link): gently accelerate up to the posted (sign /
map resolved) speed limit.  Sunnypilot's SpeedLimitAssist does not do
this in practice in Japan: its confirm-speed threshold is 80 km/h, so
below that every limit change needs a button confirmation within a
short pre-active window, and the planner's min() with the driver set
speed means the target can never rise above the set speed anyway.

This link instead works as follows:

- "Following" starts only when the driver set speed is at or above the
  current limit, i.e. the driver has shown intent to travel at the
  limit.  While following, the target is ramped gently
  (``GENTLE_ACCEL_MS2``, tapering near the limit) up to the limit, even
  if the limit rises above the original set speed.
- A deliberately lower set speed (below the limit) is never raised:
  the link only caps the target at the limit, downward only.  Any
  lowering of the set speed (even a single 1 km/h step) while
  following or while following intent is remembered cancels following
  immediately, and the lowered set speed stays a hard ceiling until
  the driver raises the set speed again -- it is never crept back
  above just because it is still within the follow tolerance.
- The map-limit fallback (resolved/sign limit invalid) can be wrong
  (stale or mis-registered).  Before the target first rises toward a
  map-fallback limit, that fact is recorded via the ``warn`` callback
  (once per map limit value), so a later log review can tell a
  map-driven rise from a sign-driven one.
- Lower targets from a lead car, curve control, the residential cap,
  or any other source always win, and the ramp is pulled down to them
  so resuming afterwards is gentle instead of a jump.
- A limit decrease caps the target immediately (downward is never
  ramped).  Invalid or implausible limits are ignored; a briefly lost
  limit is held for ``LIMIT_HOLD_S`` to bridge flicker, then following
  ends and the driver set speed governs again.
- Nothing is applied while longitudinal control is off or the driver
  is overriding; both reset the link state.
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
# Item 5 engagement: a low-limit candidate must persist this long
# (map data is ~1 Hz) before the cap engages, so one parallel-road
# match or GPS jump cannot brake the car.  The cap then ramps down
# at RESIDENTIAL_DECEL_MS2 from current speed (no target jump) and
# ramps back up at RESIDENTIAL_RESUME_MS2 when the section ends or
# gpsOK is lost (no lingering cap, no accel jump).  A brief map
# dropout with gpsOK held is bridged for RESIDENTIAL_HOLD_S.
RESIDENTIAL_CONFIRM_S = 2.0
RESIDENTIAL_DECEL_MS2 = 1.0
RESIDENTIAL_RESUME_MS2 = 0.5
RESIDENTIAL_HOLD_S = 2.0

# Item 6 gentle acceleration: target-speed ramp rate and accel cap while
# ramping up to the limit.  Well below the planner's normal cruise accel
# (0.6-1.6 m/s^2 by speed) and Sunnypilot SLA's LIMIT_MAX_ACC (1.0).
GENTLE_ACCEL_MS2 = 0.5
GENTLE_ACCEL_CAP_MS2 = 0.6
# Set speed within this of the limit counts as "at the limit" intent.
FOLLOW_TOLERANCE_MS = 1.5 * KPH_TO_MS
# Bridge brief limit flicker (sign/map source dropout) while following.
LIMIT_HOLD_S = 3.0
# Following intent is remembered this long after the limit is lost, so
# a limit that reappears (or rises) within the window resumes following
# even though the set speed is now below the new limit.  Lowering the
# set speed cancels the memory immediately.
INTENT_MEMORY_S = 60.0
# A limit below the set speed (downward cap) must persist this long
# before it caps the target, so one parallel-road match or GPS jump
# cannot brake the car (same confirm as item 5).  Once confirmed the
# cap ramps down at LIMIT_DOWN_DECEL_MS2 (no target jump) and ramps
# back up at LIMIT_RELEASE_ACCEL_MS2 when the limit rises, vanishes,
# or gpsOK is lost -- a frozen map value must neither linger as a
# cap nor vanish into an acceleration jump.  The map fallback is
# used only with gpsOK; without it the map value may be frozen at
# the last fix (the resolver already age-checks its own map source,
# but the fallback here bypassed that check).
LIMIT_DOWN_CONFIRM_S = 2.0
# 候補確認は連続観測が前提。サンプル間隔がこれを超えたら数え直す
# (単発受信＋長時間後の再受信で確認済みにしない)。
CANDIDATE_MAX_GAP_S = 0.5
LIMIT_DOWN_DECEL_MS2 = 1.0
LIMIT_RELEASE_ACCEL_MS2 = 0.5
# Largest dt credited to the ramp in one update (stall protection).
MAX_DT_S = 0.2

PARAM_RESIDENTIAL_30 = "FalconResidential30Enabled"
PARAM_SPEED_LIMIT_LINK = "FalconSpeedLimitLinkEnabled"
PARAM_TURN_SLOWDOWN = "FalconTurnSlowdownEnabled"
PARAM_TURN_SPEED_KPH = "FalconTurnSpeedKph"
PARAM_RESIDENTIAL_SPEED_KPH = "FalconResidentialSpeedKph"

# Item 7 turn slowdown.
TURN_SPEED_MIN_KPH = 5
TURN_SPEED_MAX_KPH = 20
TURN_SPEED_DEFAULT_KPH = 20
# Engage only at general-road speeds, never for a highway lane change.
TURN_ENGAGE_MAX_KPH = 60.0
# Target-cap ramp rates: firm but not abrupt down, gentle back up.
TURN_DECEL_MS2 = 1.8
TURN_RESUME_ACCEL_MS2 = 0.5
# Forgotten-signal bound: signal time at/near turn speed (ego within
# this of it) after which the cap releases and stays off until the
# signal is switched off/on.  Waiting stopped or crawling below turn
# speed does not burn the timer.
TURN_MAX_SIGNAL_S = 30.0
TURN_TIMER_EGO_MARGIN_KPH = 2.0
# Hold the cap this long after the signal goes off (mid-turn
# auto-cancel) before ramping back up.
TURN_RELEASE_HOLD_S = 2.0


def clamp_turn_speed_kph(value) -> int:
  """Driver-chosen turn speed, always within 5-20 km/h."""
  try:
    speed = int(float(value))
  except (TypeError, ValueError, OverflowError):
    return TURN_SPEED_DEFAULT_KPH
  return max(TURN_SPEED_MIN_KPH, min(TURN_SPEED_MAX_KPH, speed))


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


def _finite(value, default=None):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return default
  return value if math.isfinite(value) else default


def approach_distance_m(v_ego_ms: float, target_ms: float) -> float:
  """Distance needed to slow from v_ego to target at APPROACH_DECEL_MS2."""
  v_ego = _finite(v_ego_ms)
  if v_ego is None or v_ego <= target_ms:
    return APPROACH_MARGIN_M
  return (v_ego ** 2 - target_ms ** 2) / (2.0 * APPROACH_DECEL_MS2) + APPROACH_MARGIN_M


def _residential_cap_value_ms(cap_kph) -> float:
  try:
    cap_value = float(cap_kph)
  except (TypeError, ValueError):
    cap_value = RESIDENTIAL_LIMIT_KPH
  return max(20.0, min(40.0, cap_value)) * KPH_TO_MS


def residential_candidate_ms(*, v_ego_ms: float, cap_kph=None, map_limit_ms=None,
                             map_limit_ahead_ms=None,
                             map_limit_ahead_distance_m=None) -> float | None:
  """Desired item 5 cap from one map sample, or None.

  Detection threshold is fixed at RESIDENTIAL_LIMIT_KPH, separate
  from the driver-chosen cap value: a 30 km/h road is detected even
  with the cap set to 20 (cap = 20), and a 40 km/h road is never
  detected even with the cap set to 40.
  """
  cap_value = _residential_cap_value_ms(cap_kph)
  threshold = RESIDENTIAL_LIMIT_KPH * KPH_TO_MS
  cap = None
  current = _plausible_limit_ms(map_limit_ms)
  if current is not None and current <= threshold + 1e-6:
    cap = min(current, cap_value)
  ahead = _plausible_limit_ms(map_limit_ahead_ms)
  if ahead is not None and ahead <= threshold + 1e-6:
    distance = _finite(map_limit_ahead_distance_m)
    if distance is not None and distance >= 0:
      if distance <= approach_distance_m(v_ego_ms, min(ahead, cap_value)):
        ahead_cap = min(ahead, cap_value)
        cap = ahead_cap if cap is None else min(cap, ahead_cap)
  return cap


def residential_cap_ms(*, v_ego_ms: float, cap_kph=None, map_limit_ms=None,
                       map_limit_ahead_ms=None,
                       map_limit_ahead_distance_m=None,
                       gps_ok: bool = False) -> float | None:
  """Stateless item 5 cap; requires gpsOK, else the map may be frozen."""
  if not gps_ok:
    return None
  return residential_candidate_ms(
    v_ego_ms=v_ego_ms, cap_kph=cap_kph, map_limit_ms=map_limit_ms,
    map_limit_ahead_ms=map_limit_ahead_ms,
    map_limit_ahead_distance_m=map_limit_ahead_distance_m)


class ResidentialCap:
  """Item 5: stateful residential cap with confirm/ramp/release.

  Call ``update`` once per planner cycle.  Returns a cap in m/s, or
  None when inactive.  Counterexample handling (desk check
  2026-12-25): gpsOK loss releases the cap (ramped) instead of
  leaving a frozen-map cap in place; a candidate must persist
  RESIDENTIAL_CONFIRM_S before engaging; the cap ramps down from
  current speed (no target jump); detection threshold (30) is
  separate from the cap value.  ``active`` tells the caller a
  residential section is being capped, so item 6 does not treat a
  set speed at the residential limit as intent to accelerate past
  it on exit.
  """

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.active = False
    self._cap_ms = None
    self._candidate_ms = None
    self._candidate_since = None
    self._candidate_last_at = None
    self._last_candidate_at = None
    self._prev_now = None

  def update(self, *, v_ego_ms: float, v_target_ms: float,
             long_enabled: bool, long_override: bool, enabled: bool,
             gps_ok: bool, cap_kph=None, map_limit_ms=None,
             map_limit_ahead_ms=None, map_limit_ahead_distance_m=None,
             now: float) -> float | None:
    v_ego = _finite(v_ego_ms)
    if not enabled or not long_enabled or long_override or v_ego is None or v_ego < 0:
      self.reset()
      return None

    now = _finite(now, 0.0)
    dt = 0.0 if self._prev_now is None else min(max(now - self._prev_now, 0.0), MAX_DT_S)
    self._prev_now = now

    candidate = residential_candidate_ms(
      v_ego_ms=v_ego, cap_kph=cap_kph, map_limit_ms=map_limit_ms,
      map_limit_ahead_ms=map_limit_ahead_ms,
      map_limit_ahead_distance_m=map_limit_ahead_distance_m) if gps_ok else None

    if not self.active:
      if candidate is None:
        self._candidate_ms = None
        self._candidate_since = None
        self._candidate_last_at = None
        return None
      if self._candidate_since is None or self._candidate_last_at is None \
          or now - self._candidate_last_at > CANDIDATE_MAX_GAP_S \
          or (self._candidate_ms is not None and abs(candidate - self._candidate_ms) > FOLLOW_TOLERANCE_MS):
        self._candidate_since = now
      self._candidate_last_at = now
      self._candidate_ms = candidate
      if now - self._candidate_since < RESIDENTIAL_CONFIRM_S:
        return None
      # Confirmed: engage starting at current speed, ramp down.
      self.active = True
      self._cap_ms = max(v_ego, candidate)
      self._last_candidate_at = now
      return self._cap_ms

    # Active.
    if candidate is not None:
      self._last_candidate_at = now
      if candidate < self._cap_ms:
        self._cap_ms = max(candidate, self._cap_ms - RESIDENTIAL_DECEL_MS2 * dt)
      elif candidate > self._cap_ms:
        self._cap_ms = min(candidate, self._cap_ms + RESIDENTIAL_RESUME_MS2 * dt)
      return self._cap_ms

    # No candidate: gpsOK loss releases at once (frozen map must not
    # linger); a brief dropout with gpsOK is bridged, then releases.
    if gps_ok and self._last_candidate_at is not None \
        and now - self._last_candidate_at < RESIDENTIAL_HOLD_S:
      return self._cap_ms
    self._cap_ms += RESIDENTIAL_RESUME_MS2 * dt
    v_target = _finite(v_target_ms, math.inf)
    if self._cap_ms >= v_target:
      self.reset()
      return None
    return self._cap_ms


def apply_speed_caps(v_target_ms: float, *, v_ego_ms: float,
                     long_enabled: bool, long_override: bool,
                     residential_enabled: bool, speed_limit_link_enabled: bool,
                     resolved_limit_ms=None,
                     map_limit_ms=None, map_limit_ahead_ms=None,
                     map_limit_ahead_distance_m=None,
                     gps_ok: bool = False) -> float:
  """Stateless downward-only caps (item 5 + hard cap at the limit).

  Kept for callers/tests that only need capping; the planner uses
  ``SpeedLimitLink`` for item 6 so the target can also rise gently.
  """
  v_target = _finite(v_target_ms)
  if v_target is None or v_target <= 0:
    return v_target_ms
  if not long_enabled or long_override:
    return v_target

  cap = v_target
  if speed_limit_link_enabled:
    limit = _plausible_limit_ms(resolved_limit_ms)
    if limit is not None:
      cap = min(cap, limit)
  if residential_enabled:
    res_cap = residential_cap_ms(
      v_ego_ms=v_ego_ms, map_limit_ms=map_limit_ms,
      map_limit_ahead_ms=map_limit_ahead_ms,
      map_limit_ahead_distance_m=map_limit_ahead_distance_m, gps_ok=gps_ok)
    if res_cap is not None:
      cap = min(cap, res_cap)
  return min(v_target, cap)


class SpeedLimitLink:
  """Item 6: gently accelerate up to the posted speed limit.

  Call ``update`` once per planner cycle.  Returns
  ``(v_target_ms, accel_cap_ms2_or_None)``.
  """

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.following = False
    self._ramp_ms = None
    self._prev_v_cruise_ms = None
    self._held_limit_ms = None
    self._held_limit_until = None
    self._prev_now = None
    self._intent_until = None
    self._intent_limit_ms = None
    self._prev_limit_ms = None
    self._prev_limit_at = None
    # Hard ceiling from a deliberate set-speed lowering (even 1 km/h);
    # cleared only when the driver raises the set speed again.
    self._deliberate_cap_ms = None
    self._held_limit_source = None
    # Map-fallback limit value already recorded before rising toward it.
    self._map_rise_logged_ms = None
    # Latched on residential exit with set speed at/below the
    # residential limit; cleared when the driver raises the set
    # speed above that ceiling.
    self._residential_exit_suppress = False
    # Downward-cap confirm/ramp/release state (see LIMIT_DOWN_*).
    self._down_candidate_ms = None
    self._down_candidate_since = None
    self._down_candidate_last_at = None
    self._down_cap_ms = None
    self._down_target_ms = None
    self._down_cap_source = None
    self._down_cap_last_seen_at = None
    self._down_releasing = False

  def update(self, *, v_cruise_ms: float, other_cap_ms: float, v_ego_ms: float,
             long_enabled: bool, long_override: bool, enabled: bool,
             resolved_limit_ms=None, map_limit_ms=None, now: float,
             warn=None, residential_active: bool = False,
             gps_ok: bool = False) -> tuple[float, float | None]:
    """other_cap_ms: lowest target from lead/curve/residential/etc.

    Use a large value (e.g. V_CRUISE_UNSET) when nothing else constrains.
    The driver set speed is passed separately as v_cruise_ms so the link
    can tell deliberate low set speeds from limit-following intent.
    ``warn(message)`` records a rise toward a map-fallback limit before
    it happens; logging failures never affect control.  The map
    fallback requires ``gps_ok`` (liveMapDataSP message valid);
    without it the map value may be frozen and is ignored entirely.
    """
    v_cruise = _finite(v_cruise_ms)
    v_ego = _finite(v_ego_ms, 0.0)
    other_cap = _finite(other_cap_ms, math.inf)
    if v_cruise is None or v_cruise <= 0:
      self.reset()
      return v_cruise_ms, None
    if not enabled or not long_enabled or long_override:
      self.reset()
      return min(v_cruise, other_cap), None

    now = _finite(now, 0.0)
    dt = 0.0 if self._prev_now is None else min(max(now - self._prev_now, 0.0), MAX_DT_S)
    self._prev_now = now

    limit = _plausible_limit_ms(resolved_limit_ms)
    limit_source = "resolved" if limit is not None else None
    if limit is None and gps_ok:
      # Map-limit fallback when the resolved (sign/car) limit is
      # invalid.  gpsOK is mandatory: without it the map value may
      # be frozen at the last fix and must not raise or cap anything.
      limit = _plausible_limit_ms(map_limit_ms)
      limit_source = "map" if limit is not None else None
    # Fresh limit this cycle (not the flicker bridge below); the
    # downward-cap confirm counts only fresh samples, so a held
    # value cannot confirm a candidate that already vanished.
    fresh_limit = limit
    fresh_source = limit_source
    if limit is not None:
      self._held_limit_ms = limit
      self._held_limit_until = now + LIMIT_HOLD_S
      self._held_limit_source = limit_source
    elif self.following and self._held_limit_ms is not None and now <= self._held_limit_until \
        and (gps_ok or self._held_limit_source != "map") \
        and (self._held_limit_ms >= v_cruise - FOLLOW_TOLERANCE_MS or self._down_cap_ms is not None):
      limit = self._held_limit_ms  # bridge flicker while following
      limit_source = self._held_limit_source
    elif self.following:
      # Limit gone for good: stop following, set speed governs again.
      self.following = False
      self._ramp_ms = None
      self._held_limit_ms = None
      self._held_limit_source = None
    if limit_source != "map":
      # A resolved limit (or none) ends the map-fallback episode, so a
      # later map-driven rise is recorded again.
      self._map_rise_logged_ms = None

    if self.following and limit is not None:
      self._intent_until = now + INTENT_MEMORY_S
      self._intent_limit_ms = limit
    intent_valid = self._intent_until is not None and now <= self._intent_until
    if not intent_valid:
      self._intent_until = None
      self._intent_limit_ms = None
    limit_rose = (limit is not None and self._prev_limit_ms is not None
                  and self._prev_limit_at is not None
                  and now - self._prev_limit_at <= LIMIT_HOLD_S + 2.0
                  and limit > self._prev_limit_ms + FOLLOW_TOLERANCE_MS)
    prev_limit_ms = self._prev_limit_ms
    if limit is not None:
      self._prev_limit_ms = limit
      self._prev_limit_at = now

    # Any deliberate lowering of the set speed -- even a single
    # 1 km/h step, even while it stays within FOLLOW_TOLERANCE_MS of
    # the limit, even while no limit is currently resolved -- is
    # deliberate low-speed intent: cancel following and remembered
    # intent at once, and keep the lowered set speed as a hard
    # ceiling.  Without the ceiling, 50 -> 49 at a 50 limit would
    # re-enter following next cycle (49 is within tolerance) and
    # creep back to 50 against the driver's action.
    if (self._prev_v_cruise_ms is not None
        and v_cruise < self._prev_v_cruise_ms - 0.5 * KPH_TO_MS):
      self._deliberate_cap_ms = v_cruise
      self.following = False
      self._ramp_ms = None
      self._intent_until = None
      self._intent_limit_ms = None
      intent_valid = False
    elif (self._deliberate_cap_ms is not None
          and v_cruise > self._deliberate_cap_ms + 0.5 * KPH_TO_MS):
      # Driver raised the set speed again: the ceiling is theirs to lift.
      self._deliberate_cap_ms = None
    self._prev_v_cruise_ms = v_cruise
    deliberate_cap = self._deliberate_cap_ms if self._deliberate_cap_ms is not None else math.inf

    # Residential exit guard: a set speed at/below the residential
    # limit while capped there is not intent to accelerate past it
    # when the limit rises on exit (30 set in a 30 section, then 50).
    # Clear remembered intent and do not (re-)enter following from
    # that state; the downward cap still applies via other_cap.
    # Only while the residential cap itself is active: a plain
    # 30 -> 50 limit rise with set speed 30 is item 6 following
    # (the original 30-fixed fix) and must keep rising.
    residential_ceiling = RESIDENTIAL_LIMIT_KPH * KPH_TO_MS + FOLLOW_TOLERANCE_MS
    if v_cruise > residential_ceiling:
      self._residential_exit_suppress = False
    elif residential_active:
      self._residential_exit_suppress = True
    exit_guard = self._residential_exit_suppress and v_cruise <= residential_ceiling
    if exit_guard:
      self.following = False
      self._ramp_ms = None
      self._intent_until = None
      self._intent_limit_ms = None
      intent_valid = False

    # Downward cap: a fresh limit below the set speed must persist
    # LIMIT_DOWN_CONFIRM_S before it caps the target (one
    # parallel-road sample must not brake).  Once confirmed the cap
    # ramps down from current speed; when the limit rises, vanishes
    # or gpsOK is lost it ramps back up instead of lingering frozen
    # or vanishing into an acceleration jump.
    pending_down = False
    if fresh_limit is not None and fresh_limit < v_cruise - FOLLOW_TOLERANCE_MS:
      self._down_cap_last_seen_at = now
      if self._down_cap_ms is not None and fresh_limit >= self._down_cap_ms - FOLLOW_TOLERANCE_MS:
        # Confirmed cap still applies; track a rising limit gently.
        self._down_candidate_ms = None
        self._down_candidate_since = None
        self._down_candidate_last_at = None
        self._down_releasing = False
        self._down_target_ms = fresh_limit
        self._down_cap_source = fresh_source
      else:
        if self._down_candidate_ms is None \
            or abs(fresh_limit - self._down_candidate_ms) > FOLLOW_TOLERANCE_MS \
            or self._down_candidate_last_at is None \
            or now - self._down_candidate_last_at > CANDIDATE_MAX_GAP_S:
          self._down_candidate_ms = fresh_limit
          self._down_candidate_since = now
        self._down_candidate_last_at = now
        if now - self._down_candidate_since >= LIMIT_DOWN_CONFIRM_S:
          if self._down_cap_ms is None:
            self._down_cap_ms = max(fresh_limit, min(max(v_ego, 0.0), v_cruise))
          self._down_target_ms = fresh_limit
          self._down_cap_source = fresh_source
          self._down_releasing = False
          self._down_candidate_ms = None
          self._down_candidate_since = None
          self._down_candidate_last_at = None
        else:
          pending_down = True
    elif fresh_limit is not None:
      # Limit at/above the set speed: no downward cap; release any
      # confirmed cap by ramping up (following ramp does the same).
      self._down_candidate_ms = None
      self._down_candidate_since = None
      self._down_candidate_last_at = None
      if self._down_cap_ms is not None:
        self._down_releasing = True
    else:
      self._down_candidate_ms = None
      self._down_candidate_since = None
      self._down_candidate_last_at = None
      if self._down_cap_ms is not None and not self._down_releasing:
        # Limit gone: bridge brief flicker with gpsOK, but a
        # map-sourced cap releases at once on gpsOK loss so a frozen
        # map value cannot linger.
        if not gps_ok and self._down_cap_source == "map":
          self._down_releasing = True
        elif self._down_cap_last_seen_at is None \
            or now - self._down_cap_last_seen_at >= LIMIT_HOLD_S:
          self._down_releasing = True
    if self._down_cap_ms is not None:
      if self._down_releasing:
        self._down_cap_ms += LIMIT_RELEASE_ACCEL_MS2 * dt
        if self._down_cap_ms >= v_cruise:
          self._down_cap_ms = None
          self._down_target_ms = None
          self._down_cap_source = None
          self._down_releasing = False
      elif self._down_target_ms is not None:
        if self._down_cap_ms > self._down_target_ms:
          self._down_cap_ms = max(self._down_target_ms,
                                  self._down_cap_ms - LIMIT_DOWN_DECEL_MS2 * dt)
        elif self._down_cap_ms < self._down_target_ms:
          self._down_cap_ms = min(self._down_target_ms,
                                  self._down_cap_ms + LIMIT_RELEASE_ACCEL_MS2 * dt)
    down_cap = self._down_cap_ms if self._down_cap_ms is not None else math.inf

    if not self.following:
      if limit is not None and not exit_guard and (v_cruise >= limit - FOLLOW_TOLERANCE_MS
          or intent_valid
          or (limit_rose and prev_limit_ms is not None
              and v_cruise >= prev_limit_ms - FOLLOW_TOLERANCE_MS)):
        self.following = True
        # Start the ramp at current speed so engaging never jumps.
        # An unconfirmed downward limit must not pull the ramp down
        # either; the confirmed down cap (ramped) governs that.
        self._ramp_ms = min(limit, max(v_ego, 0.0))
        if pending_down or down_cap != math.inf:
          self._ramp_ms = max(self._ramp_ms, min(v_cruise, max(v_ego, 0.0), down_cap))
      else:
        # Deliberately low set speed (or no limit): cap downward
        # only, and only by a confirmed downward cap.
        return min(v_cruise, other_cap, deliberate_cap, down_cap), None

    # Following implies a (possibly held) limit; a deliberate-lowering
    # ceiling still wins over it, so the target can never creep above
    # the lowered set speed even if the limit later rises.
    desired = min(limit, deliberate_cap)
    if pending_down:
      # Unconfirmed downward limit: hold the ramp, neither drop to
      # the candidate nor keep rising toward the old limit.
      desired = max(desired, min(self._ramp_ms if self._ramp_ms is not None else desired,
                                 v_cruise))
    elif down_cap != math.inf:
      # Confirmed downward cap ramps; the following ramp follows it
      # down instead of jumping straight to the limit.
      desired = max(desired, min(down_cap, v_cruise)) if desired < down_cap else desired
    if self._ramp_ms is None:
      self._ramp_ms = min(desired, max(v_ego, 0.0))
    # Record a map-fallback rise before it happens: the map limit may
    # be stale or mis-registered and there is no sign limit to check
    # it against, so the log must show the rise was map-driven.
    # Once per map limit value; a resolved limit re-arms the record.
    if (limit_source == "map" and desired > self._ramp_ms + 0.1
        and self._map_rise_logged_ms != limit):
      self._map_rise_logged_ms = limit
      if warn is not None:
        try:
          warn("FalconPilot speed-limit link: rising toward map-fallback "
               f"limit {limit / KPH_TO_MS:.0f} km/h (resolved limit invalid, "
               f"set speed {v_cruise / KPH_TO_MS:.0f} km/h); map limit may be wrong")
        except Exception:
          pass  # logging must never affect control
    if desired < self._ramp_ms:
      self._ramp_ms = desired  # limit decrease: cap immediately
    elif desired > self._ramp_ms:
      gap = desired - self._ramp_ms
      # Taper the ramp rate near the limit for a smooth arrival.
      rate = GENTLE_ACCEL_MS2 if gap > 2.0 else max(0.15, 0.25 * gap)
      self._ramp_ms += min(gap, rate * dt)

    # Lead car / curve / residential constraint: it wins, and the ramp
    # is pulled down toward it so resuming afterwards stays gentle.
    if other_cap < self._ramp_ms:
      self._ramp_ms = max(other_cap, min(self._ramp_ms, max(v_ego, 0.0)))

    accel_cap = None
    if self._ramp_ms < desired - 0.1 or v_ego < self._ramp_ms - 0.5:
      accel_cap = GENTLE_ACCEL_CAP_MS2
    return min(self._ramp_ms, other_cap, deliberate_cap, down_cap), accel_cap


class TurnSlowdown:
  """Item 7: cap the target at the chosen turn speed while signalling.

  Call ``update`` once per planner cycle with the planner's current
  (pre-cap) target.  Returns a cap in m/s, or None when inactive.
  The caller applies ``min(v_target, cap)``; lower targets from a lead
  car, curve control, etc. therefore always win.

  Counterexample handling (desk check 2026-12-25, cases 1-8):
  1 late signal: residual, ramp rate unchanged; 2 cap never above
  ego speed while signalling; 3 forgotten signal times out after
  TURN_MAX_SIGNAL_S at/near turn speed, no re-engage until off/on;
  4 release hold after signal off; 5 urban lane change still slows
  (known spec, bounded by 3); 6 signal on above 60 km/h never
  engages late; 7 ego rising while active keeps the cap ramping
  down; 8 override/cruise-off resets, re-engage starts at ego speed.
  """

  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.active = False
    self._cap_ms = None
    self._prev_now = None
    self._prev_signalling = None
    self._inhibited = False
    self._timed_out = False
    self._signal_time_s = 0.0
    self._signal_off_since = None

  def _finish_release(self, signalling: bool) -> None:
    # Keep the off/on latch when a timed-out (forgotten) signal is
    # still on, so release completion cannot immediately re-engage.
    inhibited = self._inhibited and signalling
    self.reset()
    self._prev_signalling = signalling
    self._inhibited = inhibited

  def update(self, *, left_blinker: bool, right_blinker: bool,
             v_ego_ms: float, v_target_ms: float,
             long_enabled: bool, long_override: bool, enabled: bool,
             turn_speed_kph=TURN_SPEED_DEFAULT_KPH,
             now: float) -> float | None:
    v_ego = _finite(v_ego_ms)
    if not enabled or not long_enabled or long_override or v_ego is None or v_ego < 0:
      self.reset()
      return None

    now = _finite(now, 0.0)
    dt = 0.0 if self._prev_now is None else min(max(now - self._prev_now, 0.0), MAX_DT_S)
    self._prev_now = now

    turn_ms = clamp_turn_speed_kph(turn_speed_kph) * KPH_TO_MS
    signalling = bool(left_blinker) != bool(right_blinker)  # hazards: no

    if not signalling:
      self._inhibited = False
      self._signal_time_s = 0.0

    if not self.active:
      onset = self._prev_signalling is not True
      self._prev_signalling = signalling
      if not signalling or self._inhibited:
        return None
      if v_ego > TURN_ENGAGE_MAX_KPH * KPH_TO_MS:
        # Signal switched on at highway speed: never engage late
        # when speed drops; require an off/on at general-road speed.
        self._inhibited = True
        return None
      if not onset:
        return None
      self.active = True
      self._timed_out = False
      self._signal_time_s = 0.0
      self._signal_off_since = None
      # Start at current speed so engaging never jumps the target,
      # and never above it: crawling/waiting is not accelerated.
      self._cap_ms = v_ego
      return self._cap_ms

    self._prev_signalling = signalling

    if signalling and not self._timed_out:
      self._signal_off_since = None
      if v_ego >= turn_ms - TURN_TIMER_EGO_MARGIN_KPH * KPH_TO_MS:
        self._signal_time_s += dt
      if self._signal_time_s < TURN_MAX_SIGNAL_S:
        if self._cap_ms > turn_ms:
          self._cap_ms = max(turn_ms, self._cap_ms - TURN_DECEL_MS2 * dt)
        elif self._cap_ms < turn_ms:
          self._cap_ms = min(turn_ms, self._cap_ms + TURN_RESUME_ACCEL_MS2 * dt)
        # Never allow acceleration above ego speed while signalling:
        # if ego is below the cap (crawl, standstill, lead braking),
        # the cap follows ego down instead of pulling the car up.
        self._cap_ms = min(self._cap_ms, v_ego)
        return self._cap_ms
      # Forgotten signal: release gently, latch until off/on.
      self._timed_out = True
      self._inhibited = True

    # Releasing: signal off (after a hold, for mid-turn auto-cancel)
    # or timed out (no hold).
    if not signalling:
      if self._signal_off_since is None:
        self._signal_off_since = now
        # Resume from ego speed if the cap was pinned below it.
        self._cap_ms = max(self._cap_ms, min(v_ego, turn_ms))
      if now - self._signal_off_since < TURN_RELEASE_HOLD_S:
        # Hold, but still never above ego speed (no mid-turn accel).
        self._cap_ms = min(self._cap_ms, v_ego)
        return self._cap_ms
    self._cap_ms += TURN_RESUME_ACCEL_MS2 * dt
    v_target = _finite(v_target_ms, math.inf)
    if self._cap_ms >= v_target or self._cap_ms >= TURN_ENGAGE_MAX_KPH * KPH_TO_MS:
      self._finish_release(signalling)
      return None
    return self._cap_ms
