"""Fail-closed visual shadow detectors for Japanese stop signs and stop lines.

Strictly observation-only (NO control output, NO external model weights).
Accepts standard RGB images (PIL.Image.Image, 3D RGB sequence/array, or dict
with width/height/rgb_bytes). Any missing, corrupt, extreme-glare, blackout, or
ambiguous frame fails closed (returns no detection, raises no exception).

1. Stop sign (日本の一時停止標識 — inverted red triangle「止まれ」):
   - Scans upper/mid-upper road ROI (right-side biased for Japan left-hand traffic,
     while also checking upper-left/center with possible_false_positive flagging).
   - Segments saturated red pixels and extracts 4-connected components.
   - Verifies inverted-triangle geometry: upper third significantly wider than lower
     third (taper toward bottom apex), plausible aspect ratio, area, and triangular
     fill factor, rejecting upright triangles, horizontal bars, and tiny tail-light
     blobs.

2. Stop line (停止線 — horizontal white bar across ego lane):
   - Scans lower road ROI, horizontally bounded by valid modelV2 lane/road-edge
     hints when available (or conservative center-lower band otherwise).
   - Identifies a bright, low-saturation white horizontal band spanning sufficient
     lane width with clean contrast above and below.
   - Explicitly rejects repeating zebra crosswalk stripes by counting alternating
     bright/dark column transitions across the candidate band.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

from .schema import is_finite_number

try:
    from PIL import Image as _PILImage
except Exception:  # pragma: no cover - optional runtime fallback
    _PILImage = None


@dataclass(frozen=True)
class VisualCue:
    kind: str  # "stopSign" or "stopLine"
    confidence: float
    evidence_sources: tuple[str, ...]
    bbox_norm: tuple[float, float, float, float]
    possible_false_positive: bool = False
    false_positive_reasons: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


def _extract_rgb_grid(
    frame: Any,
    *,
    max_width: int = 160,
    max_height: int = 120,
) -> tuple[int, int, bytes, str] | None:
    """Convert supported RGB frame representations to downsampled (w, h, rgb_bytes, source_tag).

    Returns None on missing, invalid, or corrupt inputs (fail-closed).
    """
    if frame is None:
        return None

    # 1. PIL Image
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
            return (w, h, img.tobytes(), "pil_rgb")
        except Exception:
            return None

    # 2. Dict descriptor: {"width": int, "height": int, "rgb_bytes": bytes, "camera": str}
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
                    return (nw, nh, img.tobytes(), str(frame.get("camera") or "rgb_bytes"))
                except Exception:
                    return None
            if w > max_width or h > max_height:
                # Pure-Python nearest-neighbor downsampling when PIL is unavailable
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
                return (nw, nh, bytes(buf), str(frame.get("camera") or "rgb_bytes"))
            return (w, h, bytes(raw), str(frame.get("camera") or "rgb_bytes"))
        return None

    # 3. Numpy-like HxWx3 uint8 array (without requiring numpy import)
    shape = getattr(frame, "shape", None)
    tobytes = getattr(frame, "tobytes", None)
    if (
        isinstance(shape, tuple)
        and len(shape) == 3
        and shape[2] == 3
        and callable(tobytes)
    ):
        h, w, _ = shape
        if not (isinstance(w, int) and isinstance(h, int) and w >= 16 and h >= 16):
            return None
        try:
            raw = tobytes()
            if len(raw) != w * h * 3:
                return None
            return _extract_rgb_grid(
                {"width": w, "height": h, "rgb_bytes": raw, "camera": "array_rgb"},
                max_width=max_width,
                max_height=max_height,
            )
        except Exception:
            return None

    return None


def _frame_quality_ok(w: int, h: int, raw: bytes) -> tuple[bool, str | None, float]:
    """Fail-closed exposure/glare/blackout gate. Returns (ok, reason, mean_luma)."""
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


def _is_stop_sign_red(r: int, g: int, b: int) -> bool:
    """Strict saturated red chromaticity suitable for Japanese「止まれ」stop signs."""
    if r < 135:
        return False
    max_gb = g if g >= b else b
    if r - max_gb < 55:
        return False
    if g > int(r * 0.58) or b > int(r * 0.58):
        return False
    return True


def detect_stop_sign_visual(
    frame: Any,
    *,
    camera_name: str = "roadCameraState",
) -> tuple[list[VisualCue], str | None]:
    """Detect Japanese inverted-triangle red stop-sign candidates in an RGB frame.

    Returns (cues, quality_reject_reason). Never raises.
    """
    try:
        grid = _extract_rgb_grid(frame)
        if grid is None:
            return ([], "missing_or_corrupt_frame")
        w, h, raw, _ = grid
        ok, q_reason, mean_luma = _frame_quality_ok(w, h, raw)
        if not ok:
            return ([], q_reason)

        # Upper/mid road ROI (ignore dashboard hood and very top sky fringe)
        y_min = int(h * 0.05)
        y_max = int(h * 0.65)
        x_min = int(w * 0.05)
        x_max = int(w * 0.96)

        mask = bytearray(w * h)
        for y in range(y_min, y_max):
            row_off = y * w
            for x in range(x_min, x_max):
                off = (row_off + x) * 3
                if _is_stop_sign_red(raw[off], raw[off + 1], raw[off + 2]):
                    mask[row_off + x] = 1

        visited = bytearray(w * h)
        cues: list[VisualCue] = []
        min_area = max(18, int(w * h * 0.0012))
        max_area = int(w * h * 0.12)

        for sy in range(y_min, y_max):
            s_row = sy * w
            for sx in range(x_min, x_max):
                s_idx = s_row + sx
                if not mask[s_idx] or visited[s_idx]:
                    continue
                # BFS 4-connected component
                q = deque([(sx, sy)])
                visited[s_idx] = 1
                pts: list[tuple[int, int]] = []
                bx0 = bx1 = sx
                by0 = by1 = sy
                while q:
                    cx, cy = q.popleft()
                    pts.append((cx, cy))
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
                            if mask[n_idx] and not visited[n_idx]:
                                visited[n_idx] = 1
                                q.append((nx, ny))

                area = len(pts)
                if area < min_area or area > max_area:
                    continue

                bw = bx1 - bx0 + 1
                bh = by1 - by0 + 1
                if bw < 6 or bh < 6:
                    continue
                aspect = bw / bh
                # Japanese inverted equilateral triangle has aspect ~1.15; allow perspective margin
                if not (0.72 <= aspect <= 1.65):
                    continue

                # Compute per-row horizontal span to verify INVERTED triangle taper
                # (wide horizontal base at TOP, narrow point/apex at BOTTOM).
                row_min: dict[int, int] = {}
                row_max: dict[int, int] = {}
                for px, py in pts:
                    if py not in row_min or px < row_min[py]:
                        row_min[py] = px
                    if py not in row_max or px > row_max[py]:
                        row_max[py] = px

                top_end = by0 + max(1, bh // 3)
                mid_end = by0 + max(2, (2 * bh) // 3)

                top_spans = [row_max[y] - row_min[y] + 1 for y in range(by0, top_end) if y in row_min]
                mid_spans = [row_max[y] - row_min[y] + 1 for y in range(top_end, mid_end) if y in row_min]
                bot_spans = [row_max[y] - row_min[y] + 1 for y in range(mid_end, by1 + 1) if y in row_min]
                if not top_spans or not mid_spans or not bot_spans:
                    continue

                w_top = sum(top_spans) / len(top_spans)
                w_mid = sum(mid_spans) / len(mid_spans)
                w_bot = sum(bot_spans) / len(bot_spans)

                # Must taper downward: top clearly wider than bottom, and monotonic top > mid > bot
                if not (w_top > w_mid * 1.12 and w_mid > w_bot * 1.15 and w_top >= w_bot * 1.75):
                    continue

                # Also check apex-near bottom row is narrow compared to bounding box width
                apex_span = min(bot_spans)
                if apex_span > bw * 0.48:
                    continue

                # Fill ratio of a triangle (solid or with white 「止まれ」 text inside)
                fill_ratio = area / float(bw * bh)
                if not (0.28 <= fill_ratio <= 0.72):
                    continue

                # Check interior white/light-text pixels inside upper-middle triangle (optional boost)
                white_interior = 0
                interior_checked = 0
                for y in range(by0 + 1, mid_end):
                    if y not in row_min:
                        continue
                    lx, rx = row_min[y], row_max[y]
                    for x in range(lx + 1, rx):
                        interior_checked += 1
                        off = (y * w + x) * 3
                        r, g, b = raw[off], raw[off + 1], raw[off + 2]
                        if r >= 165 and g >= 165 and b >= 165 and (max(r, g, b) - min(r, g, b)) <= 45:
                            white_interior += 1
                white_frac = white_interior / max(1, interior_checked)

                taper_score = min(1.0, (w_top / max(1.0, w_bot) - 1.5) / 2.5)
                aspect_score = max(0.0, 1.0 - abs(aspect - 1.15) / 0.6)
                conf = 0.45 + 0.25 * taper_score + 0.15 * aspect_score + (0.10 if white_frac >= 0.04 else 0.0)
                conf = max(0.30, min(0.92, conf))

                cx_norm = ((bx0 + bx1) * 0.5) / w
                cy_norm = ((by0 + by1) * 0.5) / h
                fp_reasons: list[str] = []
                # In Japan (left-hand traffic), stop signs are typically left-side (curb) or overhead;
                # center-low red triangles can be vehicle warning reflectors/tail-light housings.
                if mean_luma < 45.0:
                    fp_reasons.append("low_light_color_ambiguity")
                if cy_norm > 0.52 and 0.35 <= cx_norm <= 0.65:
                    fp_reasons.append("center_low_possible_vehicle_reflector")
                if white_frac < 0.03:
                    fp_reasons.append("no_white_legend_contrast_confirmed")

                cues.append(
                    VisualCue(
                        kind="stopSign",
                        confidence=conf,
                        evidence_sources=(f"camera:{camera_name}:inverted_triangle_red",),
                        bbox_norm=(
                            max(0.0, bx0 / w),
                            max(0.0, by0 / h),
                            min(1.0, (bx1 + 1) / w),
                            min(1.0, (by1 + 1) / h),
                        ),
                        possible_false_positive=bool(fp_reasons),
                        false_positive_reasons=tuple(fp_reasons),
                        details={
                            "taper_top_over_bot": round(w_top / max(1.0, w_bot), 3),
                            "aspect_ratio": round(aspect, 3),
                            "fill_ratio": round(fill_ratio, 3),
                            "white_legend_frac": round(white_frac, 3),
                            "pixel_area": area,
                        },
                    )
                )

        # Keep strongest candidate per frame (highest confidence, breaking ties by area)
        cues.sort(key=lambda c: (c.confidence, (c.details or {}).get("pixel_area", 0)), reverse=True)
        return (cues[:2], None)
    except Exception:
        return ([], "detector_internal_exception_fail_closed")


def _lane_roi_bounds(model_v2: Any, w: int) -> tuple[int, int, tuple[str, ...]] | None:
    """Extract conservative horizontal pixel bounds from modelV2 laneLines if valid and non-contradictory.

    Returns (x_left, x_right, extra_sources) or None if modelV2 is contradictory.
    """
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

    # Standard openpilot laneLines indices: 1 = ego left lane line, 2 = ego right lane line
    p_left, p_right = probs[1], probs[2]
    if not (is_finite_number(p_left) and is_finite_number(p_right)):
        return None
    if not (0.0 <= float(p_left) <= 1.0 and 0.0 <= float(p_right) <= 1.0):
        return None

    def _lane_y0(line_obj: Any) -> float | None:
        if isinstance(line_obj, dict):
            ys = line_obj.get("y")
            if isinstance(ys, (list, tuple)) and len(ys) > 0 and is_finite_number(ys[0]):
                return float(ys[0])
        return None

    yl = _lane_y0(lines[1])
    yr = _lane_y0(lines[2])
    if yl is not None and yr is not None:
        # In openpilot vehicle frame, +y is right (or -y is left); lane lines must not invert/collapse
        lane_width_m = yr - yl
        if lane_width_m <= 1.2 or lane_width_m >= 7.5:
            return None  # contradictory lane width -> fail-closed
        if float(p_left) >= 0.4 and float(p_right) >= 0.4:
            return (int(w * 0.20), int(w * 0.80), ("modelV2:laneLines",))

    return (int(w * 0.22), int(w * 0.78), ())


def detect_stop_line_visual(
    frame: Any,
    *,
    model_v2: Any = None,
    camera_name: str = "roadCameraState",
) -> tuple[list[VisualCue], str | None]:
    """Detect horizontal white stop-line candidates in the lower ego-lane ROI.

    Suppresses zebra crosswalks (repeating bright/dark vertical bars) and glare.
    Returns (cues, reject_reason). Never raises.
    """
    try:
        grid = _extract_rgb_grid(frame)
        if grid is None:
            return ([], "missing_or_corrupt_frame")
        w, h, raw, _ = grid
        ok, q_reason, mean_luma = _frame_quality_ok(w, h, raw)
        if not ok:
            return ([], q_reason)

        roi_info = _lane_roi_bounds(model_v2, w)
        if roi_info is None:
            return ([], "contradictory_modelV2_lane_geometry")
        x0, x1, extra_sources = roi_info
        roi_w = x1 - x0
        if roi_w < 12:
            return ([], "invalid_roi_width")

        # Lower road ROI (ahead of hood, below horizon)
        y0 = int(h * 0.58)
        y1 = int(h * 0.90)

        def _is_white_paint(r: int, g: int, b: int) -> bool:
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            sat = max(r, g, b) - min(r, g, b)
            return luma >= 185.0 and sat <= 38

        # Row-wise white coverage and transition count (zebra crosswalk detector)
        row_white_frac: list[float] = []
        row_luma: list[float] = []
        row_transitions: list[int] = []
        row_longest_run: list[int] = []
        for y in range(y0, y1):
            row_off = y * w
            white_cnt = 0
            luma_sum = 0.0
            prev_w = False
            transitions = 0
            cur_run = 0
            max_run = 0
            for x in range(x0, x1):
                off = (row_off + x) * 3
                r, g, b = raw[off], raw[off + 1], raw[off + 2]
                luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
                is_w = _is_white_paint(r, g, b)
                if is_w:
                    white_cnt += 1
                    cur_run += 1
                    if cur_run > max_run:
                        max_run = cur_run
                else:
                    cur_run = 0
                if x > x0 and is_w != prev_w:
                    transitions += 1
                prev_w = is_w
            row_white_frac.append(white_cnt / float(roi_w))
            row_luma.append(luma_sum / float(roi_w))
            row_transitions.append(transitions)
            row_longest_run.append(max_run)

        # Find contiguous vertical bands of high horizontal white continuity
        bands: list[tuple[int, int]] = []
        in_band = False
        b_start = 0
        for i, frac in enumerate(row_white_frac):
            is_line_row = frac >= 0.45 and (row_longest_run[i] / float(roi_w)) >= 0.38
            if is_line_row and not in_band:
                in_band = True
                b_start = i
            elif not is_line_row and in_band:
                bands.append((b_start, i - 1))
                in_band = False
        if in_band:
            bands.append((b_start, len(row_white_frac) - 1))

        cues: list[VisualCue] = []
        max_band_rows = max(4, int(h * 0.12))
        for b0, b1 in bands:
            bh = b1 - b0 + 1
            if bh < 2 or bh > max_band_rows:
                continue  # too thin (1px noise) or too thick (white road/snow patch)

            # Zebra crosswalk check: repeating bright/dark bars produce many transitions
            avg_trans = sum(row_transitions[b0 : b1 + 1]) / bh
            if avg_trans >= 5.0:
                continue  # crosswalk pattern suppressed (fail-closed)

            # Contrast check against asphalt immediately above and below the band
            above_idx = list(range(max(0, b0 - 4), b0))
            below_idx = list(range(b1 + 1, min(len(row_luma), b1 + 5)))
            if not above_idx or not below_idx:
                continue
            band_luma = sum(row_luma[b0 : b1 + 1]) / bh
            bg_luma = 0.5 * (
                sum(row_luma[i] for i in above_idx) / len(above_idx)
                + sum(row_luma[i] for i in below_idx) / len(below_idx)
            )
            contrast = band_luma - bg_luma
            if contrast < 45.0:
                continue

            avg_cov = sum(row_white_frac[b0 : b1 + 1]) / bh
            avg_run_frac = sum(row_longest_run[b0 : b1 + 1]) / (bh * float(roi_w))
            if avg_run_frac < 0.42:
                continue

            conf = min(0.90, max(0.35, 0.35 + 0.30 * avg_run_frac + 0.25 * min(1.0, contrast / 120.0)))
            fp_reasons: list[str] = []
            if not extra_sources:
                fp_reasons.append("uncalibrated_roi_without_modelV2_lanes")
            if mean_luma < 45.0:
                fp_reasons.append("low_light_headlight_reflection_risk")
            if avg_trans >= 3.0:
                fp_reasons.append("partial_horizontal_breaks_possible_crosswalk_edge")

            sources = (f"camera:{camera_name}:horizontal_stop_line",) + extra_sources
            cues.append(
                VisualCue(
                    kind="stopLine",
                    confidence=conf,
                    evidence_sources=sources,
                    bbox_norm=(
                        max(0.0, x0 / w),
                        max(0.0, (y0 + b0) / h),
                        min(1.0, x1 / w),
                        min(1.0, (y0 + b1 + 1) / h),
                    ),
                    possible_false_positive=bool(fp_reasons),
                    false_positive_reasons=tuple(fp_reasons),
                    details={
                        "band_height_px": bh,
                        "white_coverage": round(avg_cov, 3),
                        "longest_run_frac": round(avg_run_frac, 3),
                        "bg_contrast_luma": round(contrast, 2),
                        "avg_transitions": round(avg_trans, 2),
                    },
                )
            )

        cues.sort(key=lambda c: c.confidence, reverse=True)
        return (cues[:1], None)
    except Exception:
        return ([], "detector_internal_exception_fail_closed")
