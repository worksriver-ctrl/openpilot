"""QRコード生成（Python標準ライブラリのみ、外部送信なし）。

DESK-PASSは机上のみ。実機表示・スマホ実読取は未検証。

対象はペアリングURL（ASCII、概ね80文字前後）なので、バイトモード・
誤り訂正レベルM・バージョン1〜10に限定した自前実装である。
外部QR生成APIへコードを送ることは絶対にしない（ワンタイムコード漏洩防止）。
生成物の正しさは qr_decode.py の抽出検証（フォーマットBCH、RS剰余0、
バイト列復元）で机上確認する。実機カメラでの読取は未検証。
"""
from __future__ import annotations

import struct
import zlib
from typing import List, Sequence, Tuple

# バージョン1〜10、誤り訂正レベルM の表（QR仕様の定数）
_TOTAL_CODEWORDS = (0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346)
_ECC_PER_BLOCK_M = (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)
_NUM_BLOCKS_M = (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
_REMAINDER_BITS = (0, 0, 7, 7, 7, 7, 7, 0, 0, 0, 0)
_ALIGNMENT = (
    (), (), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34),
    (6, 22, 38), (6, 24, 42), (6, 26, 46), (6, 28, 50),
)
MIN_VERSION, MAX_VERSION = 1, 10

Matrix = List[List[bool]]


class QrError(ValueError):
    pass


