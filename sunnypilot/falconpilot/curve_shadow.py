"""Experimental curve advisory for offline/shadow analysis only."""
import json
import logging
import math
from pathlib import Path

SETTINGS = Path("/data/falconpilot/settings.json")
LOG = logging.getLogger(__name__)


def advisory_speed(curvature, strength):
  """Return experimental advisory in km/h; curvature in inverse metres."""
  if type(strength) is not int or not 1 <= strength <= 5:
    return None
  if type(curvature) not in (float, int) or not math.isfinite(curvature):
    return None
  if abs(curvature) < 1e-6:
    return None
  lateral_accel = (2.0, 1.8, 1.6, 1.4, 1.2)[strength - 1]
  return 3.6 * math.sqrt(lateral_accel / abs(curvature))


def record(curvature, path=SETTINGS):
  """Read settings and log a diagnostic; never publish a control command."""
  try:
    with path.open(encoding="utf-8") as stream:
      settings = json.load(stream)
    if not isinstance(settings, dict) or settings.get("enabled") is not False:
      return
    if settings.get("curve_slowdown") is not True:
      return
    speed = advisory_speed(curvature, settings.get("curve_strength", 3))
    if speed is not None:
      LOG.info("falcon_curve_shadow curvature_m_inv=%s advisory_kph=%.2f", curvature, speed)
  except (OSError, ValueError, TypeError, OverflowError):
    return


def main():
  import time
  import cereal.messaging as messaging
  from openpilot.common.swaglog import cloudlog

  sm = messaging.SubMaster(["modelV2"])
  while True:
    sm.update(1000)
    if sm.updated["modelV2"] and sm.all_checks(["modelV2"]):
      curvature = float(sm["modelV2"].action.desiredCurvature)
      # Route diagnostics to the existing device logging infrastructure.
      global LOG
      LOG = cloudlog
      record(curvature)
    time.sleep(1.0)


if __name__ == "__main__":
  main()
