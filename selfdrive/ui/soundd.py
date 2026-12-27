import math
import numpy as np
import time
import wave


from cereal import car, messaging, custom
from openpilot.common.basedir import BASEDIR
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import Ratekeeper
from openpilot.common.utils import retry
from openpilot.common.swaglog import cloudlog

from openpilot.system import micd
from openpilot.system.hardware import HARDWARE

from openpilot.sunnypilot.selfdrive.ui.quiet_mode import QuietMode

SAMPLE_RATE = 48000
SAMPLE_BUFFER = 4096 # (approx 100ms)
MAX_VOLUME = 1.0
MIN_VOLUME = 0.1
ALERT_RAMP_TIME = 4 # seconds to ramp to max volume for warningImmediate
SELFDRIVE_STATE_TIMEOUT = 5 # 5 seconds
FILTER_DT = 1. / (micd.SAMPLE_RATE / micd.FFT_SAMPLES)

AMBIENT_DB = 24 # DB where MIN_VOLUME is applied
DB_SCALE = 30 # AMBIENT_DB + DB_SCALE is where MAX_VOLUME is applied

VOLUME_BASE = 20
if HARDWARE.get_device_type() == "tizi":
  AMBIENT_DB = 30
  VOLUME_BASE = 10

AudibleAlert = car.CarControl.HUDControl.AudibleAlert
AudibleAlertSP = custom.SelfdriveStateSP.AudibleAlert


sound_list_sp: dict[int, tuple[str, int | None, float]] = {
  # AudibleAlertSP, file name, play count (none for infinite)
  AudibleAlertSP.promptSingleLow: ("prompt_single_low.wav", 1, MAX_VOLUME),
  AudibleAlertSP.promptSingleHigh: ("prompt_single_high.wav", 1, MAX_VOLUME),
}

sound_list: dict[int, tuple[str, int | None, float]] = {
  # AudibleAlert, file name, play count (none for infinite)
  AudibleAlert.engage: ("engage.wav", 1, MAX_VOLUME),
  AudibleAlert.disengage: ("disengage.wav", 1, MAX_VOLUME),
  AudibleAlert.refuse: ("refuse.wav", 1, MAX_VOLUME),

  AudibleAlert.prompt: ("prompt.wav", 1, MAX_VOLUME),
  AudibleAlert.promptRepeat: ("prompt.wav", None, MAX_VOLUME),
  AudibleAlert.promptDistracted: ("prompt_distracted.wav", None, MAX_VOLUME),

  AudibleAlert.warningSoft: ("warning_soft.wav", None, MAX_VOLUME),
  AudibleAlert.warningImmediate: ("warning_immediate.wav", None, MAX_VOLUME),

  **sound_list_sp,
  # FalconPilot: 動作別ボイス案内（女性音声）
  9001: ("falcon_voice_stop.wav", 1, MAX_VOLUME),
  9002: ("falcon_voice_turn.wav", 1, MAX_VOLUME),
  9003: ("falcon_voice_speed_up.wav", 1, MAX_VOLUME),
  9004: ("falcon_voice_lane_change.wav", 1, MAX_VOLUME),
  9005: ("falcon_voice_lead.wav", 1, MAX_VOLUME),
  9006: ("falcon_voice_residential.wav", 1, MAX_VOLUME),
}
if HARDWARE.get_device_type() == "tizi":
  sound_list.update({
    AudibleAlert.engage: ("engage_tizi.wav", 1, MAX_VOLUME),
    AudibleAlert.disengage: ("disengage_tizi.wav", 1, MAX_VOLUME),
  })

def check_selfdrive_timeout_alert(sm):
  ss_missing = time.monotonic() - sm.recv_time['selfdriveState']

  if ss_missing > SELFDRIVE_STATE_TIMEOUT:
    if (sm['selfdriveState'].enabled or sm['selfdriveStateSP'].mads.enabled) and (ss_missing - SELFDRIVE_STATE_TIMEOUT) < 10:
      return True

  return False


