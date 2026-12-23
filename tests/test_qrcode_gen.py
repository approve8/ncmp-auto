from __future__ import annotations

import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.config import AppConfig
from ncmp_auto.gui import QrLoginDialog
from ncmp_auto.qrcode_gen import (
    _FORMAT_MASK,
    _FORMAT_POLY,
    _GF_EXP,
    _SPECS,
    _format_coords_copy1,
    _format_coords_copy2,
    _gf_mul,
    _init_function_modules,
    _mask_condition,
    compute_format_bits,
    encode_qr_matrix,
    render_qr_ascii,
)

# Exact ISO/IEC 18004 format information strings (Table C.1)
_EXPECTED_FORMAT_L = (0x77C4, 0x72F3, 0x7DAA, 0x789D, 0x662F, 0x6318, 0x6C41, 0x6976)
_EXPECTED_FORMAT_M = (0x5412, 0x5125, 0x5E7C, 0x5B4B, 0x45F9, 0x40CE, 0x4F97, 0x4AA0)


def _gf_poly_eval(poly: list[int], x: int) -> int:
    """Evaluate polynomial (highest degree first) at x in GF(256)."""
    acc = 0
    for coef in poly:
        acc = _gf_mul(acc, x) ^ coef
    return acc


def _decode_qr_matrix(padded: list[list[bool]], border: int = 4) -> tuple[str, int, bytes]:
    """Independent ISO/IEC 18004 verifier/decoder for uniform-block Versions 1-6."""
    padded_size = len(padded)
    assert all(len(row) == padded_size for row in padded), "Matrix must be square"

    # 1. Verify completely white quiet zone
    for r in range(padded_size):
        for c in range(padded_size):
            if r < border or r >= padded_size - border or c < border or c >= padded_size - border:
                assert not padded[r][c], f"Quiet zone violated at ({r}, {c})"

    size = padded_size - 2 * border
    modules = [row[border : border + size] for row in padded[border : border + size]]
    version = (size - 17) // 4
    assert 1 <= version <= 6

    # 2. Read & cross-check both copies of 15-bit format string
    c1 = _format_coords_copy1()
    c2 = _format_coords_copy2(size)
    fmt1 = 0
    fmt2 = 0
    for idx in range(15):
        r1, col1 = c1[idx]
        r2, col2 = c2[idx]
        fmt1 = (fmt1 << 1) | int(modules[r1][col1])
        fmt2 = (fmt2 << 1) | int(modules[r2][col2])
    assert fmt1 == fmt2, f"Format copies mismatch: {fmt1:#06x} != {fmt2:#06x}"

    unmasked = fmt1 ^ _FORMAT_MASK
    # BCH(15, 5) parity check
    rem = unmasked
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= _FORMAT_POLY << (bit - 10)
    assert rem == 0, f"BCH parity check failed for format {fmt1:#06x}"

    ecc_bits = (unmasked >> 13) & 0b11
    mask = (unmasked >> 10) & 0b111
    ecc = {0b00: "M", 0b01: "L"}[ecc_bits]
    spec = next(s for s in _SPECS if s.version == version and s.ecc == ecc)

    # 3. Verify finder patterns, separators, timing patterns, alignment pattern, dark module
    expected_func_grid, is_func = _init_function_modules(spec)
    for r in range(size):
        for c in range(size):
            if is_func[r][c] and (r, c) not in c1 and (r, c) not in c2:
                assert modules[r][c] == expected_func_grid[r][c], f"Function module mismatch at ({r}, {c})"
    assert modules[4 * version + 9][8] is True, "Dark module missing"

    # 4. Read zigzag bitstream while unmasking data modules
    bits: list[int] = []
    right = size - 1
    upward = True
    while right >= 1:
        if right == 6:
            right -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for r in row_range:
            for c in (right, right - 1):
                if c >= 0 and not is_func[r][c]:
                    val = modules[r][c]
                    if _mask_condition(mask, r, c):
                        val = not val
                    bits.append(int(val))
        upward = not upward
        right -= 2

    # 5. Convert to codewords and verify trailing remainder bits are zero
    cw_bits = spec.total_codewords * 8
    rem_bits = bits[cw_bits:]
    assert all(b == 0 for b in rem_bits), "Non-zero remainder bits"

    codewords: list[int] = []
    for i in range(0, cw_bits, 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        codewords.append(byte)

    # 6. De-interleave blocks & verify zero Reed-Solomon syndrome for every block
    block_data_len = spec.data_codewords // spec.blocks
    data_blocks = [[] for _ in range(spec.blocks)]
    ec_blocks = [[] for _ in range(spec.blocks)]
    pos = 0
    for _ in range(block_data_len):
        for b in range(spec.blocks):
            data_blocks[b].append(codewords[pos])
            pos += 1
    for _ in range(spec.ec_per_block):
        for b in range(spec.blocks):
            ec_blocks[b].append(codewords[pos])
            pos += 1

    for b in range(spec.blocks):
        full_cw = data_blocks[b] + ec_blocks[b]
        for root_idx in range(spec.ec_per_block):
            syndrome = _gf_poly_eval(full_cw, _GF_EXP[root_idx])
            assert syndrome == 0, f"RS syndrome non-zero for block {b}, root {root_idx}: {syndrome}"

    # 7. Extract Byte-mode payload
    data_bytes = [byte for block in data_blocks for byte in block]
    data_bits: list[int] = []
    for byte in data_bytes:
        for shift in range(7, -1, -1):
            data_bits.append((byte >> shift) & 1)

    def _read(start: int, width: int) -> int:
        val = 0
        for bit in data_bits[start : start + width]:
            val = (val << 1) | bit
        return val

    mode = _read(0, 4)
    assert mode == 0b0100, f"Expected Byte mode 0100, got {mode:04b}"
    length = _read(4, 8)
    payload = bytes(_read(12 + i * 8, 8) for i in range(length))
    return f"V{version}-{ecc}", mask, payload


class TestPurePythonQrCode(unittest.TestCase):
    def test_format_info_matches_iso_table(self) -> None:
        for mask in range(8):
            self.assertEqual(compute_format_bits("L", mask), _EXPECTED_FORMAT_L[mask])
            self.assertEqual(compute_format_bits("M", mask), _EXPECTED_FORMAT_M[mask])

    def test_roundtrip_versions_1_through_6_and_netease_url(self) -> None:
        cases = [
            ("Hello", "V1-M"),
            ("https://163.com/login", "V2-M"),
            ("https://music.163.com/login?k=1234", "V3-M"),
            ("https://music.163.com/login?codekey=0123456789abcdef0123456", "V4-M"),
            ("https://music.163.com/login?codekey=87e9a3d8-1234-5678-9abc-def012345678", "V5-M"),
            ("https://music.163.com/login?codekey=" + "a" * 60, "V6-M"),
            ("https://music.163.com/login?codekey=" + "b" * 84, "V6-L"),
        ]
        for text, expected_ver in cases:
            with self.subTest(expected_ver=expected_ver, length=len(text.encode("utf-8"))):
                matrix = encode_qr_matrix(text, border=4)
                decoded_ver, _mask, payload = _decode_qr_matrix(matrix, border=4)
                self.assertEqual(decoded_ver, expected_ver)
                self.assertEqual(payload.decode("utf-8"), text)

    def test_roundtrip_utf8_text(self) -> None:
        text = "网易云音乐扫码登录-测试"
        matrix = encode_qr_matrix(text, border=4)
        _ver, _mask, payload = _decode_qr_matrix(matrix, border=4)
        self.assertEqual(payload.decode("utf-8"), text)

    def test_render_qr_ascii_contains_blocks(self) -> None:
        ascii_qr = render_qr_ascii("https://music.163.com/login?codekey=87e9a3d8-1234-5678-9abc-def012345678")
        self.assertIn("█", ascii_qr)
        self.assertIn("▄", ascii_qr)
        self.assertGreater(len(ascii_qr.splitlines()), 15)


class TestQrLoginDialogCanvas(unittest.TestCase):
    def test_dialog_draws_qr_rectangles_without_third_party_qrcode(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            with mock.patch.object(QrLoginDialog, "_start_login_flow", lambda self: None):
                dlg = QrLoginDialog(root, AppConfig(), on_success=lambda *_: None)
            try:
                url = "https://music.163.com/login?codekey=87e9a3d8-1234-5678-9abc-def012345678"
                dlg._draw_qr_or_fallback(url)
                item_types = [dlg.canvas.type(item) for item in dlg.canvas.find_all()]
                rect_count = item_types.count("rectangle")
                text_count = item_types.count("text")
                self.assertGreater(rect_count, 200)
                self.assertEqual(text_count, 0)
            finally:
                dlg._close()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
