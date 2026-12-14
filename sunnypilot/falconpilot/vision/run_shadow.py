import argparse
import json
import os
import time

from camera import connect, copy_luma
from stop_line import detect
from stop_geometry import distance, Tracker, virtual_stop


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('--seconds', type=int, default=10, choices=range(1, 61))
  parser.add_argument('--calibration-json')
  parser.add_argument('--hypothetical-speed-mps', type=float)
  args = parser.parse_args()
  calibration = None
  if args.calibration_json:
    with open(args.calibration_json) as f:
      calibration = json.load(f)
  tracker = Tracker()
  os.nice(15)
  import cv2
  cv2.setNumThreads(1)
  client = connect()
  end = time.monotonic() + args.seconds
  last = None
  while time.monotonic() < end:
    start = time.monotonic()
    buf = client.recv(100)
    if buf is not None and client.frame_id != last:
      last = client.frame_id
      result = detect(copy_luma(buf))
      box = result['boxes_320x180'][0] if result['status'] == 'unconfirmed_horizontal_marking' else None
      count = tracker.update(box, time.monotonic())
      d = distance(box[1]+box[3]-1, calibration) if box and count >= 2 else None
      result.update(track_observations=count, flat_ground_candidate_distance_m=d,
                    virtual_stop=virtual_stop(d,args.hypothetical_speed_mps),
                    frame_id=last, timestamp_eof_ns=client.timestamp_eof,
                    processing_ms=(time.monotonic()-start)*1000)
      print(json.dumps(result), flush=True)
    time.sleep(max(0, 1.0-(time.monotonic()-start)))


if __name__ == '__main__':
  main()
