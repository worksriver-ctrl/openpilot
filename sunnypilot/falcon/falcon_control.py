"""Falcon Pilot V3 active control logic (pure python, no cereal imports).

Wired into LongitudinalPlanner.update: caps output aTarget and requests
shouldStop / alerts. Fail-safe: any invalid input or exception in caller
returns stock behaviour (no cap, no alert).

Functions:
- Stop sign / red signal: stock modelV2.action.shouldStop (E2E vision
  detection) with persistence gating. Brakes even in MPC/ACC mode where
  stock ignores shouldStop. Detection accuracy is stock model's, UNVERIFIED
  for Japanese signs/signals. Shadow visual detectors need RGB frames which
  plannerd does not receive, so they are not the detection source.
- Stopped lead vehicle: radarState leadOne stopped + closing -> decel cap
  + alert, cooldown.
- Bicycle proxy: low-speed close lead -> no-acceleration cap + alert.
- Wrong way / oncoming: no oneway/road-bearing input exists on device
  (liveMapDataSP = speed limit + road name only; mapd binary exposes no
  oneway flag). Operating best-effort: radar lead approaching head-on
  (vLead strongly negative, closing fast) -> alert + gentle decel cap.
  This detects an oncoming vehicle in/near ego path, not map oneway
  violation. Explicit limit, not faked.
- Residential 30: map speed limit (liveMapDataSP, OSM mapd) <= 30 km/h
  and ego above limit -> gentle decel cap toward limit, alert once per
  cooldown. Map alone never brakes hard (cap -0.8 m/s2).
- Recording: every detection transition is returned in out.detections;
  caller logs it (cloudlog) and alerts go into longitudinalPlanSP events,
  both persisted in rlog/qlog.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

MAX_DECEL = -2.0          # m/s2 hard cap for Falcon requests
STOP_PERSIST_FRAMES = 3   # shouldStop consecutive frames to engage
STOP_RELEASE_FRAMES = 10  # shouldStop absent frames to release
OVERRIDE_CANCEL_S = 5.0   # gas/brake override cancels stop request
ALERT_COOLDOWN_S = 10.0


@dataclass
class FalconOutput:
  a_cap: float = math.inf      # upper bound for aTarget; inf = no effect
  should_stop: bool = False
  alerts: list = field(default_factory=list)  # event name strings
  detections: list = field(default_factory=list)  # active detection names (recorded)


def _finite(x) -> bool:
  return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


class FalconController:
  def __init__(self, dt: float = 0.05):
    self.dt = dt if _finite(dt) and dt > 0 else 0.05
    self._stop_streak = 0
    self._stop_absent = 0
    self._stop_active = False
    self._stop_released_latch = False  # after standstill release, do not re-brake on creep
    self._override_timer = 0.0
    self._standstill_timer = 0.0
    self._cooldown = {}
    self._lead_streak = 0
    self._bike_streak = {True: 0, False: 0}  # per-lead, no shared-counter bug
    self._wrongway_streak = 0
    self._res30_streak = 0
    self._res30_active = False
    self._prev_detections = set()

  def _alert(self, out: FalconOutput, name: str):
    if self._cooldown.get(name, 0.0) <= 0.0:
      out.alerts.append(name)
      self._cooldown[name] = ALERT_COOLDOWN_S

  def _reset_streaks(self, preserve_latch=False):
    # No stale persistence may survive disable/override: re-enable must
    # re-earn every streak from current frames.
    self._stop_streak = 0
    self._stop_absent = 0
    self._stop_active = False
    if not preserve_latch:
      self._stop_released_latch = False
    self._standstill_timer = 0.0
    self._lead_streak = 0
    self._bike_streak = {True: 0, False: 0}
    self._wrongway_streak = 0
    self._res30_streak = 0
    self._res30_active = False
    self._prev_detections = set()

  def _reset_preserving_latch(self, model_should_stop):
    # Standstill-release latch must survive gas creep, a cruise toggle,
    # and a transient invalid frame alike: clearing it in any of those
    # paths re-brakes at creep speed for the sign just stopped at.
    # Absent counting continues (with the same flicker decay as the
    # normal path) so the latch still clears once the sign is gone.
    if model_should_stop is True:
      absent = max(0, self._stop_absent - 2)
    else:
      absent = min(STOP_RELEASE_FRAMES, self._stop_absent + 1)
    self._reset_streaks(preserve_latch=True)
    self._stop_absent = absent
    if self._stop_absent >= STOP_RELEASE_FRAMES:
      self._stop_released_latch = False  # sign gone: next stop may engage

  def update(self, *, enabled, v_ego, gas_pressed, brake_pressed, standstill,
             model_should_stop, lead_one, lead_two,
             map_speed_limit=None, map_speed_limit_valid=False) -> FalconOutput:
    out = FalconOutput()
    try:
      for k in list(self._cooldown):
        self._cooldown[k] = max(0.0, self._cooldown[k] - self.dt)
      self._override_timer = max(0.0, self._override_timer - self.dt)

      if not enabled or not _finite(v_ego) or not (0.0 <= float(v_ego) <= 80.0):
        self._reset_preserving_latch(model_should_stop)
        return out
      v = float(v_ego)

      # Driver override cancels stop request
      if gas_pressed or brake_pressed:
        # Honour override even before stop activation (streak building),
        # otherwise releasing the pedal re-engages stop within 3 frames.
        if self._stop_active or self._stop_streak > 0 or model_should_stop is True:
          self._override_timer = OVERRIDE_CANCEL_S
        # Preserve the standstill-release latch: the driver must press gas
        # to creep past the sign just stopped at. Clearing the latch here
        # re-engaged stop braking ~5s after pedal release (override-timer
        # expiry) while the same sign was still seen at creep speed.
        self._reset_preserving_latch(model_should_stop)
        return out

      # --- Stop sign / red signal (stock model shouldStop) ---
      if model_should_stop is True:
        self._stop_streak += 1
        # Decay, not reset: 1 flicker frame per 9 absent must not keep
        # stop braking engaged forever (release needs 10 absent).
        self._stop_absent = max(0, self._stop_absent - 2)
      else:
        self._stop_streak = 0
        # Saturate: absent history before a sign appears must not carry
        # into the release hysteresis (unbounded count released stop
        # braking on the first flicker frame after activation).
        self._stop_absent = min(STOP_RELEASE_FRAMES, self._stop_absent + 1)
        if self._stop_absent >= STOP_RELEASE_FRAMES:
          self._stop_active = False
          self._stop_released_latch = False  # sign/signal gone: next stop may engage

      if self._stop_released_latch and v > 6.0:
        self._stop_released_latch = False
        self._stop_streak = 0
      if self._stop_streak >= STOP_PERSIST_FRAMES and self._override_timer <= 0.0 and v > 0.3 and not self._stop_released_latch:
        if not self._stop_active:
          self._alert(out, "falconStop")
          # Full release hysteresis from activation, regardless of how
          # long no sign was seen before it.
          self._stop_absent = 0
        self._stop_active = True

      if standstill and self._stop_active:
        # Only count standstill while a stop request is active. Counting
        # any standstill (queue/jam) let a pre-accumulated timer instantly
        # release a newly activated stop and set the creep latch, so that
        # sign never braked at all.
        self._standstill_timer += self.dt
        if self._standstill_timer >= 2.0:
          self._stop_active = False  # stopped; release, driver proceeds
          self._stop_released_latch = True  # creeping past same sign must not re-brake
          self._stop_streak = 0
      else:
        self._standstill_timer = 0.0

      if self._stop_active and v > 0.3:
        # Gentle speed-scaled deceleration, hard-capped
        a_req = -1.0 if v < 8.0 else -1.5
        out.a_cap = min(out.a_cap, max(a_req, MAX_DECEL))
        out.should_stop = True

      active = set()
      if self._stop_active:
        active.add("stop")
      # --- Lead-based functions ---
      for lead, is_one in ((lead_one, True), (lead_two, False)):
        if not isinstance(lead, dict) or lead.get("status") is not True:
          # Invalid/absent lead breaks persistence: no stale streak resume.
          if is_one:
            self._lead_streak = 0
          self._bike_streak[is_one] = 0
          continue
        d_rel, v_lead = lead.get("dRel"), lead.get("vLead")
        if not (_finite(d_rel) and _finite(v_lead)):
          if is_one:
            self._lead_streak = 0
          self._bike_streak[is_one] = 0
          continue
        d_rel, v_lead = float(d_rel), float(v_lead)
        if not (0.0 <= d_rel <= 300.0 and abs(v_lead) <= 100.0):
          if is_one:
            self._lead_streak = 0
          self._bike_streak[is_one] = 0
          continue
        v_rel = v_lead - v

        # Stopped lead, closing. No lower distance bound: dropping the
        # cap/shouldStop below 3m removed Falcon braking at the closest,
        # most critical moment (only the bicycle no-accel cap remained).
        if is_one and abs(v_lead) <= 0.5 and d_rel <= 50.0 and v >= 2.78 and v_rel <= -1.0:
          self._lead_streak += 1
          if self._lead_streak >= 8:  # ~0.4s at 20Hz
            ttc = d_rel / max(0.1, -v_rel)
            if ttc < 6.0:
              a_req = max(MAX_DECEL, -(v * v) / (2.0 * max(d_rel - 3.0, 5.0)))
              out.a_cap = min(out.a_cap, a_req)
              out.should_stop = out.should_stop or d_rel < 15.0
              self._alert(out, "falconLeadAlert")
              active.add("stopped_lead")
        elif is_one:
          self._lead_streak = 0

        # Bicycle proxy: low-speed close lead -> do not accelerate toward it.
        # Require lateral proximity (|yRel|<=2.0m, road-edge bicycle included,
        # adjacent-lane centre ~3m excluded); missing yRel fails safe.
        y_rel = lead.get("yRel")
        if 0.0 <= v_lead < 4.17 and d_rel < 20.0 and v > v_lead and _finite(y_rel) and abs(float(y_rel)) <= 2.0:
          self._bike_streak[is_one] += 1
          if self._bike_streak[is_one] >= 10:  # ~0.5s
            out.a_cap = min(out.a_cap, 0.0)
            self._alert(out, "falconBicycleAlert")
            active.add("bicycle_proxy")
        else:
          self._bike_streak[is_one] = 0

      # --- Wrong way / oncoming vehicle (best-effort, alert + gentle cap) ---
      oncoming = False
      for lead in (lead_one, lead_two):
        if isinstance(lead, dict) and lead.get("status") is True:
          d_rel, v_lead, y_rel = lead.get("dRel"), lead.get("vLead"), lead.get("yRel")
          if _finite(d_rel) and _finite(v_lead) and _finite(y_rel):
            d_rel, v_lead, y_rel = float(d_rel), float(v_lead), float(y_rel)
            # Head-on AND laterally in ego path (|yRel|<=1.5m). Adjacent-lane
            # oncoming traffic (yRel ~3m) must not alert/decelerate. Missing
            # yRel fails safe: no wrong-way action.
            # No 5m lower bound: the alert/cap must not vanish as the
            # oncoming vehicle reaches the closest, most critical range.
            if v_lead <= -3.0 and 0.0 <= d_rel <= 80.0 and (v_lead - v) <= -5.0 and abs(y_rel) <= 1.5:
              oncoming = True
      if oncoming:
        # Alert/record at any ego speed: stopped or creeping in traffic is
        # exactly when an oncoming vehicle in the ego path must be warned
        # about. Gating the streak on v>=2.78 suppressed the alert entirely
        # below 10 km/h. The decel cap applies only while actually moving
        # (v>0.3, same threshold as stop braking) so a standstill hold is
        # never disturbed by a negative aTarget cap.
        self._wrongway_streak += 1
        if self._wrongway_streak >= 6:  # ~0.3s at 20Hz
          if v > 0.3:
            out.a_cap = min(out.a_cap, -0.8)
          self._alert(out, "falconWrongWayAlert")
          active.add("wrong_way_oncoming")
      else:
        self._wrongway_streak = 0

      # --- Residential-road 30 km/h (map speed limit) ---
      if map_speed_limit_valid is True and _finite(map_speed_limit):
        limit = float(map_speed_limit)  # m/s from liveMapDataSP
        if 0.0 < limit <= 30.0 / 3.6 + 0.5 and v > limit + 1.0:
          self._res30_streak += 1
          if self._res30_streak >= 20:  # ~1s persistence
            self._res30_active = True
        elif not (0.0 < limit <= 30.0 / 3.6 + 0.5) or v <= limit + 0.3:
          # Hysteresis: once engaged, keep capping until near the limit
          # itself, not merely below the +1.0 m/s trigger (which left ego
          # cruising at ~33.6 km/h in a 30 zone, cycling on/off).
          self._res30_streak = 0
          self._res30_active = False
        else:
          # Middle band (limit+0.3 < v <= limit+1.0), not yet active:
          # persistence must be consecutive. A stale streak surviving a
          # long middle-band spell would engage on a single fresh frame.
          # An already-active cap stays engaged (hysteresis above).
          self._res30_streak = 0
        if self._res30_active:
          out.a_cap = min(out.a_cap, -0.8)  # map alone never brakes hard
          self._alert(out, "falconResidential30")
          active.add("residential_30")
      else:
        self._res30_streak = 0
        self._res30_active = False

      # Recording: report newly-active detections (transitions)
      out.detections = sorted(active - self._prev_detections)
      self._prev_detections = active
      return out
    except Exception:
      try:
        self._reset_streaks()
      except Exception:
        pass
      return FalconOutput()  # fail-safe to stock, no stale state
