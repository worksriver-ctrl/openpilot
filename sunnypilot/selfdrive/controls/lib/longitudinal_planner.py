"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

from cereal import messaging, custom
from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.sunnypilot.selfdrive.controls.lib.dec.dec import DynamicExperimentalController
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_alerts_helper import E2EAlertsHelper
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.smart_cruise_control import SmartCruiseControl
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
from openpilot.sunnypilot.models.helpers import get_active_bundle
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.falconpilot.config import (
  get_intersection_slowdown_profile,
  get_uphill_assist_profile,
)

try:
  from openpilot.sunnypilot.falconpilot import curve_radius
except ImportError:
  curve_radius = None

try:
  from openpilot.sunnypilot.falconpilot import stop_line
except ImportError:
  stop_line = None

try:
  from openpilot.sunnypilot.falconpilot import lane_warning
except ImportError:
  lane_warning = None

try:
  from openpilot.sunnypilot.falconpilot import narrow_warning
except ImportError:
  narrow_warning = None

try:
  from openpilot.sunnypilot.falconpilot import curve_db_reader
except ImportError:
  curve_db_reader = None

DecState = custom.LongitudinalPlanSP.DynamicExperimentalControl.DynamicExperimentalControlState
LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource


def curve_db_shadow_query(reader, lat, lon, heading):
  path = "/data/falconpilot_curve.db"
  try:
    if not os.path.isfile(path):
      return {"status": "db_missing", "allowed": False}
    match = reader.nearest_radius(path, lat, lon, heading)
    if match and all(math.isfinite(float(match[k])) for k in ("radius_m", "dist_m", "bearing")) and match["radius_m"] > 0:
      return {"status": "nearby_sample_unconfirmed", "match": match, "allowed": False}
    return {"status": "no_valid_match_or_db_error", "allowed": False}
  except Exception:
    return {"status": "query_error", "allowed": False}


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

    self._curve_gps_service = get_gps_location_service(Params())
    self._curve_executor = ThreadPoolExecutor(max_workers=1)
    self._curve_future = None
    self._curve_last_query = -1.0
    self._model_shadow_last = -1.0
    self.output_v_target = 0.
    self.output_a_target = 0.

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

    isp_prof = get_intersection_slowdown_profile()
    if isp_prof.mode != "off":
      left_blinker = getattr(CS, 'leftBlinker', None)
      right_blinker = getattr(CS, 'rightBlinker', None)
      blinker_side = "left" if left_blinker else ("right" if right_blinker else None)
      target_ms = isp_prof.target_kph / 3.6

      # Intersection detection wiring: unknown state blocks active slowdown (unknown-safe)
      intersection_status = "unknown"
      reason = "missing_or_invalid_nav"
      nav_age = None
      try:
        with open("/data/falconpilot_nav.json", encoding="utf-8") as f:
          nav = json.load(f)
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as f:
          boot_id = f.read().strip()
        nav_age = time.monotonic() - float(nav["received_monotonic"])
        distance = float(nav["dist_m"])
        if (boot_id and nav["received_boot_id"] == boot_id and
            0 <= nav_age <= 3.0 and math.isfinite(distance) and 0 <= distance <= 100.0 and
            bool(left_blinker) != bool(right_blinker) and nav["turn_direction"] == blinker_side):
          intersection_status = "nav_turn_candidate"
          reason = "unconfirmed_intersection_candidate"
        else:
          reason = "nav_stale_or_turn_mismatch"
      except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
      allowed = False

      if blinker_side and v_ego > target_ms:
        cloudlog.event("intersection_slowdown_shadow",
                       v_ego=v_ego,
                       target=target_ms,
                       side=blinker_side,
                       intersection=intersection_status,
                       allowed=allowed,
                       nav_age=nav_age if nav_age is not None and math.isfinite(nav_age) else None,
                       reason=reason)

    uha_prof = get_uphill_assist_profile()
    if uha_prof.mode != "off" and v_ego < 3.0:
      pitch_rad = None
      sensors_ok = False
      try:
        dm = sm['livePose']
        age = time.monotonic() - sm.recv_time['livePose']
        pitch = float(dm.orientationNED.y)
        sensors_ok = bool(sm.seen['livePose'] and sm.valid['livePose'] and
                          sm.alive['livePose'] and 0 <= age <= 0.5 and
                          dm.sensorsOK and dm.inputsOK and dm.orientationNED.valid and
                          math.isfinite(pitch))
        pitch_rad = pitch if sensors_ok else None
      except Exception:
        pitch_rad = None
        sensors_ok = False

      if pitch_rad is not None:
        clipped_pitch = max(-0.20, min(0.20, pitch_rad))
        a_grade = 0.0 if abs(clipped_pitch) < 0.03 else 9.81 * math.sin(clipped_pitch)
      else:
        a_grade = 0.0

      cloudlog.event("uphill_assist_shadow",
                     pitch=pitch_rad,
                     a_grade=a_grade,
                     v_ego=v_ego,
                     sensors_ok=sensors_ok,
                     source="livePose_device_frame",
                     rollback_confirmed=False)

    if isp_prof.mode != "off" or uha_prof.mode != "off":
      cloudlog.event("warning_modules_shadow",
                     curve_radius=bool(curve_radius),
                     stop_line=bool(stop_line),
                     lane_warning=bool(lane_warning),
                     narrow_warning=bool(narrow_warning),
                     curve_db_reader=bool(curve_db_reader))

    # Nav state shadow mode
    try:
      nav_path = "/data/falconpilot_nav.json"
      if os.path.exists(nav_path):
        with open(nav_path, "r", encoding="utf-8") as f:
          nav_raw = json.load(f)
        nav_obj = nav_raw.get("nav") if isinstance(nav_raw, dict) and isinstance(nav_raw.get("nav"), dict) else nav_raw
        if isinstance(nav_obj, dict):
          turn_dir = nav_obj.get("turn_direction") or nav_obj.get("direction")
          dist = nav_obj.get("dist_m")
          if dist is None:
            dist = nav_obj.get("dist") or nav_obj.get("distance_m") or nav_obj.get("distance")
          if turn_dir is not None or dist is not None:
            dist_val = float(dist) if dist is not None else 0.0
            lw_res = None
            # Actual lane index and count are not available from model boundaries.
            cloudlog.event("nav_shadow",
                           turn_direction=turn_dir,
                           dist_m=dist_val,
                           lane_warning=lw_res,
                           warn=False)
    except Exception:
      pass

    # Model observations only; no stop-line detector in ModelDataV2.
    now = time.monotonic()
    if now - self._model_shadow_last >= 1.0:
      self._model_shadow_last = now
      try:
        fresh = (sm.seen['modelV2'] and sm.valid['modelV2'] and sm.alive['modelV2']
                 and 0 <= now - sm.recv_time['modelV2'] <= 0.5)
        md = sm['modelV2'] if fresh else None
        accel = float(md.action.desiredAcceleration) if fresh else None
        cloudlog.event("stop_line_shadow", model_fresh=bool(fresh),
                       model_should_stop=bool(md.action.shouldStop) if fresh else None,
                       model_accel=accel if accel is not None and math.isfinite(accel) else None,
                       stop_line_distance=None, stop_line_detected=None, allowed=False)
      except Exception:
        pass

    # Lane geometry observations, not absolute lane identity.
    if now == self._model_shadow_last:
      try:
        fresh = (sm.seen['modelV2'] and sm.valid['modelV2'] and sm.alive['modelV2']
                 and 0 <= now - sm.recv_time['modelV2'] <= 0.5)
        md = sm['modelV2'] if fresh else None
        lines = []
        if fresh:
          for line, prob in zip(md.laneLines, md.laneLineProbs):
            y = float(line.y[0]) if len(line.y) else None
            prob = float(prob)
            lines.append({"y_m": y if y is not None and math.isfinite(y) else None,
                          "prob": prob if math.isfinite(prob) and 0 <= prob <= 1 else None})
        cloudlog.event("lane_position_shadow", model_fresh=bool(fresh), boundaries=lines,
                       current_lane=None, lane_count=None, allowed=False)
      except Exception:
        pass

    # Road-edge and predicted lead observations; no parked-object classifier.
    if now == self._model_shadow_last:
      try:
        fresh = (sm.seen['modelV2'] and sm.valid['modelV2'] and sm.alive['modelV2']
                 and 0 <= now - sm.recv_time['modelV2'] <= 0.5)
        md = sm['modelV2'] if fresh else None
        width = None
        edges = []
        leads = []
        if fresh:
          for edge, std in zip(md.roadEdges, md.roadEdgeStds):
            y = float(edge.y[0]) if len(edge.y) else None
            std = float(std)
            edges.append({"y_m": y if y is not None and math.isfinite(y) else None,
                          "std": std if math.isfinite(std) and std >= 0 else None})
          if len(edges) == 2 and all(e["y_m"] is not None for e in edges):
            width = abs(edges[1]["y_m"] - edges[0]["y_m"])
          for lead in md.leadsV3:
            values = [float(lead.prob)] + [float(a[0]) if len(a) else None for a in (lead.x, lead.y, lead.v)]
            leads.append([v if v is not None and math.isfinite(v) else None for v in values])
        cloudlog.event("narrow_road_shadow", model_fresh=bool(fresh), road_edges=edges,
                       road_width_m=width, lead_prob_xyv=leads, parked_vehicle=None,
                       oncoming_vehicle=None, passable_width_m=None, allowed=False)
      except Exception:
        pass

    # Curve DB shadow: one background query at a time; never feeds targets.
    try:
      now = time.monotonic()
      if self._curve_future is not None and self._curve_future.done():
        result = self._curve_future.result()
        self._curve_future = None
        cloudlog.event("curve_db_shadow", **result)
      if self._curve_future is None and now - self._curve_last_query >= 1.0:
        self._curve_last_query = now
        service = self._curve_gps_service
        gps = sm[service]
        if (curve_db_reader is not None and sm.seen[service] and sm.valid[service]
            and sm.alive[service] and 0 <= now - sm.recv_time[service] <= 2.0 and gps.hasFix):
          lat, lon, heading = float(gps.latitude), float(gps.longitude), float(gps.bearingDeg)
          if (all(math.isfinite(x) for x in (lat, lon, heading)) and
              -90 <= lat <= 90 and -180 <= lon <= 180 and 0 <= heading <= 360):
            self._curve_future = self._curve_executor.submit(
              curve_db_shadow_query, curve_db_reader, lat, lon, heading)
        else:
          cloudlog.event("curve_db_shadow", status="gps_or_reader_unavailable", allowed=False)
    except Exception:
      self._curve_future = None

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
