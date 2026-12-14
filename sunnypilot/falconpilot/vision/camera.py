import numpy as np


def copy_luma(buf):
  w, h, stride = int(buf.width), int(buf.height), int(buf.stride)
  if not (0 < w <= stride <= 8192 and 0 < h <= 4320):
    raise ValueError('invalid geometry')
  if buf.uv_offset < stride * h or len(buf.data) < stride * h:
    raise ValueError('invalid luma buffer')
  return np.frombuffer(buf.data, dtype=np.uint8, count=stride*h).reshape(h, stride)[:, :w].copy()


def connect():
  from msgq.visionipc import VisionIpcClient, VisionStreamType
  client = VisionIpcClient('camerad', VisionStreamType.VISION_STREAM_ROAD, True)
  if not client.connect(False):
    raise RuntimeError('road camera unavailable')
  return client
