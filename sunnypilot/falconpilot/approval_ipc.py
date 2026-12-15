"""Local pairing IPC. The UI owns approval; the API can only request/consume."""
import json
import os
import socket
import stat
import struct

MAX_MESSAGE = 4096


def check_directory(path):
  info = path.lstat()
  if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
    raise PermissionError("unsafe IPC directory")


def receive(sock):
  with sock.makefile("rb") as stream:
    raw = stream.readline(MAX_MESSAGE + 1)
  if len(raw) > MAX_MESSAGE or not raw.endswith(b"\n"):
    raise ValueError("invalid IPC frame")
  value = json.loads(raw)
  if type(value) is not dict:
    raise ValueError("invalid IPC message")
  return value


def send(sock, value):
  raw = json.dumps(value, separators=(",", ":")).encode() + b"\n"
  if len(raw) > MAX_MESSAGE:
    raise ValueError("oversized IPC frame")
  sock.sendall(raw)


def check_peer(sock, uid):
  _, peer_uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
  if peer_uid != uid:
    raise PermissionError("unexpected IPC peer")


class ApprovalIPC:
  """Call poll from the UI owner thread; never expose approve/start over IPC."""
  def __init__(self, path, session, api_uid):
    check_directory(path.parent)
    self.path, self.session, self.api_uid = path, session, api_uid
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
      self.sock.bind(str(path))
      os.chmod(path, 0o600)
      self.sock.listen(4)
      self.sock.setblocking(False)
    except BaseException:
      self.sock.close()
      raise

  def poll(self):
    try:
      conn, _ = self.sock.accept()
    except BlockingIOError:
      return
    with conn:
      conn.settimeout(0.05)
      try:
        check_peer(conn, self.api_uid)
        msg = receive(conn)
        if set(msg) != {"op", "code", "digest"}:
          raise ValueError("invalid request")
        op = msg["op"]
        if op not in ("request", "consume"):
          raise ValueError("invalid operation")
        result = getattr(self.session, op)(msg["code"], msg["digest"])
        send(conn, {"ok": result is True})
      except (OSError, ValueError, TypeError):
        return

  def close(self):
    self.session.cancel()
    self.sock.close()
    self.path.unlink(missing_ok=True)


def call(path, op, code, digest, ui_uid):
  try:
    check_directory(path.parent)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
      sock.settimeout(0.5)
      sock.connect(str(path))
      check_peer(sock, ui_uid)
      send(sock, {"op": op, "code": code, "digest": digest})
      return receive(sock) == {"ok": True}
  except (OSError, ValueError, TypeError):
    return False
