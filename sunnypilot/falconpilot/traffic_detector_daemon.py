"""FalconPilot traffic-light / stop-line detector daemon.

Reads the road camera via VisionIPC, runs the classical-CV detector
(traffic_detector.TrafficDetector) at ~10 Hz and publishes the
result as JSON for the longitudinal planner (file IPC because the
cereal/params binaries in the prebuilt tree cannot gain new fields).

Fail-closed: publishes nothing while both toggles are OFF, and any
error simply stops publishing; the planner rejects stale data and
never brakes.  The detector runs when either the stop toggle or
the log-only toggle is ON; log-only mode cannot brake (the gate in
traffic_light.py keeps the brake path disconnected).  DESK only,
unverified on device.
"""
from __future__ import annotations

import time

import numpy as np

from openpilot.common.params import Params
from openpilot.sunnypilot.falconpilot.falconpilot_pairing.state import get_bool
from openpilot.sunnypilot.falconpilot.traffic_detector import TrafficDetector, write_detection
from openpilot.sunnypilot.falconpilot.traffic_light import PARAM_TRAFFIC_LIGHT_LOG, PARAM_TRAFFIC_LIGHT_STOP
from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

RUN_PERIOD_S = 0.1
TOGGLE_CHECK_PERIOD_S = 1.0


def nv12_to_rgb_small(buf, width, height, max_w=480):
  """NV12 VisionBuf bytes -> downsampled RGB uint8 (BT.601 limited)."""
  stride, y_height, _, _ = get_nv12_info(width, height)
  data = np.frombuffer(buf, dtype=np.uint8)
  step = max(1, width // max_w)
  ys = np.arange(0, height, step)
  xs = np.arange(0, width, step)
  y_plane = data[:stride * y_height].reshape(y_height, stride)
  y = y_plane[np.ix_(ys, xs)].astype(np.float32)
  uv_offset = stride * y_height
  uv_plane = data[uv_offset:uv_offset + stride * (height // 2)].reshape(height // 2, stride)
  uv = uv_plane[np.ix_(ys // 2, (xs // 2) * 2)]
  vv = uv_plane[np.ix_(ys // 2, (xs // 2) * 2 + 1)]
  u = uv.astype(np.float32) - 128.0
  v = vv.astype(np.float32) - 128.0
  yy = 1.164 * (y - 16.0)
  rgb = np.stack([yy + 1.596 * v,
                  yy - 0.813 * v - 0.391 * u,
                  yy + 2.018 * u], axis=-1)
  return np.clip(rgb, 0, 255).astype(np.uint8)


def main():
  from msgq.visionipc import VisionIpcClient, VisionStreamType

  params = Params()
  detector = TrafficDetector()
  client = None
  enabled = False
  last_toggle_check = 0.0
  while True:
    now = time.monotonic()
    if now - last_toggle_check >= TOGGLE_CHECK_PERIOD_S:
      last_toggle_check = now
      enabled = (get_bool(params, PARAM_TRAFFIC_LIGHT_STOP, default=False)
                 or get_bool(params, PARAM_TRAFFIC_LIGHT_LOG, default=False))
      if not enabled:
        detector.reset()
    if not enabled:
      time.sleep(0.5)
      continue
    try:
      if client is None:
        streams = VisionIpcClient.available_streams("camerad", block=False)
        stream = (VisionStreamType.VISION_STREAM_ROAD
                  if VisionStreamType.VISION_STREAM_ROAD in streams
                  else VisionStreamType.VISION_STREAM_WIDE_ROAD)
        client = VisionIpcClient("camerad", stream, True)
        while not client.connect(False):
          time.sleep(0.1)
      buf = client.recv()
      if buf is None:
        time.sleep(0.05)
        continue
      rgb = nv12_to_rgb_small(buf.data, client.width, client.height)
      write_detection(detector.update(rgb))
    except Exception:
      # Fail-closed: stop publishing; planner rejects stale data.
      client = None
      detector.reset()
      time.sleep(1.0)
      continue
    time.sleep(RUN_PERIOD_S)


if __name__ == "__main__":
  main()
