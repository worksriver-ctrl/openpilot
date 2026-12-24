"""FalconPilot v2 本体配線（机上実装、DESK-PASSは机上のみ）。

上流の既存部品へ接続する薄い層。公式Sunnylinkペアリングには触れない。
  - 鍵: BaseApi.get_key_pair() 相当の (alg, private_pem, public_pem) を注入。
    秘密鍵はこのプロセス内でのみ使い、ログ・Param・戻り値へ出さない。
  - signer: RS256/ES256 のみ。jwt.encode で claims を署名する。
  - 公開鍵: PEM -> SPKI DER 変換（cryptography）。変換できなければ
    発行しない（fail-closed）。
  - params: Params 相当（get / get_bool）を読み取り専用で使う。
  - endpoint: Param "FalconPilotPairingEndpoint"（未設定なら発行しない。
    registrar 側の許可リストでも二重に弾く）。
実機鍵・実登録は未検証。完成とは言わない。
"""
from __future__ import annotations

from typing import Callable, Dict, Optional, Tuple

from .controller import PairingController
from .registrar import PairingRegistrar
from .state import get_pairing_enabled, get_string, set_string

PARAM_ENDPOINT = "FalconPilotPairingEndpoint"
_ALLOWED_ALGS = ("RS256", "ES256")


def make_signer(alg: object, private_pem: object,
                jwt_module=None) -> Optional[Callable[[Dict[str, object]], str]]:
    """RS256/ES256 以外・鍵なし・jwt 不在では None（発行しない）。"""
    if alg not in _ALLOWED_ALGS:
        return None
    if not isinstance(private_pem, str) or not private_pem.strip():
        return None
    if jwt_module is None:
        try:
            import jwt as jwt_module  # 本体環境の PyJWT
        except Exception:
            return None

    def signer(claims: Dict[str, object]) -> str:
        token = jwt_module.encode(dict(claims), private_pem, algorithm=alg)
        if isinstance(token, bytes):
            token = token.decode("utf-8")
        return token

    return signer


def public_key_spki_der(public_pem: object, loader=None) -> Optional[bytes]:
    """公開鍵 PEM を SPKI DER へ。失敗・短すぎる場合は None。"""
    if not isinstance(public_pem, str) or not public_pem.strip():
        return None
    if loader is None:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.serialization import (
                load_pem_public_key)

            def loader(pem: str) -> bytes:
                key = load_pem_public_key(pem.encode("utf-8"))
                return key.public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo)
        except Exception:
            return None
    try:
        der = loader(public_pem)
    except Exception:
        return None
    if not isinstance(der, (bytes, bytearray)) or len(der) < 16:
        return None
    return bytes(der)


def read_params(params) -> Dict[str, object]:
    """Params 相当から必要キーだけ読む。例外・型異常は欠落扱い。"""
    # FalconPilotキーはプリビルドparams_pyx未登録のためstate経由
    # （登録済みParam優先、未登録時はフォールバックファイル）。
    out: Dict[str, object] = {
        "FalconPilotPairingEnabled": get_pairing_enabled(params),
        "FalconPilotPairedFingerprint":
            get_string(params, "FalconPilotPairedFingerprint"),
        PARAM_ENDPOINT: get_string(params, PARAM_ENDPOINT),
    }
    try:
        out["SunnylinkDongleId"] = params.get("SunnylinkDongleId")
    except Exception:
        out["SunnylinkDongleId"] = None
    return out


def build_controller(*, params, key_pair: Tuple[object, object, object],
                     is_offroad=None, is_online=None,
                     jwt_module=None, public_key_loader=None,
                     transport=None) -> Optional[PairingController]:
    """配線済みコントローラを作る。材料が欠ければ None（QRを出さない）。"""
    values = read_params(params)
    alg, private_pem, public_pem = key_pair
    signer = make_signer(alg, private_pem, jwt_module=jwt_module)
    public_der = public_key_spki_der(public_pem, loader=public_key_loader)
    if signer is None or public_der is None:
        return None
    endpoint = values.get(PARAM_ENDPOINT)
    registrar = PairingRegistrar(
        endpoint=endpoint if isinstance(endpoint, str) else None,
        signer=signer, transport=transport)
    return PairingController(
        params=values, public_key=public_der,
        is_offroad=is_offroad, is_online=is_online, registrar=registrar)


def make_is_online(sm) -> Callable[[], bool]:
    """ui_state.sm（SubMaster）から接続判定を作る。

    deviceState.networkType != none（wifi/cell/ethernet）でオンライン。
    sm 未更新・例外・型異常は False（発行しない、fail-closed）。
    registration_manager.py の公式判定と同じ基準。
    """
    def is_online() -> bool:
        try:
            if not sm.updated["deviceState"]:
                return False
            network_type = sm["deviceState"].networkType
            raw = getattr(network_type, "raw", network_type)
            return isinstance(raw, int) and not isinstance(raw, bool) and raw != 0
        except Exception:
            return False
    return is_online


def save_paired_fingerprint(params, fingerprint: object) -> bool:
    """結び付け完了後に表示キャッシュだけ保存する。

    秘密・コードは保存しない。型異常・空・長すぎる値は拒否。
    params_pyx 再生成前は UnknownKeyName 等で失敗し得るため、
    失敗は False を返し、呼び出し側は成功と偽らないこと。
    """
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        return False
    if len(fingerprint) > 128 or any(c.isspace() for c in fingerprint):
        return False
    return set_string(params, "FalconPilotPairedFingerprint", fingerprint)
