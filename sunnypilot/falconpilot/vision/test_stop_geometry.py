import unittest
import numpy as np
from stop_line import detect
from stop_geometry import distance, Tracker, virtual_stop

class TestStopGeometry(unittest.TestCase):
  def test_crosswalk(self):
    a=np.zeros((180,320),np.uint8)
    for x in (80,110,140,170):
      a[110:150,x:x+8]=255
    self.assertTrue(detect(a)['crosswalk_candidate'])
  def test_distance(self):
    self.assertIsNone(distance(140,None))
    c=dict(height_m=1.5,fy_px=100,cy_px=90,pitch_rad=0,bumper_offset_m=1)
    self.assertAlmostEqual(distance(140,c),2)
  def test_track(self):
    t=Tracker()
    self.assertEqual(t.update([10,100,80,5],1),1)
    self.assertEqual(t.update([10,105,80,5],2),2)
    self.assertEqual(t.update(None,3),0)
  def test_virtual(self):
    self.assertIsNone(virtual_stop(None,5))
    self.assertAlmostEqual(virtual_stop(10,5)['ideal_constant_decel_mps2'],1.25)
    self.assertFalse(virtual_stop(10,5)['allowed'])
