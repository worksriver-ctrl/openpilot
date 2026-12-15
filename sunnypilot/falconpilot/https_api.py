"""Standalone HTTPS service; no vehicle-control interfaces."""
import json
import logging
import os
import ssl
import tempfile
import threading
import time
from contextlib import ExitStack
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

from .approval_ipc import call_diagnostic, IPCRejected
from .boot_diagnostic import build_tls_context, load_tls_credentials
from .enrollment import parse, enroll, read_private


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
        body = json.load(f)
    except FileNotFoundError:
      body = {"enabled": False, "display_name": ""}
    self.validate(body)
    return body

  @staticmethod
  def validate(body):
    if (type(body) is not dict or set(body) != {"enabled", "display_name"}
        or body["enabled"] is not False or type(body["display_name"]) is not str
        or len(body["display_name"]) > 32):
      raise ValueError("invalid settings")
    body["display_name"].encode("utf-8")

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

  def do_GET(self):
    if self.server.enrollment_only or not self.connection.getpeercert():
      return self.reply(403, {"error": "forbidden"})
    if self.path == "/api/settings":
      return self.settings_request(False)
    if self.path != "/api/status":
      return self.reply(404, {"error": "not_found"})
    self.reply(200, {"enabled": False, "transport": "mtls"})

  def do_PUT(self):
    if self.server.enrollment_only or not self.connection.getpeercert():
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
    if not self.server.enrollment_only or self.path not in ("/api/enroll/request", "/api/enroll/finish"):
      return self.reply(405, {"error": "method_not_allowed"})
    try:
      if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
        raise ValueError("invalid framing")
      size = int(self.headers["Content-Length"])
      if not 0 < size <= 20000:
        raise ValueError("invalid length")
      body = json.loads(self.rfile.read(size))
      if type(body) is not dict or set(body) != {"code", "csr"}:
        raise ValueError("invalid body")
      code, pem = body["code"], body["csr"]
      _, digest = parse(pem)
      if self.path.endswith("/request"):
        if not self.server.session.request(code, digest):
          raise PermissionError()
        return self.reply(200, {"pending": True})
      cert = enroll(self.server.session, code, pem, self.server.directory)
      self.reply(200, {"certificate": cert})
    except (EnrollmentRejected, IPCRejected) as exc:
      self.reply(403, {"error": str(exc)})
    except PermissionError:
      self.reply(403, {"error": "approval_required"})
    except (ValueError, TypeError, OSError, KeyError):
      self.reply(400, {"error": "invalid_request"})


class EnrollmentRejected(PermissionError):
  pass


class RemoteSession:
  def __init__(self, path, uid, offroad):
    self.path, self.uid, self.offroad = path, uid, offroad

  def request(self, code, digest):
    if not self.offroad():
      raise EnrollmentRejected("offroad_unavailable")
    return call_diagnostic(self.path, "request", code, digest, self.uid)

  def consume(self, code, digest):
    if not self.offroad():
      raise EnrollmentRejected("offroad_unavailable")
    return call_diagnostic(self.path, "consume", code, digest, self.uid)


def make_server(address, directory, enrollment_only=False, session=None, settings=None):
  if load_tls_credentials(directory) != "loaded":
    raise RuntimeError("TLS credentials unavailable")
  context = build_tls_context()
  context.load_cert_chain(str(directory / "server.pem"), str(directory / "server.key"), password=b"")
  context.load_verify_locations(cadata=read_private(directory, "client-ca.pem").decode("ascii"))
  if enrollment_only:
    if session is None:
      raise RuntimeError("approval IPC required")
    read_private(directory, "client-ca.key")
    context.verify_mode = ssl.CERT_NONE
  server = Server(address, Handler, bind_and_activate=False)
  server.context, server.directory = context, directory
  server.enrollment_only, server.session = enrollment_only, session
  server.settings = settings
  try:
    server.server_bind()
    server.server_activate()
  except BaseException:
    server.server_close()
    raise
  return server


def main():
  from cereal import messaging

  sm = messaging.SubMaster(["deviceState"])
  lock = threading.Lock()

  def offroad():
    with lock:
      try:
        sm.update(0)
        age = time.monotonic() - sm.logMonoTime["deviceState"] / 1e9
        return (sm.seen["deviceState"] and sm.valid["deviceState"]
                and sm.alive["deviceState"] and 0 <= age <= 2
                and not sm["deviceState"].started)
      except Exception:
        return False

  directory = Path("/data/falconpilot/tls")
  session = RemoteSession(Path("/data/falconpilot/ipc/approval.sock"), os.geteuid(), offroad)
  with ExitStack() as stack:
    enrollment = stack.enter_context(make_server(("0.0.0.0", 8444), directory, True, session))
    status = stack.enter_context(make_server(("0.0.0.0", 8443), directory,
                                             settings=Settings(Path("/data/falconpilot/settings.json"), offroad)))
    threads = []
    try:
      for server in (enrollment, status):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        threads.append((server, thread))
      while all(thread.is_alive() for _, thread in threads):
        time.sleep(0.1)
    finally:
      for server, thread in threads:
        if thread.is_alive():
          server.shutdown()
        thread.join()


if __name__ == "__main__":
  main()