# --- GF(256) / Reed-Solomon ----------------------------------------------
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def rs_divisor(degree: int) -> List[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(len(result)):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < len(result):
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def rs_remainder(data: Sequence[int], divisor: Sequence[int]) -> List[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for (i, coef) in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


# --- データ符号化 ----------------------------------------------------------
def data_capacity_codewords(version: int) -> int:
    return (_TOTAL_CODEWORDS[version]
            - _ECC_PER_BLOCK_M[version] * _NUM_BLOCKS_M[version])


def _bit_length_field(version: int) -> int:
    return 8 if version <= 9 else 16  # バイトモード


def _data_codewords(payload: bytes, version: int) -> List[int]:
    capacity_bits = data_capacity_codewords(version) * 8
    bits: List[int] = []

    def append(value: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)

    append(0b0100, 4)  # バイトモード
    append(len(payload), _bit_length_field(version))
    for b in payload:
        append(b, 8)
    if len(bits) > capacity_bits:
        raise QrError("payload_too_long")
    append(0, min(4, capacity_bits - len(bits)))  # 終端子
    append(0, (-len(bits)) % 8)                    # バイト境界
    pad = (0xEC, 0x11)
    i = 0
    while len(bits) < capacity_bits:
        append(pad[i % 2], 8)
        i += 1
    out = []
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return out


def _interleaved_codewords(payload: bytes, version: int) -> List[int]:
    data = _data_codewords(payload, version)
    num_blocks = _NUM_BLOCKS_M[version]
    ecc_len = _ECC_PER_BLOCK_M[version]
    raw = _TOTAL_CODEWORDS[version]
    num_short = num_blocks - (raw % num_blocks)
    short_len = raw // num_blocks
    blocks: List[List[int]] = []
    divisor = rs_divisor(ecc_len)
    k = 0
    for i in range(num_blocks):
        dat_len = short_len - ecc_len + (0 if i < num_short else 1)
        block = data[k:k + dat_len]
        k += dat_len
        ecc = rs_remainder(block, divisor)
        if i < num_short:
            block = block + [0]  # インターリーブ時の詰め物（出力時は除く）
        blocks.append(block + ecc)
    result: List[int] = []
    for i in range(len(blocks[0])):
        for (j, block) in enumerate(blocks):
            if i != short_len - ecc_len or j >= num_short:
                result.append(block[i])
    return result


def choose_version(payload: bytes) -> int:
    for version in range(MIN_VERSION, MAX_VERSION + 1):
        need = 4 + _bit_length_field(version) + len(payload) * 8
        if need <= data_capacity_codewords(version) * 8:
            return version
    raise QrError("payload_too_long")


# --- マトリクス描画 --------------------------------------------------------
def _blank(version: int) -> Tuple[Matrix, List[List[bool]]]:
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    is_function = [[False] * size for _ in range(size)]
    return modules, is_function


def _set(modules: Matrix, is_function: List[List[bool]],
         x: int, y: int, dark: bool) -> None:
    if 0 <= x < len(modules) and 0 <= y < len(modules):
        modules[y][x] = dark
        is_function[y][x] = True


def function_modules(version: int) -> Tuple[Matrix, List[List[bool]]]:
    """機能パターンを描き、(modules, is_function) を返す。検証側と共用。"""
    modules, is_function = _blank(version)
    size = len(modules)
    # タイミング
    for i in range(size):
        _set(modules, is_function, i, 6, i % 2 == 0)
        _set(modules, is_function, 6, i, i % 2 == 0)
    # ファインダー3箇所
    for (cx, cy) in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                _set(modules, is_function, cx + dx, cy + dy,
                     dist != 2 and dist != 4)
    # アライメント
    align = _ALIGNMENT[version]
    for (i, ay) in enumerate(align):
        for (j, ax) in enumerate(align):
            if (i == 0 and j == 0) or (i == 0 and j == len(align) - 1) \
                    or (i == len(align) - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    _set(modules, is_function, ax + dx, ay + dy,
                         max(abs(dx), abs(dy)) != 1)
    # フォーマット情報の予約（値はマスク確定後に書く。ここでは白で予約）
    for i in range(6):
        _set(modules, is_function, 8, i, False)
    _set(modules, is_function, 8, 7, False)
    _set(modules, is_function, 8, 8, False)
    _set(modules, is_function, 7, 8, False)
    for i in range(9, 15):
        _set(modules, is_function, 14 - i, 8, False)
    for i in range(8):
        _set(modules, is_function, size - 1 - i, 8, False)
    for i in range(8, 15):
        _set(modules, is_function, 8, size - 15 + i, False)
    _set(modules, is_function, 8, size - 8, True)  # 常に黒
    # バージョン情報（7以上）
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (version << 12) | rem
        for i in range(18):
            dark = ((bits >> i) & 1) != 0
            _set(modules, is_function, size - 11 + i % 3, i // 3, dark)
            _set(modules, is_function, i // 3, size - 11 + i % 3, dark)
    return modules, is_function


def _mask_bit(mask: int, x: int, y: int) -> bool:
    if mask == 0:
        return (x + y) % 2 == 0
    if mask == 1:
        return y % 2 == 0
    if mask == 2:
        return x % 3 == 0
    if mask == 3:
        return (x + y) % 3 == 0
    if mask == 4:
        return (x // 3 + y // 2) % 2 == 0
    if mask == 5:
        return (x * y) % 2 + (x * y) % 3 == 0
    if mask == 6:
        return ((x * y) % 2 + (x * y) % 3) % 2 == 0
    return ((x + y) % 2 + (x * y) % 3) % 2 == 0  # mask == 7


def _draw_format(modules: Matrix, mask: int) -> None:
    size = len(modules)
    data = (0b00 << 3) | mask  # 誤り訂正レベルM = 00
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = ((data << 10) | rem) ^ 0x5412

    def bit(i: int) -> bool:
        return ((bits >> i) & 1) != 0

    for i in range(6):
        modules[i][8] = bit(i)
    modules[7][8] = bit(6)
    modules[8][8] = bit(7)
    modules[8][7] = bit(8)
    for i in range(9, 15):
        modules[8][14 - i] = bit(i)
    for i in range(8):
        modules[8][size - 1 - i] = bit(i)
    for i in range(8, 15):
        modules[size - 15 + i][8] = bit(i)
    modules[size - 8][8] = True


def _penalty(modules: Matrix) -> int:
    """マスク選択用の簡易ペナルティ（仕様の4規則の近似。正確性には影響しない）。"""
    size = len(modules)
    score = 0
    lines = list(modules) + [[modules[y][x] for y in range(size)]
                             for x in range(size)]
    for line in lines:
        run_color, run_len = line[0], 1
        for cell in line[1:]:
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color, run_len = cell, 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
        # ファインダー様パターン 1011101（前後4モジュール白）
        s = "".join("1" if c else "0" for c in line)
        for pat in ("00001011101", "10111010000"):
            start = 0
            while True:
                idx = s.find(pat, start)
                if idx < 0:
                    break
                score += 40
                start = idx + 1
    for y in range(size - 1):
        for x in range(size - 1):
            if modules[y][x] == modules[y][x + 1] == \
                    modules[y + 1][x] == modules[y + 1][x + 1]:
                score += 3
    dark = sum(sum(1 for c in row if c) for row in modules)
    percent = dark * 100 // (size * size)
    score += (abs(percent - 50) // 5) * 10
    return score


def encode_matrix(text: str) -> Tuple[Matrix, int, int]:
    """文字列をQRマトリクス化し (modules, version, mask) を返す。"""
    if not isinstance(text, str) or not text:
        raise QrError("payload_type")
    payload = text.encode("utf-8")
    version = choose_version(payload)
    codewords = _interleaved_codewords(payload, version)
    bits: List[int] = []
    for byte in codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    bits.extend([0] * _REMAINDER_BITS[version])

    best: Tuple[int, Matrix, int] | None = None
    for mask in range(8):
        modules, is_function = function_modules(version)
        size = len(modules)
        i = 0
        # 右下から2列ずつジグザグ配置（列6は飛ばす）
        right = size - 1
        upward = True
        while right >= 1:
            if right == 6:
                right = 5
            ys = range(size - 1, -1, -1) if upward else range(size)
            for y in ys:
                for x in (right, right - 1):
                    if not is_function[y][x]:
                        bit = bits[i] if i < len(bits) else 0
                        i += 1
                        dark = bit == 1
                        if _mask_bit(mask, x, y):
                            dark = not dark
                        modules[y][x] = dark
            upward = not upward
            right -= 2
        if i != len(bits):
            raise QrError(f"placement_mismatch:{i}!={len(bits)}")
        _draw_format(modules, mask)
        score = _penalty(modules)
        if best is None or score < best[0]:
            best = (score, modules, mask)
    assert best is not None
    return best[1], version, best[2]


# --- 画像出力（標準ライブラリのみ） ----------------------------------------
def matrix_to_png(modules: Matrix, scale: int = 10, border: int = 4) -> bytes:
    """グレースケールPNG。クワイエットゾーン border モジュール付き。"""
    if scale < 1 or border < 0:
        raise QrError("image_params")
    size = len(modules)
    dim = (size + border * 2) * scale
    raw = bytearray()
    for py in range(dim):
        raw.append(0)  # フィルタなし
        my = py // scale - border
        for px in range(dim):
            mx = px // scale - border
            dark = 0 <= mx < size and 0 <= my < size and modules[my][mx]
            raw.append(0 if dark else 255)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", dim, dim, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def matrix_to_svg(modules: Matrix, border: int = 4) -> str:
    size = len(modules)
    dim = size + border * 2
    rects = "".join(
        f'<rect x="{x + border}" y="{y + border}" width="1" height="1"/>'
        for y, row in enumerate(modules) for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
            f'shape-rendering="crispEdges"><rect width="{dim}" height="{dim}" '
            f'fill="#fff"/><g fill="#000">{rects}</g></svg>')


def encode_png(text: str, scale: int = 10, border: int = 4) -> bytes:
    modules, _, _ = encode_matrix(text)
    return matrix_to_png(modules, scale=scale, border=border)
