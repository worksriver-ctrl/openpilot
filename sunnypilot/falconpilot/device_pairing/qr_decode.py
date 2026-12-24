"""生成QRの机上デコード検証（カメラ読取の代替ではない）。

マトリクス／PNGから、フォーマット情報BCH検証 → マスク解除 →
コードワード抽出 → ブロック分解 → RS剰余0確認 → バイト列復元まで行う。
これで「仕様どおり符号化されている」ことは机上確認できるが、
スマホカメラでの実読取・実機画面表示は未検証である。
"""
from __future__ import annotations

import struct
import zlib
from typing import List, Tuple

from .qr import (Matrix, QrError, _ECC_PER_BLOCK_M, _NUM_BLOCKS_M,
                 _REMAINDER_BITS, _TOTAL_CODEWORDS, _mask_bit,
                 data_capacity_codewords, function_modules, rs_divisor,
                 rs_remainder)


def _read_format(modules: Matrix) -> Tuple[int, int]:
    """(ecc_format_bits, mask) を返す。BCH剰余が合わなければ拒否。"""
    size = len(modules)
    bits = 0
    for i in range(6):
        bits |= int(modules[i][8]) << i
    bits |= int(modules[7][8]) << 6
    bits |= int(modules[8][8]) << 7
    bits |= int(modules[8][7]) << 8
    for i in range(9, 15):
        bits |= int(modules[8][14 - i]) << i
    # 第2コピーと一致すること
    bits2 = 0
    for i in range(8):
        bits2 |= int(modules[8][size - 1 - i]) << i
    for i in range(8, 15):
        bits2 |= int(modules[size - 15 + i][8]) << i
    if bits != bits2:
        raise QrError("format_copy_mismatch")
    unmasked = bits ^ 0x5412
    # BCH(15,5): 生成多項式 0x537 で割り切れること
    rem = unmasked
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= 0x537 << (i - 10)
    if rem != 0:
        raise QrError("format_bch")
    data = unmasked >> 10
    return data >> 3, data & 0b111


def decode_matrix(modules: Matrix) -> str:
    size = len(modules)
    if size < 21 or (size - 17) % 4 != 0:
        raise QrError("matrix_size")
    version = (size - 17) // 4
    if not 1 <= version <= 10:
        raise QrError("matrix_version")
    ecc_bits, mask = _read_format(modules)
    if ecc_bits != 0b00:  # 本実装はレベルMのみ生成する
        raise QrError("ecc_level_not_m")
    _, is_function = function_modules(version)
    bits: List[int] = []
    right, upward = size - 1, True
    while right >= 1:
        if right == 6:
            right = 5
        ys = range(size - 1, -1, -1) if upward else range(size)
        for y in ys:
            for x in (right, right - 1):
                if not is_function[y][x]:
                    dark = modules[y][x]
                    if _mask_bit(mask, x, y):
                        dark = not dark
                    bits.append(1 if dark else 0)
        upward = not upward
        right -= 2
    total_cw = _TOTAL_CODEWORDS[version]
    if len(bits) != total_cw * 8 + _REMAINDER_BITS[version]:
        raise QrError("bit_count")
    if any(bits[total_cw * 8:]):
        raise QrError("remainder_bits_nonzero")
    codewords = []
    for i in range(total_cw):
        byte = 0
        for bit in bits[i * 8:(i + 1) * 8]:
            byte = (byte << 1) | bit
        codewords.append(byte)
    # ブロック分解（インターリーブ解除）とRS検証
    num_blocks = _NUM_BLOCKS_M[version]
    ecc_len = _ECC_PER_BLOCK_M[version]
    raw = total_cw
    num_short = num_blocks - (raw % num_blocks)
    short_len = raw // num_blocks
    blocks: List[List[int]] = [[] for _ in range(num_blocks)]
    idx = 0
    for i in range(short_len + 1):
        for j in range(num_blocks):
            if i == short_len - ecc_len and j < num_short:
                continue  # 詰め物位置
            blocks[j].append(codewords[idx])
            idx += 1
    if idx != total_cw:
        raise QrError("deinterleave_count")
    divisor = rs_divisor(ecc_len)
    data: List[int] = []
    for j, block in enumerate(blocks):
        dat_len = short_len - ecc_len + (0 if j < num_short else 1)
        if len(block) != dat_len + ecc_len:
            raise QrError("block_length")
        if any(rs_remainder(block, divisor)):
            raise QrError("rs_remainder_nonzero")
        data.extend(block[:dat_len])
    if len(data) != data_capacity_codewords(version):
        raise QrError("data_length")
    # セグメント解析（バイトモードのみ）
    dbits: List[int] = []
    for byte in data:
        for i in range(7, -1, -1):
            dbits.append((byte >> i) & 1)
    pos = 0

    def take(n: int) -> int:
        nonlocal pos
        if pos + n > len(dbits):
            raise QrError("segment_overrun")
        value = 0
        for bit in dbits[pos:pos + n]:
            value = (value << 1) | bit
        pos += n
        return value

    if take(4) != 0b0100:
        raise QrError("segment_mode")
    length = take(8 if version <= 9 else 16)
    payload = bytes(take(8) for _ in range(length))
    return payload.decode("utf-8")


