import argparse
import json
import os
import time
from vehicle_shadow import LeadTracker
from lane_shadow import estimate

def main():
  import cereal.messaging as messaging
  parser = argparse.ArgumentParser()
  parser.add_argument('--seconds', type=int, default=10, choices=range(1,61))
  args = parser.parse_args()
  os.nice(15)
  sm = messaging.SubMaster(['modelV2'])
  tracker = LeadTracker()
  end = time.monotonic()+args.seconds
  while time.monotonic() < end:
    start = time.monotonic()
    sm.update(100)
    now = time.monotonic()
    if sm.updated['modelV2'] and sm.valid['modelV2'] and 0 <= now-sm.recv_time['modelV2'] <= 0.5:
      model = sm['modelV2']
      print(json.dumps(dict(frame_id=model.frameId, vehicle=tracker.update(model,now),
                            lane=estimate(model)), allow_nan=False), flush=True)
    else:
      tracker.previous = None
      print(json.dumps(dict(status='model_unavailable',allowed=False)), flush=True)
    time.sleep(max(0,1-(time.monotonic()-start)))

if __name__ == '__main__':
  main()
