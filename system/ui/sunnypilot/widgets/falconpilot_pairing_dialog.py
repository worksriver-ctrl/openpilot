"""FalconPilot ペアリングダイアログ（v2追加）。

公式 SunnylinkPairingDialog は変更せず、別ダイアログとして追加する。
配置先: system/ui/sunnypilot/widgets/falconpilot_pairing_dialog.py
（本体では openpilot.system.ui.sunnypilot.widgets 配下として import される）

本体組み込み時の配線:
  - controller は sunnypilot.falconpilot.falconpilot_pairing.wiring
    .build_controller(...) で生成して渡す。生成できなければ None を渡し、
    このダイアログは日本語メッセージのみ表示してQRを出さない。
  - 本体では Widget を継承し、gui_app.push_widget / render(rect) /
    pop_widget の契約に合わせる（show_event / set_enabled / _render）。
    pyray・Widget が無い机上環境では object 継承に落ち、状態遷移と
    注入式描画（render_with）だけが使える。
実機描画・実読取は未検証。完成とは言わない。
"""
from __future__ import annotations

import threading
import time

# 本体配置時の import（机上では未解決でもモジュール自体は読める形にする）
try:  # pragma: no cover - 本体環境でのみ解決
    from openpilot.sunnypilot.falconpilot.falconpilot_pairing.pyray_dialog import (
        draw_pairing_dialog)
except Exception:  # 机上（オーバーレイ単体）では相対配置から読む
    import sys
    from pathlib import Path

    _overlay = Path(__file__).resolve().parents[4]
    if str(_overlay) not in sys.path:
        sys.path.insert(0, str(_overlay))
    from sunnypilot.falconpilot.falconpilot_pairing.pyray_dialog import (
        draw_pairing_dialog)

try:  # pragma: no cover - 本体環境（pyray有り）でのみ解決
    import pyray as rl
    from openpilot.system.ui.lib.application import FontWeight, gui_app
    from openpilot.system.ui.widgets import Widget
except Exception:  # 机上: Widget契約の最小互換だけ持つ
    rl = None
    gui_app = None
    FontWeight = None
    Widget = object


