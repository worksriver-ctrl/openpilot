#!/usr/bin/env python3
"""Wrap Comma 4 (mici) UI menu strings in tr() and add Japanese translations to app_ja.po."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import sys

# (relative_path, list of (old, new) replacements)
PATCHES: dict[str, list[tuple[str, str]]] = {
  "selfdrive/ui/mici/layouts/settings/settings.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app, FontWeight\n",
      "from openpilot.system.ui.lib.application import gui_app, FontWeight\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('SettingsBigButton("toggles",', 'SettingsBigButton(tr("toggles"),'),
    ('SettingsBigButton("network",', 'SettingsBigButton(tr("network"),'),
    ('SettingsBigButton("device",', 'SettingsBigButton(tr("device"),'),
    ('SettingsBigButton("developer",', 'SettingsBigButton(tr("developer"),'),
    ('SettingsBigButton("firehose",', 'SettingsBigButton(tr("firehose"),'),
  ],
  "selfdrive/ui/mici/layouts/settings/toggles.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app\n",
      "from openpilot.system.ui.lib.application import gui_app\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    (
      'BigMultiParamToggle("driving personality", "LongitudinalPersonality", ["aggressive", "standard", "relaxed"])',
      'BigMultiParamToggle(tr("driving personality"), "LongitudinalPersonality", [tr("aggressive"), tr("standard"), tr("relaxed")])',
    ),
    ('BigParamControl("experimental mode",', 'BigParamControl(tr("experimental mode"),'),
    ('BigParamControl("use metric units",', 'BigParamControl(tr("use metric units"),'),
    ('BigParamControl("lane departure warnings",', 'BigParamControl(tr("lane departure warnings"),'),
    ('BigParamControl("always-on driver monitor",', 'BigParamControl(tr("always-on driver monitor"),'),
    ('BigParamControl("record & upload driver camera",', 'BigParamControl(tr("record & upload driver camera"),'),
    ('BigParamControl("record & upload mic audio",', 'BigParamControl(tr("record & upload mic audio"),'),
    ('BigParamControl("enable sunnypilot",', 'BigParamControl(tr("enable sunnypilot"),'),
  ],
  "selfdrive/ui/mici/layouts/settings/device.py": [
    (
      'BigConfirmationDialog(f"slide to\\n{action_text.lower()}",',
      'BigConfirmationDialog(tr("slide to\\n{}").format(action_text.lower()),',
    ),
    (
      'BigDialog("", f"Disengage to {action_text}")',
      'BigDialog("", tr("Disengage to {}").format(action_text))',
    ),
    ('UnifiedLabel("device ID",', 'UnifiedLabel(tr("device ID"),'),
    ('UnifiedLabel("serial",', 'UnifiedLabel(tr("serial"),'),
    ('super().__init__("pair", "connect.comma.ai",', 'super().__init__(tr("pair"), "connect.comma.ai",'),
    ('self.set_text("paired")', 'self.set_text(tr("paired"))'),
    ('self.set_value("subscribed")', 'self.set_value(tr("subscribed"))'),
    ('self.set_value("upgrade to prime")', 'self.set_value(tr("upgrade to prime"))'),
    ('self.set_text("pair")', 'self.set_text(tr("pair"))'),
    ('super().__init__("update sunnypilot",', 'super().__init__(tr("update sunnypilot"),'),
    ('if self.get_value() == "download update":', 'if self.get_value() == tr("download update"):'),
    ('elif self.get_value() == "update now":', 'elif self.get_value() == tr("update now"):'),
    ('self.set_text("update sunnypilot")', 'self.set_text(tr("update sunnypilot"))'),
    ('if self.get_value() != "update now":', 'if self.get_value() != tr("update now"):'),
    ('self.set_value("update now")', 'self.set_value(tr("update now"))'),
    ('self.set_value("updater failed\\nto respond")', 'self.set_value(tr("updater failed\\nto respond"))'),
    ('if self.get_value() != "failed to update":', 'if self.get_value() != tr("failed to update"):'),
    ('self.set_value("failed to update")', 'self.set_value(tr("failed to update"))'),
    ('if self.get_value() != "download update":', 'if self.get_value() != tr("download update"):'),
    ('self.set_value("download update")', 'self.set_value(tr("download update"))'),
    ('if self.get_value() == "checking...":', 'if self.get_value() in ("checking...", tr("checking...")):'),
    ('self.set_value("up to date")', 'self.set_value(tr("up to date"))'),
    (
      'EngagedConfirmationButton("reset calibration", "reset",',
      'EngagedConfirmationButton(tr("reset calibration"), tr("reset"),',
    ),
    (
      'EngagedConfirmationButton("uninstall sunnypilot", "uninstall",',
      'EngagedConfirmationButton(tr("uninstall sunnypilot"), tr("uninstall"),',
    ),
    ('EngagedConfirmationCircleButton("reboot",', 'EngagedConfirmationCircleButton(tr("reboot"),'),
    ('EngagedConfirmationCircleButton("power off",', 'EngagedConfirmationCircleButton(tr("power off"),'),
    ('BigButton("regulatory info",', 'BigButton(tr("regulatory info"),'),
    ('BigButton("driver\\ncamera preview",', 'BigButton(tr("driver\\ncamera preview"),'),
    ('BigButton("review\\ntraining guide",', 'BigButton(tr("review\\ntraining guide"),'),
    ('BigButton("terms &\\nconditions",', 'BigButton(tr("terms &\\nconditions"),'),
  ],
  "selfdrive/ui/mici/layouts/settings/developer.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app\n",
      "from openpilot.system.ui.lib.application import gui_app\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('BigConfirmationCircleButton("enable alpha\\nlongitudinal",', 'BigConfirmationCircleButton(tr("enable alpha\\nlongitudinal"),'),
    (
      'GreyBigButton("enabling alpha longitudinal", "scroll to continue",',
      'GreyBigButton(tr("enabling alpha longitudinal"), tr("scroll to continue"),',
    ),
    (
      'GreyBigButton("", "WARNING: alpha longitudinal control may disable Automatic Emergency Braking (AEB)")',
      'GreyBigButton("", tr("WARNING: alpha longitudinal control may disable Automatic Emergency Braking (AEB)"))',
    ),
    (
      'GreyBigButton("", "On this car, openpilot defaults to the stock system\'s built-in ACC.")',
      'GreyBigButton("", tr("On this car, openpilot defaults to the stock system\'s built-in ACC."))',
    ),
    (
      'GreyBigButton("", "Enabling this will switch to openpilot longitudinal control.")',
      'GreyBigButton("", tr("Enabling this will switch to openpilot longitudinal control."))',
    ),
    (
      'GreyBigButton("", "Using Experimental mode is recommended with openpilot longitudinal control alpha.")',
      'GreyBigButton("", tr("Using Experimental mode is recommended with openpilot longitudinal control alpha."))',
    ),
    (
      'GreyBigButton("", "Changing this setting will restart openpilot if the car is powered on.")',
      'GreyBigButton("", tr("Changing this setting will restart openpilot if the car is powered on."))',
    ),
    ('self._ssh_keys_btn.set_value("Loading...")', 'self._ssh_keys_btn.set_value(tr("Loading..."))'),
    ('self._ssh_keys_btn.set_value("Not set")', 'self._ssh_keys_btn.set_value(tr("Not set"))'),
    ('BigInputDialog("enter GitHub username...",', 'BigInputDialog(tr("enter GitHub username..."),'),
    ('BigDialog("", "Please connect to Wi-Fi to fetch your key.")', 'BigDialog("", tr("Please connect to Wi-Fi to fetch your key."))'),
    (
      'BigButton("SSH keys", "Not set" if not github_username else github_username,',
      'BigButton(tr("SSH keys"), tr("Not set") if not github_username else github_username,',
    ),
    ('BigToggle("joystick debug mode",', 'BigToggle(tr("joystick debug mode"),'),
    ('BigToggle("longitudinal maneuver mode",', 'BigToggle(tr("longitudinal maneuver mode"),'),
    ('BigToggle("lateral maneuver mode",', 'BigToggle(tr("lateral maneuver mode"),'),
    ('BigToggle("alpha longitudinal",', 'BigToggle(tr("alpha longitudinal"),'),
    ('BigParamControl("ui debug mode",', 'BigParamControl(tr("ui debug mode"),'),
  ],
  "selfdrive/ui/mici/layouts/settings/network/network_layout.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app\n",
      "from openpilot.system.ui.lib.application import gui_app\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('BigToggle("enable tethering",', 'BigToggle(tr("enable tethering"),'),
    ('BigInputDialog("enter password...",', 'BigInputDialog(tr("enter password..."),'),
    ('BigButton("tethering password",', 'BigButton(tr("tethering password"),'),
    (
      "        'default': MeteredType.UNKNOWN,\n        'metered': MeteredType.YES,\n        'unmetered': MeteredType.NO",
      "        tr('default'): MeteredType.UNKNOWN,\n        tr('metered'): MeteredType.YES,\n        tr('unmetered'): MeteredType.NO",
    ),
    (
      'BigMultiToggle("network usage", ["default", "metered", "unmetered"],',
      'BigMultiToggle(tr("network usage"), [tr("default"), tr("metered"), tr("unmetered")],',
    ),
    ('BigParamControl("enable roaming",', 'BigParamControl(tr("enable roaming"),'),
    ('BigButton("apn settings", "edit")', 'BigButton(tr("apn settings"), tr("edit"))'),
    ('BigParamControl("cellular metered",', 'BigParamControl(tr("cellular metered"),'),
    ('BigInputDialog("enter APN...",', 'BigInputDialog(tr("enter APN..."),'),
    (
      "        MeteredType.UNKNOWN: 'default',\n        MeteredType.YES: 'metered',\n        MeteredType.NO: 'unmetered'\n      }.get(self._wifi_manager.current_network_metered, 'default'))",
      "        MeteredType.UNKNOWN: tr('default'),\n        MeteredType.YES: tr('metered'),\n        MeteredType.NO: tr('unmetered')\n      }.get(self._wifi_manager.current_network_metered, tr('default')))",
    ),
  ],
  "selfdrive/ui/mici/layouts/settings/network/__init__.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app\n",
      "from openpilot.system.ui.lib.application import gui_app\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('super().__init__("wi-fi", "not connected",', 'super().__init__(tr("wi-fi"), tr("not connected"),'),
    ('self.set_value("starting" if self._wifi_manager.is_tethering_active() else "connecting...")',
     'self.set_value(tr("starting") if self._wifi_manager.is_tethering_active() else tr("connecting..."))'),
    ('self.set_value(self._wifi_manager.ipv4_address or "obtaining IP...")',
     'self.set_value(self._wifi_manager.ipv4_address or tr("obtaining IP..."))'),
    ('self.set_text("wi-fi")', 'self.set_text(tr("wi-fi"))'),
    ('self.set_value("not connected")', 'self.set_value(tr("not connected"))'),
  ],
  "selfdrive/ui/mici/layouts/settings/network/wifi_ui.py": [
    (
      "from openpilot.system.ui.lib.application import gui_app, MousePos, FontWeight\n",
      "from openpilot.system.ui.lib.application import gui_app, MousePos, FontWeight\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('self.set_value("forgetting...")', 'self.set_value(tr("forgetting..."))'),
    ('self.set_value("starting..." if self._network.is_tethering else "connecting...")',
     'self.set_value(tr("starting...") if self._network.is_tethering else tr("connecting..."))'),
    ('self.set_value("tethering" if self._network.is_tethering else "connected")',
     'self.set_value(tr("tethering") if self._network.is_tethering else tr("connected"))'),
    ('self.set_value("not in range")', 'self.set_value(tr("not in range"))'),
    ('self.set_value("unsupported")', 'self.set_value(tr("unsupported"))'),
    ('self.set_value("wrong password" if self._wrong_password else "connect")',
     'self.set_value(tr("wrong password") if self._wrong_password else tr("connect"))'),
    ('BigConfirmationDialog("slide to forget",', 'BigConfirmationDialog(tr("slide to forget"),'),
    ('super().__init__("", "searching for networks")', 'super().__init__("", tr("searching for networks"))'),
    ('BigInputDialog("enter password...",', 'BigInputDialog(tr("enter password..."),'),
  ],
  "selfdrive/ui/mici/widgets/pairing_dialog.py": [
    (
      "from openpilot.system.ui.lib.application import FontWeight, gui_app\n",
      "from openpilot.system.ui.lib.application import FontWeight, gui_app\nfrom openpilot.system.ui.lib.multilang import tr\n",
    ),
    ('UnifiedLabel("pair with comma connect",', 'UnifiedLabel(tr("pair with comma connect"),'),
  ],
  "selfdrive/ui/sunnypilot/mici/layouts/sunnylink.py": [
    ('description="try again later."', 'description=tr("try again later.")'),
    ('title="slide to restart"', 'title=tr("slide to restart")'),
  ],
  "selfdrive/ui/sunnypilot/mici/layouts/models.py": [
    ('UnifiedLabel("cache size",', 'UnifiedLabel(tr("cache size"),'),
    ('btn = BigButton(folder.lower())', 'btn = BigButton(tr(folder.lower()))'),
  ],
}

JA_TRANSLATIONS: dict[str, str] = {
  # Top-level settings
  "toggles": "トグル設定",
  "network": "ネットワーク",
  "device": "デバイス",
  "developer": "開発者",
  "firehose": "Firehose",
  "sunnylink": "sunnylink",
  "models": "モデル",
  "pair": "ペアリング",
  "paired": "接続済み",
  "subscribed": "契約中",
  "upgrade to prime": "Primeへ更新",
  "slide to exit always offroad": "スライドで通常復帰",
  "disengage to enable always offroad": "常時オフロードには解除が必要",
  "slide to force offroad": "スライドで強制オフロード",

  # Toggles
  "driving personality": "走行スタイル",
  "aggressive": "アグレッシブ",
  "standard": "標準",
  "relaxed": "リラックス",
  "experimental mode": "実験モード",
  "use metric units": "メートル法 (km/h)",
  "lane departure warnings": "車線逸脱警報",
  "always-on driver monitor": "常時ドライバー監視",
  "record & upload driver camera": "車内カメラ録画・送信",
  "record & upload mic audio": "マイク音声録音・送信",
  "enable sunnypilot": "sunnypilot 有効化",

  # Device
  "device ID": "デバイスID",
  "serial": "シリアル",
  "update sunnypilot": "更新を確認",
  "download update": "更新をダウンロード",
  "update now": "今すぐ更新",
  "checking...": "確認中...",
  "up to date": "最新です",
  "failed to update": "更新に失敗",
  "updater failed\nto respond": "更新サーバー\n応答なし",
  "reset calibration": "校正リセット",
  "reset": "リセット",
  "uninstall sunnypilot": "アンインストール",
  "uninstall": "削除",
  "reboot": "再起動",
  "power off": "電源オフ",
  "slide to\n{}": "スライドして\n{}",
  "Disengage to {}": "実行するには制御を解除してください（{}）",
  "regulatory info": "法規・技適情報",
  "driver\ncamera preview": "車内カメラ\nプレビュー",
  "review\ntraining guide": "トレーニング\nガイド確認",
  "terms &\nconditions": "利用規約",
  "pair with comma connect": "comma connect とペアリング",

  # Developer
  "SSH keys": "SSHキー",
  "Not set": "未設定",
  "Loading...": "読込中...",
  "enter GitHub username...": "GitHubユーザー名を入力...",
  "Please connect to Wi-Fi to fetch your key.": "キー取得にはWi-Fi接続が必要です。",
  "joystick debug mode": "ジョイスティック検証",
  "longitudinal maneuver mode": "縦方向テストモード",
  "lateral maneuver mode": "横方向テストモード",
  "alpha longitudinal": "縦制御 (Alpha)",
  "ui debug mode": "UIデバッグ表示",
  "enable alpha\nlongitudinal": "縦制御(Alpha)\nを有効化",
  "enabling alpha longitudinal": "縦制御 (Alpha) の有効化",
  "scroll to continue": "スクロールして続行",
  "WARNING: alpha longitudinal control may disable Automatic Emergency Braking (AEB)": "警告：Alpha縦制御を有効にすると衝突被害軽減ブレーキ(AEB)が無効になる場合があります。",
  "On this car, openpilot defaults to the stock system's built-in ACC.": "この車両では標準で純正ACCを使用します。",
  "Enabling this will switch to openpilot longitudinal control.": "有効にするとopenpilot側の縦方向制御に切り替わります。",
  "Using Experimental mode is recommended with openpilot longitudinal control alpha.": "Alpha縦制御では実験モードの併用を推奨します。",
  "Changing this setting will restart openpilot if the car is powered on.": "車両電源オン時に変更すると再起動します。",

  # Network / Wi-Fi
  "wi-fi": "Wi-Fi",
  "not connected": "未接続",
  "starting": "起動中",
  "starting...": "起動中...",
  "connecting...": "接続中...",
  "obtaining IP...": "IP取得中...",
  "enable tethering": "テザリング有効化",
  "tethering password": "テザリングパスワード",
  "enter password...": "パスワードを入力...",
  "network usage": "データ通信扱い",
  "default": "自動",
  "metered": "従量制",
  "unmetered": "無制限",
  "enable roaming": "ローミング有効化",
  "apn settings": "APN設定",
  "edit": "編集",
  "cellular metered": "モバイル従量制",
  "enter APN...": "APNを入力...",
  "forgetting...": "削除中...",
  "tethering": "テザリング中",
  "connected": "接続済み",
  "not in range": "圏外",
  "unsupported": "非対応",
  "wrong password": "パスワード不一致",
  "connect": "接続",
  "slide to forget": "スライドして削除",
  "searching for networks": "ネットワーク検索中",

  # Sunnylink
  "device id": "デバイスID",
  "sponsor tier": "スポンサー枠",
  "enable sunnylink": "sunnylink 有効化",
  "backup settings": "設定バックアップ",
  "restore settings": "設定を復元",
  "sunnylink uploader": "sunnylink送信",
  "thanks": "感謝",
  "sponsor": "スポンサー",
  "slide to restore": "スライドして復元",
  "slide to backup": "スライドして保存",
  "backing up": "保存中",
  "backup": "バックアップ",
  "failed": "失敗",
  "settings backed up": "設定を保存しました",
  "restoring": "復元中",
  "restore": "復元",
  "unable to restore": "復元できません",
  "try again later.": "後ほど再試行してください。",
  "slide to restart": "スライドして再起動",
  "no internet": "ネット未接続",
  "please connect to WiFi & try again": "Wi-Fiに接続して再試行してください",
  "sunnylink dongle id not found": "sunnylink ID未検出",
  "please reboot & try again": "再起動して再試行してください",

  # Models
  "active model": "使用中モデル",
  "cache size": "キャッシュ容量",
  "select model": "モデル選択",
  "cancel download": "ダウンロード中止",
  "release models": "リリース版モデル",
  "master models": "開発版モデル",
  "favorites": "お気に入り",
  "error": "エラー",
  "download failed": "ダウンロード失敗",
  "downloading": "ダウンロード中",
  "progress": "進捗",

  # Alerts / misc mici
  "no alerts": "警告なし",
  "camera starting": "カメラ起動中",
  "Please connect to Wi-Fi to complete initial pairing.": "初回ペアリングにはWi-Fi接続が必要です。",
  "Device must be registered with the comma.ai backend to pair.": "ペアリングにはデバイス登録が必要です。",
  "Please connect to Wi-Fi to update.": "更新にはWi-Fi接続が必要です。",
}


def po_escape(s: str) -> str:
  return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def patch_python_files(root: Path, make_backup: bool = True) -> None:
  for rel, repls in PATCHES.items():
    p = root / rel
    if not p.exists():
      raise FileNotFoundError(f"Missing target file: {p}")
    orig = p.with_suffix(p.suffix + ".orig")
    if make_backup and not orig.exists():
      shutil.copy2(p, orig)
    src = orig.read_text(encoding="utf-8") if (make_backup and orig.exists()) else p.read_text(encoding="utf-8")
    for old, new in repls:
      if old not in src:
        raise RuntimeError(f"Pattern not found in {rel}: {old!r}")
      src = src.replace(old, new)
    p.write_text(src, encoding="utf-8")
    print(f"PATCHED {rel}")


def update_po_file(root: Path, make_backup: bool = True) -> None:
  po_path = root / "selfdrive/ui/translations/app_ja.po"
  orig = po_path.with_suffix(".po.orig")
  if make_backup and not orig.exists():
    shutil.copy2(po_path, orig)
  text = orig.read_text(encoding="utf-8") if (make_backup and orig.exists()) else po_path.read_text(encoding="utf-8")

  # Parse existing msgids
  existing_msgids = set(re.findall(r'^msgid "((?:[^"\\]|\\.)*)"$', text, flags=re.MULTILINE))

  # Fill empty msgstrs for keys we have, and append missing entries
  lines = text.splitlines()
  out_lines: list[str] = []
  i = 0
  updated = 0
  while i < len(lines):
    line = lines[i]
    m = re.match(r'^msgid "((?:[^"\\]|\\.)*)"$', line)
    if m and i + 1 < len(lines) and lines[i + 1] == 'msgstr ""':
      esc_id = m.group(1)
      # Unescape \n and \" for lookup
      unesc = esc_id.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
      if unesc in JA_TRANSLATIONS:
        out_lines.append(line)
        out_lines.append(f'msgstr "{po_escape(JA_TRANSLATIONS[unesc])}"')
        updated += 1
        i += 2
        continue
    out_lines.append(line)
    i += 1

  added = 0
  append_blocks: list[str] = ["", "# --- Comma 4 (mici) / sunnypilot Japanese UI additions ---"]
  for k, v in JA_TRANSLATIONS.items():
    esc_k = po_escape(k)
    if esc_k not in existing_msgids:
      append_blocks.append(f'msgid "{esc_k}"')
      append_blocks.append(f'msgstr "{po_escape(v)}"')
      append_blocks.append("")
      added += 1

  final_text = "\n".join(out_lines) + "\n" + "\n".join(append_blocks) + "\n"
  po_path.write_text(final_text, encoding="utf-8")
  print(f"UPDATED app_ja.po: filled={updated}, added={added}")


def main() -> None:
  root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/data/openpilot")
  patch_python_files(root, make_backup=True)
  update_po_file(root, make_backup=True)


if __name__ == "__main__":
  main()
