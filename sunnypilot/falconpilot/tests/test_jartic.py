"""Counterexample tests for jartic.py lookup (synthetic data, desk only)."""
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from sunnypilot.falconpilot.jartic import JarticData  # noqa: E402


def _pts(path, pts):
  with open(path, "wb") as f:
    for lat, lon in pts:
      f.write(struct.pack("<ii", int(lat * 1e7), int(lon * 1e7)))


def _build(d):
  # stop 100 m north of origin point, signal 50 m south (behind)
  _pts(os.path.join(d, "stop.bin"), [(35.0009, 139.0)])
  _pts(os.path.join(d, "signal.bin"), [(34.99955, 139.0)])
  _pts(os.path.join(d, "noentry.bin"), [(35.00045, 139.0)])
  # one-way segment running north through origin
  _pts(os.path.join(d, "oneway.bin"),
       [(34.999, 139.0), (35.001, 139.0), (0, 0)])
  with open(os.path.join(d, "speed.bin"), "wb") as f:
    seg = [(34.999, 139.0), (35.001, 139.0)]
    f.write(struct.pack("<BH", 30, len(seg)))
    for lat, lon in seg:
      f.write(struct.pack("<ii", int(lat * 1e7), int(lon * 1e7)))


def main():
  with tempfile.TemporaryDirectory() as d:
    _build(d)
    j = JarticData(d)
    assert j.available
    # heading north: stop ahead ~100 m, noentry ~50 m
    assert 90 < j.stop_ahead_m(35.0, 139.0, 0) < 110
    assert 40 < j.noentry_ahead_m(35.0, 139.0, 0) < 60
    # signal is behind when heading north, ahead when heading south
    assert j.signal_ahead_m(35.0, 139.0, 0) is None
    assert 40 < j.signal_ahead_m(35.0, 139.0, 180) < 60
    # stop too far when search radius is small
    assert j.stop_ahead_m(35.0, 139.0, 0, max_dist_m=50) is None
    # wrong way: segment permits northbound
    assert j.wrong_way(35.0, 139.0, 0) is False
    assert j.wrong_way(35.0, 139.0, 180) is True
    # far from any segment: unknown, not False
    assert j.wrong_way(36.0, 140.0, 180) is None
    # speed limit only in segment direction
    assert j.speed_limit_kph(35.0, 139.0, 0) == 30
    assert j.speed_limit_kph(35.0, 139.0, 180) is None
    assert j.speed_limit_kph(36.0, 140.0, 0) is None
  # missing data directory: unavailable, all queries None
  j = JarticData("/nonexistent-jartic-dir")
  assert not j.available
  assert j.stop_ahead_m(35.0, 139.0, 0) is None
  assert j.wrong_way(35.0, 139.0, 0) is None
  print("test_jartic: all passed")


if __name__ == "__main__":
  main()
