"""Zero-dependency, ISO/IEC 18004-compliant pure-Python QR code generator (Versions 1-6).

Supports Byte mode across Versions 1-6 Level M (up to 106 UTF-8 bytes) and
Version 6 Level L fallback (up to 134 UTF-8 bytes). For longer payloads, falls
back to the optional third-party `qrcode` package if installed.
"""

from __future__ import annotations

from dataclasses import dataclass

# GF(256) primitive polynomial x^8 + x^4 + x^3 + x^2 + 1
_GF_POLY = 0x11D

# BCH(15, 5) generator and XOR mask for format information
_FORMAT_POLY = 0x537
_FORMAT_MASK = 0x5412

# ECC level format indicator bits (ISO/IEC 18004 Table 12)
_ECC_BITS = {
    "M": 0b00,
    "L": 0b01,
}


@dataclass(frozen=True)
class _QrSpec:
    version: int
    ecc: str
    size: int
    total_codewords: int
    data_codewords: int
    blocks: int
    ec_per_block: int
    remainder_bits: int
    align_center: int | None


# Exact ISO/IEC 18004 Tables 1, 7, 9 for uniform-block Versions 1-6
_SPECS: tuple[_QrSpec, ...] = (
    _QrSpec(version=1, ecc="M", size=21, total_codewords=26, data_codewords=16, blocks=1, ec_per_block=10, remainder_bits=0, align_center=None),
    _QrSpec(version=2, ecc="M", size=25, total_codewords=44, data_codewords=28, blocks=1, ec_per_block=16, remainder_bits=7, align_center=18),
    _QrSpec(version=3, ecc="M", size=29, total_codewords=70, data_codewords=44, blocks=1, ec_per_block=26, remainder_bits=7, align_center=22),
    _QrSpec(version=4, ecc="M", size=33, total_codewords=100, data_codewords=64, blocks=2, ec_per_block=18, remainder_bits=7, align_center=26),
    _QrSpec(version=5, ecc="M", size=37, total_codewords=134, data_codewords=86, blocks=2, ec_per_block=24, remainder_bits=7, align_center=30),
    _QrSpec(version=6, ecc="M", size=41, total_codewords=172, data_codewords=108, blocks=4, ec_per_block=16, remainder_bits=7, align_center=34),
    _QrSpec(version=6, ecc="L", size=41, total_codewords=172, data_codewords=136, blocks=2, ec_per_block=18, remainder_bits=7, align_center=34),
)


def _build_gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    val = 1
    for i in range(255):
        exp[i] = val
        log[val] = i
        val <<= 1
        if val & 0x100:
            val ^= _GF_POLY
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _build_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    """Return RS generator polynomial coefficients (highest degree first, leading 1)."""
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        new_poly = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            new_poly[j] ^= coef
            new_poly[j + 1] ^= _gf_mul(coef, root)
        poly = new_poly
    return poly


def _rs_compute_remainder(data: list[int], ec_len: int) -> list[int]:
    """Compute Reed-Solomon EC codewords for `data`."""
    gen = _rs_generator_poly(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data) :]


def compute_format_bits(ecc: str, mask: int) -> int:
    """Compute the 15-bit BCH(15, 5) + XOR-masked QR format information integer."""
    if ecc not in _ECC_BITS:
        raise ValueError(f"Unsupported ECC level: {ecc!r}")
    if not (0 <= mask <= 7):
        raise ValueError(f"Mask index must be 0..7, got {mask}")

    data = (_ECC_BITS[ecc] << 3) | mask
    rem = data << 10
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= _FORMAT_POLY << (bit - 10)
    return ((data << 10) | rem) ^ _FORMAT_MASK


def _select_spec(byte_len: int) -> _QrSpec:
    # Byte mode header = 4-bit mode + 8-bit count = 12 bits; total data capacity = data_codewords * 8
    needed_bytes = (12 + byte_len * 8 + 7) // 8
    for spec in _SPECS:
        if needed_bytes <= spec.data_codewords:
            return spec
    raise ValueError(f"QR payload length {byte_len} bytes exceeds built-in V6-L limit (134 bytes)")