class FalconPilotPairingDialog(Widget):
    """設定画面「FalconPilotペアリング」から開くダイアログ。

    状態遷移:
      show: controller.open()（再表示は再発行、旧コード即失効）
      hide: controller.close()（平文コード破棄）
      _render(rect): view_model + qr_matrix を draw_pairing_dialog へ。
        左上の閉じるボタン（×）で gui_app.pop_widget()。
    """

    # mici 536x240 でもタイトルを潰さない大きさ（rect比例で拡大）
    _CLOSE_SIZE = 40
    # オフライン/登録失敗で開いた場合の再発行間隔（秒）。
    # 開いた瞬間の瞬断で「ネット接続が必要です」のまま固定化させない。
    _RETRY_SECONDS = 15.0

    def __init__(self, controller=None):
        if Widget is not object:
            super().__init__()
        self._controller = controller
        self._model = None
        self._enabled = True
        self._close_was_down = False
        self._last_issue_at = 0.0
        # Non-blocking issue: controller.open() does a network
        # registration; calling it from show_event/_render froze the
        # whole UI (including the close button) until it returned.
        # It now runs on one worker thread; the UI only polls state.
        self._lock = threading.Lock()
        self._generation = 0          # bumped on show/hide; stale results dropped
        self._pending_generation = None
        self._worker = None
        self._issuing = False

    # Widget契約（本体では基底と同等動作。机上フォールバックでも使える）
    def set_enabled(self, enabled):
        self._enabled = enabled() if callable(enabled) else bool(enabled)

    @property
    def enabled(self):  # type: ignore[override]
        return self._enabled() if callable(self._enabled) else self._enabled

    _ISSUING_MODEL = {
        "state": "issuing", "title": "FalconPilot ペアリング",
        "qrPayload": None, "humanCode": None,
        "remainingSeconds": 0,
        "message": "ペアリングコードを発行しています…",
    }

    def _request_issue(self):
        """Queue an issue on the worker; returns immediately."""
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._pending_generation = generation
            self._issuing = True
            self._last_issue_at = time.monotonic()
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._issue_worker, daemon=True,
                    name="falconpilot-pairing-issue")
                self._worker.start()
        return generation

    def _issue_worker(self):
        # Serialised: at most one controller.open() at a time, and only
        # the latest requested generation is honoured.  A result that
        # arrives after hide/re-show is discarded and closed, never shown.
        while True:
            with self._lock:
                generation = self._pending_generation
                self._pending_generation = None
                if generation is None:
                    self._issuing = False
                    return
            try:
                model = self._controller.open()
            except Exception:
                model = None
            with self._lock:
                current = generation == self._generation
                more_pending = self._pending_generation is not None
                if current and not more_pending:
                    self._issuing = False
                    if model is not None:
                        self._model = model
            if not current or more_pending:
                # Superseded while registering: kill that code.
                try:
                    self._controller.close()
                except Exception:
                    pass

    def show_event(self):
        if Widget is not object:
            super().show_event()
        self._close_was_down = False
        if self._controller is None:
            self._model = {
                "state": "blocked", "title": "FalconPilot ペアリング",
                "qrPayload": None, "humanCode": None,
                "remainingSeconds": 0,
                "message": "ペアリングを開始できません",
            }
            return self._model
        self._model = dict(self._ISSUING_MODEL)
        self._request_issue()
        return self._model

    def hide_event(self):
        # Never blocks: invalidate any in-flight issue; the worker
        # discards/closes it when the registration returns.
        with self._lock:
            self._generation += 1
            self._pending_generation = None
            issuing = self._issuing
        if self._controller is not None and not issuing:
            self._controller.close()
        self._model = None
        if Widget is not object:
            super().hide_event()

    def _current_model(self):
        if self._controller is not None:
            with self._lock:
                issuing = self._issuing
            if issuing:
                return dict(self._ISSUING_MODEL), None
            model = self._controller.view_model()
            if model.get("state") in ("offline", "error"):
                now = time.monotonic()
                if now - self._last_issue_at >= self._RETRY_SECONDS:
                    # Retry off the render path too (was blocking _render).
                    self._request_issue()
                    return dict(self._ISSUING_MODEL), None
            return model, self._controller.qr_matrix()
        model = self._model or {
            "qrPayload": None,
            "message": "ペアリングを開始できません"}
        return model, None

    def _font(self):
        # 日本語は unifont 必須。LanguageSetting=en では自動フォールバック
        # （font_fallback）が効かないため、明示的に UNIFONT を渡す。
        if gui_app is None or FontWeight is None:
            return None
        try:
            return gui_app.font(FontWeight.UNIFONT)
        except Exception:
            return None

    def render_with(self, rl_module, rect, font=None):
        """注入式描画（机上テスト用）。font 省略時は本体 unifont。"""
        model, modules = self._current_model()
        draw_pairing_dialog(rl_module, rect, model, modules,
                            font=font if font is not None else self._font())
        self._draw_close(rl_module, rect)
        return model

    def render(self, rect=None):
        # 本体では Widget.render(rect)（_update_state・マウス処理込み）に委譲。
        # 机上フォールバック（object継承）では _render を直接呼ぶ。
        if Widget is not object:
            return super().render(rect)
        return self._render(rect)

    def _render(self, rect):
        """Widget.render(rect) から呼ばれる本体描画。"""
        if rl is None:
            return -1
        self.render_with(rl, rect)
        self._handle_close(rl, rect)
        return -1

    def _close_rect(self, rl_module, rect):
        scale = min(max(1.0, float(rect.width)) / 536.0,
                    max(1.0, float(rect.height)) / 240.0)
        size = max(32.0, self._CLOSE_SIZE * scale)
        margin = max(8.0, 12.0 * scale)
        return rl_module.Rectangle(
            rect.x + margin, rect.y + margin, size, size)

    def _draw_close(self, rl_module, rect):
        close = self._close_rect(rl_module, rect)
        rl_module.draw_rectangle(
            int(close.x), int(close.y), int(close.width), int(close.height),
            rl_module.Color(70, 70, 70, 255))
        font_size = max(20, int(close.height * 0.6))
        rl_module.draw_text(
            "×", int(close.x + close.width * 0.32),
            int(close.y + close.height * 0.18), font_size,
            rl_module.Color(255, 255, 255, 255))

    def _handle_close(self, rl_module, rect):
        # 押して離した時点で閉じる（押しっぱなしの誤爆防止）
        try:
            down = bool(
                rl_module.is_mouse_button_down(
                    rl_module.MouseButton.MOUSE_BUTTON_LEFT)
                and rl_module.check_collision_point_rec(
                    rl_module.get_mouse_position(),
                    self._close_rect(rl_module, rect)))
        except Exception:
            return
        if self._close_was_down and not down and gui_app is not None:
            gui_app.pop_widget()
        self._close_was_down = down
