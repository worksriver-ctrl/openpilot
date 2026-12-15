"""Standalone HTTPS service; no vehicle-control interfaces."""
import json
import os
import ssl
import threading
import time
from contextlib import ExitStack
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path

from .approval_ipc import call
from .boot_diagnostic import build_tls_context, load_tls_credentials
from .enrollment import parse, enroll, read_private


class Server(HTTPServer):
  def get_request(self):
    conn, addr = super().get_request()
    conn.settimeout(2)
    try:
      return self.context.wrap_socket(conn, server_side=True), addr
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
    if self.path != "/api/status":
      return self.reply(404, {"error": "not_found"})
    self.reply(200, {"enabled": False, "transport": "mtls"})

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
    except PermissionError:
      self.reply(403, {"error": "approval_required"})
    except (ValueError, TypeError, OSError, KeyError):
      self.reply(400, {"error": "invalid_request"})


class RemoteSession:
  def __init__(self, path, uid, offroad):
    self.path, self.uid, self.offroad = path, uid, offroad

  def request(self, code, digest):
    return self.offroad() and call(self.path, "request", code, digest, self.uid)

  def consume(self, code, digest):
    return self.offroad() and call(self.path, "consume", code, digest, self.uid)


def make_server(address, directory, enrollment_only=False, session=None):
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
    status = stack.enter_context(make_server(("0.0.0.0", 8443), directory))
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
