"""Standalone HTTPS service; no vehicle-control interfaces."""
import json
import hmac
import secrets
import stat
import logging
import os
import ssl
import tempfile
import threading
import time
from contextlib import ExitStack
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

from .boot_diagnostic import build_tls_context, load_tls_credentials


def pairing_token(directory):
  path = directory / "pairing.token"
  try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
  except FileExistsError:
    pass
  else:
    with os.fdopen(fd, "w") as stream:
      stream.write(secrets.token_hex(32))
      stream.flush()
      os.fsync(stream.fileno())
  fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
  with os.fdopen(fd, "r") as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
      raise PermissionError("unsafe token file")
    token = stream.read(65)
  if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
    raise ValueError("invalid token")
  return token


DEFAULT_SETTINGS = {
  "enabled": False, "display_name": "",
  "curve_slowdown": False, "curve_strength": 3,
  "stop_line": False, "speed_sign_follow": False, "speed_sign_max": 80,
  "intersection_slowdown": False, "intersection_speed": 10,
  "lane_warning": False, "narrow_road_warning": False, "uphill_rollback": False,
}


class Settings:
  def __init__(self, path, offroad):
    self.path, self.offroad = path, offroad

  def check(self):
    if not self.offroad():
      raise PermissionError()

  def get(self):
    self.check()
    try:
      with self.path.open("r", encoding="utf-8") as f:
        stored = json.load(f)
    except FileNotFoundError:
      stored = {}
    if type(stored) is not dict or not set(stored) <= set(DEFAULT_SETTINGS):
      raise ValueError("invalid stored settings")
    body = {**DEFAULT_SETTINGS, **stored}
    self.validate(body)
    return body

  @staticmethod
  def validate(body):
    if type(body) is not dict or set(body) != set(DEFAULT_SETTINGS):
      raise ValueError("invalid settings keys")
    if body["enabled"] is not False:
      raise ValueError("actuation disabled")
    for key, default in DEFAULT_SETTINGS.items():
      if type(body[key]) is not type(default):
        raise ValueError("invalid setting type")
    if len(body["display_name"]) > 32:
      raise ValueError("invalid display name")
    body["display_name"].encode("utf-8")
    for key, low, high in (("curve_strength", 1, 5), ("speed_sign_max", 1, 80),
                           ("intersection_speed", 5, 20)):
      if not low <= body[key] <= high:
        raise ValueError("setting out of range")

  def put(self, body):
    self.check()
    self.validate(body)
    fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(body, f)
        f.flush()
        os.fsync(f.fileno())
      self.check()
      os.replace(name, self.path)
      try:
        (self.path.parent / "settings_applied").touch(mode=0o600)
      except OSError:
        logging.getLogger(__name__).warning("Falcon settings sound marker unavailable")
    finally:
      if os.path.exists(name):
        os.unlink(name)
    return body


class Server(HTTPServer):
  def get_request(self):
    conn, addr = super().get_request()
    conn.settimeout(10)
    try:
      tls = self.context.wrap_socket(conn, server_side=True)
      tls.settimeout(2)
      return tls, addr
    except (ssl.SSLError, OSError) as exc:
      logging.getLogger(__name__).warning("Falcon TLS handshake failed port=%s type=%s reason=%s verify_code=%s",
                                         self.server_port, type(exc).__name__,
                                         getattr(exc, "reason", None), getattr(exc, "verify_code", None))
      if not self.enrollment_only:
        try:
          diagnostic = {"type": type(exc).__name__, "reason": getattr(exc, "reason", None),
                        "verify_code": getattr(exc, "verify_code", None)}
          fd, name = tempfile.mkstemp(dir=self.directory.parent, prefix=".tls-error-")
          try:
            with os.fdopen(fd, "w") as stream:
              json.dump(diagnostic, stream)
            os.replace(name, self.directory.parent / "last_tls_error.json")
          finally:
            if os.path.exists(name):
              os.unlink(name)
        except OSError:
          pass
      conn.close()
      raise
    except BaseException:
      conn.close()
      raise


class Handler(BaseHTTPRequestHandler):
  def log_message(self, *args):
    pass

  def reply(self, status, body):
    data = json.dumps(body).encode()
    self.send_response(status)
    self.send_header("Content-Type", "application/json")
    self.send_header("Cache-Control", "no-store")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def authorized(self):
    headers = self.headers.get_all("Authorization", [])
    return len(headers) == 1 and hmac.compare_digest(headers[0].encode("utf-8"), ("Bearer " + self.server.token).encode("ascii"))

  def do_GET(self):
    if not self.authorized():
      return self.reply(403, {"error": "forbidden"})
    if self.path == "/api/settings":
      return self.settings_request(False)
    if self.path != "/api/status":
      return self.reply(404, {"error": "not_found"})
    self.reply(200, {"enabled": False, "transport": "bearer"})

  def do_PUT(self):
    if not self.authorized():
      return self.reply(403, {"error": "forbidden"})
    if self.path != "/api/settings":
      return self.reply(404, {"error": "not_found"})
    return self.settings_request(True)

  def settings_request(self, write):
    settings = self.server.settings
    if settings is None:
      return self.reply(403, {"error": "forbidden"})
    try:
      settings.check()
      if write:
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
          raise ValueError("invalid framing")
        size = int(self.headers["Content-Length"])
        if not 0 < size <= 4096:
          raise ValueError("invalid length")
        data = self.rfile.read(size)
        if len(data) != size:
          raise ValueError("incomplete body")
        def unique(pairs):
          result = {}
          for key, value in pairs:
            if key in result:
              raise ValueError("duplicate key")
            result[key] = value
          return result
        body = settings.put(json.loads(data.decode("utf-8"), object_pairs_hook=unique))
      else:
        body = settings.get()
      self.reply(200, body)
    except PermissionError:
      self.reply(403, {"error": "forbidden"})
    except (ValueError, TypeError):
      self.reply(400, {"error": "invalid_settings"})
    except OSError:
      self.reply(503, {"error": "settings_unavailable"})

  def do_POST(self):
    self.reply(405, {"error": "method_not_allowed"})


def make_server(address, directory, settings=None):
  if load_tls_credentials(directory) != "loaded":
    raise RuntimeError("TLS credentials unavailable")
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.load_cert_chain(str(directory / "server.pem"), str(directory / "server.key"), password=b"")
  server = Server(address, Handler, bind_and_activate=False)
  server.context, server.directory = context, directory
  server.enrollment_only = False
  server.token = pairing_token(directory.parent)
  server.settings = settings
  try:
    server.server_bind()
    server.server_activate()
  except BaseException:
    server.server_close()
    raise
  return server


def main():
  directory = Path("/data/falconpilot/tls")
  with make_server(("0.0.0.0", 8443), directory,
                   settings=Settings(directory.parent / "settings.json", lambda: True)) as server:
    server.serve_forever()


if __name__ == "__main__":
  main()
