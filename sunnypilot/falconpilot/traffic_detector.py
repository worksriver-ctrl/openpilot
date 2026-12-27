"""FalconPilot: classical-CV traffic-light / stop-line detector.

File-addition detector feeding traffic_light.TrafficLightStop.
No ML model exists in this tree for signal colour or stop lines, so
this uses colour segmentation + blob geometry on the road camera:

- Signal lamp: saturated red / amber / green blob in the upper part
  of the image, roughly round, small.  Japanese signals are
  horizontal (red left, amber centre, green right); a blob whose
  colour contradicts its position among sibling lamp blobs is
  rejected.  Wide/low red blobs (tail lights, brake lights) are
  rejected by shape and position.
- Stop line: bright, low-saturation horizontal band across the
  central lane region in the lower image.  Distance from the
  ground plane: d = cam_height * focal_y / (row - horizon_row).
  Multiple parallel bands (crosswalk) lower the confidence.
- Temporal tracking: colour must agree over consecutive frames at a
  similar position before confidence >= 0.7 is reported; distance
  is median-filtered.  Anything doubtful reports low confidence /
  None, and the control side never brakes on that (fail-closed).

Honest limits (DESK only, unverified on device): colour segmentation
is fooled by neon signs, reflections, strong backlight and dirty
lenses; stop-line distance depends on camera height/pitch
calibration; crosswalks and lane markings can look like stop lines.
That is why the toggle defaults OFF and confidence is capped.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import tempfile
import time

try:
  import numpy as np
except ImportError:  # pragma: no cover - numpy exists on device/desk
  np = None

DETECTION_PATH = "/tmp/falcon_traffic_detection.json"
MAX_REPORT_AGE_S = 1.0
CONFIDENCE_CAP = 0.85
TRACK_CONFIRM_FRAMES = 3


class CameraGeometry:
  """Ground-plane geometry for stop-line distance.

  Defaults are placeholders for a comma-class device on a Corolla
  windshield; they MUST be calibrated on device before trusting
  distances (pitch error dominates at long range).
  """

  def __init__(self, height_m=1.25, focal_y_frac=1.15, horizon_frac=0.46):
    self.height_m = float(height_m)
    # focal length in pixels = focal_y_frac * image_height
    self.focal_y_frac = float(focal_y_frac)
    self.horizon_frac = float(horizon_frac)

  def distance_m(self, row_frac):
    denom = row_frac - self.horizon_frac
    if denom <= 0.01:
      return None
    return self.height_m * self.focal_y_frac / denom


def _downsample(img, max_w=480):
  h, w = img.shape[:2]
  if w <= max_w:
    return img
  step = int(math.ceil(w / max_w))
  return img[::step, ::step]


def _color_masks(img):
  """RGB uint8 -> {color: bool mask} via ratio thresholds."""
  r = img[:, :, 0].astype(np.int16)
  g = img[:, :, 1].astype(np.int16)
  b = img[:, :, 2].astype(np.int16)
  mx = np.maximum(np.maximum(r, g), b)
  return {
    # g well under r excludes amber (which also has r >> b).
    "red": (r > 110) & (r - g > 55) & (r - b > 55) & (g * 2 < r),
    "yellow": (r > 130) & (g > 90) & (r - b > 70) & (g - b > 45) & (r >= g),
    # Japanese green lamps are blue-green: g dominant, b may be high.
    "green": (g > 100) & (g - r > 35) & (g >= b - 10),
  }, mx


def _blobs(mask):
  """Connected components (4-neighbour) via run-length union-find."""
  h, w = mask.shape
  labels = np.zeros((h, w), dtype=np.int32)
  parent = [0]

  def find(a):
    while parent[a] != a:
      parent[a] = parent[parent[a]]
      a = parent[a]
    return a

  def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb:
      parent[max(ra, rb)] = min(ra, rb)

  for y in range(h):
    row = mask[y]
    x = 0
    while x < w:
      if not row[x]:
        x += 1
        continue
      x0 = x
      while x < w and row[x]:
        x += 1
      lab = len(parent)
      parent.append(lab)
      labels[y, x0:x] = lab
      if y > 0:
        above = labels[y - 1, x0:x]
        for other in np.unique(above[above > 0]):
          union(lab, int(other))
  blobs = {}
  ys, xs = np.nonzero(labels)
  for y, x in zip(ys.tolist(), xs.tolist()):
    root = find(int(labels[y, x]))
    blob = blobs.get(root)
    if blob is None:
      blobs[root] = [1, x, x, y, y, x, y]  # area,x0,x1,y0,y1,sumx,sumy
    else:
      blob[0] += 1
      blob[1] = min(blob[1], x); blob[2] = max(blob[2], x)
      blob[3] = min(blob[3], y); blob[4] = max(blob[4], y)
      blob[5] += x; blob[6] += y
  out = []
  for area, x0, x1, y0, y1, sx, sy in blobs.values():
    out.append({"area": area, "x0": x0, "x1": x1, "y0": y0, "y1": y1,
                "cx": sx / area, "cy": sy / area})
  return out


def _lamp_candidates(img):
  """Plausible signal-lamp blobs: [{color, cx_frac, cy_frac, score}]."""
  h, w = img.shape[:2]
  masks, _ = _color_masks(img)
  candidates = []
  for color, mask in masks.items():
    for blob in _blobs(mask):
      bw = blob["x1"] - blob["x0"] + 1
      bh = blob["y1"] - blob["y0"] + 1
      area_frac = blob["area"] / float(h * w)
      cy_frac = blob["cy"] / h
      # Lamp: upper image, small, roughly round, well filled.
      # Rejects tail/brake lights (low, wide) and signs (huge).
      if cy_frac > 0.62 or area_frac > 0.02 or blob["area"] < 6:
        continue
      aspect = bw / float(bh)
      if not 0.45 <= aspect <= 2.2:
        continue
      fill = blob["area"] / float(bw * bh)
      if fill < 0.45:
        continue
      roundness = 1.0 - min(1.0, abs(math.log(aspect)))
      score = 0.45 + 0.3 * fill + 0.25 * roundness
      candidates.append({"color": color, "cx_frac": blob["cx"] / w,
                         "cy_frac": cy_frac, "score": score,
                         "area_frac": area_frac})
  return candidates


def detect_light(img):
  """Best lamp colour or (None, low confidence)."""
  candidates = _lamp_candidates(img)
  if not candidates:
    return None, 0.0, None
  candidates.sort(key=lambda c: -c["score"])
  best = candidates[0]
  # Horizontal Japanese signal: red left of amber left of green.
  # A strong different-colour blob at a contradictory side means
  # this is probably not a signal housing: distrust both.
  order = {"red": 0, "yellow": 1, "green": 2}
  for other in candidates[1:]:
    if other["color"] == best["color"]:
      continue
    if abs(other["cy_frac"] - best["cy_frac"]) > 0.08:
      continue
    if (order[other["color"]] - order[best["color"]]) * \
       (other["cx_frac"] - best["cx_frac"]) < 0 and other["score"] > 0.6:
      return None, 0.3, best
  # Another colour nearly as strong elsewhere: ambiguous.
  rivals = [c for c in candidates[1:] if c["color"] != best["color"]]
  if rivals and rivals[0]["score"] > best["score"] - 0.08:
    return None, 0.35, best
  return best["color"], min(CONFIDENCE_CAP, best["score"]), best


def detect_stop_line(img, geometry):
  """Nearest white horizontal band -> (distance_m, confidence)."""
  h, w = img.shape[:2]
  r = img[:, :, 0].astype(np.int16)
  g = img[:, :, 1].astype(np.int16)
  b = img[:, :, 2].astype(np.int16)
  mx = np.maximum(np.maximum(r, g), b)
  mn = np.minimum(np.minimum(r, g), b)
  white = (mn > 165) & (mx - mn < 45)
  x0, x1 = int(w * 0.28), int(w * 0.72)
  coverage = white[:, x0:x1].mean(axis=1)
  bands = []
  y = int(h * 0.45)
  while y < h:
    if coverage[y] < 0.35:
      y += 1
      continue
    y_start = y
    while y < h and coverage[y] >= 0.35:
      y += 1
    bands.append((y_start, y - 1, float(coverage[y_start:y].max())))
  if not bands:
    return None, 0.0
  # Nearest band = lowest in image.  Extra parallel bands above it
  # suggest a crosswalk: penalise, do not silently trust.
  y_start, y_end, peak = bands[-1]
  thickness = y_end - y_start + 1
  if thickness > h * 0.18:  # whole road is white: snow/glare
    return None, 0.2
  row_frac = ((y_start + y_end) / 2.0) / h
  distance = geometry.distance_m(row_frac)
  if distance is None or not 0.5 <= distance <= 120.0:
    return None, 0.2
  conf = 0.35 + 0.45 * peak
  if len(bands) >= 3:
    conf -= 0.25
  elif len(bands) == 2:
    conf -= 0.1
  return distance, max(0.0, min(CONFIDENCE_CAP, conf))


class TrafficDetector:
  """Per-frame detection with temporal confirmation."""

  def __init__(self, geometry=None):
    self.geometry = geometry or CameraGeometry()
    self._track_color = None
    self._track_pos = None
    self._track_frames = 0
    self._distances = []

  def reset(self):
    self._track_color = None
    self._track_pos = None
    self._track_frames = 0
    self._distances = []

  def update(self, rgb, now=None):
    """rgb: HxWx3 uint8 array-like. Returns detection dict."""
    now = time.time() if now is None else now
    result = {"color": None, "color_confidence": 0.0,
              "stop_line_distance_m": None, "stop_line_confidence": 0.0,
              "timestamp": now}
    if np is None or rgb is None:
      return result
    img = np.asarray(rgb)
    if img.ndim != 3 or img.shape[2] < 3 or img.shape[0] < 40 or img.shape[1] < 40:
      self.reset()
      return result
    img = _downsample(img[:, :, :3].astype(np.uint8))

    color, conf, blob = detect_light(img)
    if color is not None and blob is not None:
      pos = (blob["cx_frac"], blob["cy_frac"])
      same = (color == self._track_color and self._track_pos is not None
              and abs(pos[0] - self._track_pos[0]) < 0.12
              and abs(pos[1] - self._track_pos[1]) < 0.12)
      self._track_frames = self._track_frames + 1 if same else 1
      self._track_color, self._track_pos = color, pos
      if self._track_frames < TRACK_CONFIRM_FRAMES:
        conf = min(conf, 0.55)  # unconfirmed: control must not brake
      result["color"], result["color_confidence"] = color, conf
    else:
      self._track_color, self._track_pos, self._track_frames = None, None, 0

    distance, line_conf = detect_stop_line(img, self.geometry)
    if distance is not None and line_conf >= 0.5:
      self._distances = (self._distances + [distance])[-5:]
      result["stop_line_distance_m"] = float(statistics.median(self._distances))
      result["stop_line_confidence"] = line_conf
    elif distance is not None:
      result["stop_line_distance_m"] = distance
      result["stop_line_confidence"] = line_conf
      self._distances = []
    else:
      self._distances = []
    return result


def write_detection(detection, path=DETECTION_PATH):
  """Atomic publish for the planner (file IPC; cereal is prebuilt)."""
  fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".",
                             prefix=".falcon-detection-", suffix=".tmp")
  try:
    with os.fdopen(fd, "w") as f:
      json.dump(detection, f)
    os.replace(tmp, path)
  except BaseException:
    try:
      os.unlink(tmp)
    except OSError:
      pass
    raise


def load_detection(path=DETECTION_PATH, now=None):
  """Planner side: validated detection or all-None (fail-closed)."""
  empty = {"color": None, "color_confidence": None,
           "stop_line_distance_m": None, "stop_line_confidence": None,
           "detection_age_s": None}
  try:
    with open(path) as f:
      data = json.load(f)
    now = time.time() if now is None else now
    age = now - float(data["timestamp"])
    if not 0.0 <= age <= MAX_REPORT_AGE_S:
      return empty
    color = data.get("color")
    if color not in ("red", "yellow", "green"):
      color = None

    def bounded(key, lo, hi):
      value = float(data[key])
      return value if math.isfinite(value) and lo <= value <= hi else None

    return {"color": color,
            "color_confidence": bounded("color_confidence", 0.0, 1.0),
            "stop_line_distance_m": bounded("stop_line_distance_m", 0.0, 120.0),
            "stop_line_confidence": bounded("stop_line_confidence", 0.0, 1.0),
            "detection_age_s": age}
  except Exception:
    return empty
