"""Fail-closed classical visual detectors for traffic signals and stop lines.

Observation-only (zero control output, zero external model weights).
Provides:
1. SignalDetectorBackend protocol (pluggable backend interface so a vetted
   lightweight ONNX/TFLite/QNN model could be integrated later if authorized).
2. ClassicalSignalDetector:
   - Scans upper/mid-upper road ROI for dark signal housings containing bright
     red, yellow, or green lamps (supports both Japan horizontal 3-lamp and
     snow-region vertical 3-lamp housings).
   - Rejects unframed saturated blobs (tail lights, shop signs) unless surrounded
     by dark housing contrast.
   - Detects red + secondary green lit cue within the same housing and flags
     `arrow_candidate=True` + `possible_false_positive` rather than guessing
     arrow direction (critical Japan 矢印信号 safety nuance).
   - Rejects glare/whiteout, blackout, corrupt, and ambiguous frames fail-closed.
3. detect_stop_line_visual:
   - Scans lower ego-lane ROI (lane-edge-bounded when valid modelV2 lanes exist),
     detects horizontal white stop bars, and suppresses repeating zebra crosswalk
     stripes fail-closed.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol

from .schema import is_finite_number

try:
    from PIL import Image as _PILImage
except Exception:  # pragma: no cover
    _PILImage = None


@dataclass(frozen=True)
class SignalCue:
    color: str  # "red", "yellow", "green", "unknown"
    confidence: float
    bbox_norm: tuple[float, float, float, float]
    orientation: str  # "horizontal", "vertical", "unknown"
    evidence_sources: tuple[str, ...]
    arrow_candidate: bool = False
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


@dataclass(frozen=True)
class StopLineCue:
    confidence: float
    bbox_norm: tuple[float, float, float, float]
    evidence_sources: tuple[str, ...]
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


class SignalDetectorBackend(Protocol):
    """Pluggable detector interface for observation-only traffic-signal backends."""

    def detect(
        self, frame: Any, *, camera_name: str = "roadCameraState"
    ) -> tuple[list[SignalCue], str | None]:
        ...


def extract_rgb_grid(
    frame: Any,
    *,
    max_width: int = 160,
    max_height: int = 120,
) -> tuple[int, int, bytes] | None:
    """Convert PIL Image, dict{width,height,rgb_bytes}, or HxWx3 array to (w, h, rgb_bytes)."""
    if frame is None:
        return None

    if _PILImage is not None and isinstance(frame, _PILImage.Image):
        try:
            w, h = frame.size
            if w < 16 or h < 16:
                return None
            img = frame.convert("RGB")
            if w > max_width or h > max_height:
                scale = min(max_width / w, max_height / h)
                nw = max(16, int(round(w * scale)))
                nh = max(16, int(round(h * scale)))
                img = img.resize((nw, nh), _PILImage.Resampling.BILINEAR)
                w, h = nw, nh
            return (w, h, img.tobytes())
        except Exception:
            return None

    if isinstance(frame, dict):
        w = frame.get("width")
        h = frame.get("height")
        raw = frame.get("rgb_bytes")
        if (
            isinstance(w, int)
            and not isinstance(w, bool)
            and isinstance(h, int)
            and not isinstance(h, bool)
            and w >= 16
            and h >= 16
            and isinstance(raw, (bytes, bytearray))
            and len(raw) == w * h * 3
        ):
            if _PILImage is not None and (w > max_width or h > max_height):
                try:
                    img = _PILImage.frombytes("RGB", (w, h), bytes(raw))
                    scale = min(max_width / w, max_height / h)
                    nw = max(16, int(round(w * scale)))
                    nh = max(16, int(round(h * scale)))
                    img = img.resize((nw, nh), _PILImage.Resampling.BILINEAR)
                    return (nw, nh, img.tobytes())
                except Exception:
                    return None
            if w > max_width or h > max_height:
                scale = min(max_width / w, max_height / h)
                nw = max(16, int(round(w * scale)))
                nh = max(16, int(round(h * scale)))
                buf = bytearray(nw * nh * 3)
                for ny in range(nh):
                    sy = min(h - 1, int(ny * h / nh))
                    row_off = sy * w * 3
                    dst_off = ny * nw * 3
                    for nx in range(nw):
                        sx = min(w - 1, int(nx * w / nw))
                        si = row_off + sx * 3
                        di = dst_off + nx * 3
                        buf[di : di + 3] = raw[si : si + 3]
                return (nw, nh, bytes(buf))
            return (w, h, bytes(raw))
        return None

    shape = getattr(frame, "shape", None)
    tobytes = getattr(frame, "tobytes", None)
    if isinstance(shape, tuple) and len(shape) == 3 and shape[2] == 3 and callable(tobytes):
        h, w, _ = shape
        if not (isinstance(w, int) and isinstance(h, int) and w >= 16 and h >= 16):
            return None
        try:
            raw = tobytes()
            if len(raw) != w * h * 3:
                return None
            return extract_rgb_grid(
                {"width": w, "height": h, "rgb_bytes": raw},
                max_width=max_width,
                max_height=max_height,
            )
        except Exception:
            return None

    return None


def frame_quality_ok(w: int, h: int, raw: bytes) -> tuple[bool, str | None, float]:
    """Fail-closed exposure/glare/blackout gate."""
    n_px = w * h
    if n_px == 0 or len(raw) != n_px * 3:
        return (False, "invalid_buffer", 0.0)
    total_luma = 0.0
    very_bright = 0
    very_dark = 0
    step = max(1, n_px // 2000)
    sampled = 0
    for idx in range(0, n_px, step):
        off = idx * 3
        r, g, b = raw[off], raw[off + 1], raw[off + 2]
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        total_luma += luma
        if luma >= 245.0:
            very_bright += 1
        elif luma <= 10.0:
            very_dark += 1
        sampled += 1
    mean_luma = total_luma / max(1, sampled)
    if very_bright / max(1, sampled) >= 0.70 or mean_luma >= 238.0:
        return (False, "frame_whiteout_or_glare", mean_luma)
    if very_dark / max(1, sampled) >= 0.92 or mean_luma <= 12.0:
        return (False, "frame_blackout_or_occluded", mean_luma)
    return (True, None, mean_luma)


def _classify_lamp_pixel(r: int, g: int, b: int) -> int:
    """Classify a bright saturated lamp pixel: 1=red, 2=yellow, 3=green (incl. Japan blue-green), 0=none."""
    # Red lamp: strong R, clearly above G and B
    if r >= 175 and (r - g) >= 70 and (r - b) >= 70 and g <= 135 and b <= 135:
        return 1
    # Yellow/Amber lamp: strong R and G, low B
    if r >= 175 and g >= 145 and b <= 95 and abs(r - g) <= 65 and (min(r, g) - b) >= 75:
        return 2
    # Green / Japan blue-green ("青信号") lamp: strong G (and optionally high B), low R
    if g >= 150 and r <= 105 and (g - r) >= 65 and b >= 40:
        return 3
    return 0


def _is_dark_housing_pixel(r: int, g: int, b: int) -> bool:
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    sat = max(r, g, b) - min(r, g, b)
    return luma <= 52.0 and sat <= 38


class ClassicalSignalDetector:
    """Classical housing+chromaticity traffic-signal detector (offline v1 baseline)."""

    def detect(
        self,
        frame: Any,
        *,
        camera_name: str = "roadCameraState",
    ) -> tuple[list[SignalCue], str | None]:
        try:
            grid = extract_rgb_grid(frame)
            if grid is None:
                return ([], "missing_or_corrupt_frame")
            w, h, raw = grid
            ok, q_reason, mean_luma = frame_quality_ok(w, h, raw)
            if not ok:
                return ([], q_reason)

            # Upper/mid-upper traffic-signal ROI (above vehicle tail-light band)
            y_min = int(h * 0.03)
            y_max = int(h * 0.55)
            x_min = int(w * 0.04)
            x_max = int(w * 0.96)

            # Build dark-housing mask (excluding lamp pixels which sit INSIDE housing)
            lamp_map = bytearray(w * h)
            dark_map = bytearray(w * h)
            for y in range(y_min, y_max):
                row_off = y * w
                for x in range(x_min, x_max):
                    off = (row_off + x) * 3
                    r, g, b = raw[off], raw[off + 1], raw[off + 2]
                    code = _classify_lamp_pixel(r, g, b)
                    if code:
                        lamp_map[row_off + x] = code
                    elif _is_dark_housing_pixel(r, g, b):
                        dark_map[row_off + x] = 1

            # Extract connected dark-housing + embedded-lamp components
            combined = bytearray(w * h)
            for idx in range(y_min * w, y_max * w):
                if dark_map[idx] or lamp_map[idx]:
                    combined[idx] = 1

            visited = bytearray(w * h)
            cues: list[SignalCue] = []
            min_housing_area = max(36, int(w * h * 0.0022))
            max_housing_area = int(w * h * 0.14)

            for sy in range(y_min, y_max):
                s_row = sy * w
                for sx in range(x_min, x_max):
                    s_idx = s_row + sx
                    if not combined[s_idx] or visited[s_idx]:
                        continue
                    q = deque([(sx, sy)])
                    visited[s_idx] = 1
                    bx0 = bx1 = sx
                    by0 = by1 = sy
                    dark_cnt = 0
                    color_counts = {1: 0, 2: 0, 3: 0}
                    color_ys = {1: [], 2: [], 3: []}
                    color_xs = {1: [], 2: [], 3: []}
                    total_cnt = 0
                    while q:
                        cx, cy = q.popleft()
                        c_idx = cy * w + cx
                        total_cnt += 1
                        if dark_map[c_idx]:
                            dark_cnt += 1
                        lc = lamp_map[c_idx]
                        if lc:
                            color_counts[lc] += 1
                            color_xs[lc].append(cx)
                            color_ys[lc].append(cy)
                        if cx < bx0:
                            bx0 = cx
                        if cx > bx1:
                            bx1 = cx
                        if cy < by0:
                            by0 = cy
                        if cy > by1:
                            by1 = cy
                        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                            if x_min <= nx < x_max and y_min <= ny < y_max:
                                n_idx = ny * w + nx
                                if combined[n_idx] and not visited[n_idx]:
                                    visited[n_idx] = 1
                                    q.append((nx, ny))

                    if total_cnt < min_housing_area or total_cnt > max_housing_area:
                        continue
                    bw = bx1 - bx0 + 1
                    bh = by1 - by0 + 1
                    if bw < 6 or bh < 6:
                        continue

                    # Require real dark housing framing (rejects bare unframed tail lights/signs)
                    dark_frac = dark_cnt / float(total_cnt)
                    if dark_frac < 0.42:
                        continue
                    fill_ratio = total_cnt / float(bw * bh)
                    if fill_ratio < 0.55:
                        continue

                    # Determine housing orientation (horizontal Japan 3-lamp vs vertical snow-region)
                    aspect = bw / float(bh)
                    if 1.60 <= aspect <= 4.50:
                        orientation = "horizontal"
                    elif 0.22 <= aspect <= 0.65:
                        orientation = "vertical"
                    else:
                        continue  # neither horizontal nor vertical signal housing geometry

                    min_lamp_px = max(6, int(total_cnt * 0.03))
                    active = {k: v for k, v in color_counts.items() if v >= min_lamp_px}
                    if not active:
                        continue

                    # Check lamp size sanity (a single lamp should not flood >55% of housing)
                    lamp_total = sum(active.values())
                    if lamp_total / float(total_cnt) > 0.55:
                        continue

                    code_to_name = {1: "red", 2: "yellow", 3: "green"}
                    fp_reasons: list[str] = []
                    arrow_candidate = False

                    if len(active) == 1:
                        dom_code = next(iter(active))
                        color_name = code_to_name[dom_code]
                    elif set(active.keys()) == {1, 3}:
                        # Red + Green in same housing -> Japan arrow signal (矢印信号) candidate!
                        # Do NOT guess arrow direction; report red + arrow_candidate=True + FP warning.
                        color_name = "red"
                        arrow_candidate = True
                        fp_reasons.append("simultaneous_red_and_green_possible_arrow_signal")
                    else:
                        # Contradictory simultaneous colors (e.g. yellow+green or all three) -> unknown / ambiguous
                        color_name = "unknown"
                        fp_reasons.append("ambiguous_multiple_lamp_colors_active")

                    # Check spatial slot consistency for Japan 3-lamp layouts:
                    # Horizontal (Japan standard): left=green, middle=yellow, right=red
                    # Vertical (snow-region): top=red, middle=yellow, bottom=green
                    slot_match = True
                    if color_name in ("red", "yellow", "green") and not arrow_candidate:
                        dom_code = {"red": 1, "yellow": 2, "green": 3}[color_name]
                        mx = sum(color_xs[dom_code]) / len(color_xs[dom_code])
                        my = sum(color_ys[dom_code]) / len(color_ys[dom_code])
                        rel_x = (mx - bx0) / max(1.0, float(bw - 1))
                        rel_y = (my - by0) / max(1.0, float(bh - 1))
                        if orientation == "horizontal":
                            # Allow standard Japan (green-left, yellow-mid, red-right)
                            if color_name == "green" and rel_x > 0.48:
                                slot_match = False
                            elif color_name == "yellow" and not (0.28 <= rel_x <= 0.72):
                                slot_match = False
                            elif color_name == "red" and rel_x < 0.52:
                                slot_match = False
                        elif orientation == "vertical":
                            if color_name == "red" and rel_y > 0.48:
                                slot_match = False
                            elif color_name == "yellow" and not (0.28 <= rel_y <= 0.72):
                                slot_match = False
                            elif color_name == "green" and rel_y < 0.52:
                                slot_match = False
                        if not slot_match:
                            fp_reasons.append("lamp_position_unexpected_for_japan_housing_order")

                    if mean_luma < 45.0:
                        fp_reasons.append("low_light_night_bloom_risk")

                    base_conf = 0.50 + 0.22 * min(1.0, dark_frac / 0.75) + 0.16 * min(1.0, lamp_total / max(1.0, total_cnt * 0.22))
                    if slot_match and not fp_reasons:
                        base_conf += 0.06
                    if color_name == "unknown":
                        base_conf = min(base_conf, 0.45)
                    conf = max(0.30, min(0.92, base_conf))

                    cues.append(
                        SignalCue(
                            color=color_name,
                            confidence=conf,
                            bbox_norm=(
                                max(0.0, bx0 / w),
                                max(0.0, by0 / h),
                                min(1.0, (bx1 + 1) / w),
                                min(1.0, (by1 + 1) / h),
                            ),
                            orientation=orientation,
                            evidence_sources=(f"camera:{camera_name}:traffic_signal_housing_{orientation}",),
                            arrow_candidate=arrow_candidate,
                            possible_false_positive=bool(fp_reasons),
                            false_positive_reasons=tuple(fp_reasons),
                            details={
                                "aspect_ratio": round(aspect, 3),
                                "dark_housing_frac": round(dark_frac, 3),
                                "lamp_pixels": {code_to_name[k]: v for k, v in active.items()},
                                "slot_order_consistent": slot_match,
                            },
                        )
                    )

            cues.sort(key=lambda c: (not c.possible_false_positive, c.confidence), reverse=True)
            return (cues[:3], None)
        except Exception:
            return ([], "signal_detector_exception_fail_closed")


def _lane_roi_bounds(model_v2: Any, w: int) -> tuple[int, int, tuple[str, ...]] | None:
    if model_v2 is None:
        return (int(w * 0.22), int(w * 0.78), ())
    if not isinstance(model_v2, dict):
        return None
    probs = model_v2.get("laneLineProbs")
    lines = model_v2.get("laneLines")
    if probs is None and lines is None:
        return (int(w * 0.22), int(w * 0.78), ())
    if not isinstance(probs, (list, tuple)) or not isinstance(lines, (list, tuple)):
        return None
    if len(probs) < 3 or len(lines) < 3:
        return None
    p_left, p_right = probs[1], probs[2]
    if not (is_finite_number(p_left) and is_finite_number(p_right)):
        return None
    if not (0.0 <= float(p_left) <= 1.0 and 0.0 <= float(p_right) <= 1.0):
        return None

    def _y0(ln: Any) -> float | None:
        if isinstance(ln, dict):
            ys = ln.get("y")
            if isinstance(ys, (list, tuple)) and len(ys) > 0 and is_finite_number(ys[0]):
                return float(ys[0])
        return None

    yl, yr = _y0(lines[1]), _y0(lines[2])
    if yl is not None and yr is not None:
        lane_w = yr - yl
        if lane_w <= 1.2 or lane_w >= 7.5:
            return None
        if float(p_left) >= 0.4 and float(p_right) >= 0.4:
            return (int(w * 0.20), int(w * 0.80), ("modelV2:laneLines",))
    return (int(w * 0.22), int(w * 0.78), ())


def detect_stop_line_visual(
    frame: Any,
    *,
    model_v2: Any = None,
    camera_name: str = "roadCameraState",
) -> tuple[list[StopLineCue], str | None]:
    """Detect horizontal white stop-line candidates in lower road ROI; suppresses crosswalks."""
    try:
        grid = extract_rgb_grid(frame)
        if grid is None:
            return ([], "missing_or_corrupt_frame")
        w, h, raw = grid
        ok, q_reason, mean_luma = frame_quality_ok(w, h, raw)
        if not ok:
            return ([], q_reason)

        roi = _lane_roi_bounds(model_v2, w)
        if roi is None:
            return ([], "contradictory_modelV2_lane_geometry")
        x0, x1, extra_sources = roi
        roi_w = x1 - x0
        if roi_w < 12:
            return ([], "invalid_roi_width")

        y0 = int(h * 0.58)
        y1 = int(h * 0.90)

        def _is_white(r: int, g: int, b: int) -> bool:
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            sat = max(r, g, b) - min(r, g, b)
            return luma >= 185.0 and sat <= 38

        row_cov: list[float] = []
        row_luma: list[float] = []
        row_trans: list[int] = []
        row_max_run: list[int] = []
        for y in range(y0, y1):
            row_off = y * w
            w_cnt = 0
            luma_sum = 0.0
            prev = False
            trans = 0
            cur = 0
            best = 0
            for x in range(x0, x1):
                off = (row_off + x) * 3
                r, g, b = raw[off], raw[off + 1], raw[off + 2]
                luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
                is_w = _is_white(r, g, b)
                if is_w:
                    w_cnt += 1
                    cur += 1
                    if cur > best:
                        best = cur
                else:
                    cur = 0
                if x > x0 and is_w != prev:
                    trans += 1
                prev = is_w
            row_cov.append(w_cnt / float(roi_w))
            row_luma.append(luma_sum / float(roi_w))
            row_trans.append(trans)
            row_max_run.append(best)

        bands: list[tuple[int, int]] = []
        in_band = False
        b_start = 0
        for i, cov in enumerate(row_cov):
            is_line = cov >= 0.45 and (row_max_run[i] / float(roi_w)) >= 0.38
            if is_line and not in_band:
                in_band = True
                b_start = i
            elif not is_line and in_band:
                bands.append((b_start, i - 1))
                in_band = False
        if in_band:
            bands.append((b_start, len(row_cov) - 1))

        cues: list[StopLineCue] = []
        max_band_rows = max(4, int(h * 0.12))
        for b0, b1 in bands:
            bh = b1 - b0 + 1
            if bh < 2 or bh > max_band_rows:
                continue
            avg_trans = sum(row_trans[b0 : b1 + 1]) / bh
            if avg_trans >= 5.0:
                continue  # zebra crosswalk suppressed
            above = list(range(max(0, b0 - 4), b0))
            below = list(range(b1 + 1, min(len(row_luma), b1 + 5)))
            if not above or not below:
                continue
            band_l = sum(row_luma[b0 : b1 + 1]) / bh
            bg_l = 0.5 * (
                sum(row_luma[i] for i in above) / len(above)
                + sum(row_luma[i] for i in below) / len(below)
            )
            contrast = band_l - bg_l
            if contrast < 45.0:
                continue
            avg_run_frac = sum(row_max_run[b0 : b1 + 1]) / (bh * float(roi_w))
            if avg_run_frac < 0.42:
                continue

            conf = min(0.90, max(0.35, 0.35 + 0.30 * avg_run_frac + 0.25 * min(1.0, contrast / 120.0)))
            fp_reasons: list[str] = []
            if not extra_sources:
                fp_reasons.append("uncalibrated_roi_without_modelV2_lanes")
            if mean_luma < 45.0:
                fp_reasons.append("low_light_headlight_reflection_risk")
            if avg_trans >= 3.0:
                fp_reasons.append("partial_breaks_possible_crosswalk_edge")

            cues.append(
                StopLineCue(
                    confidence=conf,
                    bbox_norm=(
                        max(0.0, x0 / w),
                        max(0.0, (y0 + b0) / h),
                        min(1.0, x1 / w),
                        min(1.0, (y0 + b1 + 1) / h),
                    ),
                    evidence_sources=(f"camera:{camera_name}:horizontal_stop_line",) + extra_sources,
                    possible_false_positive=bool(fp_reasons),
                    false_positive_reasons=tuple(fp_reasons),
                    details={
                        "band_height_px": bh,
                        "longest_run_frac": round(avg_run_frac, 3),
                        "bg_contrast_luma": round(contrast, 2),
                        "avg_transitions": round(avg_trans, 2),
                    },
                )
            )

        cues.sort(key=lambda c: c.confidence, reverse=True)
        return (cues[:1], None)
    except Exception:
        return ([], "stop_line_detector_exception_fail_closed")
