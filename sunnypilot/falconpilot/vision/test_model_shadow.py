import unittest
from types import SimpleNamespace as N
from vehicle_shadow import LeadTracker
from lane_shadow import estimate

class TestModelShadow(unittest.TestCase):
  def test_track(self):
    t=LeadTracker()
    m=N(leadsV3=[N(x=[10],y=[0],v=[0],prob=.9,probTime=0)])
    a=t.update(m,1)
    b=t.update(m,2)
    self.assertEqual(a['track']['id'],b['track']['id'])
    self.assertIsNone(b['parked'])
    self.assertIsNone(b['oncoming'])
    self.assertFalse(b['allowed'])
  def test_missing(self):
    self.assertIsNone(LeadTracker().update(N(leadsV3=[]),1)['track'])
  def test_lane(self):
    m=N(laneLines=[N(y=[y]) for y in [-5,-1.5,1.5,5]],laneLineProbs=[.9]*4)
    r=estimate(m)
    self.assertEqual(r['ego_visible_index'],1)
    self.assertIsNone(r['road_lane_count'])
    self.assertIsNone(r['absolute_lane_number'])
  def test_low_confidence(self):
    m=N(laneLines=[N(y=[y]) for y in [-5,-1.5,1.5,5]],laneLineProbs=[.1]*4)
    self.assertIsNone(estimate(m)['ego_visible_index'])
