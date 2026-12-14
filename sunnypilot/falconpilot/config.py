from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(os.getenv("FALCONPILOT_CONFIG_PATH", "/data/falconpilot_config.json"))
DEFAULT_CURVE_MODE = "jp_std"
DEFAULT_TL_CAUTION = "cautious"
DEFAULT_JERK_SMOOTH = "soft"


@dataclass(frozen=True)
class CurveProfile:
  mode: str
  # SCC-M (map_controller.py)
  target_jerk: float
  target_offset: float
  # SCC-V (vision_controller.py)
  entering_pred_lat_acc_th: float
  abort_entering_pred_lat_acc_th: float
  a_lat_reg_max: float

  def to_dict(self) -> dict[str, Any]:
    return {
      "mode": self.mode,
      "target_jerk": self.target_jerk,
      "target_offset": self.target_offset,
      "entering_pred_lat_acc_th": self.entering_pred_lat_acc_th,
      "abort_entering_pred_lat_acc_th": self.abort_entering_pred_lat_acc_th,
      "a_lat_reg_max": self.a_lat_reg_max,
    }


@dataclass(frozen=True)
class TrafficLightProfile:
  caution: str
  enabled: bool
  slow_down_dist_scale: float
  slow_down_prob_mult: float
  emergency_urgency_th: float
  green_smooth_launch: bool

  def to_dict(self) -> dict[str, Any]:
    return {
      "caution": self.caution,
      "enabled": self.enabled,
      "slow_down_dist_scale": self.slow_down_dist_scale,
      "slow_down_prob_mult": self.slow_down_prob_mult,
      "emergency_urgency_th": self.emergency_urgency_th,
      "green_smooth_launch": self.green_smooth_launch,
    }


@dataclass(frozen=True)
class StopSmoothProfile:
  jerk_smooth: str
  enabled: bool
  margin_m: float                 # extra stopping margin behind stopped lead/motorcycle (0.0..2.5m)
  low_speed_v_max: float          # m/s (~10 km/h = 2.8 m/s)
  min_decel_at_stop: float        # m/s^2 soft decel floor near 0 m/s
  min_decel_at_entry: float       # m/s^2 soft decel floor at low_speed_v_max
  max_decel_step: float           # max negative accel change per 0.05s step
  emergency_bypass_accel: float   # bypass smoothing if target <= this (emergency brake)

  def to_dict(self) -> dict[str, Any]:
    return {
      "jerk_smooth": self.jerk_smooth,
      "enabled": self.enabled,
      "margin_m": self.margin_m,
      "low_speed_v_max": self.low_speed_v_max,
      "min_decel_at_stop": self.min_decel_at_stop,
      "min_decel_at_entry": self.min_decel_at_entry,
      "max_decel_step": self.max_decel_step,
      "emergency_bypass_accel": self.emergency_bypass_accel,
    }


@dataclass(frozen=True)
class ResidentialLimitProfile:
  enabled: bool
  cap_kph: float                  # 30.0 km/h (2026-09 Japan statutory residential speed limit)
  zero_plus_offset_in_zone30: bool
  max_road_width_m: float         # narrow road width threshold (< 5.8m)
  centerline_prob_th: float       # right lane line prob below this => no centerline (JP LHT)
  mode: str = "notify"            # "notify": detect and log only (default) / "assist": actually cap the speed limit

  def to_dict(self) -> dict[str, Any]:
    return {
      "enabled": self.enabled,
      "cap_kph": self.cap_kph,
      "zero_plus_offset_in_zone30": self.zero_plus_offset_in_zone30,
      "max_road_width_m": self.max_road_width_m,
      "centerline_prob_th": self.centerline_prob_th,
      "mode": self.mode,
    }

@dataclass(frozen=True)
class IntersectionSlowdownProfile:
  mode: str = "off"
  target_kph: float = 20.0

  def to_dict(self) -> dict[str, Any]:
    return {
      "mode": self.mode,
      "target_kph": self.target_kph,
    }

@dataclass(frozen=True)
class LimitSpeedFollowProfile:
  mode: str = "off"
  max_raise_kph: float = 20.0
  max_speed_kph: float = 80.0

  def to_dict(self) -> dict[str, Any]:
    return {
      "mode": self.mode,
      "max_raise_kph": self.max_raise_kph,
      "max_speed_kph": self.max_speed_kph,
    }


@dataclass(frozen=True)
class UphillAssistProfile:
  mode: str = "off"

  def to_dict(self) -> dict[str, Any]:
    return {
      "mode": self.mode,
    }

