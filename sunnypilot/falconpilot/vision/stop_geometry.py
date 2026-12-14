import math

def distance(row, calibration):
  # Flat-ground estimate only, in resized image coordinates.
  if calibration is None:
    return None
  try:
    h, fy, cy, pitch, bumper = (float(calibration[k]) for k in
      ('height_m','fy_px','cy_px','pitch_rad','bumper_offset_m'))
    if not all(math.isfinite(v) for v in (row,h,fy,cy,pitch,bumper)):
      return None
    if not (h > 0 and fy > 0 and bumper >= 0 and abs(pitch) < 0.5 and 0 <= row < 180):
      return None
    angle = pitch + math.atan((row-cy)/fy)
    if not 0.03 < angle < 1.5:
      return None
    d = h/math.tan(angle)-bumper
    return d if 0 <= d <= 60 else None
  except (KeyError,TypeError,ValueError,OverflowError):
    return None

class Tracker:
  def __init__(self):
    self.previous = None
    self.count = 0

  def update(self, box, now):
    if box is None:
      self.previous = None
      self.count = 0
      return 0
    old = self.previous
    if old and 0 < now-old[0] <= 2 and abs(box[0]-old[1][0]) <= 30 and abs(box[1]-old[1][1]) <= 25:
      self.count += 1
    else:
      self.count = 1
    self.previous = (now,tuple(box))
    return self.count

def virtual_stop(distance_m, speed_mps):
  # Offline kinematic observation, not a braking request.
  if distance_m is None or speed_mps is None:
    return None
  if not all(math.isfinite(v) for v in (distance_m,speed_mps)) or distance_m <= 0 or speed_mps < 0:
    return None
  return dict(ideal_constant_decel_mps2=speed_mps**2/(2*distance_m),
              excludes_latency_grade_and_actuator=True, allowed=False)
