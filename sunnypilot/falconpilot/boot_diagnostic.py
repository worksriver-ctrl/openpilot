"""Standalone Falcon Pilot boot test diagnostic; no automatic execution."""


def main():
  from openpilot.common.swaglog import cloudlog
  cloudlog.info("Falcon Pilot boot test 04: diagnostic initialized")
  from pathlib import Path
  cloudlog.info("Falcon Pilot boot test 05: config present=%s", Path("/data/falconpilot/config.json").is_file())
  cloudlog.info("Falcon Pilot boot test 06: directory present=%s", Path("/data/falconpilot").is_dir())
  cloudlog.info("Falcon Pilot boot test 07: core mode=disabled")


if __name__ == "__main__":
  main()