class Soundd(QuietMode):
  def __init__(self):
    super().__init__()

    self.load_sounds()

    self.current_alert = AudibleAlert.none
    self.current_volume = MIN_VOLUME
    self.current_sound_frame = 0

    self.ramp_start_volume = MIN_VOLUME
    self.ramp_start_time = 0.

    self.selfdrive_timeout_alert = False
    self._falcon_chime_revision = None
    self._falcon_lead_chime = None

    self.spl_filter_weighted = FirstOrderFilter(0, 2.5, FILTER_DT, initialized=False)

  def load_sounds(self):
    self.loaded_sounds: dict[int, np.ndarray] = {}
    for sound in sound_list:
      filename, play_count, volume = sound_list[sound]
      try:
        path = BASEDIR + "/selfdrive/assets/sounds/" + filename
        if filename.startswith("falcon_voice_"):
          # FalconPilot: ボイスはbase64同梱から毎回復元（陳腐化・部分書込防止）
          import base64
          src = BASEDIR + "/sunnypilot/falconpilot/" + filename + ".b64"
          with open(src) as f:
            data = base64.b64decode(f.read())
          tmp = path + ".tmp"
          with open(tmp, "wb") as f:
            f.write(data)
          import os
          os.replace(tmp, path)
        with wave.open(path, 'r') as wavefile:
          assert wavefile.getnchannels() == 1
          assert wavefile.getsampwidth() == 2
          assert wavefile.getframerate() == SAMPLE_RATE
          length = wavefile.getnframes()
          self.loaded_sounds[sound] = np.frombuffer(wavefile.readframes(length), dtype=np.int16).astype(np.float32) / (2**16/2)
      except Exception:
        # 付加音声の失敗で警告音まで止めない
        cloudlog.warning(f"soundd: failed to load {filename}")
        self.loaded_sounds[sound] = np.zeros(1, dtype=np.float32)

  def get_sound_data(self, frames): # get "frames" worth of data from the current alert sound, looping when required

    ret = np.zeros(frames, dtype=np.float32)

    if self.should_play_sound(self.current_alert):
      num_loops = sound_list[self.current_alert][1]
      sound_data = self.loaded_sounds[self.current_alert]
      written_frames = 0

      current_sound_frame = self.current_sound_frame % len(sound_data)
      loops = self.current_sound_frame // len(sound_data)

      while written_frames < frames and (num_loops is None or loops < num_loops):
        available_frames = sound_data.shape[0] - current_sound_frame
        frames_to_write = min(available_frames, frames - written_frames)
        ret[written_frames:written_frames+frames_to_write] = sound_data[current_sound_frame:current_sound_frame+frames_to_write]
        written_frames += frames_to_write
        self.current_sound_frame += frames_to_write

    return ret * self.current_volume

  def callback(self, data_out: np.ndarray, frames: int, time, status) -> None:
    if status:
      cloudlog.warning(f"soundd stream over/underflow: {status}")
    data_out[:frames, 0] = self.get_sound_data(frames)

  def update_alert(self, new_alert):
    current_alert_played_once = self.current_alert == AudibleAlert.none or self.current_sound_frame > len(self.loaded_sounds[self.current_alert]) or not self.should_play_sound(self.current_alert)
    if self.current_alert != new_alert and (new_alert != AudibleAlert.none or current_alert_played_once):
      if new_alert == AudibleAlert.warningImmediate:
        self.ramp_start_volume = self.current_volume
        self.ramp_start_time = time.monotonic()
      self.current_alert = new_alert
      self.current_sound_frame = 0

  def get_audible_alert(self, sm):
    if sm.updated['selfdriveState']:
      new_alert = sm['selfdriveState'].alertSound.raw
      self.update_alert(new_alert)
    elif check_selfdrive_timeout_alert(sm):
      self.update_alert(AudibleAlert.warningImmediate)
      self.selfdrive_timeout_alert = True
    elif self.selfdrive_timeout_alert:
      self.update_alert(AudibleAlert.none)
      self.selfdrive_timeout_alert = False

  def check_falcon_settings_chime(self):
    # FalconPilot: アプリ設定が本体へ反映されたら確認音を1回鳴らす。
    # 警告等が鳴っている間は鳴らさない（警告優先）。失敗しても止めない。
    try:
      from openpilot.sunnypilot.falconpilot.settings_chime import (
        chime_kind, parse_request, read_request, should_chime)
      content = read_request(self.params)
      parsed = parse_request(content)
      if parsed is None:
        return
      # (revision, kind) 単位で単回。失敗音の後に成功音も鳴らせる。
      key = (parsed[0], chime_kind(content))
      if self._falcon_chime_revision == key:
        return
      if not should_chime(None, content):  # 鮮度チェックのみ
        return
      # 成功は高い音、失敗・保留は低い音で区別する
      kind = chime_kind(content)
      voice_alerts = {"voice_stop": 9001, "voice_turn": 9002,
                      "voice_speed_up": 9003, "voice_lane_change": 9004,
                      "voice_lead": 9005, "voice_residential": 9006, "stop": 9001}
      alert = (AudibleAlertSP.promptSingleLow if kind == "fail"
               else voice_alerts.get(kind, AudibleAlertSP.promptSingleHigh))
      if self.current_alert == AudibleAlert.none and self.should_play_sound(alert):
        self._falcon_chime_revision = key
        self.current_alert = alert
        self.current_sound_frame = 0
    except Exception:
      pass

  def check_falcon_lead_chime(self, sm):
    # FalconPilot: 停止・低速の前方車を認識したら低い確認音を1回鳴らす
    # （設定変更音 promptSingleHigh と区別）。警告等が鳴っている間は
    # 鳴らさない（警告優先）。失敗しても警告音処理を止めない。
    try:
      from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
      from openpilot.sunnypilot.falconpilot.lead_chime import PARAM_LEAD_CHIME, LeadChime
      if not get_bool(self.params, PARAM_LEAD_CHIME, default=True):
        self._falcon_lead_chime = None
        return
      if self._falcon_lead_chime is None:
        self._falcon_lead_chime = LeadChime()
      lead = sm['radarState'].leadOne
      should = self._falcon_lead_chime.update(
        time.monotonic(),
        enabled=bool(sm['selfdriveState'].enabled),
        status=bool(lead.status),
        d_rel_m=lead.dRel, y_rel_m=lead.yRel, v_lead_ms=lead.vLead,
        v_ego_ms=sm['carState'].vEgo)
      if should and self.current_alert == AudibleAlert.none:
        from openpilot.sunnypilot.falconpilot.voice_announce import voice_enabled
        alert = 9005 if voice_enabled(self.params, "lead") else AudibleAlertSP.promptSingleLow
        if self.should_play_sound(alert):
          self.current_alert = alert
          self.current_sound_frame = 0
    except Exception:
      pass

  def check_falcon_lane_change_voice(self, sm):
    # FalconPilot: 車線変更開始でボイス案内。警告優先、失敗しても止めない。
    try:
      state = sm['drivingModelData'].meta.laneChangeState.raw
      prev = getattr(self, "_falcon_lane_change_state", 0)
      self._falcon_lane_change_state = state
      if state == 2 and prev != 2 and self.current_alert == AudibleAlert.none:
        from openpilot.sunnypilot.falconpilot.voice_announce import voice_enabled
        if voice_enabled(self.params, "lane_change") and self.should_play_sound(9004):
          self.current_alert = 9004
          self.current_sound_frame = 0
    except Exception:
      pass

  def calculate_volume(self, weighted_db):
    volume = ((weighted_db - AMBIENT_DB) / DB_SCALE) * (MAX_VOLUME - MIN_VOLUME) + MIN_VOLUME
    return math.pow(VOLUME_BASE, (np.clip(volume, MIN_VOLUME, MAX_VOLUME) - 1))

  @retry(attempts=10, delay=3)
  def get_stream(self, sd):
    # reload sounddevice to reinitialize portaudio
    sd._terminate()
    sd._initialize()
    return sd.OutputStream(channels=1, samplerate=SAMPLE_RATE, callback=self.callback, blocksize=SAMPLE_BUFFER)

  def soundd_thread(self):
    # sounddevice must be imported after forking processes
    import sounddevice as sd

    sm = messaging.SubMaster(['selfdriveState', 'selfdriveStateSP', 'soundPressure', 'radarState', 'carState', 'drivingModelData'])

    with self.get_stream(sd) as stream:
      rk = Ratekeeper(20)

      cloudlog.info(f"soundd stream started: {stream.samplerate=} {stream.channels=} {stream.dtype=} {stream.device=}, {stream.blocksize=}")
      while True:
        sm.update(0)

        self.load_param()

        # Always update volume, even when alert is playing
        if sm.updated['soundPressure']:
          self.spl_filter_weighted.update(sm["soundPressure"].soundPressureWeightedDb)
          self.current_volume = self.calculate_volume(float(self.spl_filter_weighted.x))

        self.get_audible_alert(sm)
        self.check_falcon_settings_chime()
        self.check_falcon_lead_chime(sm)
        self.check_falcon_lane_change_voice(sm)

        # Ramp up immediate warning sound over 4s
        if self.current_alert == AudibleAlert.warningImmediate:
          elapsed = time.monotonic() - self.ramp_start_time
          ramp_vol = float(np.interp(elapsed, [0, ALERT_RAMP_TIME], [self.ramp_start_volume, MAX_VOLUME]))
          self.current_volume = max(self.current_volume, ramp_vol)

        rk.keep_time()

        assert stream.active


def main():
  s = Soundd()
  s.soundd_thread()


if __name__ == "__main__":
  main()
