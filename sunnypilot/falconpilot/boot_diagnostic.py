"""Standalone Falcon Pilot boot test diagnostic; no automatic execution."""


def load_config(path):
  import json
  try:
    with path.open('rb') as stream:
      raw = stream.read(4097)
    if len(raw) > 4096:
      return 'invalid'
    data = json.loads(raw)
    if type(data) is not dict or data != {'enabled': False} or data.get('enabled') is not False:
      return 'invalid'
    return 'valid_disabled'
  except FileNotFoundError:
    return 'missing'
  except (OSError, ValueError, RecursionError):
    return 'invalid'


def main():
  from openpilot.common.swaglog import cloudlog
  cloudlog.info("Falcon Pilot boot test 04: diagnostic initialized")
  from pathlib import Path
  cloudlog.info("Falcon Pilot boot test 05: config present=%s", Path("/data/falconpilot/config.json").is_file())
  cloudlog.info("Falcon Pilot boot test 06: directory present=%s", Path("/data/falconpilot").is_dir())
  cloudlog.info("Falcon Pilot boot test 07: core mode=disabled")
  cloudlog.info("Falcon Pilot boot test 08: config status=%s", load_config(Path("/data/falconpilot/config.json")))


if __name__ == "__main__":
  main()
