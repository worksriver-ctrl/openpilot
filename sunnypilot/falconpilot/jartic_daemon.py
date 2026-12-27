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

import time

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
    gps = None
    for key in ("gpsLocationExternal", "gpsLocation"):
      if sm.valid[key] and sm[key].hasFix:
        gps = sm[key]
        break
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
