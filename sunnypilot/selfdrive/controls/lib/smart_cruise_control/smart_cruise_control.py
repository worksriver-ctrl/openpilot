"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import cereal.messaging as messaging
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.curve_offset import read_offset
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.vision_controller import SmartCruiseControlVision
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.map_controller import SmartCruiseControlMap


class SmartCruiseControl:
  def __init__(self):
    self.vision = SmartCruiseControlVision()
    self.map = SmartCruiseControlMap()
    self.offset_kph = read_offset(self.vision.params)
    self._refresh_frames = max(1, int(PARAMS_UPDATE_PERIOD / DT_MDL))
    self._until_read = self._refresh_frames
    self._was_enabled = False
    self._was_stopped = False

  def update(self, sm: messaging.SubMaster, long_enabled: bool, long_override: bool, v_ego: float, a_ego: float, v_cruise: float) -> None:
    # Take one snapshot for both controllers. No hot changes in motion or
    # during engagement. Check again on stationary engagement after a Park save.
    self._until_read = max(self._until_read - 1, 0)
    # The planner's v_ego argument can be filtered. Use the measured state.
    try:
      cs = sm['carState']
      stopped = (sm.valid['carState'] is True and sm.alive['carState'] is True and cs.standstill is True
                 and type(cs.vEgo) in (int, float) and cs.vEgo == 0)
    except (KeyError, TypeError, AttributeError):
      stopped = False
    if stopped and ((not long_enabled and (not self._was_stopped or not self._until_read))
                    or (long_enabled and not self._was_enabled)):
      self.offset_kph = read_offset(self.vision.params)
      self._until_read = self._refresh_frames
    self._was_stopped = stopped
    self._was_enabled = long_enabled
    self.map.offset_kph = self.vision.offset_kph = self.offset_kph
    self.map.update(long_enabled, long_override, v_ego, a_ego, v_cruise)
    self.vision.update(sm, long_enabled, long_override, v_ego, a_ego, v_cruise)
