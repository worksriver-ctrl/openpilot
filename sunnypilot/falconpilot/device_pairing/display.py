"""デバイス側ペアリング表示部品（机上実装、DESK-PASSは机上のみ）。

本体ソース待ちのため、実機画面への組み込み・実表示・スマホ実読取は未検証。
ここでは本体UIが呼ぶ想定の状態機械と表示モデル／HTMLモックを実装する。

fail-closed原則:
  - ネット未接続（is_online が厳密に True でない）ならコードを発行しない。
  - サーバー登録（registrar）が厳密に True を返さなければQRを表示しない。
    平文コードはサーバーへ送らず、ハッシュのみを登録ペイロードに入れる。
  - 再表示（issue再実行）で旧コードは即座に失効扱いとし、登録失敗時も
    旧コードを復活させない。サーバー側でも新規登録で旧セッションを失効させる。
  - 期限300秒を過ぎたら平文コードを破棄し、QRを出さない。
  - 本体UI側の署名（デバイスJWT付与）は registrar 実装の責務とし、
    この部品は秘密鍵に触れない。
"""
from __future__ import annotations

import base64
import hashlib
import html
import re
import secrets
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, Optional

from .qr import encode_matrix, matrix_to_png

# falcon_pilot_link/pairing.py と一致させる定数（テストで照合する）
PAIRING_HOST = "falcon-pilot-926e7.web.app"
PAIRING_PATH = "/pair"
CODE_TTL_SECONDS = 300
HUMAN_CODE_LEN = 8
_HUMAN_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")


class DisplayError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DisplayState(Enum):
    IDLE = "idle"
    OFFLINE = "offline"      # ネット未接続のため未発行
    SHOWING = "showing"      # QR表示中
    EXPIRED = "expired"      # 期限切れ（平文破棄済み）
    ERROR = "error"          # 登録失敗（QR非表示）


def generate_code() -> str:
    return secrets.token_urlsafe(24)  # 192bit、pairing.py と同一


def generate_human_code() -> str:
    raw = "".join(secrets.choice(_HUMAN_ALPHABET)
                  for _ in range(HUMAN_CODE_LEN))
    return f"{raw[:4]}-{raw[4:]}"


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def human_code_hash(code: str) -> str:
    cleaned = re.sub(r"[\s-]", "", code).upper()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def public_key_fingerprint(public_key: bytes) -> str:
    """公開鍵（SPKI DER想定）の短縮フィンガープリント。pairing.py と同一。"""
    if not isinstance(public_key, (bytes, bytearray)) or len(public_key) < 16:
        raise DisplayError("public_key")
    digest = hashlib.sha256(bytes(public_key)).hexdigest().upper()
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))


def build_qr_payload(device_id: str, code: str) -> str:
    if not isinstance(device_id, str) or not _DEVICE_ID_RE.match(device_id):
        raise DisplayError("device_id")
    if not isinstance(code, str) or len(code) < 16:
        raise DisplayError("code_type")
    return f"https://{PAIRING_HOST}{PAIRING_PATH}?d={device_id}&c={code}"


@dataclass
class _Showing:
    code: str
    human_code: str
    qr_payload: str
    issued_at: float
    expires_at: float


# registrar: 登録ペイロード(dict) -> True で登録成功。それ以外は全て失敗扱い。
Registrar = Callable[[Dict[str, object]], object]


