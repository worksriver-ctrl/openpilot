"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import socket
import time
from urllib.parse import quote

import pyray as rl
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.mici.widgets.pairing_dialog import PairingDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.falconpilot.secure_transport import server_fingerprint
from openpilot.sunnypilot.falconpilot.pairing_auth import PairingAuth, PAIRING_CODE_TTL_S
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel

# QR payload format (Android app must parse the same):
#   falconpilot://pair?code=<one-time code>&host=<https://<device ip>:8765>
# "host" is omitted when the LAN address cannot be determined; the app
# then falls back to its saved/discovered host. The code is valid for
# PAIRING_CODE_TTL_S seconds and can be claimed only once via
# POST /pair/claim.
QR_SCHEME = "falconpilot://pair"
API_PORT = int(os.getenv("FALCONPILOT_API_PORT", "8765"))
# deviceState is published at 2 Hz; older than this is stale.
DEVICE_STATE_MAX_AGE_S = 3.0
MAX_DEVICE_ROWS = 5  # pairing_auth caps registered devices at 5


class _DeviceRow(Widget):
  """One registered device; tap once to arm, tap again to revoke.

  Two taps instead of a confirm dialog: ConfirmDialog is sized for
  the big UI and does not fit the mici screen. Arming expires after
  a few seconds so a stray later tap cannot revoke.
  """

  ARM_TIMEOUT_S = 5.0

  def __init__(self, on_revoke, approval=False):
    super().__init__()
    self._on_revoke = on_revoke
    self._approval = approval
    self.device_id: str | None = None
    self._armed_until = float("-inf")
    self._label = UnifiedLabel("", font_size=28, font_weight=FontWeight.NORMAL,
                               text_color=rl.Color(255, 255, 255, int(255 * 0.85)), line_height=0.8)

  def set_device(self, device: dict | None):
    next_id = device.get("device_id") if device else None
    if next_id != self.device_id:
      self._armed_until = float("-inf")
    self.device_id = next_id
    if device is None:
      self._armed_until = float("-inf")
      self._label.set_text("")
      return
    name = str(device.get("device_name") or "device")
    if self._approval:
      self._label.set_text(("Approve " if self.armed else "Tap ") + name)
    elif time.monotonic() < self._armed_until:
      self._label.set_text(tr("tap again to revoke: {}").format(name))
    else:
      self._label.set_text(tr("{}  (tap to revoke)").format(name))

  @property
  def armed(self) -> bool:
    return time.monotonic() < self._armed_until

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    if self.device_id is None:
      return
    if self.armed:
      self._armed_until = float("-inf")
      self._on_revoke(self.device_id)
    else:
      self._armed_until = time.monotonic() + self.ARM_TIMEOUT_S

  def _render(self, rect: rl.Rectangle):
    if self.device_id is None:
      return
    if self.armed:
      rl.draw_rectangle_rounded(rect, 0.3, 6, rl.Color(180, 60, 60, 200))
    self._label.set_max_width(int(rect.width - 8))
    self._label.set_position(rect.x + 4, rect.y + 2)
    self._label.render()


def _lan_host() -> str | None:
  """Best-effort LAN address of this device, e.g. https://192.168.11.32:8765."""
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      # No packet is sent; this only asks the OS which source address
      # would be used to reach the LAN gateway.
      sock.connect(("192.168.1.1", 80))
      ip = sock.getsockname()[0]
  except OSError:
    try:
      ip = socket.gethostbyname(socket.gethostname())
    except OSError:
      return None
  if not ip or ip.startswith("127."):
    return None
  return f"https://{ip}:{API_PORT}"


