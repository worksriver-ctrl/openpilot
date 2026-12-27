"""FalconPilot JARTIC log-only daemon.

Reads GPS, looks up stop/signal/no-entry/wrong-way/speed-limit from
/data/jartic (see jartic.py), and writes one line per second to
cloudlog via print (captured by manager). Log-only: no control, no
warning sound, no UI. Purpose is onroad validation against reality
before any control use (Task judgment required for that step).

Enable: param FalconJarticLogEnabled (default ON when data present;
set False to disable). Missing data dir -> exits quietly.
"""
from __future__ import annotations

import math
import time

# A GPS message whose publisher died keeps hasFix/valid on the last
# fix forever; announcing/logging from that frozen position is wrong.
# gpsLocationExternal is 10 Hz, gpsLocation 1 Hz; 2 s covers both.
GPS_MAX_AGE_S = 2.0

try:
  from openpilot.sunnypilot.falconpilot.jartic import JarticData
except ImportError:
  from sunnypilot.falconpilot.jartic import JarticData


def enabled():
  try:
    from openpilot.common.params import Params
    v = Params().get_bool("FalconJarticLogEnabled")
    return True if v is None else bool(v)
  except Exception:
    return True


def fresh_gps(sm, now):
  """Newest usable GPS fix, or None.  Requires valid + hasFix + a
  receipt age within GPS_MAX_AGE_S + finite, in-range fields."""
  for key in ("gpsLocationExternal", "gpsLocation"):
    try:
      if not sm.valid[key]:
        continue
      age = now - sm.recv_time[key]
      if not (0.0 <= age <= GPS_MAX_AGE_S):
        continue
      gps = sm[key]
      if not gps.hasFix:
        continue
      lat, lon = float(gps.latitude), float(gps.longitude)
      heading, speed = float(gps.bearingDeg), float(gps.speed)
    except Exception:
      continue
    if not all(math.isfinite(v) for v in (lat, lon, heading, speed)):
      continue
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
      continue
    if lat == 0.0 and lon == 0.0:
      continue
    return gps
  return None


def format_line(lat, lon, heading, speed_mps, data):
  stop = data.stop_ahead_m(lat, lon, heading)
  signal = data.signal_ahead_m(lat, lon, heading)
  noentry = data.noentry_ahead_m(lat, lon, heading)
  wrong = data.wrong_way(lat, lon, heading)
  limit = data.speed_limit_kph(lat, lon, heading)
  def fmt(v):
    return "-" if v is None else f"{v:.0f}"
  return (f"falcon jartic lat={lat:.6f} lon={lon:.6f} hdg={heading:.0f} "
          f"v={speed_mps * 3.6:.0f} stop_m={fmt(stop)} signal_m={fmt(signal)} "
          f"noentry_m={fmt(noentry)} wrong_way={wrong} limit_kph={fmt(limit)}")


class StopAnnouncer:
  """Announce once when a stop point comes within range ahead.
  Rearms after passing it (no stop ahead / far again)."""
  TRIGGER_M = 80.0
  MIN_M = 12.0
  COOLDOWN_S = 20.0

  def __init__(self):
    self._announced = False
    self._last_t = None

  def update(self, stop_m, speed_mps, now):
    if stop_m is None or stop_m > 150.0:
      self._announced = False
      return False
    if self._announced or speed_mps * 3.6 < 5.0:
      return False
    if not (self.MIN_M <= stop_m <= self.TRIGGER_M):
      return False
    if self._last_t is not None and now - self._last_t < self.COOLDOWN_S:
      return False
    self._announced = True
    self._last_t = now
    return True


def main():
  data = JarticData()
  while not data.available:
    # データ未配置時は再起動ループにせず、配置を待つ
    print("falcon jartic: no data in /data/jartic, waiting", flush=True)
    time.sleep(60.0)
    data = JarticData()
  import cereal.messaging as messaging
  sm = messaging.SubMaster(["gpsLocationExternal", "gpsLocation"])
  print("falcon jartic: log-only daemon started", flush=True)
  last = 0.0
  announcer = StopAnnouncer()
  revision = int(time.time())
  while True:
   try:
    sm.update(1000)
    now = time.monotonic()
    if now - last < 1.0:
      continue
    gps = fresh_gps(sm, now)
    if gps is None or not enabled():
      continue
    last = now
    print(format_line(gps.latitude, gps.longitude, gps.bearingDeg,
                      gps.speed, data), flush=True)
    stop_m = data.stop_ahead_m(gps.latitude, gps.longitude, gps.bearingDeg)
    if announcer.update(stop_m, gps.speed, now):
      revision += 1
      try:
        from openpilot.common.params import Params
        try:
          from openpilot.sunnypilot.falconpilot.voice_announce import announce
        except ImportError:
          from sunnypilot.falconpilot.voice_announce import announce
        announce(Params(), "stop")
        print(f"falcon jartic: stop announce chime stop_m={stop_m:.0f}", flush=True)
      except Exception:
        pass
   except Exception:
    time.sleep(1.0)


if __name__ == "__main__":
  main()