# --- PNG読み取り（自前生成PNGの検証用、グレースケール8bit） ---------------
def _read_png_gray(png: bytes) -> Tuple[int, List[bytes]]:
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise QrError("png_signature")
    pos, idat, dim = 8, b"", None
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        tag = png[pos + 4:pos + 8]
        chunk = png[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", chunk[:10])
            if width != height or depth != 8 or color != 0:
                raise QrError("png_format")
            dim = width
        elif tag == b"IDAT":
            idat += chunk
        pos += 12 + length
    if dim is None:
        raise QrError("png_no_ihdr")
    raw = zlib.decompress(idat)
    rows: List[bytes] = []
    prev = bytearray(dim)
    offset = 0
    for _ in range(dim):
        filter_type = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + dim])
        offset += 1 + dim
        if filter_type == 0:
            pass
        elif filter_type == 1:
            for i in range(1, dim):
                line[i] = (line[i] + line[i - 1]) & 0xFF
        elif filter_type == 2:
            for i in range(dim):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filter_type == 3:
            for i in range(dim):
                left = line[i - 1] if i else 0
                line[i] = (line[i] + (left + prev[i]) // 2) & 0xFF
        elif filter_type == 4:
            for i in range(dim):
                a = line[i - 1] if i else 0
                b = prev[i]
                c = prev[i - 1] if i else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        else:
            raise QrError("png_filter")
        rows.append(bytes(line))
        prev = line
    return dim, rows


def decode_png(png: bytes) -> str:
    """生成PNG（整数倍スケール＋クワイエットゾーン）から復元する。"""
    dim, rows = _read_png_gray(png)
    dark = [(x, y) for y in range(dim) for x in range(dim) if rows[y][x] < 128]
    if not dark:
        raise QrError("png_blank")
    min_x = min(x for x, _ in dark)
    max_x = max(x for x, _ in dark)
    min_y = min(y for _, y in dark)
    max_y = max(y for _, y in dark)
    # ファインダーが四辺に接するため、黒画素の外接矩形＝QR本体
    extent = max_x - min_x + 1
    if extent != max_y - min_y + 1:
        raise QrError("png_extent")
    for version in range(1, 11):
        size = version * 4 + 17
        if extent % size:
            continue
        scale = extent // size
        modules = [[rows[min_y + (y * scale) + scale // 2]
                    [min_x + (x * scale) + scale // 2] < 128
                    for x in range(size)] for y in range(size)]
        try:
            return decode_matrix(modules)
        except QrError:
            continue
    raise QrError("png_decode_failed")