UphillAssist = UphillAssistProfile



CURVE_PROFILES: dict[str, CurveProfile] = {
  "stock": CurveProfile(
    mode="stock",
    target_jerk=-0.6,
    target_offset=1.0,
    entering_pred_lat_acc_th=1.3,
    abort_entering_pred_lat_acc_th=1.1,
    a_lat_reg_max=2.0,
  ),
  "jp_std": CurveProfile(
    mode="jp_std",
    target_jerk=-0.45,
    target_offset=2.0,
    entering_pred_lat_acc_th=1.0,
    abort_entering_pred_lat_acc_th=0.8,
    a_lat_reg_max=1.65,
  ),
  "gentle": CurveProfile(
    mode="gentle",
    target_jerk=-0.35,
    target_offset=2.8,
    entering_pred_lat_acc_th=0.85,
    abort_entering_pred_lat_acc_th=0.65,
    a_lat_reg_max=1.4,
  ),
}

_TL_BASE_PROFILES: dict[str, tuple[float, float, float]] = {
  # caution: (slow_down_dist_scale, slow_down_prob_mult, emergency_urgency_th)
  "standard": (1.0, 0.80, 0.70),
  "cautious": (1.18, 0.62, 0.58),
  "strict": (1.35, 0.48, 0.48),
}

_STOP_SMOOTH_PROFILES: dict[str, StopSmoothProfile] = {
  "normal": StopSmoothProfile(
    jerk_smooth="normal",
    enabled=False,
    margin_m=0.0,
    low_speed_v_max=2.8,
    min_decel_at_stop=-3.5,
    min_decel_at_entry=-3.5,
    max_decel_step=9.9,
    emergency_bypass_accel=-2.2,
  ),
  "soft": StopSmoothProfile(
    jerk_smooth="soft",
    enabled=True,
    margin_m=1.2,
    low_speed_v_max=2.8,
    min_decel_at_stop=-1.15,
    min_decel_at_entry=-2.0,
    max_decel_step=0.06,
    emergency_bypass_accel=-2.2,
  ),
  "extra_soft": StopSmoothProfile(
    jerk_smooth="extra_soft",
    enabled=True,
    margin_m=1.2,
    low_speed_v_max=2.8,
    min_decel_at_stop=-0.85,
    min_decel_at_entry=-1.7,
    max_decel_step=0.04,
    emergency_bypass_accel=-2.2,
  ),
}

_cache_key: tuple[str, int, int] | None = None
_cache_data: dict[str, Any] = {}


def get_config_path() -> Path:
  return Path(os.getenv("FALCONPILOT_CONFIG_PATH", str(CONFIG_PATH)))


def load_falconpilot_config(path: Path | None = None) -> dict[str, Any]:
  """Load Falcon Pilot JSON config with stat-based caching. Never raises."""
  global _cache_key, _cache_data
  cfg_path = path or get_config_path()
  try:
    st = cfg_path.stat()
    key = (str(cfg_path), st.st_mtime_ns, st.st_size)
    if key == _cache_key:
      return _cache_data
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
      _cache_key = key
      _cache_data = raw
      return _cache_data
  except FileNotFoundError:
    _cache_key = None
    _cache_data = {}
  except Exception:
    # Keep last known good config or empty fallback on transient/corrupt read
    pass
  return _cache_data


def get_curve_profile(path: Path | None = None) -> CurveProfile:
  cfg = load_falconpilot_config(path)
  curve = cfg.get("curve") if isinstance(cfg, dict) else None
  mode = curve.get("mode") if isinstance(curve, dict) else None
  if isinstance(mode, str) and mode in CURVE_PROFILES:
    return CURVE_PROFILES[mode]
  return CURVE_PROFILES[DEFAULT_CURVE_MODE]


