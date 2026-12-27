"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

import time

from cereal import messaging, custom
from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool as falcon_get_bool, get_int as falcon_get_int
from openpilot.sunnypilot.falconpilot.speed_policy import (PARAM_RESIDENTIAL_30, PARAM_RESIDENTIAL_SPEED_KPH, PARAM_SPEED_LIMIT_LINK, PARAM_TURN_SLOWDOWN,
                                                             PARAM_TURN_SPEED_KPH, TURN_SPEED_DEFAULT_KPH, SpeedLimitLink,
                                                             ResidentialCap, TurnSlowdown, clamp_turn_speed_kph)
from openpilot.sunnypilot.falconpilot.hill_hold import HillHold
from openpilot.sunnypilot.falconpilot.traffic_detector import load_detection
from openpilot.sunnypilot.falconpilot.traffic_light import (PARAM_TRAFFIC_LIGHT_LOG, PARAM_TRAFFIC_LIGHT_STOP,
                                                               TrafficLightGate, TrafficLightLogWriter)
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.sunnypilot.selfdrive.controls.lib.dec.dec import DynamicExperimentalController
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_alerts_helper import E2EAlertsHelper
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.smart_cruise_control import SmartCruiseControl
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
from openpilot.sunnypilot.models.helpers import get_active_bundle

DecState = custom.LongitudinalPlanSP.DynamicExperimentalControl.DynamicExperimentalControlState
LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource


