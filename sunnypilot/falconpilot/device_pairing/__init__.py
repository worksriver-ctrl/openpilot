"""FalconPilot デバイス側ペアリング表示部品（机上実装、実機未検証）。"""
from .display import (CODE_TTL_SECONDS, DisplayError, DisplayState,
                      PairingDisplay, build_qr_payload, code_hash,
                      generate_code, generate_human_code, human_code_hash,
                      public_key_fingerprint)
from .qr import QrError, encode_matrix, encode_png, matrix_to_png, matrix_to_svg
from .qr_decode import decode_matrix, decode_png

__all__ = [
    "CODE_TTL_SECONDS", "DisplayError", "DisplayState", "PairingDisplay",
    "QrError", "build_qr_payload", "code_hash", "decode_matrix", "decode_png",
    "encode_matrix", "encode_png", "generate_code", "generate_human_code",
    "human_code_hash", "matrix_to_png", "matrix_to_svg",
    "public_key_fingerprint",
]