def get_traffic_light_profile(path: Path | None = None) -> TrafficLightProfile:
  cfg = load_falconpilot_config(path)
  tl = cfg.get("traffic_light") if isinstance(cfg, dict) else None
  enabled = bool(tl.get("enabled", True)) if isinstance(tl, dict) else True
  caution = tl.get("caution") if isinstance(tl, dict) else None
  if not isinstance(caution, str) or caution not in _TL_BASE_PROFILES:
    caution = DEFAULT_TL_CAUTION
  green_smooth = bool(tl.get("green_smooth_launch", True)) if isinstance(tl, dict) else True

  if not enabled:
    scale, prob_mult, urg_th = _TL_BASE_PROFILES["standard"]
    return TrafficLightProfile(
      caution="standard",
      enabled=False,
      slow_down_dist_scale=scale,
      slow_down_prob_mult=prob_mult,
      emergency_urgency_th=urg_th,
      green_smooth_launch=False,
    )

  scale, prob_mult, urg_th = _TL_BASE_PROFILES[caution]
  return TrafficLightProfile(
    caution=caution,
    enabled=True,
    slow_down_dist_scale=scale,
    slow_down_prob_mult=prob_mult,
    emergency_urgency_th=urg_th,
    green_smooth_launch=green_smooth,
  )


def get_stop_smooth_profile(path: Path | None = None) -> StopSmoothProfile:
  cfg = load_falconpilot_config(path)
  sl = cfg.get("stop_line") if isinstance(cfg, dict) else None
  enabled = bool(sl.get("enabled", True)) if isinstance(sl, dict) else True
  if not enabled:
    return _STOP_SMOOTH_PROFILES["normal"]
  mode = sl.get("jerk_smooth") if isinstance(sl, dict) else None
  if not isinstance(mode, str) or mode not in _STOP_SMOOTH_PROFILES:
    mode = DEFAULT_JERK_SMOOTH
  base = _STOP_SMOOTH_PROFILES[mode]
  try:
    margin_m = float(sl.get("margin_m", 1.2)) if isinstance(sl, dict) else 1.2
  except Exception:
    margin_m = 1.2
  margin_m = max(0.0, min(2.5, margin_m))
  return StopSmoothProfile(
    jerk_smooth=base.jerk_smooth,
    enabled=base.enabled,
    margin_m=margin_m,
    low_speed_v_max=base.low_speed_v_max,
    min_decel_at_stop=base.min_decel_at_stop,
    min_decel_at_entry=base.min_decel_at_entry,
    max_decel_step=base.max_decel_step,
    emergency_bypass_accel=base.emergency_bypass_accel,
  )


def apply_stop_margin_to_lead(x_lead: float, v_lead: float, path: Path | None = None) -> float:
  """Add extra stopping margin behind stopped/slow leads (e.g. motorcycles at traffic lights).

  Full margin applies at v_lead <= 3.0 m/s (~10.8 km/h), linearly fading to 0 by 10.0 m/s (36 km/h).
  """
  prof = get_stop_smooth_profile(path)
  if prof.margin_m <= 0.0:
    return x_lead
  if v_lead >= 10.0:
    return x_lead
  fade = 1.0 if v_lead <= 3.0 else (10.0 - v_lead) / 7.0
  # The 0.5 m floor keeps the MPC away from zero distance, but it must never move the lead
  # FARTHER than it really is (x_lead < 0.5 used to become 0.5 = less braking). Claude 2026-12-06
  return min(x_lead, max(0.5, x_lead - prof.margin_m * fade))


# --- Safety bounds for the low-speed stop smoothing (Claude 2026-12-06) ---
# The smoothing may make braking SOFTER than the planner asked only when a short look-ahead shows the
# softer stop still ends at a safe place. Otherwise the planner's braking passes through unchanged.
SMOOTH_MIN_GAP_M = 6.0          # with a tracked lead: the softened stop must end at least this far behind it (= stock STOP_DISTANCE, never closer than stock)
SMOOTH_NO_LEAD_EXTRA_M = 0.3    # without a tracked lead (stop line, model stop): softening may add at most this much stopping distance
SMOOTH_LEAD_HARD_BRAKE = 6.0    # m/s^2, assume the lead could brake this hard
SMOOTH_ACTUATOR_DELAY_S = 0.25  # s, from braking request to the wheels
_SMOOTH_DT = 0.05
_SMOOTH_MAX_STEPS = 240         # 12 s look-ahead cap


def _soft_value(a_req: float, a_prev: float, v: float, p: StopSmoothProfile) -> float:
  """The original (v1) smoothing rule for one step: soft decel floor + limited braking increase."""
  ratio = max(0.0, min(1.0, v / max(p.low_speed_v_max, 0.1)))
  soft_floor = p.min_decel_at_stop + (p.min_decel_at_entry - p.min_decel_at_stop) * ratio
  a = max(a_req, soft_floor)
  if a_prev > a:
    a = max(a, a_prev - p.max_decel_step)
  return a


