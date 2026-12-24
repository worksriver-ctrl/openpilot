"""pyray（raylib）描画アダプタ（机上実装、実機描画は未検証）。

上流 SunnylinkPairingDialog と同じく pyray で描く想定だが、公式ダイアログは
変更せず別ダイアログとして追加する。ここでは rl モジュールを注入式にして
机上テスト可能にし、pyray 本体の import は本体組み込み側で行う。

描画規則:
  - qrPayload が無い状態（オフライン・期限切れ・エラー・ブロック）では
    QRモジュールを一切描かず、日本語メッセージのみ表示する。
  - 表示中はQR＋手入力コード＋フィンガープリント＋残り秒数を表示する。
"""
from __future__ import annotations

from typing import Dict, Optional, Sequence


def _draw_text(rl, font, text, x, y, size, color) -> None:
    """日本語は unifont 必須。raylib 既定フォント（draw_text）は
    日本語グリフを持たず文字化けするため、font が渡されたら
    draw_text_ex を使う。font 無しは机上フォールバックのみ。"""
    if font is not None and hasattr(rl, "draw_text_ex"):
        rl.draw_text_ex(font, text, rl.Vector2(int(x), int(y)), size, 0, color)
    else:
        rl.draw_text(text, int(x), int(y), size, color)


def draw_pairing_dialog(rl, rect, model: Dict[str, object],
                        qr_modules: Optional[Sequence[Sequence[bool]]],
                        font=None) -> None:
    """rect は x/y/width/height 属性を持つ矩形（rl.Rectangle想定）。
    font は gui_app.font(FontWeight.UNIFONT) を渡すこと（日本語表示）。"""
    white = rl.Color(255, 255, 255, 255)
    black = rl.Color(0, 0, 0, 255)
    rl.clear_background(white)

    x = rect.x + 70
    y = rect.y + 70
    _draw_text(rl, font, "FalconPilot ペアリング", x, y, 60, black)
    y += 100

    payload = model.get("qrPayload")
    if isinstance(payload, str) and qr_modules:
        size = min(rect.width, rect.height) * 0.55
        count = len(qr_modules)
        border = 4
        module = size / (count + border * 2)
        qr_x = rect.x + rect.width - size - 70
        qr_y = rect.y + 70
        rl.draw_rectangle(int(qr_x), int(qr_y), int(size), int(size), white)
        for row_index, row in enumerate(qr_modules):
            for col_index, filled in enumerate(row):
                if filled:
                    rl.draw_rectangle(
                        int(qr_x + (col_index + border) * module),
                        int(qr_y + (row_index + border) * module),
                        max(1, int(module + 0.5)), max(1, int(module + 0.5)),
                        black)
        lines = [
            "スマホのカメラでQRコードを",
            "読み取ってください",
            f"手入力コード: {model.get('humanCode') or ''}",
            f"フィンガープリント: {model.get('fingerprint') or ''}",
            f"残り時間: {model.get('remainingSeconds') or 0} 秒",
        ]
    else:
        # QR非表示状態: メッセージのみ（コード類は出さない）
        lines = [str(model.get("message") or "ペアリングを開始してください")]

    for line in lines:
        _draw_text(rl, font, line, x, y, 44, black)
        y += 64
