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


def initialize_config(path):
  import os
  import stat
  import tempfile
  try:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
      return 'unsafe_directory'
    if os.path.lexists(path):
      return 'preserved'
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
      with os.fdopen(fd, 'wb') as stream:
        stream.write(b'{"enabled": false}\n')
        stream.flush()
        os.fsync(stream.fileno())
      os.link(temporary, path)
      return 'created'
    finally:
      os.unlink(temporary)
  except FileExistsError:
    return 'preserved'
  except OSError:
    return 'unavailable'


def dispatch(method, route):
  if route != '/api/status':
    return 404, {'error': 'not_found'}
  if method != 'GET':
    return 405, {'error': 'method_not_allowed'}
  return 200, {'enabled': False, 'transport': 'offline'}


def build_tls_context():
  import ssl
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.verify_mode = ssl.CERT_REQUIRED
  return context


def main():
  from openpilot.common.swaglog import cloudlog
  cloudlog.info("Falcon Pilot boot test 04: diagnostic initialized")
  from pathlib import Path
  cloudlog.info("Falcon Pilot boot test 05: config present=%s", Path("/data/falconpilot/config.json").is_file())
  cloudlog.info("Falcon Pilot boot test 06: directory present=%s", Path("/data/falconpilot").is_dir())
  cloudlog.info("Falcon Pilot boot test 07: core mode=disabled")
  cloudlog.info("Falcon Pilot boot test 09: storage status=%s", initialize_config(Path("/data/falconpilot/config.json")))
  cloudlog.info("Falcon Pilot boot test 08: config status=%s", load_config(Path("/data/falconpilot/config.json")))
  cloudlog.info("Falcon Pilot boot test 10: offline status=%s", dispatch('GET', '/api/status'))
  context = build_tls_context()
  cloudlog.info("Falcon Pilot boot test 11: offline TLS policy=%s", context.minimum_version.name)


if __name__ == "__main__":
  main()
