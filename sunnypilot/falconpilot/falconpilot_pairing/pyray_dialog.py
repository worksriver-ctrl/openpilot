"""pyray（raylib）描画アダプタ（机上実装、実機描画は未検証）。

上流 SunnylinkPairingDialog と同じく pyray で描く想定だが、公式ダイアログは
変更せず別ダイアログとして追加する。ここでは rl モジュールを注入式にして
机上テスト可能にし、pyray 本体の import は本体組み込み側で行う。

描画規則:
  - qrPayload が無い状態（オフライン・期限切れ・エラー・ブロック）では
    QRモジュールを一切描かず、日本語メッセージのみ表示する。
  - 表示中はQR＋手入力コード＋フィンガープリント＋残り秒数を表示する。
  - レイアウトは rect に追従する。Comma 4 (mici) は 536x240 と小さいため、
    固定の大きなフォント・余白では文字が切れる（2026-12-24 実機障害）。
    mici を基準に設計し、大きな画面では比例拡大する。本文は幅で折り返す。
"""
from __future__ import annotations

import unicodedata
from typing import Dict, List, Optional, Sequence


def _draw_text(rl, font, text, x, y, size, color) -> None:
    """日本語は unifont 必須。raylib 既定フォント（draw_text）は
    日本語グリフを持たず文字化けするため、font が渡されたら
    draw_text_ex を使う。font 無しは机上フォールバックのみ。"""
    if font is not None and hasattr(rl, "draw_text_ex"):
        rl.draw_text_ex(font, text, rl.Vector2(int(x), int(y)), size, 0, color)
    else:
        rl.draw_text(text, int(x), int(y), size, color)


def _char_width(ch: str, size: float) -> float:
    # unifont は全角=size、半角≒size/2。安全側に少し広く見積もる。
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return size
    return size * 0.55


def wrap_text(text: str, size: float, max_width: float) -> List[str]:
    """表示幅で折り返す。1文字も入らない幅でも1文字ずつは出す。"""
    lines: List[str] = []
    for paragraph in str(text).split("\n"):
        line = ""
        width = 0.0
        for ch in paragraph:
            w = _char_width(ch, size)
            if line and width + w > max_width:
                lines.append(line)
                line, width = "", 0.0
                if ch == " ":
                    continue
            line += ch
            width += w
        lines.append(line)
    return lines


def draw_pairing_dialog(rl, rect, model: Dict[str, object],
                        qr_modules: Optional[Sequence[Sequence[bool]]],
                        font=None) -> None:
    """rect は x/y/width/height 属性を持つ矩形（rl.Rectangle想定）。
    font は gui_app.font(FontWeight.UNIFONT) を渡すこと（日本語表示）。"""
    white = rl.Color(255, 255, 255, 255)
    black = rl.Color(0, 0, 0, 255)
    rl.clear_background(white)

    width = max(1.0, float(rect.width))
    height = max(1.0, float(rect.height))
    # mici 536x240 を基準に比例。タイトル・本文とも画面内に収める。
    scale = min(width / 536.0, height / 240.0)
    margin = max(10.0, 16.0 * scale)
    title_size = max(18, int(28 * scale))
    body_size = max(14, int(21 * scale))
    line_height = body_size * 1.35

    x = rect.x + margin
    y = rect.y + margin * 0.7
    # 閉じるボタン（左上、ダイアログ側で描く）と重ならないよう右へ寄せる
    title_x = x + max(40.0, 48.0 * scale)
    _draw_text(rl, font, "FalconPilot ペアリング", title_x, y,
               title_size, black)
    y += title_size * 1.45

    payload = model.get("qrPayload")
    if isinstance(payload, str) and qr_modules:
        size = min(height - margin * 2, width * 0.42)
        count = len(qr_modules)
        border = 4
        module = size / (count + border * 2)
        qr_x = rect.x + width - size - margin
        qr_y = rect.y + (height - size) / 2
        rl.draw_rectangle(int(qr_x), int(qr_y), int(size), int(size), white)
        for row_index, row in enumerate(qr_modules):
            for col_index, filled in enumerate(row):
                if filled:
                    rl.draw_rectangle(
                        int(qr_x + (col_index + border) * module),
                        int(qr_y + (row_index + border) * module),
                        max(1, int(module + 0.5)), max(1, int(module + 0.5)),
                        black)
        text_width = qr_x - x - margin
        raw_lines = [
            "スマホのカメラでQRコードを読み取ってください",
            f"手入力コード: {model.get('humanCode') or ''}",
            f"フィンガープリント: {model.get('fingerprint') or ''}",
            f"残り時間: {model.get('remainingSeconds') or 0} 秒",
        ]
    else:
        # QR非表示状態: メッセージのみ（コード類は出さない）
        text_width = width - margin * 2
        raw_lines = [str(model.get("message") or "ペアリングを開始してください")]

    for raw in raw_lines:
        for line in wrap_text(raw, body_size, text_width):
            if y + body_size > rect.y + height - margin * 0.5:
                return  # 画面外へは描かない
            _draw_text(rl, font, line, x, y, body_size, black)
            y += line_height
