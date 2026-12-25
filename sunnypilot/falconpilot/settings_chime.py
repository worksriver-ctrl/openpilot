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


def format_request(revision, now=None):
  return f"{int(revision)} {int(time.time() if now is None else now)}"


def parse_request(content):
  try:
    rev_s, ts_s = str(content).strip().split()
    return int(rev_s), int(ts_s)
  except Exception:
    return None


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


def request_chime(params, revision):
  """反映成功後に呼ぶ。失敗しても設定反映自体は止めない。"""
  try:
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import _write_fallback
    return bool(_write_fallback(params, CHIME_KEY, format_request(revision)))
  except Exception:
    return False


def read_request(params):
  try:
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import _read_fallback
    return _read_fallback(params, CHIME_KEY)
  except Exception:
    return None
