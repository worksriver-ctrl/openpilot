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
- Wrong way: logic present but no oneway reference / road-direction input
  exists in plannerd (liveMapDataSP has speed limit only), so it never
  fires until a reference source is wired. Alert-only by design.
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


def _finite(x) -> bool:
  return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


class FalconController:
  def __init__(self, dt: float = 0.05):
    self.dt = dt if _finite(dt) and dt > 0 else 0.05
    self._stop_streak = 0
    self._stop_absent = 0
    self._stop_active = False
    self._override_timer = 0.0
    self._standstill_timer = 0.0
    self._cooldown = {}
    self._lead_streak = 0
    self._bike_streak = 0

  def _alert(self, out: FalconOutput, name: str):
    if self._cooldown.get(name, 0.0) <= 0.0:
      out.alerts.append(name)
      self._cooldown[name] = ALERT_COOLDOWN_S

  def update(self, *, enabled, v_ego, gas_pressed, brake_pressed, standstill,
             model_should_stop, lead_one, lead_two) -> FalconOutput:
    out = FalconOutput()
    try:
      for k in list(self._cooldown):
        self._cooldown[k] = max(0.0, self._cooldown[k] - self.dt)
      self._override_timer = max(0.0, self._override_timer - self.dt)

      if not enabled or not _finite(v_ego) or not (0.0 <= float(v_ego) <= 80.0):
        self._stop_streak = 0
        self._stop_active = False
        return out
      v = float(v_ego)

      # Driver override cancels stop request
      if gas_pressed or brake_pressed:
        if self._stop_active:
          self._override_timer = OVERRIDE_CANCEL_S
        self._stop_active = False
        self._stop_streak = 0
        return out

      # --- Stop sign / red signal (stock model shouldStop) ---
      if model_should_stop is True:
        self._stop_streak += 1
        self._stop_absent = 0
      else:
        self._stop_streak = 0
        self._stop_absent += 1
        if self._stop_absent >= STOP_RELEASE_FRAMES:
          self._stop_active = False

      if self._stop_streak >= STOP_PERSIST_FRAMES and self._override_timer <= 0.0 and v > 0.3:
        if not self._stop_active:
          self._alert(out, "falconStop")
        self._stop_active = True

      if standstill:
        self._standstill_timer += self.dt
        if self._standstill_timer >= 2.0:
          self._stop_active = False  # stopped; release, driver proceeds
      else:
        self._standstill_timer = 0.0

      if self._stop_active and v > 0.3:
        # Gentle speed-scaled deceleration, hard-capped
        a_req = -1.0 if v < 8.0 else -1.5
        out.a_cap = min(out.a_cap, max(a_req, MAX_DECEL))
        out.should_stop = True

      # --- Lead-based functions ---
      for lead, is_one in ((lead_one, True), (lead_two, False)):
        if not isinstance(lead, dict) or lead.get("status") is not True:
          continue
        d_rel, v_lead = lead.get("dRel"), lead.get("vLead")
        if not (_finite(d_rel) and _finite(v_lead)):
          continue
        d_rel, v_lead = float(d_rel), float(v_lead)
        if not (0.0 <= d_rel <= 300.0 and abs(v_lead) <= 100.0):
          continue
        v_rel = v_lead - v

        # Stopped lead, closing
        if is_one and abs(v_lead) <= 0.5 and 3.0 <= d_rel <= 50.0 and v >= 2.78 and v_rel <= -1.0:
          self._lead_streak += 1
          if self._lead_streak >= 8:  # ~0.4s at 20Hz
            ttc = d_rel / max(0.1, -v_rel)
            if ttc < 6.0:
              a_req = max(MAX_DECEL, -(v * v) / (2.0 * max(d_rel - 3.0, 5.0)))
              out.a_cap = min(out.a_cap, a_req)
              out.should_stop = out.should_stop or d_rel < 15.0
              self._alert(out, "falconLeadAlert")
        elif is_one:
          self._lead_streak = 0

        # Bicycle proxy: low-speed close lead -> do not accelerate toward it
        if v_lead < 4.17 and d_rel < 20.0 and v > v_lead:
          self._bike_streak += 1
          if self._bike_streak >= 10:  # ~0.5s
            out.a_cap = min(out.a_cap, 0.0)
            self._alert(out, "falconBicycleAlert")
        else:
          self._bike_streak = 0

      # Wrong way: no road-direction reference input in plannerd; never fires.
      return out
    except Exception:
      return FalconOutput()  # fail-safe to stock
