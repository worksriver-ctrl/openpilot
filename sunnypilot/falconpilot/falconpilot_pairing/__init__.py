"""FalconPilot v2 デバイス側QRリンク（机上実装、DESK-PASSは机上のみ）。"""
from .controller import (PARAM_DEVICE_ID_SOURCE, PARAM_ENABLED,
                         PARAM_PAIRED_FINGERPRINT, PairingController)
from .registrar import AUD_REGISTER, PairingRegistrar, valid_endpoint

__all__ = [
    "AUD_REGISTER",
    "PARAM_DEVICE_ID_SOURCE",
    "PARAM_ENABLED",
    "PARAM_PAIRED_FINGERPRINT",
    "PairingController",
    "PairingRegistrar",
    "valid_endpoint",
]
