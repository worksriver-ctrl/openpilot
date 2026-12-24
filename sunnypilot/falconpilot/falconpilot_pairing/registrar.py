"""FalconPilot v2 デバイス側登録クライアント（机上実装、DESK-PASSは机上のみ）。

Cloud Functions `pairingRegister` へ、コード平文を送らずハッシュのみを
デバイス署名JWT付きで登録する。秘密鍵には触れない。署名は本体側注入の
signer(claims: dict) -> JWT文字列 が行う（既存デバイス鍵ペアを本体プロセス内
でのみ使う想定。鍵・トークン・コード平文はログ・Paramへ出さない）。

fail-closed:
  - endpoint は https かつ *.cloudfunctions.net / *.run.app の
    /pairingRegister のみ。未設定・その他は登録しない。
  - signer 未注入・署名結果がJWT形式でない場合は送らない。
  - 応答は 200 かつ JSON {"ok": true, "expiresAt": 妥当な整数} のみ成功。
    リダイレクト追従なし、応答サイズ上限あり、タイムアウトあり。
実サーバー・実機鍵形式は未検証。完成とは言わない。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

AUD_REGISTER = "falcon-pilot-pairing-register"
CODE_TTL_SECONDS = 300
JWT_LIFETIME_SECONDS = 120
MAX_RESPONSE_BYTES = 4096
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_FINGERPRINT_RE = re.compile(r"^[0-9A-F]{4}(-[0-9A-F]{4}){3}$")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
_JWT_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")

# transport(url, body_bytes, headers, timeout) -> (status:int, body:bytes)
Transport = Callable[[str, bytes, Dict[str, str], float], Tuple[int, bytes]]
Signer = Callable[[Dict[str, object]], object]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # リダイレクトは追従せずエラー扱い（fail-closed）


def _default_transport(url: str, body: bytes, headers: Dict[str, str],
                       timeout: float) -> Tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as err:
        return err.code, err.read(MAX_RESPONSE_BYTES + 1)


def valid_endpoint(endpoint: object) -> bool:
    if not isinstance(endpoint, str) or not endpoint:
        return False
    try:
        parsed = urlparse(endpoint)
    except ValueError:
        return False
    host = parsed.hostname or ""
    return (
        parsed.scheme == "https"
        and (host.endswith(".cloudfunctions.net") or host.endswith(".run.app"))
        and parsed.path.rstrip("/").endswith("/pairingRegister")
        and not parsed.username and not parsed.password
        and not parsed.query and not parsed.fragment
    )


class PairingRegistrar:
    """PairingDisplay の registrar 注入点にそのまま渡せる登録クライアント。"""

    def __init__(self, *, endpoint: Optional[str], signer: Optional[Signer],
                 transport: Optional[Transport] = None,
                 clock: Callable[[], float] = time.time,
                 timeout: float = 10.0):
        self._endpoint = endpoint
        self._signer = signer
        self._transport = transport or _default_transport
        self._clock = clock
        self._timeout = timeout
        self.last_error: Optional[str] = None

    def __call__(self, registration: Dict[str, object]) -> bool:
        self.last_error = None
        now = self._clock()
        if not isinstance(now, (int, float)) or isinstance(now, bool):
            self.last_error = "clock"
            return False
        if not valid_endpoint(self._endpoint):
            self.last_error = "endpoint"
            return False
        if self._signer is None:
            self.last_error = "signer_missing"
            return False
        device_id = registration.get("deviceId")
        code_hash = registration.get("codeHash")
        human_hash = registration.get("humanCodeHash")
        public_key = registration.get("publicKeySpkiBase64")
        fingerprint = registration.get("fingerprint")
        if not (isinstance(device_id, str) and _DEVICE_ID_RE.match(device_id)):
            self.last_error = "device_id"
            return False
        if not (isinstance(code_hash, str) and _HASH_RE.match(code_hash)):
            self.last_error = "code_hash"
            return False
        if not (isinstance(human_hash, str) and _HASH_RE.match(human_hash)):
            self.last_error = "human_code_hash"
            return False
        if not (isinstance(public_key, str) and 0 < len(public_key) <= 4096):
            self.last_error = "public_key"
            return False
        if fingerprint is not None and not (
                isinstance(fingerprint, str)
                and _FINGERPRINT_RE.match(fingerprint)):
            self.last_error = "fingerprint"
            return False
        # 平文コードらしき余分フィールドが混入していたら送らない
        if set(registration) - {"deviceId", "codeHash", "humanCodeHash",
                                "publicKeySpkiBase64", "fingerprint",
                                "issuedAt", "expiresAt"}:
            self.last_error = "unexpected_field"
            return False

        claims: Dict[str, object] = {
            "iss": f"falconpilot-device:{device_id}",
            "sub": device_id,
            "aud": AUD_REGISTER,
            "iat": int(now),
            "exp": int(now) + JWT_LIFETIME_SECONDS,
            "codeHash": code_hash,
            "humanCodeHash": human_hash,
        }
        try:
            token = self._signer(claims)
        except Exception:
            self.last_error = "signer_failed"
            return False
        if not (isinstance(token, str) and _JWT_RE.match(token)
                and len(token) <= 8192):
            self.last_error = "signer_result"
            return False

        body = json.dumps({
            "deviceId": device_id,
            "codeHash": code_hash,
            "humanCodeHash": human_hash,
            "publicKeySpkiBase64": public_key,
            "fingerprint": fingerprint,
        }, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        try:
            status, raw = self._transport(
                self._endpoint, body, headers, self._timeout)
        except Exception:
            self.last_error = "transport_failed"
            return False
        if status != 200 or not isinstance(raw, (bytes, bytearray)) \
                or len(raw) > MAX_RESPONSE_BYTES:
            self.last_error = "response_status"
            return False
        try:
            payload = json.loads(bytes(raw).decode("utf-8"))
        except Exception:
            self.last_error = "response_json"
            return False
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            self.last_error = "response_not_ok"
            return False
        expires_at = payload.get("expiresAt")
        if not isinstance(expires_at, int) or isinstance(expires_at, bool) \
                or not (int(now) <= expires_at
                        <= int(now) + CODE_TTL_SECONDS + 60):
            self.last_error = "response_expires_at"
            return False
        return True
