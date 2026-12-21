"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import re
import socket
import time

import pyray as rl

from collections.abc import Callable

from cereal import custom
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigDialog, BigConfirmationDialog
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.onboarding import SunnylinkConsentPage
from openpilot.selfdrive.ui.sunnypilot.mici.widgets.sunnylink_pairing_dialog import SunnylinkPairingDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.sunnylink.api import UNREGISTERED_SUNNYLINK_DONGLE_ID
from openpilot.system.ui.lib.application import gui_app, MousePos, FontWeight
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.system.version import sunnylink_consent_version, sunnylink_consent_declined



def _backup_metadata(sm):
  return {entry.key: entry.value for entry in sm["backupManagerSP"].currentBackup.backupMetadata}


class SunnylinkInfo(Widget):
  def __init__(self):
    super().__init__()

    self.set_rect(rl.Rectangle(0, 0, 360, 180))

    header_color = rl.Color(255, 255, 255, int(255 * 0.9))
    subheader_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    max_width = int(self._rect.width - 20)
    self.device_id_header = UnifiedLabel(tr("device id"), 48, max_width=max_width, text_color=header_color,
                                         font_weight=FontWeight.DISPLAY, shimmer=True)
    self.device_id_text = UnifiedLabel(UNREGISTERED_SUNNYLINK_DONGLE_ID, 32, max_width=max_width, text_color=subheader_color,
                                       font_weight=FontWeight.ROMAN, scroll=True)

    self.sponsor_header = UnifiedLabel(tr("sponsor tier"), 48, max_width=max_width, text_color=header_color,
                                       font_weight=FontWeight.DISPLAY, shimmer=True)
    self.sponsor_text = UnifiedLabel("N/A", 32, max_width=max_width, text_color=subheader_color, font_weight=FontWeight.ROMAN)

  def _render(self, _):
    self.device_id_header.set_position(self._rect.x + 20, self._rect.y - 10)
    self.device_id_header.render()

    self.device_id_text.set_position(self._rect.x + 20, self._rect.y + 68 - 25)
    self.device_id_text.render()

    self.sponsor_header.set_position(self._rect.x + 20, self._rect.y + 114 - 30)
    self.sponsor_header.render()

    self.sponsor_text.set_position(self._rect.x + 20, self._rect.y + 161 - 25)
    self.sponsor_text.render()

