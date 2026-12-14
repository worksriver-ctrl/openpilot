import unittest
from types import SimpleNamespace
import numpy as np
from camera import copy_luma
from stop_line import detect

class TestVision(unittest.TestCase):
  def test_stride(self):
    b = SimpleNamespace(width=2,height=2,stride=4,uv_offset=8,data=bytes(range(12)))
    self.assertEqual(copy_luma(b).tolist(), [[0,1],[4,5]])
  def test_bad_buffer(self):
    with self.assertRaises(ValueError):
      copy_luma(SimpleNamespace(width=2,height=2,stride=4,uv_offset=4,data=b''))
  def test_blank(self):
    self.assertEqual(detect(np.zeros((180,320),np.uint8))['status'],'no_candidate')
  def test_marking(self):
    a=np.zeros((180,320),np.uint8)
    a[130:138,60:260]=255
    r=detect(a)
    self.assertEqual(r['status'],'unconfirmed_horizontal_marking')
    self.assertIsNone(r['distance_m'])
    self.assertFalse(r['allowed'])
  def test_vertical(self):
    a=np.zeros((180,320),np.uint8)
    a[90:,150:156]=255
    self.assertEqual(detect(a)['status'],'no_candidate')
