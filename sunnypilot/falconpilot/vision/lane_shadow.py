import math

def estimate(model):
  result = dict(visible_intervals=None, ego_visible_index=None,
                road_lane_count=None, absolute_lane_number=None, allowed=False)
  try:
    if len(model.laneLines) != 4 or len(model.laneLineProbs) != 4:
      return result
    ys = [float(l.y[0]) for l in model.laneLines]
    ps = list(model.laneLineProbs)
    if not all(math.isfinite(y) for y in ys) or not all(a < b for a,b in zip(ys,ys[1:])):
      return result
    intervals = []
    for i in range(3):
      if all(math.isfinite(p) and 0.7 <= p <= 1 for p in ps[i:i+2]) and 2 <= ys[i+1]-ys[i] <= 4.5:
        intervals.append(i)
    result['visible_intervals'] = intervals
    ego = [i for i in intervals if ys[i] < 0 < ys[i+1]]
    if len(ego) == 1:
      result['ego_visible_index'] = ego[0]
  except (AttributeError, ValueError, TypeError, IndexError, OverflowError):
    pass
  return result