class PairingDisplay:
    """本体設定画面「FalconPilotペアリング」が呼ぶ想定の表示部品。

    is_online: ネット接続判定（本体側注入）。厳密に True のときだけ発行。
    registrar: Cloud Functions pairingRegister への送信（本体側注入、
               デバイスJWT署名はこの中で行う）。未注入なら発行しない。
    public_key: デバイス公開鍵（SPKI DERバイト列）。フィンガープリント表示と
                登録ペイロード（base64）用。秘密鍵は受け取らない。
    """

    def __init__(self, *, device_id: str, public_key: bytes,
                 is_online: Optional[Callable[[], object]] = None,
                 registrar: Optional[Registrar] = None,
                 clock: Callable[[], float] = time.time,
                 code_factory: Callable[[], str] = generate_code,
                 human_code_factory: Callable[[], str] = generate_human_code):
        if not isinstance(device_id, str) or not _DEVICE_ID_RE.match(device_id):
            raise DisplayError("device_id")
        self.device_id = device_id
        self.public_key = bytes(public_key)
        self.fingerprint = public_key_fingerprint(public_key)
        self._is_online = is_online
        self._registrar = registrar
        self._clock = clock
        self._code_factory = code_factory
        self._human_code_factory = human_code_factory
        self.state = DisplayState.IDLE
        self._showing: Optional[_Showing] = None
        self.last_error: Optional[str] = None

    # --- 発行 ---------------------------------------------------------------
    def issue(self) -> DisplayState:
        """コードを発行してQR表示状態にする。再実行で旧コードは失効する。"""
        # 旧コードは結果によらず即失効（復活させない）
        self._showing = None
        self.last_error = None
        now = self._clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool):
            self.state = DisplayState.ERROR
            self.last_error = "clock"
            return self.state
        try:
            online = self._is_online() if self._is_online else None
        except Exception:
            online = None
        if online is not True:
            self.state = DisplayState.OFFLINE
            self.last_error = "offline"
            return self.state
        if self._registrar is None:
            self.state = DisplayState.ERROR
            self.last_error = "registrar_missing"
            return self.state
        code = self._code_factory()
        human_code = self._human_code_factory()
        try:
            payload_url = build_qr_payload(self.device_id, code)
            registration: Dict[str, object] = {
                "deviceId": self.device_id,
                # 平文コードは送らない。ハッシュのみ。
                "codeHash": code_hash(code),
                "humanCodeHash": human_code_hash(human_code),
                "publicKeySpkiBase64": base64.b64encode(
                    self.public_key).decode("ascii"),
                "fingerprint": self.fingerprint,
                "issuedAt": int(now),
                "expiresAt": int(now) + CODE_TTL_SECONDS,
            }
        except Exception:
            self.state = DisplayState.ERROR
            self.last_error = "code_generation"
            return self.state
        try:
            result = self._registrar(registration)
        except Exception:
            result = None
        if result is not True:
            self.state = DisplayState.ERROR
            self.last_error = "registration_failed"
            return self.state
        self._showing = _Showing(
            code=code, human_code=human_code, qr_payload=payload_url,
            issued_at=float(now), expires_at=float(now) + CODE_TTL_SECONDS)
        self.state = DisplayState.SHOWING
        return self.state

    def close(self) -> None:
        """画面を閉じたら平文を破棄する（サーバー側セッションは期限で失効）。"""
        self._showing = None
        self.state = DisplayState.IDLE

    # --- 表示モデル -----------------------------------------------------------
    def _refresh(self, now: float) -> None:
        if self.state is DisplayState.SHOWING and self._showing is not None:
            if now >= self._showing.expires_at or now < self._showing.issued_at:
                self._showing = None
                self.state = DisplayState.EXPIRED

    def view_model(self, now: Optional[float] = None) -> Dict[str, object]:
        """本体UI（実機画面）が描画するための表示モデル。"""
        if now is None:
            now = self._clock()
        self._refresh(now)
        base: Dict[str, object] = {
            "state": self.state.value,
            "title": "FalconPilot ペアリング",
            "deviceId": self.device_id,
            "fingerprint": self.fingerprint,
            "qrPayload": None,
            "humanCode": None,
            "remainingSeconds": 0,
            "message": "",
        }
        if self.state is DisplayState.SHOWING and self._showing is not None:
            base.update({
                "qrPayload": self._showing.qr_payload,
                "humanCode": self._showing.human_code,
                "remainingSeconds": max(
                    0, int(self._showing.expires_at - now)),
                "message": "スマホのカメラでQRコードを読み取ってください",
            })
        elif self.state is DisplayState.OFFLINE:
            base["message"] = "ネット接続が必要です。接続してから開き直してください"
        elif self.state is DisplayState.EXPIRED:
            base["message"] = "コードの有効期限が切れました。開き直してください"
        elif self.state is DisplayState.ERROR:
            # 原因を切り分けられる文言にする（QRは出さない、fail-closed）
            if self.last_error == "registration_failed":
                base["message"] = ("サーバー登録に失敗しました。"
                                   "しばらく待つと自動で再試行します")
            else:
                base["message"] = "登録に失敗しました。QRコードは表示しません"
        else:
            base["message"] = "ペアリングを開始してください"
        return base

    def qr_png(self, now: Optional[float] = None, scale: int = 10) -> Optional[bytes]:
        """表示中のみQR PNGを返す。それ以外は None（fail-closed）。"""
        model = self.view_model(now)
        payload = model["qrPayload"]
        if not isinstance(payload, str):
            return None
        modules, _, _ = encode_matrix(payload)
        return matrix_to_png(modules, scale=scale, border=4)

    def render_html(self, now: Optional[float] = None) -> str:
        """表示用HTMLモック（日本語）。実機画面の代替確認材料であり実表示ではない。"""
        if now is None:
            now = self._clock()
        model = self.view_model(now)
        payload = model["qrPayload"]
        if isinstance(payload, str):
            png = self.qr_png(now, scale=10)
            assert png is not None
            img = ("<img alt=\"ペアリング用QRコード\" width=\"410\" height=\"410\" "
                   f"src=\"data:image/png;base64,"
                   f"{base64.b64encode(png).decode('ascii')}\">")
            human = html.escape(str(model["humanCode"]))
            body = f"""
  {img}
  <p class="msg">{html.escape(str(model['message']))}</p>
  <p>手入力コード: <strong class="code">{human}</strong></p>
  <p>フィンガープリント: <strong>{html.escape(self.fingerprint)}</strong></p>
  <p>残り時間: <strong id="remaining">{model['remainingSeconds']}</strong> 秒</p>
  <script>
    var left = {int(model['remainingSeconds'])};
    var el = document.getElementById('remaining');
    var timer = setInterval(function () {{
      left -= 1;
      if (left <= 0) {{ clearInterval(timer); document.body.innerHTML =
        '<main><h1>FalconPilot ペアリング</h1>' +
        '<p>コードの有効期限が切れました。開き直してください</p></main>'; }}
      else {{ el.textContent = left; }}
    }}, 1000);
  </script>"""
        else:
            body = f'<p class="msg">{html.escape(str(model["message"]))}</p>'
        return f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8">
<title>FalconPilot ペアリング（表示モック）</title>
<style>body{{font-family:sans-serif;text-align:center;background:#111;color:#eee}}
main{{max-width:560px;margin:24px auto;padding:24px}}
.code{{font-size:32px;letter-spacing:2px}} .msg{{font-size:18px}}</style>
</head><body><main>
  <h1>FalconPilot ペアリング</h1>
  <p>デバイスID: {html.escape(self.device_id)}</p>
  {body}
  <p><small>表示モック（机上確認用）。実機表示は未検証。</small></p>
</main></body></html>
"""
