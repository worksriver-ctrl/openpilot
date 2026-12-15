import socket
from pathlib import Path
from urllib.parse import urlencode
import pyray as rl
import qrcode
import numpy as np
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.sunnypilot.falconpilot.boot_diagnostic import server_fingerprint
from openpilot.sunnypilot.falconpilot.https_api import pairing_token


def lan_host():
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.connect(("192.0.2.1", 9))
    host = sock.getsockname()[0]
  if host.startswith("127.") or host == "0.0.0.0":
    raise ValueError("LAN address unavailable")
  return host


class FalconPairingDialog(NavWidget):
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
    self.texture = None
    self.status = "Connect to Wi-Fi and reopen"
    try:
      directory = Path("/data/falconpilot")
      payload = "falconpilot://pair?" + urlencode({
        "host": "https://" + lan_host() + ":8443",
        "token": pairing_token(directory),
        "sha256": server_fingerprint(directory / "tls"),
      })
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
      self.status = "Scan QR to connect"
    except (OSError, ValueError):
      pass

  def hide_event(self):
    if self.texture is not None:
      rl.unload_texture(self.texture)
      self.texture = None
    super().hide_event()

  def _render(self, rect):
    size = min(rect.height - 40, rect.width * 0.55)
    if self.texture is not None and self.texture.id:
      rl.draw_texture_ex(self.texture, rl.Vector2(rect.x + 12, rect.y + 20), 0, size / self.texture.height, rl.WHITE)
    x = rect.x + size + 24
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), self.status,
                    rl.Vector2(x, rect.y + 24), 24, 0, rl.WHITE)
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), "Keep QR private",
                    rl.Vector2(x, rect.y + 65), 22, 0, rl.WHITE)
