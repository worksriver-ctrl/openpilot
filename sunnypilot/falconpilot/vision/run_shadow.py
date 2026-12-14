import argparse
import json
import os
import time

from camera import connect, copy_luma
from stop_line import detect


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('--seconds', type=int, default=10, choices=range(1, 61))
  args = parser.parse_args()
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
      result.update(frame_id=last, timestamp_eof_ns=client.timestamp_eof,
                    processing_ms=(time.monotonic()-start)*1000)
      print(json.dumps(result), flush=True)
    time.sleep(max(0, 1.0-(time.monotonic()-start)))


if __name__ == '__main__':
  main()