def _stop_distance(v0: float, a_req: float, a_prev: float, p: StopSmoothProfile | None) -> float:
  """Distance needed to stop from v0 if the planner keeps asking for a_req (p=None: no smoothing).
  Returns inf when the car would not stop within the look-ahead."""
  v = max(0.0, v0)
  d = v * SMOOTH_ACTUATOR_DELAY_S
  a = a_prev
  for _ in range(_SMOOTH_MAX_STEPS):
    if v <= 0.0:
      return d
    if p is not None and v < p.low_speed_v_max and a_req > p.emergency_bypass_accel:
      a = _soft_value(a_req, a, v, p)
    else:
      a = a_req
    a = min(a, 0.0)
    v_next = v + a * _SMOOTH_DT
    if v_next <= 0.0:
      d += v * v / (2.0 * max(-a, 1e-3))
      return d
    d += (v + v_next) * 0.5 * _SMOOTH_DT
    v = v_next
  return float("inf")


def apply_low_speed_smoothing(
  output_a_target: float,
  prev_output_a_target: float,
  v_ego: float,
  fcw: bool = False,
  force_slow_decel: bool = False,
  path: Path | None = None,
  *,
  lead_d: float | None = None,
  lead_v: float | None = None,
) -> float:
  """Apply low-speed (<=10 km/h) stop jerk smoothing and gentle green-light launch.

  SAFETY: Never softens emergency braking (FCW, force_slow_decel, or hard decel <= emergency_bypass_accel).
  SAFETY (2026-12-06): softens other braking only when the softer stop is shown to end
    - at least SMOOTH_MIN_GAP_M behind a tracked lead (lead_d / lead_v from radarState.leadOne), or
    - without a tracked lead, at most SMOOTH_NO_LEAD_EXTRA_M farther than the planner's own stop.
  Checked again every cycle, so as soon as the gap gets tight the planner's braking is used as is.
  """
  if fcw or force_slow_decel:
    return output_a_target

  stop_p = get_stop_smooth_profile(path)
  if stop_p.enabled and output_a_target < 0.0 and v_ego < stop_p.low_speed_v_max:
    if output_a_target > stop_p.emergency_bypass_accel:
      smoothed = _soft_value(output_a_target, prev_output_a_target, v_ego, stop_p)
      if smoothed <= output_a_target + 1e-6:
        return output_a_target  # nothing softer than the plan
      d_soft = _stop_distance(v_ego, output_a_target, prev_output_a_target, stop_p)
      if lead_d is not None:
        v_l = max(0.0, lead_v or 0.0)
        room = lead_d + v_l * v_l / (2.0 * SMOOTH_LEAD_HARD_BRAKE) - SMOOTH_MIN_GAP_M
        return smoothed if d_soft <= room else output_a_target
      d_raw = _stop_distance(v_ego, output_a_target, prev_output_a_target, None)
      if d_raw == float("inf"):
        return smoothed if d_soft == float("inf") else output_a_target
      return smoothed if d_soft - d_raw <= SMOOTH_NO_LEAD_EXTRA_M else output_a_target
    return output_a_target

  tl_p = get_traffic_light_profile(path)
  if tl_p.green_smooth_launch and output_a_target > 0.0 and v_ego < 3.5:
    ratio = max(0.0, min(1.0, v_ego / 3.5))
    max_launch_accel = 0.95 + (1.45 - 0.95) * ratio
    return min(output_a_target, max_launch_accel)

  return output_a_target


def get_residential_limit_profile(path: Path | None = None) -> ResidentialLimitProfile:
  cfg = load_falconpilot_config(path)
  res = cfg.get("residential_zone") if isinstance(cfg, dict) else None
  enabled = bool(res.get("enabled", True)) if isinstance(res, dict) else True
  zero_plus = bool(res.get("zero_plus_offset_in_zone30", True)) if isinstance(res, dict) else True
  try:
    cap_kph = float(res.get("cap_kph", 30.0)) if isinstance(res, dict) else 30.0
  except Exception:
    cap_kph = 30.0
  cap_kph = max(20.0, min(40.0, cap_kph))
  mode = res.get("mode", "notify") if isinstance(res, dict) else "notify"
  if mode not in ("notify", "assist"):
    mode = "notify"
  return ResidentialLimitProfile(
    enabled=enabled,
    cap_kph=cap_kph,
    zero_plus_offset_in_zone30=zero_plus,
    max_road_width_m=5.8,
    centerline_prob_th=0.35,
    mode=mode,
  )