class LongitudinalPlannerSP:
  def __init__(self, CP: structs.CarParams, CP_SP: structs.CarParamsSP, mpc):
    self.events_sp = EventsSP()
    self.resolver = SpeedLimitResolver()
    self.dec = DynamicExperimentalController(CP, mpc)
    self.scc = SmartCruiseControl()
    self.resolver = SpeedLimitResolver()
    self.sla = SpeedLimitAssist(CP, CP_SP)
    self.generation = int(model_bundle.generation) if (model_bundle := get_active_bundle()) else None
    self.source = LongitudinalPlanSource.cruise
    self.e2e_alerts_helper = E2EAlertsHelper()

    self.output_v_target = 0.
    self.output_a_target = 0.

    # FalconPilot items 5-6 toggles, refreshed at most once per second.
    self._falcon_params = Params()
    self._falcon_caps_refresh = 0.
    self._residential_30_enabled = True
    self._residential_speed_kph = 30
    self._speed_limit_link_enabled = True
    self._speed_limit_link = SpeedLimitLink()
    self._residential_cap = ResidentialCap()
    self._turn_slowdown_enabled = True
    self._turn_speed_kph = TURN_SPEED_DEFAULT_KPH
    self._turn_slowdown = TurnSlowdown()
    self._hill_hold = HillHold()
    self._traffic_light_gate = TrafficLightGate()
    self._traffic_light_log_writer = TrafficLightLogWriter()
    self._traffic_light_stop_enabled = False
    self._traffic_light_log_enabled = False
    self._falcon_voice_turn_active = False
    self._falcon_voice_speed_up_active = False
    self._falcon_voice_residential_active = False
    self._falcon_voice_last = {}

  def _refresh_falcon_caps(self) -> None:
    now = time.monotonic()
    if now < self._falcon_caps_refresh:
      return
    self._falcon_caps_refresh = now + 1.0
    # Default on (params_keys.h); fallback file can turn them off on
    # prebuilt params_pyx builds that do not know the keys yet.
    self._residential_30_enabled = falcon_get_bool(self._falcon_params, PARAM_RESIDENTIAL_30, default=True)
    self._residential_speed_kph = max(20, min(40, falcon_get_int(self._falcon_params, PARAM_RESIDENTIAL_SPEED_KPH, default=30)))
    self._speed_limit_link_enabled = falcon_get_bool(self._falcon_params, PARAM_SPEED_LIMIT_LINK, default=True)
    self._turn_slowdown_enabled = falcon_get_bool(self._falcon_params, PARAM_TURN_SLOWDOWN, default=True)
    self._turn_speed_kph = clamp_turn_speed_kph(
      falcon_get_int(self._falcon_params, PARAM_TURN_SPEED_KPH, default=TURN_SPEED_DEFAULT_KPH))
    # Default OFF: detector exists but is unverified on device.
    self._traffic_light_stop_enabled = falcon_get_bool(
      self._falcon_params, PARAM_TRAFFIC_LIGHT_STOP, default=False)
    # Log-only validation, default OFF; can never brake (gate).
    self._traffic_light_log_enabled = falcon_get_bool(
      self._falcon_params, PARAM_TRAFFIC_LIGHT_LOG, default=False)

  def is_e2e(self, sm: messaging.SubMaster) -> bool:
    experimental_mode = sm['selfdriveState'].experimentalMode
    if not self.dec.active():
      return experimental_mode

    return experimental_mode and self.dec.mode() == "blended"

  def update_targets(self, sm: messaging.SubMaster, v_ego: float, a_ego: float, v_cruise: float) -> tuple[float, float]:
    CS = sm['carState']
    v_cruise_cluster_kph = min(CS.vCruiseCluster, V_CRUISE_MAX)
    v_cruise_cluster = v_cruise_cluster_kph * CV.KPH_TO_MS

    long_enabled = sm['carControl'].enabled
    long_override = sm['carControl'].cruiseControl.override

    # Smart Cruise Control
    self.scc.update(sm, long_enabled, long_override, v_ego, a_ego, v_cruise)

    # Speed Limit Resolver
    self.resolver.update(v_ego, sm)

    # Speed Limit Assist
    has_speed_limit = self.resolver.speed_limit_valid or self.resolver.speed_limit_last_valid
    self.sla.update(long_enabled, long_override, v_ego, a_ego, v_cruise_cluster, self.resolver.speed_limit,
                    self.resolver.speed_limit_final_last, has_speed_limit, self.resolver.distance, self.events_sp)

    targets = {
      LongitudinalPlanSource.cruise: (v_cruise, a_ego),
      LongitudinalPlanSource.sccVision: (self.scc.vision.output_v_target, self.scc.vision.output_a_target),
      LongitudinalPlanSource.sccMap: (self.scc.map.output_v_target, self.scc.map.output_a_target),
      LongitudinalPlanSource.speedLimitAssist: (self.sla.output_v_target, self.sla.output_a_target),
    }

    self.source = min(targets, key=lambda k: targets[k][0])
    self.output_v_target, self.output_a_target = targets[self.source]

    # FalconPilot items 5-6: residential 30 km/h cap + speed-limit link.
    # Item 6 gently accelerates up to the posted limit when the driver
    # set speed shows limit-following intent; a deliberately lower set
    # speed is never raised, and lead/curve/residential targets win.
    self._refresh_falcon_caps()
    if long_enabled and not long_override:
      map_data = sm['liveMapDataSP']
      # liveMapDataSP message valid == gpsOK (base_map_data.py);
      # without it map values may be frozen at the last fix.  valid
      # alone is not enough: if the publisher dies, valid stays True
      # on the last message forever, so also require a fresh receipt
      # (1 Hz service; 3 s = three missed messages).
      map_recv_age = time.monotonic() - sm.recv_time['liveMapDataSP']
      gps_ok = bool(sm.valid['liveMapDataSP']) and 0.0 <= map_recv_age <= 3.0
      res_cap = self._residential_cap.update(
        v_ego_ms=CS.vEgo, v_target_ms=v_cruise,
        long_enabled=long_enabled, long_override=long_override,
        enabled=self._residential_30_enabled, gps_ok=gps_ok,
        cap_kph=self._residential_speed_kph,
        map_limit_ms=map_data.speedLimit if map_data.speedLimitValid else None,
        map_limit_ahead_ms=map_data.speedLimitAhead if map_data.speedLimitAheadValid else None,
        map_limit_ahead_distance_m=map_data.speedLimitAheadDistance if map_data.speedLimitAheadValid else None,
        now=time.monotonic(),
      )
      # FalconPilot voice: residential cap engaged (entered life road)
      residential_active = bool(self._residential_cap.active)
      if residential_active and not self._falcon_voice_residential_active:
        if time.monotonic() - self._falcon_voice_last.get("residential", -1e9) > 30.0:
          self._falcon_voice_last["residential"] = time.monotonic()
          try:
            from openpilot.sunnypilot.falconpilot.voice_announce import announce
            announce(self._falcon_params, "residential")
          except Exception:
            pass
      self._falcon_voice_residential_active = residential_active
      # Everything except the driver set speed constrains the link.
      other_cap = min(self.scc.vision.output_v_target, self.scc.map.output_v_target,
                      self.sla.output_v_target,
                      res_cap if res_cap is not None else float('inf'))
      self.output_v_target, accel_cap = self._speed_limit_link.update(
        v_cruise_ms=v_cruise, other_cap_ms=other_cap, v_ego_ms=CS.vEgo,
        long_enabled=long_enabled, long_override=long_override,
        enabled=self._speed_limit_link_enabled,
        resolved_limit_ms=self.resolver.speed_limit if self.resolver.speed_limit_valid else None,
        map_limit_ms=map_data.speedLimit if map_data.speedLimitValid else None,
        now=time.monotonic(),
        # Record map-fallback rises before they happen (map may be wrong).
        warn=cloudlog.warning,
        residential_active=self._residential_cap.active,
        # Map fallback requires gpsOK; frozen map values are ignored.
        gps_ok=gps_ok,
      )
      if accel_cap is not None:
        self.output_a_target = min(self.output_a_target, accel_cap)
      # FalconPilot voice: speed limit rose and link is raising target
      speed_up_active = self.output_v_target > v_cruise + 0.3
      if speed_up_active and not self._falcon_voice_speed_up_active:
        if time.monotonic() - self._falcon_voice_last.get("speed_up", -1e9) > 30.0:
          self._falcon_voice_last["speed_up"] = time.monotonic()
          try:
            from openpilot.sunnypilot.falconpilot.voice_announce import announce
            announce(self._falcon_params, "speed_up")
          except Exception:
            pass
      self._falcon_voice_speed_up_active = speed_up_active
      # FalconPilot item 7: while signalling a turn, slow to the
      # driver-chosen speed (<=20 km/h). Steering stays with the driver.
      turn_cap = self._turn_slowdown.update(
        left_blinker=CS.leftBlinker, right_blinker=CS.rightBlinker,
        v_ego_ms=CS.vEgo, v_target_ms=self.output_v_target,
        long_enabled=long_enabled, long_override=long_override,
        enabled=self._turn_slowdown_enabled,
        turn_speed_kph=self._turn_speed_kph,
        now=time.monotonic(),
      )
      if turn_cap is not None:
        self.output_v_target = min(self.output_v_target, turn_cap)
      # FalconPilot voice: turn slowdown engaged
      turn_active = turn_cap is not None and CS.vEgo > turn_cap + 0.3
      if turn_active and not self._falcon_voice_turn_active:
        if time.monotonic() - self._falcon_voice_last.get("turn", -1e9) > 30.0:
          self._falcon_voice_last["turn"] = time.monotonic()
          try:
            from openpilot.sunnypilot.falconpilot.voice_announce import announce
            announce(self._falcon_params, "turn")
          except Exception:
            pass
      self._falcon_voice_turn_active = turn_active
      # FalconPilot item 9: hill rollback prevention, downward only.
      # Brake-hold actuation is not wired (needs device verification).
      hill = self._hill_hold.update(
        v_ego_ms=CS.vEgo, a_ego_ms2=CS.aEgo,
        long_enabled=long_enabled,
        gas_pressed=CS.gasPressed, brake_pressed=CS.brakePressed,
        now=time.monotonic())
      if hill["v_cap_ms"] is not None:
        self.output_v_target = min(self.output_v_target, hill["v_cap_ms"])
        self.output_a_target = min(self.output_a_target, 0.0)
    else:
      self._falcon_voice_turn_active = False
      self._falcon_voice_speed_up_active = False
      self._falcon_voice_residential_active = False
      self._speed_limit_link.reset()
      self._residential_cap.reset()
      self._turn_slowdown.reset()
      self._hill_hold.reset()
    # FalconPilot traffic-light stop / log-only validation.  Stop at
    # the white stop line on camera-confirmed red, never by distance
    # to the light and never from map alone.  Detection comes from
    # the classical-CV detector daemon (file IPC, validated +
    # age-checked on load; stale/invalid data feeds None and cannot
    # brake).  Both toggles default OFF until verified on device.
    # The gate is the only route to a cap: with log-only ON and stop
    # OFF it structurally returns v_cap_ms=None and only records the
    # shadow (would-have-braked) state.  It runs outside the
    # long_enabled block so log-only validation also records during
    # manual driving; a real cap still requires stop ON plus the
    # usual long/gas/override conditions inside the gate.
    det = load_detection() if (self._traffic_light_stop_enabled
                               or self._traffic_light_log_enabled) else {}
    tl = self._traffic_light_gate.update(
      color=det.get("color"), color_confidence=det.get("color_confidence"),
      stop_line_distance_m=det.get("stop_line_distance_m"),
      stop_line_confidence=det.get("stop_line_confidence"),
      detection_age_s=det.get("detection_age_s") or 0.0,
      v_ego_ms=CS.vEgo, gas_pressed=CS.gasPressed,
      brake_pressed=CS.brakePressed,
      long_enabled=long_enabled, long_override=long_override,
      log_enabled=self._traffic_light_log_enabled,
      stop_enabled=self._traffic_light_stop_enabled,
      now=time.monotonic())
    if tl["v_cap_ms"] is not None:
      self.output_v_target = min(self.output_v_target, tl["v_cap_ms"])
    if tl["log_record"] is not None:
      self._traffic_light_log_writer.write(tl["log_record"])
    return self.output_v_target, self.output_a_target

  def update(self, sm: messaging.SubMaster) -> None:
    self.events_sp.clear()
    self.dec.update(sm)
    self.e2e_alerts_helper.update(sm, self.events_sp)

  def publish_longitudinal_plan_sp(self, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    plan_sp_send = messaging.new_message('longitudinalPlanSP')

    plan_sp_send.valid = sm.all_checks(service_list=['carState', 'controlsState'])

    longitudinalPlanSP = plan_sp_send.longitudinalPlanSP
    longitudinalPlanSP.longitudinalPlanSource = self.source
    longitudinalPlanSP.vTarget = float(self.output_v_target)
    longitudinalPlanSP.aTarget = float(self.output_a_target)
    longitudinalPlanSP.events = self.events_sp.to_msg()

    # Dynamic Experimental Control
    dec = longitudinalPlanSP.dec
    dec.state = DecState.blended if self.dec.mode() == 'blended' else DecState.acc
    dec.enabled = self.dec.enabled()
    dec.active = self.dec.active()

    # Smart Cruise Control
    smartCruiseControl = longitudinalPlanSP.smartCruiseControl
    # Vision Control
    sccVision = smartCruiseControl.vision
    sccVision.state = self.scc.vision.state
    sccVision.vTarget = float(self.scc.vision.output_v_target)
    sccVision.aTarget = float(self.scc.vision.output_a_target)
    sccVision.currentLateralAccel = float(self.scc.vision.current_lat_acc)
    sccVision.maxPredictedLateralAccel = float(self.scc.vision.max_pred_lat_acc)
    sccVision.enabled = self.scc.vision.is_enabled
    sccVision.active = self.scc.vision.is_active
    # Map Control
    sccMap = smartCruiseControl.map
    sccMap.state = self.scc.map.state
    sccMap.vTarget = float(self.scc.map.output_v_target)
    sccMap.aTarget = float(self.scc.map.output_a_target)
    sccMap.enabled = self.scc.map.is_enabled
    sccMap.active = self.scc.map.is_active

    # Speed Limit
    speedLimit = longitudinalPlanSP.speedLimit
    resolver = speedLimit.resolver
    resolver.speedLimit = float(self.resolver.speed_limit)
    resolver.speedLimitLast = float(self.resolver.speed_limit_last)
    resolver.speedLimitFinal = float(self.resolver.speed_limit_final)
    resolver.speedLimitFinalLast = float(self.resolver.speed_limit_final_last)
    resolver.speedLimitValid = self.resolver.speed_limit_valid
    resolver.speedLimitLastValid = self.resolver.speed_limit_last_valid
    resolver.speedLimitOffset = float(self.resolver.speed_limit_offset)
    resolver.distToSpeedLimit = float(self.resolver.distance)
    resolver.source = self.resolver.source
    assist = speedLimit.assist
    assist.state = self.sla.state
    assist.enabled = self.sla.is_enabled
    assist.active = self.sla.is_active
    assist.vTarget = float(self.sla.output_v_target)
    assist.aTarget = float(self.sla.output_a_target)

    # E2E Alerts
    e2eAlerts = longitudinalPlanSP.e2eAlerts
    e2eAlerts.greenLightAlert = self.e2e_alerts_helper.green_light_alert
    e2eAlerts.leadDepartAlert = self.e2e_alerts_helper.lead_depart_alert

    pm.send('longitudinalPlanSP', plan_sp_send)