def _encode_data_codewords(raw: bytes, spec: _QrSpec) -> list[int]:
    bits: list[int] = []

    def _append(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    _append(0b0100, 4)  # Byte mode indicator
    _append(len(raw), 8)  # Character count indicator (Versions 1-9)
    for b in raw:
        _append(b, 8)

    capacity_bits = spec.data_codewords * 8
    # Terminator (up to 4 zero bits)
    terminator_len = min(4, capacity_bits - len(bits))
    bits.extend([0] * terminator_len)

    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        codewords.append(byte)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < spec.data_codewords:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1
    return codewords


def _interleave_with_ec(data_codewords: list[int], spec: _QrSpec) -> list[int]:
    block_data_len = spec.data_codewords // spec.blocks
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    for b in range(spec.blocks):
        start = b * block_data_len
        block = data_codewords[start : start + block_data_len]
        data_blocks.append(block)
        ec_blocks.append(_rs_compute_remainder(block, spec.ec_per_block))

    stream_bytes: list[int] = []
    for col in range(block_data_len):
        for b in range(spec.blocks):
            stream_bytes.append(data_blocks[b][col])
    for col in range(spec.ec_per_block):
        for b in range(spec.blocks):
            stream_bytes.append(ec_blocks[b][col])

    bits: list[int] = []
    for byte in stream_bytes:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    bits.extend([0] * spec.remainder_bits)
    return bits


def _init_function_modules(spec: _QrSpec) -> tuple[list[list[bool]], list[list[bool]]]:
    size = spec.size
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = val
            is_func[r][c] = True

    # 3 Finder patterns + 1-module white separator
    for origin_r, origin_c in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = origin_r + dr, origin_c + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dist = max(abs(dr - 3), abs(dc - 3))
                    dark = dist != 2  # outer ring (3), inner square (0,1) dark; ring (2) white
                else:
                    dark = False
                _set_func(r, c, dark)

    # Timing patterns (row 6 and col 6)
    for i in range(8, size - 8):
        dark = (i % 2) == 0
        _set_func(6, i, dark)
        _set_func(i, 6, dark)

    # Single alignment pattern for Versions 2-6
    if spec.align_center is not None:
        ac = spec.align_center
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                dist = max(abs(dr), abs(dc))
                _set_func(ac + dr, ac + dc, dist != 1)

    # Mandatory dark module at (4*V + 9, 8)
    _set_func(4 * spec.version + 9, 8, True)

    # Reserve both 15-bit format information areas before zigzag placement
    for r, c in _format_coords_copy1():
        is_func[r][c] = True
    for r, c in _format_coords_copy2(size):
        is_func[r][c] = True

    return modules, is_func


def _format_coords_copy1() -> list[tuple[int, int]]:
    """Coordinates for format bits 14 (MSB) down to 0 (LSB), first copy."""
    return [
        (8, 0),
        (8, 1),
        (8, 2),
        (8, 3),
        (8, 4),
        (8, 5),
        (8, 7),
        (8, 8),
        (7, 8),
        (5, 8),
        (4, 8),
        (3, 8),
        (2, 8),
        (1, 8),
        (0, 8),
    ]


def _format_coords_copy2(size: int) -> list[tuple[int, int]]:
    """Coordinates for format bits 14 (MSB) down to 0 (LSB), second copy."""
    coords = [(size - 1 - i, 8) for i in range(7)]  # bits 14..8
    coords.extend((8, size - 8 + i) for i in range(8))  # bits 7..0
    return coords


def _write_format_bits(modules: list[list[bool]], spec: _QrSpec, mask: int) -> None:
    fmt = compute_format_bits(spec.ecc, mask)
    c1 = _format_coords_copy1()
    c2 = _format_coords_copy2(spec.size)
    for idx in range(15):
        bit = bool((fmt >> (14 - idx)) & 1)
        r1, col1 = c1[idx]
        r2, col2 = c2[idx]
        modules[r1][col1] = bit
        modules[r2][col2] = bit


def _place_data_bits(modules: list[list[bool]], is_func: list[list[bool]], bits: list[int]) -> None:
    size = len(modules)
    bit_idx = 0
    total_bits = len(bits)
    right = size - 1
    upward = True

    while right >= 1:
        if right == 6:
            right -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for r in row_range:
            for c in (right, right - 1):
                if c >= 0 and not is_func[r][c]:
                    if bit_idx < total_bits:
                        modules[r][c] = bool(bits[bit_idx])
                        bit_idx += 1
        upward = not upward
        right -= 2


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    if mask == 7:
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
    raise ValueError(f"Invalid mask: {mask}")


def _apply_mask(base_modules: list[list[bool]], is_func: list[list[bool]], mask: int) -> list[list[bool]]:
    size = len(base_modules)
    out = [row[:] for row in base_modules]
    for r in range(size):
        for c in range(size):
            if not is_func[r][c] and _mask_condition(mask, r, c):
                out[r][c] = not out[r][c]
    return out


def _penalty_score(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in rows/cols
    for r in range(size):
        run = 1
        for c in range(1, size):
            if modules[r][c] == modules[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    for c in range(size):
        run = 1
        for r in range(1, size):
            if modules[r][c] == modules[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    # Rule 2: 2x2 same-color blocks
    for r in range(size - 1):
        for c in range(size - 1):
            val = modules[r][c]
            if modules[r][c + 1] == val and modules[r + 1][c] == val and modules[r + 1][c + 1] == val:
                score += 3

    # Rule 3: Finder-like 1:1:3:1:1 patterns preceded or followed by 4 white modules
    p1 = (True, False, True, True, True, False, True, False, False, False, False)
    p2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = tuple(modules[r])
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == p1 or seg == p2:
                score += 40
    for c in range(size):
        col = tuple(modules[r][c] for r in range(size))
        for r in range(size - 10):
            seg = col[r : r + 11]
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: Dark module balance deviation from 50%
    dark_count = sum(1 for row in modules for cell in row if cell)
    percent = (dark_count * 100) / (size * size)
    k = int(abs(percent - 50) // 5)
    score += k * 10
    return score


def _add_border(modules: list[list[bool]], border: int) -> list[list[bool]]:
    if border <= 0:
        return modules
    width = len(modules) + 2 * border
    padded = [[False] * width for _ in range(border)]
    for row in modules:
        padded.append(([False] * border) + row + ([False] * border))
    padded.extend([False] * width for _ in range(border))
    return padded


def encode_qr_matrix(text: str, border: int = 4) -> list[list[bool]]:
    """Encode `text` as a QR code boolean matrix (`True`=dark) with white quiet-zone `border`."""
    raw = text.encode("utf-8")
    if len(raw) > 134:
        try:
            import qrcode  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ValueError(
                f"二维码内容长度 {len(raw)} 字节超出内置 V6-L 上限 (134 字节)，请安装 qrcode 库。"
            ) from exc
        qr = qrcode.QRCode(border=border)
        qr.add_data(text)
        qr.make(fit=True)
        return [[bool(cell) for cell in row] for row in qr.get_matrix()]

    spec = _select_spec(len(raw))
    data_cw = _encode_data_codewords(raw, spec)
    bit_stream = _interleave_with_ec(data_cw, spec)
    base_modules, is_func = _init_function_modules(spec)
    _place_data_bits(base_modules, is_func, bit_stream)

    best_matrix: list[list[bool]] | None = None
    best_penalty: int | None = None
    for mask in range(8):
        candidate = _apply_mask(base_modules, is_func, mask)
        _write_format_bits(candidate, spec, mask)
        penalty = _penalty_score(candidate)
        if best_penalty is None or penalty < best_penalty:
            best_penalty = penalty
            best_matrix = candidate

    assert best_matrix is not None
    return _add_border(best_matrix, border)


def render_qr_ascii(text: str, border: int = 2) -> str:
    """Render `text` as a compact Unicode half-block QR code for terminal scanning."""
    matrix = encode_qr_matrix(text, border=border)
    lines: list[str] = []
    height = len(matrix)
    width = len(matrix[0]) if height else 0
    for r in range(0, height, 2):
        chars: list[str] = []
        for c in range(width):
            top = matrix[r][c]
            bottom = matrix[r + 1][c] if (r + 1) < height else False
            # Inverted colors for typical dark terminals (white quiet zone rendered as lit blocks)
            if not top and not bottom:
                chars.append("█")
            elif not top and bottom:
                chars.append("▀")
            elif top and not bottom:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)
