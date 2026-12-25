"""FalconPilot 前方車認識音: 止まっている前車を認識したら音で知らせる。

信号待ち等で前方に止まっている車をデバイスが認識しているかを
ドライバーが不安に感じるため、停止・低速の前方車 (radarState leadOne)
を安定して検知した時点で1回だけ確認音を鳴らす。制御には一切触れない。

鳴らし過ぎ防止:
- 検知が STABLE_S 続いて初めて鳴らす（単発の誤検知・ちらつきでは鳴らない）
- 同じ前車に対しては1回だけ。前車が消える／流れ出すまで再武装しない
- 最小間隔 COOLDOWN_S（渋滞のストップ＆ゴーで連打しない）
- 走行制御OFF・無効な検知値では鳴らさない（fail-closed）
警告音との優先順位・QuietMode は soundd 側で担保する。
"""
from __future__ import annotations

import math

PARAM_LEAD_CHIME = "FalconLeadChimeEnabled"  # 既定ON、fallbackでOFF化可能

STABLE_S = 0.5          # 安定検知とみなす継続時間
REARM_ABSENT_S = 2.0    # 前車消失がこれだけ続いたら再武装
REARM_MOVING_S = 1.0    # 前車が流れ出した状態が続いたら再武装
COOLDOWN_S = 15.0       # 鳴らす最小間隔
MAX_DREL_M = 60.0       # これより遠い前車では鳴らさない
MIN_DREL_M = 2.0
MAX_YREL_M = 1.8        # 自車線内とみなす横ずれ
MAX_VLEAD_MS = 3.0      # 停止・低速とみなす前車速度
MOVING_VLEAD_MS = 5.0   # 流れ出したとみなす前車速度
MIN_VEGO_MS = 0.5       # 自車がほぼ止まっている時は鳴らさない


def _finite(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return value if math.isfinite(value) else None


def is_stopped_lead(*, enabled, status, d_rel_m, y_rel_m, v_lead_ms, v_ego_ms):
  """停止・低速の前方車を認識している状態か（純粋判定）。"""
  if enabled is not True or status is not True:
    return False
  d_rel = _finite(d_rel_m)
  y_rel = _finite(y_rel_m)
  v_lead = _finite(v_lead_ms)
  v_ego = _finite(v_ego_ms)
  if None in (d_rel, y_rel, v_lead, v_ego):
    return False
  return (MIN_DREL_M <= d_rel <= MAX_DREL_M
          and abs(y_rel) <= MAX_YREL_M
          and -1.0 <= v_lead <= MAX_VLEAD_MS
          and v_ego >= MIN_VEGO_MS
          and v_ego > v_lead)  # 近づいている場面だけ知らせる


class LeadChime:
  """20Hz程度で update() を呼び、True が返った時だけ1回鳴らす。"""

  def __init__(self):
    self._stable_since = None
    self._chimied = False        # 現在の前車エピソードで鳴らし済みか
    self._absent_since = None
    self._moving_since = None
    self._last_chime_t = None

  def _rearm(self):
    self._chimied = False
    self._stable_since = None
    self._absent_since = None
    self._moving_since = None

  def update(self, now, *, enabled, status, d_rel_m, y_rel_m, v_lead_ms, v_ego_ms):
    now = _finite(now)
    if now is None:
      return False
    v_lead = _finite(v_lead_ms)

    if is_stopped_lead(enabled=enabled, status=status, d_rel_m=d_rel_m,
                       y_rel_m=y_rel_m, v_lead_ms=v_lead_ms, v_ego_ms=v_ego_ms):
      self._absent_since = None
      self._moving_since = None
      if self._chimied:
        return False
      if self._stable_since is None:
        self._stable_since = now
        return False
      if now - self._stable_since < STABLE_S:
        return False
      if self._last_chime_t is not None and now - self._last_chime_t < COOLDOWN_S:
        # クールダウン中は鳴らさず、このエピソードは鳴らし済み扱い
        # （渋滞で間隔を空けて遅れて鳴る方が分かりにくいため）。
        self._chimied = True
        return False
      self._chimied = True
      self._last_chime_t = now
      return True

    # 停止・低速の前車ではない: 再武装条件を見る
    self._stable_since = None
    if status is True and v_lead is not None and v_lead > MOVING_VLEAD_MS:
      self._absent_since = None
      if self._moving_since is None:
        self._moving_since = now
      elif now - self._moving_since >= REARM_MOVING_S:
        self._rearm()
    else:
      self._moving_since = None
      if self._absent_since is None:
        self._absent_since = now
      elif now - self._absent_since >= REARM_ABSENT_S:
        self._rearm()
    return False