def get_intersection_slowdown_profile(path: Path | None = None) -> IntersectionSlowdownProfile:
  cfg = load_falconpilot_config(path)
  isp = cfg.get("intersection_slowdown") if isinstance(cfg, dict) else None
  mode = isp.get("mode", "off") if isinstance(isp, dict) else "off"
  if mode not in ("off", "notify", "assist"):
    mode = "off"
  try:
    target_kph = float(isp.get("target_kph", 20.0)) if isinstance(isp, dict) else 20.0
  except Exception:
    target_kph = 20.0
  target_kph = max(5.0, min(20.0, target_kph))
  return IntersectionSlowdownProfile(mode=mode, target_kph=target_kph)

def get_limit_speed_follow_profile(path: Path | None = None) -> LimitSpeedFollowProfile:
  cfg = load_falconpilot_config(path)
  lsf = cfg.get("limit_speed_follow") if isinstance(cfg, dict) else None
  mode = lsf.get("mode", "off") if isinstance(lsf, dict) else "off"
  if mode not in ("off", "notify"):
    mode = "off"
  try:
    max_raise_kph = float(lsf.get("max_raise_kph", 20.0)) if isinstance(lsf, dict) else 20.0
  except Exception:
    max_raise_kph = 20.0
  try:
    max_speed_kph = float(lsf.get("max_speed_kph", 80.0)) if isinstance(lsf, dict) else 80.0
  except Exception:
    max_speed_kph = 80.0
  return LimitSpeedFollowProfile(mode=mode, max_raise_kph=max_raise_kph, max_speed_kph=max_speed_kph)


def get_uphill_assist_profile(path: Path | None = None) -> UphillAssistProfile:
  cfg = load_falconpilot_config(path)
  ua = cfg.get("uphill_assist") if isinstance(cfg, dict) else None
  mode = ua.get("mode", "off") if isinstance(ua, dict) else "off"
  if mode not in ("off", "notify", "assist"):
    mode = "off"
  return UphillAssistProfile(mode=mode)

class ResidentialRoadGuard:
  """Japan 2026-09 residential road (no centerline) 30 km/h statutory limit guard with hysteresis."""

  ENTER_FRAMES = 40   # ~2.0 s at 20 Hz
  EXIT_FRAMES = 30    # ~1.5 s at 20 Hz

  def __init__(self, path: Path | None = None):
    self._path = path
    self.active = False
    self._enter_cnt = 0
    self._exit_cnt = 0

  def apply(
    self,
    speed_limit_ms: float,
    speed_limit_offset_ms: float,
    centerline_prob: float | None,
    road_width_m: float | None,
  ) -> tuple[float, float]:
    """Return adjusted (speed_limit_ms, speed_limit_offset_ms)."""
    prof = get_residential_limit_profile(self._path)
    if not prof.enabled:
      self.active = False
      self._enter_cnt = 0
      self._exit_cnt = 0
      return speed_limit_ms, speed_limit_offset_ms

    cap_ms = prof.cap_kph / 3.6

    # 1. Explicit sign / map speed limit present -> posted limit takes legal priority
    if speed_limit_ms > 0.0:
      self.active = False
      self._enter_cnt = 0
      self._exit_cnt = 0
      # In 30 km/h (or lower) zones, suppress positive offset so we never exceed 30 km/h (assist mode only)
      if prof.mode == "assist" and prof.zero_plus_offset_in_zone30 and speed_limit_ms <= cap_ms + 0.1 and speed_limit_offset_ms > 0.0:
        speed_limit_offset_ms = 0.0
      return speed_limit_ms, speed_limit_offset_ms

    # 2. Unposted road: check Japan residential criteria (no centerline + narrow road)
    is_narrow_no_centerline = (
      centerline_prob is not None
      and road_width_m is not None
      and centerline_prob < prof.centerline_prob_th
      and 2.0 <= road_width_m < prof.max_road_width_m
    )
    if is_narrow_no_centerline:
      self._enter_cnt += 1
      self._exit_cnt = 0
      if self._enter_cnt >= self.ENTER_FRAMES:
        self.active = True
    else:
      self._enter_cnt = 0
      if self.active:
        self._exit_cnt += 1
        if self._exit_cnt >= self.EXIT_FRAMES:
          self.active = False

    if self.active and prof.mode == "assist":
      adj_offset = min(speed_limit_offset_ms, 0.0) if prof.zero_plus_offset_in_zone30 else speed_limit_offset_ms
      return cap_ms, adj_offset

    return speed_limit_ms, speed_limit_offset_ms
