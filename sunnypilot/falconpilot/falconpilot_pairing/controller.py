"""FalconPilot v2 ペアリング画面コントローラ（机上実装）。

公式Sunnylinkペアリング（SunnylinkPairingDialog）には一切触れず、
設定画面へ「FalconPilotペアリング」を追加する形の状態機械。
表示部品 PairingDisplay（falcon-pilot-device-pairing）を内包する。

fail-closed:
  - FalconPilotPairingEnabled が厳密に True でなければ発行しない。
  - offroad（停車中）が厳密に True でなければ発行しない（走行中発行禁止）。
  - deviceId は既存 SunnylinkDongleId を再利用し、無ければ発行しない
    （IDを捏造しない。公式登録が前提）。
  - ネット未接続・登録失敗・期限切れではQRを出さない（表示部品側でも強制）。
  - ローカルParamのペアリング済み表示はキャッシュに過ぎず、サーバーが正。
    フィンガープリント不一致なら「未ペアリング」扱いにする。
実機表示・実登録は未検証。完成とは言わない。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional

# ワークスペース配置では兄弟ディレクトリ、本体組み込み時は
# sunnypilot/falconpilot/ 配下へ device_pairing と並べてコピーする想定。
_HERE = Path(__file__).resolve()
for _candidate in (_HERE.parents[2] / "falcon-pilot-device-pairing",
                   _HERE.parents[1]):
    if (_candidate / "device_pairing").is_dir() \
            and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from device_pairing import DisplayState, PairingDisplay  # noqa: E402
from device_pairing.qr import encode_matrix  # noqa: E402

# 本体 params_keys.h へ追加する想定のキー（BACKUPは付けない:
# バックアップ復元でペアリング状態を持ち込まないため）
PARAM_ENABLED = "FalconPilotPairingEnabled"
PARAM_PAIRED_FINGERPRINT = "FalconPilotPairedFingerprint"
PARAM_DEVICE_ID_SOURCE = "SunnylinkDongleId"  # 既存キー再利用、新規発行しない


class PairingController:
    def __init__(self, *, params: Mapping[str, object],
                 public_key: bytes,
                 is_offroad: Optional[Callable[[], object]] = None,
                 is_online: Optional[Callable[[], object]] = None,
                 registrar=None,
                 clock: Callable[[], float] = time.time):
        self._params = params
        self._public_key = public_key
        self._is_offroad = is_offroad
        self._is_online = is_online
        self._registrar = registrar
        self._clock = clock
        self._display: Optional[PairingDisplay] = None
        self.last_error: Optional[str] = None

    # --- ゲート -------------------------------------------------------------
    def _gate_error(self) -> Optional[str]:
        if self._params.get(PARAM_ENABLED) is not True:
            return "disabled"
        try:
            offroad = self._is_offroad() if self._is_offroad else None
        except Exception:
            offroad = None
        if offroad is not True:
            return "not_offroad"
        device_id = self._params.get(PARAM_DEVICE_ID_SOURCE)
        if not isinstance(device_id, str) or not device_id:
            return "device_id_missing"
        return None

    def open(self) -> Dict[str, object]:
        """設定画面で「FalconPilotペアリング」を開いたとき。再実行は再発行。"""
        self.last_error = self._gate_error()
        if self.last_error is not None:
            self._display = None
            return self.view_model()
        device_id = str(self._params[PARAM_DEVICE_ID_SOURCE])
        try:
            self._display = PairingDisplay(
                device_id=device_id,
                public_key=self._public_key,
                is_online=self._is_online,
                registrar=self._registrar,
                clock=self._clock,
            )
        except Exception:
            self._display = None
            self.last_error = "display_init"
            return self.view_model()
        state = self._display.issue()
        if state is not DisplayState.SHOWING:
            self.last_error = self._display.last_error or state.value
        return self.view_model()

    def close(self) -> None:
        if self._display is not None:
            self._display.close()
        self._display = None

    # --- 表示 ---------------------------------------------------------------
    def paired_status(self) -> str:
        """ローカルキャッシュ表示。サーバー registry が正であり断定しない。"""
        cached = self._params.get(PARAM_PAIRED_FINGERPRINT)
        if self._display is not None and isinstance(cached, str) \
                and cached == self._display.fingerprint:
            return "paired_cached"
        return "unpaired_or_unknown"

    def view_model(self, now: Optional[float] = None) -> Dict[str, object]:
        if now is None:
            now = self._clock()
        if self._display is None:
            messages = {
                "disabled": "FalconPilotペアリングは無効です",
                "not_offroad": "停車中のみペアリングできます",
                "device_id_missing": "デバイスIDが未登録のため開始できません",
                "display_init": "ペアリングを開始できません",
            }
            return {
                "state": "blocked",
                "title": "FalconPilot ペアリング",
                "qrPayload": None,
                "humanCode": None,
                "remainingSeconds": 0,
                "pairedStatus": "unpaired_or_unknown",
                "message": messages.get(self.last_error or "",
                                        "ペアリングを開始してください"),
            }
        model = dict(self._display.view_model(now))
        model["pairedStatus"] = self.paired_status()
        return model

    def qr_matrix(self, now: Optional[float] = None):
        """表示中のみQRモジュール行列を返す。それ以外は None。"""
        model = self.view_model(now)
        payload = model.get("qrPayload")
        if not isinstance(payload, str):
            return None
        modules, _version, _mask = encode_matrix(payload)
        return modules
