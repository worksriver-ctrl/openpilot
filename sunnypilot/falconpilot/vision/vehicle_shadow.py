import math

class LeadTracker:
  def __init__(self):
    self.previous = None
    self.next_id = 1

  def update(self, model, now):
    # Only the present-time lead hypothesis; future hypotheses may duplicate it.
    result = dict(track=None, parked=None, oncoming=None, allowed=False)
    old = self.previous
    self.previous = None
    try:
      lead = min(model.leadsV3, key=lambda l: abs(l.probTime))
      x, y, v, p = map(float, (lead.x[0], lead.y[0], lead.v[0], lead.prob))
      if not all(math.isfinite(z) for z in (x,y,v,p,now,lead.probTime)):
        return result
      if not (abs(lead.probTime) <= 0.1 and 0.7 <= p <= 1 and x > 0 and v >= 0):
        return result
      if old and 0 < now-old[0] <= 2 and abs(x-old[1]) <= 8 and abs(y-old[2]) <= 1.5:
        ident = old[3]
      else:
        ident = self.next_id
        self.next_id += 1
      self.previous = (now,x,y,ident)
      result['track'] = dict(id=ident,x_m=x,y_m=y,speed_mps=v,prob=p,
                             stationary_candidate=v < 0.5)
    except (AttributeError, ValueError, TypeError, IndexError, OverflowError):
      pass
    return result