class FalconPairingDialog(PairingDialog):
  """QR pairing dialog for the Falcon Pilot phone app.

  Opening the dialog issues a one-time pairing code (shared with the
  API process through the pairing_auth store file) and shows it as a
  QR code. The code is re-issued before it expires while the dialog
  stays open, and cancelled when the dialog is dismissed.

  Registered devices are listed beside the QR code; tapping a row
  twice revokes that device. Listing/revoking is offroad-only, like
  pairing itself.
  """

  # Re-issue a little before the code itself expires.
  QR_REFRESH_INTERVAL = max(10, int(PAIRING_CODE_TTL_S) - 10)

  def __init__(self):
    PairingDialog.__init__(self)
    self._auth = PairingAuth()
    self._cancelled = True
    self._displayed_code = None
    self._approval_row = self._child(_DeviceRow(self._approve_code, approval=True))
    self._last_status_update = float("-inf")
    self._pair_label = UnifiedLabel(tr("pair with falcon pilot"), font_size=48, font_weight=FontWeight.BOLD,
                                    text_color=rl.Color(255, 255, 255, int(255 * 0.9)), line_height=0.8)
    self._status_label = UnifiedLabel("", font_size=36, font_weight=FontWeight.NORMAL,
                                      text_color=rl.Color(255, 255, 255, int(255 * 0.6)), line_height=0.8)
    self._devices: list[dict] = []
    self._device_rows = [self._child(_DeviceRow(self._revoke_device)) for _ in range(MAX_DEVICE_ROWS)]

  def _approve_code(self, digest: str):
    code = self._displayed_code
    if self._is_offroad() and not self._cancelled and code:
      if self._auth.approve_pairing(code, digest):
        self._status_label.set_text("QR approved")
        self._displayed_code = None

  def _revoke_device(self, device_id: str):
    # Re-check offroad at tap time; the row may have been armed
    # before the vehicle started moving.
    if not self._is_offroad():
      return
    try:
      self._auth.revoke(device_id)
    except Exception:
      cloudlog.exception("Failed to revoke falcon paired device")
    self._last_status_update = float("-inf")
    self._update_status()

  def _is_offroad(self) -> bool:
    """True only when offroad is positively confirmed.

    Mirrors the API side: missing/unreadable IsOnroad is unknown, not
    offroad. The params are only rewritten on a started transition,
    so also require a fresh deviceState (the UI process already
    subscribes) agreeing the vehicle is not started; a stale signal
    blocks pairing/revoking instead of trusting old params.
    """
    try:
      if self._params.get("IsOnroad") is None:
        return False
      if self._params.get_bool("IsOnroad"):
        return False
      if not (self._params.get("IsOffroad") is not None and bool(self._params.get_bool("IsOffroad"))):
        return False
      sm = ui_state.sm
      if not sm.seen["deviceState"] or not sm.valid["deviceState"]:
        return False
      if time.monotonic() - sm.recv_time["deviceState"] > DEVICE_STATE_MAX_AGE_S:
        return False
      return not sm["deviceState"].started and not ui_state.started
    except Exception:
      return False

  def _generate_qr_code(self) -> None:
    if not self._is_offroad():
      # Onroad/unknown: no QR, no code. Cancel any pending code and
      # clear the texture so a stale QR is not left on screen.
      self._cancel()
      if self._qr_texture and self._qr_texture.id != 0:
        rl.unload_texture(self._qr_texture)
      self._qr_texture = None
      return
    super()._generate_qr_code()

  def _check_qr_refresh(self) -> None:
    if not self._is_offroad():
      if self._qr_texture is not None or not self._cancelled:
        self._generate_qr_code()  # clears QR + cancels code
      # Re-check soon so the QR appears once parked, without
      # auto-reissuing codes while driving.
      self._last_qr_generation = time.monotonic() - self.QR_REFRESH_INTERVAL + 2.0
      return
    super()._check_qr_refresh()

  def _get_pairing_url(self) -> str:
    if not self._is_offroad():
      raise RuntimeError("pairing is only available while parked")
    fingerprint = server_fingerprint()
    code = self._auth.start_pairing()
    self._cancelled = False
    self._displayed_code = code
    url = f"{QR_SCHEME}?code={quote(code, safe='')}&sha256={fingerprint}"
    host = _lan_host()
    if host:
      url += f"&host={quote(host, safe='')}"
    return url

  def _cancel(self) -> None:
    self._displayed_code = None
    if not self._cancelled:
      self._cancelled = True
      try:
        self._auth.cancel_pairing()
      except Exception:
        cloudlog.exception("Failed to cancel falcon pairing code")

  def show_event(self):
    super().show_event()
    # Always issue a fresh code when the dialog is opened.
    self._last_qr_generation = float("-inf")
    self._update_status()

  def dismiss(self, callback=None):
    self._cancel()
    super().dismiss(callback)

  def _update_state(self):
    # Swipe-to-dismiss does not go through dismiss(); cancel once the
    # dismiss animation is actually playing (not while merely dragging).
    if self._playing_dismiss_animation:
      self._cancel()
    # PairingDialog._update_state dismisses on comma-connect pairing,
    # which does not apply here; go straight to NavWidget.
    super(PairingDialog, self)._update_state()

  def _update_status(self):
    now = time.monotonic()
    if now - self._last_status_update < 2.0:
      return
    self._last_status_update = now
    if not self._is_offroad():
      self._devices = []
      self._status_label.set_text(tr("pairing is available while parked"))
      return
    try:
      self._devices = self._auth.list_devices()
    except Exception:
      self._devices = []
    self._status_label.set_text(tr("paired devices: {}").format(len(self._devices)))

  def _render_qr_code(self) -> None:
    if not self._is_offroad():
      return  # no QR (and no "QR Code Error") while onroad/unknown
    super()._render_qr_code()

  def _render(self, rect: rl.Rectangle):
    super()._render(rect)
    self._update_status()
    label_x = self._rect.x + 8 + self._rect.height + 24
    self._status_label.set_max_width(int(self._rect.width - label_x))
    self._status_label.set_position(label_x, self._rect.y + 16 + 120)
    self._status_label.render()
    # Registered-device rows under the status label (offroad only;
    # _devices is emptied while onroad/unknown). Row height fits the
    # 240px mici screen: title + status + up to 5 rows.
    row_y = self._rect.y + 16 + 120 + 44
    approval = self._approval_row
    digest = self._auth.pending_csr(self._displayed_code) if self._displayed_code and self._is_offroad() else None
    approval.set_device({"device_id": digest, "device_name": digest[:12]} if digest else None)
    approval.set_enabled(bool(digest))
    if digest and self._is_offroad() and row_y + 32 <= self._rect.y + self._rect.height:
      approval.render(rl.Rectangle(label_x, row_y, self._rect.width - (label_x - self._rect.x) - 8, 32))
      row_y += 32
    row_h = 32
    offroad = self._is_offroad()
    for i, row in enumerate(self._device_rows):
      device = self._devices[i] if i < len(self._devices) else None
      row.set_device(device)
      row.set_enabled(device is not None and offroad)
      if device is not None and row_y + row_h <= self._rect.y + self._rect.height:
        row.render(rl.Rectangle(label_x, row_y, self._rect.width - (label_x - self._rect.x) - 8, row_h))
      row_y += row_h

  def __del__(self):
    self._cancel()
    super().__del__()


if __name__ == "__main__":
  gui_app.init_window("falcon pairing")
  pairing = FalconPairingDialog()
  gui_app.push_widget(pairing)
  try:
    for _ in gui_app.render():
      pass
  finally:
    del pairing
