import socket
import time
from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.ui_state import ui_state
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
    self._settings_sound = None
    self._next_sound_poll = 0.0
    self.status = "Wi-Fi接続後に開き直してください"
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
      self.status = "スマートフォンでQRコードを読み取る"
    except (OSError, ValueError):
      pass

  def _poll_settings_sound(self):
    sm = ui_state.sm
    offroad = (sm.alive['deviceState'] and sm.valid['deviceState']
               and not sm['deviceState'].started and not ui_state.ignition)
    if not offroad:
      if self._settings_sound is not None:
        rl.stop_sound(self._settings_sound)
      return
    now = time.monotonic()
    if now < self._next_sound_poll:
      return
    self._next_sound_poll = now + 0.25
    marker = Path('/data/falconpilot/settings_applied')
    try:
      if not marker.is_file():
        return
      if not rl.is_audio_device_ready():
        rl.init_audio_device()
      if not rl.is_audio_device_ready():
        return
      if self._settings_sound is None:
        self._settings_sound = rl.load_sound(BASEDIR + '/selfdrive/assets/sounds/prompt_single_high.wav')
      if not self._settings_sound.frameCount:
        return
      marker.unlink()
      rl.play_sound(self._settings_sound)
    except OSError:
      pass

  def hide_event(self):
    if self._settings_sound is not None:
      rl.stop_sound(self._settings_sound)
      rl.unload_sound(self._settings_sound)
      self._settings_sound = None
    if self.texture is not None:
      rl.unload_texture(self.texture)
      self.texture = None
    super().hide_event()

  def _render(self, rect):
    self._poll_settings_sound()
    size = min(rect.height - 40, rect.width * 0.55)
    if self.texture is not None and self.texture.id:
      rl.draw_texture_ex(self.texture, rl.Vector2(rect.x + 12, rect.y + 20), 0, size / self.texture.height, rl.WHITE)
    x = rect.x + size + 24
    y = rect.y + 24
    accent = rl.Color(60, 190, 240, 255)
    rl.draw_triangle(rl.Vector2(x, y), rl.Vector2(x + 16, y + 30),
                     rl.Vector2(x + 32, y + 8), accent)
    rl.draw_triangle(rl.Vector2(x + 32, y + 8), rl.Vector2(x + 16, y + 30),
                     rl.Vector2(x + 48, y), accent)
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), "Falcon Pilot",
                    rl.Vector2(x + 56, y), 28, 0, rl.WHITE)
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), "スマートフォン接続",
                    rl.Vector2(x, y + 34), 20, 0, rl.WHITE)
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), self.status,
                    rl.Vector2(x, rect.y + 82), 20, 0, rl.WHITE)
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD), "QRコードは共有しないでください",
                    rl.Vector2(x, rect.y + 112), 18, 0, rl.WHITE)
