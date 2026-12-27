"""FalconPilot 設定変更チャイム: アプリ設定が本体へ反映されたら音で知らせる。

settings_daemon（反映成功時）が要求ファイルを書き、soundd がそれを読んで
既存の prompt_single_high.wav を1回鳴らす。cereal がプリビルドのため
ファイルIPC（交通検知器と同じ方式）。要求は鮮度10秒・revision単回のみ
有効で、古い/壊れた要求では鳴らない（fail-closed）。警告音が鳴っている
間は soundd 側で鳴らさない（警告優先）。
"""
from __future__ import annotations

import time

CHIME_KEY = "settings_chime"  # fallback file: falconpilot_settings_chime
FRESH_S = 10.0


def format_request(revision, now=None, kind="ok"):
  kind = kind if kind in ("fail", "stop", "voice_stop", "voice_turn", "voice_speed_up", "voice_lane_change", "voice_lead", "voice_residential") else "ok"
  return f"{int(revision)} {int(time.time() if now is None else now)} {kind}"


def parse_request(content):
  try:
    parts = str(content).strip().split()
    if len(parts) == 2:  # 旧形式は成功音
      return int(parts[0]), int(parts[1])
    if len(parts) == 3 and parts[2] in ("ok", "fail", "stop", "voice_stop", "voice_turn", "voice_speed_up", "voice_lane_change", "voice_lead", "voice_residential"):
      return int(parts[0]), int(parts[1])
    return None
  except Exception:
    return None

def chime_kind(content):
  """成功は "ok"（高い音）、失敗・保留は "fail"（低い音）。壊れた要求は None。"""
  if parse_request(content) is None:
    return None
  parts = str(content).strip().split()
  return parts[2] if len(parts) == 3 else "ok"


def should_chime(last_revision, content, now=None):
  """新しい revision の鮮度内要求だけ True。"""
  parsed = parse_request(content)
  if parsed is None:
    return False
  revision, ts = parsed
  now = time.time() if now is None else now
  if revision == last_revision:
    return False
  return 0 <= now - ts <= FRESH_S


def request_chime(params, revision, kind="ok"):
  """反映成功後に呼ぶ。失敗しても設定反映自体は止めない。"""
  try:
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import _write_fallback
    return bool(_write_fallback(params, f"{CHIME_KEY}_{kind}", format_request(revision, kind=kind)))
  except Exception:
    return False


def read_request(params, kind=None):
  try:
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import _read_fallback
    if kind:
      return _read_fallback(params, f"{CHIME_KEY}_{kind}")
    # kind別スロットから最も新しい鮮度内要求を返す（単一スロット競合回避）
    best = None
    for k in ("voice_stop", "fail", "voice_turn", "voice_speed_up", "voice_lane_change", "voice_lead", "voice_residential", "ok", "stop"):
      content = _read_fallback(params, f"{CHIME_KEY}_{k}")
      parsed = parse_request(content)
      if parsed and should_chime(None, content) and (best is None or parsed[1] > parse_request(best)[1]):
        best = content
    return best or _read_fallback(params, CHIME_KEY)
  except Exception:
    return None
