"""FalconPilot ボイス案内: 動作ごとに女性ボイスで知らせる。

各案内はアプリから個別にON/OFFできる（既定ON）。
再生は settings_chime の要求ファイル経由で soundd が行う。
警告音が鳴っている間は soundd 側で鳴らさない（警告優先）。
"""
from __future__ import annotations

import time

VOICE_PARAMS = {
  "stop": "FalconVoiceStopEnabled",
  "turn": "FalconVoiceTurnEnabled",
  "speed_up": "FalconVoiceSpeedUpEnabled",
  "lane_change": "FalconVoiceLaneChangeEnabled",
  "lead": "FalconVoiceLeadEnabled",
  "residential": "FalconVoiceResidentialEnabled",
}

_revision = [int(time.time())]


def voice_enabled(params, kind):
  try:
    try:
      from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
    except ImportError:
      from sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
    return get_bool(params, VOICE_PARAMS[kind], default=True)
  except Exception:
    return True


def announce(params, kind):
  """案内ボイスを要求する。OFFなら何もしない。失敗しても制御を止めない。"""
  if kind not in VOICE_PARAMS or not voice_enabled(params, kind):
    return False
  try:
    try:
      from openpilot.sunnypilot.falconpilot.settings_chime import request_chime
    except ImportError:
      from sunnypilot.falconpilot.settings_chime import request_chime
    _revision[0] += 1
    return bool(request_chime(params, _revision[0], kind=f"voice_{kind}"))
  except Exception:
    return False
