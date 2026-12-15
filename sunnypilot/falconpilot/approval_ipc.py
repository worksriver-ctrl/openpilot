"""Local pairing IPC. The UI owns approval; the API can only request/consume."""
import json
import os
import socket
import stat
import struct

MAX_MESSAGE = 4096

class IPCRejected(PermissionError):
  pass

ERRORS = frozenset(("offroad_unavailable", "session_inactive", "session_expired", "code_mismatch",
                    "invalid_csr_digest", "csr_conflict", "approval_required", "session_rejected",
                    "ipc_uid_mismatch", "ipc_permission_denied", "ipc_protocol_error"))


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
    raise IPCRejected("ipc_uid_mismatch")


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
        send(conn, {"ok": True} if result is True else {"ok": False, "error": self.session.rejection(op, msg["code"], msg["digest"])})
      except IPCRejected:
        send(conn, {"ok": False, "error": "ipc_uid_mismatch"})
      except (OSError, ValueError, TypeError):
        return

  def close(self):
    self.session.cancel()
    self.sock.close()
    self.path.unlink(missing_ok=True)


def call_diagnostic(path, op, code, digest, ui_uid):
  try:
    check_directory(path.parent)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
      sock.settimeout(0.5)
      sock.connect(str(path))
      check_peer(sock, ui_uid)
      send(sock, {"op": op, "code": code, "digest": digest})
      response = receive(sock)
      if response == {"ok": True}:
        return True
      error = response.get("error")
      if response.get("ok") is False and isinstance(error, str) and error in ERRORS:
        raise IPCRejected(error)
      raise IPCRejected("ipc_protocol_error")
  except IPCRejected:
    raise
  except FileNotFoundError:
    raise IPCRejected("ipc_socket_missing") from None
  except PermissionError:
    raise IPCRejected("ipc_permission_denied") from None
  except TimeoutError:
    raise IPCRejected("ipc_timeout") from None
  except ConnectionRefusedError:
    raise IPCRejected("ipc_listener_unavailable") from None
  except (ValueError, TypeError):
    raise IPCRejected("ipc_protocol_error") from None
  except OSError:
    raise IPCRejected("ipc_transport_error") from None


def call(path, op, code, digest, ui_uid):
  try:
    return call_diagnostic(path, op, code, digest, ui_uid)
  except IPCRejected:
    return False