class SunnylinkLayoutMici(NavScroller):
  def __init__(self, back_callback: Callable):
    super().__init__()
    self.set_back_callback(back_callback)
    self._pending = None
    self._sunnylink_enabled = ui_state.params.get("SunnylinkEnabled")

    self._sunnylink_info = SunnylinkInfo()

    self._sunnylink_toggle = BigToggle(text=tr("enable sunnylink"),
                                       initial_state=self._sunnylink_enabled,
                                       toggle_callback=self._sunnylink_toggle_callback)
    self._sunnylink_sponsor_button = SunnylinkPairBigButton(sponsor_pairing=False)
    self._sunnylink_pair_button = SunnylinkPairBigButton(sponsor_pairing=True)
    self._backup_btn = BigButton(tr("backup settings"), "")
    self._backup_btn.set_click_callback(lambda: self._handle_backup_restore_btn(restore=False))
    self._restore_btn = BigButton(tr("restore settings"), "")
    self._restore_btn.set_click_callback(lambda: self._handle_backup_restore_btn(restore=True))
    self._sunnylink_uploader_toggle = BigToggle(text=tr("sunnylink uploader"), initial_state=False,
                                                toggle_callback=self._sunnylink_uploader_callback)

    self._scroller.add_widgets([
      self._sunnylink_info,
      self._sunnylink_toggle,
      self._sunnylink_sponsor_button,
      self._sunnylink_pair_button,
      self._backup_btn,
      self._restore_btn,
      self._sunnylink_uploader_toggle
    ])

  def _update_state(self):
    super()._update_state()
    self._sunnylink_enabled = ui_state.params.get("SunnylinkEnabled")
    self._sunnylink_toggle.set_checked(self._sunnylink_enabled)
    self._sunnylink_pair_button.set_visible(self._sunnylink_enabled)
    self._sunnylink_sponsor_button.set_visible(self._sunnylink_enabled)
    self._backup_btn.set_visible(self._sunnylink_enabled)
    self._restore_btn.set_visible(self._sunnylink_enabled)
    self._sunnylink_uploader_toggle.set_visible(self._sunnylink_enabled)
    self.handle_backup_restore_progress()

    self._sunnylink_info.device_id_text.set_text(ui_state.params.get("SunnylinkDongleId") or UNREGISTERED_SUNNYLINK_DONGLE_ID)
    self._sunnylink_info.sponsor_text.set_text(ui_state.sunnylink_state.get_sponsor_tier().name.lower() or "N/A")
    self._sunnylink_info.set_visible(self._sunnylink_enabled)

    if ui_state.sunnylink_state.is_sponsor():
      self._sunnylink_sponsor_button.set_text(tr("thanks"))
      self._sunnylink_sponsor_button.set_value(ui_state.sunnylink_state.get_sponsor_tier().name.lower())
      self._sunnylink_sponsor_button.set_enabled(False)
    else:
      self._sunnylink_sponsor_button.set_text(tr("sponsor"))
      self._sunnylink_sponsor_button.set_value("")

    if ui_state.sunnylink_state.is_paired():
      self._sunnylink_pair_button.set_text(tr("paired"))
    else:
      self._sunnylink_pair_button.set_text(tr("pair"))

  def show_event(self):
    super().show_event()
    ui_state.update_params()
    ui_state.sunnylink_state.set_settings_open(True)

  def hide_event(self):
    super().hide_event()
    ui_state.sunnylink_state.set_settings_open(False)

  @staticmethod
  def _sunnylink_toggle_callback(state: bool):
    sl_consent: bool = ui_state.params.get("CompletedSunnylinkConsentVersion") == sunnylink_consent_version
    sl_enabled: bool = ui_state.params.get("SunnylinkEnabled")

    def sl_terms_accepted():
      ui_state.params.put("CompletedSunnylinkConsentVersion", sunnylink_consent_version)
      ui_state.params.put_bool("SunnylinkEnabled", True)
      gui_app.pop_widget()

    def sl_terms_declined():
      ui_state.params.put("CompletedSunnylinkConsentVersion", sunnylink_consent_declined)
      ui_state.params.put_bool("SunnylinkEnabled", False)
      gui_app.pop_widget()

    if state and not sl_consent and not sl_enabled:
      sl_terms_dlg = SunnylinkConsentPage(on_accept=sl_terms_accepted, on_decline=sl_terms_declined)
      gui_app.push_widget(sl_terms_dlg)
    else:
      ui_state.params.put_bool("SunnylinkEnabled", state)

    ui_state.update_params()

  @staticmethod
  def _sunnylink_uploader_callback(state: bool):
    ui_state.params.put_bool("EnableSunnylinkUploader", state)

  def _action_offer(self, restore):
    # UI hints and slide recheck. Only the manager owns the continuous gate.
    sm = ui_state.sm
    now = time.monotonic_ns()
    try:
      if ui_state.params.get("SunnylinkEnabled") is not True or self._pending:
        return None
      services = {'backupManagerSP': 2_000_000_000, 'deviceState': 1_000_000_000}
      if restore:
        services.update({s: 100_000_000 for s in ('carState', 'selfdriveState', 'selfdriveStateSP', 'carControl')})
      for s, limit in services.items():
        if not (sm.seen[s] is True and sm.valid[s] is True and sm.alive[s] is True
                and 0 < sm.logMonoTime[s] <= now < sm.logMonoTime[s] + limit):
          return None
      if sm['deviceState'].started is not restore or ui_state.is_onroad() is not restore:
        return None
      if restore:
        car, ss, sp, cc = (sm[k] for k in ('carState', 'selfdriveState', 'selfdriveStateSP', 'carControl'))
        if not (str(car.gearShifter) == 'park' and car.standstill is True and car.parkingBrake is True
                and car.canValid is True and car.canTimeout is False and type(car.vEgo) is float and car.vEgo == 0.
                and sp._has('mads') is True
                and all(x.enabled is False and x.active is False and str(x.state) == 'disabled' for x in (ss, sp.mads))
                and cc.enabled is False and cc.latActive is False and cc.longActive is False):
          return None
      meta = _backup_metadata(sm)
      ticket = meta['fp17.offer']
      if meta['fp17.action'] == ('restore' if restore else 'backup') and re.fullmatch('[0-9a-f]{32}', ticket):
        return ticket
    except Exception:
      return None
    return None

  def _handle_backup_restore_btn(self, restore: bool = False):
    ticket = self._action_offer(restore)
    if not ticket:
      return
    lbl = tr("slide to restore") if restore else tr("slide to backup")
    icon = gui_app.texture("icons_mici/settings/device/update.png", 64, 64)
    dlg = BigConfirmationDialog(lbl, icon, confirm_callback=lambda: self._confirm(restore, ticket))
    gui_app.push_widget(dlg)

  def _confirm(self, restore, ticket):
    if self._pending:
      return
    now = time.monotonic_ns()
    if not ticket or ticket != self._action_offer(restore):
      self._show_problem()
      return
    action = 'restore' if restore else 'backup'
    packet = f'{ticket}:{action}:{now}'.encode('ascii')
    try:
      # One nonblocking local send. No persistent command, retry or legacy fallback.
      with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.setblocking(False)
        if client.sendto(packet, b'\0fp17.' + ticket.encode('ascii')) != len(packet):
          raise OSError('incomplete request')
    except OSError:
      self._show_problem()
      return
    self._pending = (restore, ticket, now)
    self._backup_btn.set_enabled(False)
    self._restore_btn.set_enabled(False)

  def _show_problem(self, detail=''):
    self._pending = None
    gui_app.push_widget(BigDialog(title=tr("result unconfirmed"),
                                  description=detail or tr("Check settings before trying again.")))

  def handle_backup_restore_progress(self):
    if self._pending:
      restore, ticket, sent = self._pending
      self._backup_btn.set_enabled(False)
      self._restore_btn.set_enabled(False)
      button = self._restore_btn if restore else self._backup_btn
      try:
        sm, now = ui_state.sm, time.monotonic_ns()
        if not sent <= now < sent + 30_000_000_000:
          self._show_problem()
          return
        meta = _backup_metadata(sm)
        state = sm["backupManagerSP"]
        stamp = sm.logMonoTime['backupManagerSP']
        matched = (sm.seen['backupManagerSP'] is True and sm.alive['backupManagerSP'] is True
                   and sm.valid['backupManagerSP'] is True and sent <= stamp <= now
                   and now - stamp < 2_000_000_000 and meta.get('fp17.result') == ticket)
        if matched:
          status = state.restoreStatus if restore else state.backupStatus
          if status == custom.BackupManagerSP.Status.failed:
            detail = ''
            if restore and 'fp17.total' in meta:
              detail = tr("Verified / total") + f" {int(meta['fp17.verified'])} / {int(meta['fp17.total'])}"
            self._show_problem(detail)
            return
          if status == custom.BackupManagerSP.Status.completed:
            self._pending = None
            # No restart prompt during an ignition-on restore.
            title = tr("settings restored") if restore else tr("settings backed up")
            gui_app.push_widget(BigDialog(title=title, description=""))
            return
          if status == custom.BackupManagerSP.Status.inProgress:
            amount = state.restoreProgress if restore else state.backupProgress
            button.set_value(f"{int(amount)}%")
      except Exception:
        self._show_problem()
      return

    self._backup_btn.set_enabled(bool(self._action_offer(False)))
    self._restore_btn.set_enabled(bool(self._action_offer(True)))
    self._backup_btn.set_value("")
    self._restore_btn.set_value("")


class SunnylinkPairBigButton(BigButton):
  def __init__(self, sponsor_pairing: bool = False):
    self.sponsor_pairing = sponsor_pairing
    super().__init__("")

  def _update_state(self):
    super()._update_state()

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    network_type = ui_state.sm["deviceState"].networkType

    dlg: BigDialog | SunnylinkPairingDialog | None = None

    if network_type == 0:
      dlg = BigDialog(tr("no internet"), tr("please connect to WiFi & try again"))
    elif UNREGISTERED_SUNNYLINK_DONGLE_ID == (ui_state.params.get("SunnylinkDongleId") or UNREGISTERED_SUNNYLINK_DONGLE_ID):
      dlg = BigDialog(tr("sunnylink dongle id not found"), tr("please reboot & try again"))
    elif self.sponsor_pairing:
      dlg = SunnylinkPairingDialog(sponsor_pairing=True)
    elif not self.sponsor_pairing:
      dlg = SunnylinkPairingDialog(sponsor_pairing=False)
    if dlg:
      gui_app.push_widget(dlg)
