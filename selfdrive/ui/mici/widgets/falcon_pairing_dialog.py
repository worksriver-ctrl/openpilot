import os
import json
from pathlib import Path
import pyray as rl
import qrcode
import numpy as np
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.sunnypilot.falconpilot.offline_pairing import OfflinePairing
from openpilot.sunnypilot.falconpilot.approval_ipc import ApprovalIPC
from openpilot.sunnypilot.falconpilot.boot_diagnostic import server_fingerprint
from openpilot.sunnypilot.falconpilot.enrollment import parse


class FalconPairingDialog(NavWidget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    self.session = OfflinePairing(ui_state.is_offroad)
    self.texture = None
    self.shown_digest = None
    self.approve_button = self._child(BigButton("Approve", "Waiting for CSR"))
    self.approve_button.set_enabled(lambda: self.session.active() and self.shown_digest is not None and not self.session.approved and not self.is_dismissing)
    self.approve_button.set_click_callback(self._approve)
    payload = self.session.start(server_fingerprint(Path("/data/falconpilot/tls")))
    self.ipc = None
    try:
      path = Path("/data/falconpilot/ipc/approval.sock")
      path.parent.mkdir(mode=0o700, exist_ok=True)
      self.ipc = ApprovalIPC(path, self.session, os.geteuid())
    except (OSError, ValueError):
      self.session.cancel()
      return
    qr = qrcode.QRCode(box_size=8, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    pixels = np.array(qr.make_image().convert("RGBA"), dtype=np.uint8)
    img = rl.Image()
    img.data = rl.ffi.cast("void *", pixels.ctypes.data)
    img.width = pixels.shape[1]
    img.height = pixels.shape[0]
    img.mipmaps = 1
    img.format = rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8
    self.texture = rl.load_texture_from_image(img)

  def submit_csr(self, code, pem):
    _, digest = parse(pem)
    return self.session.request(code, digest)

  def _approve(self):
    if self.shown_digest is not None and not self.is_dismissing:
      self.session.approve(self.shown_digest)

  def hide_event(self):
    try:
      if self.ipc is not None:
        self.ipc.close()
    finally:
      self.ipc = None
      self.session.cancel()
    if self.texture is not None:
      rl.unload_texture(self.texture)
      self.texture = None
    super().hide_event()

  def _render(self, rect):
    if not self.session.active():
      self.dismiss()
      return
    if self.ipc is not None:
      self.ipc.poll()
    size = min(rect.height - 40, rect.width * 0.42)
    if self.texture is not None and self.texture.id:
      rl.draw_texture_ex(self.texture, rl.Vector2(rect.x + 12, rect.y + 20), 0, size / self.texture.height, rl.WHITE)
    x = rect.x + size + 24
    self.shown_digest = self.session.digest
    status = "Offline only" if not self.shown_digest else self.shown_digest[:16]
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), status, rl.Vector2(x, rect.y + 24), 28, 0, rl.WHITE)
    self.approve_button.set_value("Approved" if self.session.approved else "Review CSR" if self.shown_digest else "Waiting for CSR")
    self.approve_button.render(rl.Rectangle(x, rect.y + 85, min(402, rect.width - size - 36), 180))
    try:
      with Path("/data/falconpilot/last_tls_error.json").open("r") as stream:
        error = json.loads(stream.read(2048))
      reason = str(error.get("reason") or error.get("type") or "unknown")[:80]
      code = str(error.get("verify_code"))[:12]
      rl.draw_text_ex(gui_app.font(FontWeight.BOLD), "Last TLS error (8443): " + code,
                      rl.Vector2(x, rect.y + 270), 22, 0, rl.WHITE)
      for i in range(0, len(reason), 24):
        rl.draw_text_ex(gui_app.font(FontWeight.BOLD), reason[i:i+24],
                        rl.Vector2(x, rect.y + 298 + i // 24 * 24), 20, 0, rl.WHITE)
    except (OSError, ValueError, TypeError, AttributeError):
      pass
