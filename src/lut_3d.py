"""Clean-room Track 1A: Bake-in Hardware 17^3 3D LUT (`lut-3d`) for GFX100 II (v2.50 & v2.51).

Two components:
  1. PC-side `.cube` -> XP5 8-bank hardware packer (`0xB640` = 46,656 bytes):
     - Parses standard Adobe `.cube` 3D LUTs (`17^3`, `33^3`, `65^3`, or arbitrary `N^3`).
     - Resamples to `17^3` via cinema-grade 6-tetrahedra barycentric (tetrahedral) interpolation
       and quantizes to 12-bit unsigned (`0..4095`).
     - Packs into the exact X-Processor 5 8-bank parity-octant hardware SRAM format (`0xB640` B),
       bit-exact against GFX100 II's own Section 4 packer (`0x0146F768` / `0x0146F444`).
     - Users drop the output file as `CUSTOM.LUT` in the root of their Slot 2 SD card (`B:\\CUSTOM.LUT`)
       or Slot 1 CFexpress card (`A:\\CUSTOM.LUT`).

  2. On-camera Slot 2 RAM-only Section 5 hooks (placed in verified all-zero `CAVE_A` `0x0355D330`):
     - `0x032DA118` (`0x032DA008` epilogue): clears `LUT_MAGIC` (`[base + 0xAB640]`) and `LUT_STATE`
       (`[base + 0xAB648]`) inside the unused tail of the 1 MiB 3DLUT work area (`[0x05874AC8]`,
       stock uses `[0..0x9F7C0)`). Zero FATFS calls during early boot!
     - `0x032CC61C` (`0x032CC46C` YCPI 3DLUT dispatch, right after `0x032D9C98` fills YCbCr<->RGB
       matrices): checks user-selected trigger (`flog2c`, `flog2`, `all`, or `fsim:<id>`), lazy-loads
       `B:\\CUSTOM.LUT` (fallback `A:\\CUSTOM.LUT`) ONCE via verified non-DCF FATFS APIs (`open`,
       `read`, `close`, resolved dynamically from Section 5 anchors) + exact stock D-cache clean
       (`decode_bl_target(0x032D9AB8)`), then forces `[ycpi_3dlut + 0x00] = 1` (master block enable),
       `[ycpi_3dlut + 0x30] = 1` (table enable), and `[ycpi_3dlut + 0x28] = base + 0xA0000`.
       If `CUSTOM.LUT` is absent or wrong size, marks `LUT_STATE = 1` and falls back 100% to stock!

Zero vendor firmware bytes are stored in this repository.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from .aarch64 import (
    CAVE_END,
    SEC4_INIT_HI,
    SEC4_INIT_LO,
    SEC4_RX_HI,
    SEC4_RX_LO,
    SEC5_INIT_HI,
    SEC5_INIT_LO,
    TRAMPOLINE_ADDR,
    build_compact_trampoline_words,
    decode_bl_target,
    disasm_one,
    enc_add_x_imm,
    enc_add_x_imm_lsl12,
    enc_adr,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cbnz_w,
    enc_cbnz_x,
    enc_cbz_w,
    enc_cbz_x,
    enc_cmp_w_imm,
    enc_cmp_w_reg,
    enc_cmp_x_reg,
    enc_ldp_x_off,
    enc_ldp_x_post,
    enc_ldr_w_uimm,
    enc_ldr_x_uimm,
    enc_mov_w,
    enc_mov_x,
    enc_movk_x,
    enc_movz_w,
    enc_movz_x,
    enc_stp_x_off,
    enc_stp_x_pre,
    enc_str_w_uimm,
    enc_str_x_uimm,
    enc_strb_w_uimm,
    validate_cave_instructions,
)
from .firmware_dat import FirmwareImage
from .video_layout import video_layout

# XP5 hardware 3D LUT geometry constants
LUT_GRID_SIZE = 17
LUT_PADDED_SIZE = 18
LUT_PACKED_BYTES = 0xB640  # 8 * 9 * 9 * 9 * 8 = 46,656 bytes
LUT_MAX_12B = 4095

# Unused tail inside stock 1 MiB 3DLUT work area (`[0x05874AC8]`, stock uses [0..0x9F7C0))
LUT_WORK_BASE_PTR = 0x05874AC8
LUT_BUF_PAGE_OFF = 0xA0     # base + 0xA0000 (46,656 B -> [0xA0000..0xAB640))
LUT_META_PAGE_OFF = 0xAB    # base + 0xAB000
LUT_MAGIC_OFF_IN_PAGE = 0x640  # base + 0xAB640 (u64 magic)
LUT_STATE_OFF_IN_PAGE = 0x648  # base + 0xAB648 (u64 one-shot attempt state)
LUT_MAGIC_U64 = 0x33444C544F4B3031  # ASCII "3DLTOK01"

# GFX100 II Section 5 anchors (identical VAs across v2.50 & v2.51)
LUT_SETUP_EPILOGUE_HOOK = 0x032DA118  # `ldp x19, x20, [sp, #0x10]` in `0x032DA008`
LUT_SETUP_EPILOGUE_RESUME = 0x032DA11C
YCPI_3DLUT_DISPATCH_HOOK = 0x032CC61C  # `ldr w0, [x19, #0x58]` right after `bl 0x032D9C98`
YCPI_3DLUT_DISPATCH_RESUME = 0x032CC620
YCPI_3DLUT_DISPATCH_DONE = 0x032CC628

# Section 5 BL anchors used to dynamically resolve version-exact Section 4 APIs (v2.50 & v2.51)
ANCHOR_BL_CACHE_CLEAN = 0x032D9AB8   # inside 0x032D9A1C: `bl fw_cache_clean(ptr, 0xB640)`
ANCHOR_BL_FS_OPEN = 0x03048764       # inside 0x03048748: `bl fw_fs_open_nondcf(path, 0, NULL, &fd)`
ANCHOR_BL_FS_READ = 0x030487CC       # inside 0x03048748: `bl fw_fs_read_nondcf(buf, len, fd, NULL, &out_read)`
ANCHOR_BL_FS_CLOSE = 0x030487D8      # inside 0x03048748: `bl fw_fs_close_nondcf(fd, NULL)`

# Verified all-zero Section 5 executable cave dedicated to `lut-3d` (3,280 B)
CAVE_A_START = 0x0355D330
CAVE_A_END = 0x0355E000

CUSTOM_LUT_FILENAME = "CUSTOM.LUT"
PATH_SLOT2_B = f"B:\\{CUSTOM_LUT_FILENAME}"
PATH_SLOT1_A = f"A:\\{CUSTOM_LUT_FILENAME}"

SUPPORTED_NAMED_TRIGGERS: Tuple[str, ...] = ("flog2c", "flog2", "all")

# Parity octant iteration order matching GFX100 II `0x0146F768`
XP5_OCTANT_ORDER: Tuple[Tuple[int, int, int], ...] = (
    (0, 0, 0),
    (0, 0, 1),
    (0, 1, 0),
    (0, 1, 1),
    (1, 0, 0),
    (1, 0, 1),
    (1, 1, 0),
    (1, 1, 1),
)


# ---------------------------------------------------------------------------
# 1. PC-side `.cube` Parser, Tetrahedral Resampler & XP5 8-Bank Packer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CubeLUT:
    size: int
    data: Tuple[Tuple[float, float, float], ...]
    title: str = ""
    domain_min: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    domain_max: Tuple[float, float, float] = (1.0, 1.0, 1.0)


def parse_cube_text(text: str) -> CubeLUT:
    """Parse an Adobe `.cube` 3D LUT from text (R fastest, G middle, B slowest)."""
    size: Optional[int] = None
    title = ""
    domain_min = (0.0, 0.0, 0.0)
    domain_max = (1.0, 1.0, 1.0)
    entries: List[Tuple[float, float, float]] = []

    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("TITLE"):
            rest = line[5:].strip()
            title = rest.strip('"')
            continue
        if upper.startswith("LUT_1D_SIZE"):
            raise ValueError(f"Line {lineno}: 1D LUTs (`LUT_1D_SIZE`) are not supported; supply a 3D `.cube` LUT.")
        if upper.startswith("LUT_3D_SIZE"):
            parts = line.split()
            if len(parts) != 2:
                raise ValueError(f"Line {lineno}: malformed LUT_3D_SIZE directive: {raw_line!r}")
            size = int(parts[1])
            if not (2 <= size <= 129):
                raise ValueError(f"Line {lineno}: unsupported LUT_3D_SIZE={size} (expected 2..129)")
            continue
        if upper.startswith("DOMAIN_MIN"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Line {lineno}: malformed DOMAIN_MIN: {raw_line!r}")
            domain_min = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if upper.startswith("DOMAIN_MAX"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Line {lineno}: malformed DOMAIN_MAX: {raw_line!r}")
            domain_max = (float(parts[1]), float(parts[2]), float(parts[3]))
            continue
        if upper.startswith(("LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE")):
            continue

        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"Line {lineno}: expected 3 RGB floats, got {raw_line!r}")
        entries.append((float(parts[0]), float(parts[1]), float(parts[2])))

    if size is None:
        raise ValueError("Missing `LUT_3D_SIZE` header in `.cube` file.")
    expected = size ** 3
    if len(entries) != expected:
        raise ValueError(f"`.cube` entry count mismatch: got {len(entries)}, expected {size}^3 = {expected}.")
    for c in range(3):
        if domain_max[c] <= domain_min[c]:
            raise ValueError(f"Invalid DOMAIN_MIN/MAX on channel {c}: {domain_min[c]}..{domain_max[c]}")
    return CubeLUT(size=size, data=tuple(entries), title=title, domain_min=domain_min, domain_max=domain_max)


def parse_cube_file(path: Union[str, Path]) -> CubeLUT:
    """Load and parse an Adobe `.cube` 3D LUT file."""
    return parse_cube_text(Path(path).read_text(encoding="utf-8", errors="replace"))


def _tetrahedral_sample(lut: CubeLUT, r_in: float, g_in: float, b_in: float) -> Tuple[float, float, float]:
    """Evaluate a 3D LUT at normalized input `(r_in, g_in, b_in)` via exact tetrahedral interpolation."""
    n = lut.size
    data = lut.data

    def _norm(val: float, ch: int) -> float:
        u = (val - lut.domain_min[ch]) / (lut.domain_max[ch] - lut.domain_min[ch])
        if u <= 0.0:
            return 0.0
        if u >= 1.0:
            return 1.0
        return u

    rx = _norm(r_in, 0) * (n - 1)
    gx = _norm(g_in, 1) * (n - 1)
    bx = _norm(b_in, 2) * (n - 1)

    r0 = min(int(rx), n - 1)
    g0 = min(int(gx), n - 1)
    b0 = min(int(bx), n - 1)
    r1 = min(r0 + 1, n - 1)
    g1 = min(g0 + 1, n - 1)
    b1 = min(b0 + 1, n - 1)

    dr = rx - r0
    dg = gx - g0
    db = bx - b0

    def at(bi: int, gi: int, ri: int) -> Tuple[float, float, float]:
        return data[(bi * n + gi) * n + ri]

    c000 = at(b0, g0, r0)
    c111 = at(b1, g1, r1)

    if dr >= dg:
        if dg >= db:
            # Tetra 1: dr >= dg >= db
            c100 = at(b0, g0, r1)
            c110 = at(b0, g1, r1)
            return tuple(
                c000[i] + dr * (c100[i] - c000[i]) + dg * (c110[i] - c100[i]) + db * (c111[i] - c110[i])
                for i in range(3)
            )
        if dr >= db:
            # Tetra 2: dr >= db > dg
            c100 = at(b0, g0, r1)
            c101 = at(b1, g0, r1)
            return tuple(
                c000[i] + dr * (c100[i] - c000[i]) + db * (c101[i] - c100[i]) + dg * (c111[i] - c101[i])
                for i in range(3)
            )
        # Tetra 3: db > dr >= dg
        c001 = at(b1, g0, r0)
        c101 = at(b1, g0, r1)
        return tuple(
            c000[i] + db * (c001[i] - c000[i]) + dr * (c101[i] - c001[i]) + dg * (c111[i] - c101[i])
            for i in range(3)
        )
    else:
        if dr >= db:
            # Tetra 4: dg > dr >= db
            c010 = at(b0, g1, r0)
            c110 = at(b0, g1, r1)
            return tuple(
                c000[i] + dg * (c010[i] - c000[i]) + dr * (c110[i] - c010[i]) + db * (c111[i] - c110[i])
                for i in range(3)
            )
        if dg >= db:
            # Tetra 5: dg >= db > dr
            c010 = at(b0, g1, r0)
            c011 = at(b1, g1, r0)
            return tuple(
                c000[i] + dg * (c010[i] - c000[i]) + db * (c011[i] - c010[i]) + dr * (c111[i] - c011[i])
                for i in range(3)
            )
        # Tetra 6: db > dg > dr
        c001 = at(b1, g0, r0)
        c011 = at(b1, g1, r0)
        return tuple(
            c000[i] + db * (c001[i] - c000[i]) + dg * (c011[i] - c001[i]) + dr * (c111[i] - c011[i])
            for i in range(3)
        )


def resample_cube_to_17_u12(lut: CubeLUT) -> List[Tuple[int, int, int]]:
    """Resample any 3D `CubeLUT` to `17^3` 12-bit unsigned `(R, G, B)` tuples in `(B, G, R)` order."""
    out: List[Tuple[int, int, int]] = []
    exact_17 = (
        lut.size == LUT_GRID_SIZE
        and lut.domain_min == (0.0, 0.0, 0.0)
        and lut.domain_max == (1.0, 1.0, 1.0)
    )
    for b in range(LUT_GRID_SIZE):
        bf = b / (LUT_GRID_SIZE - 1)
        for g in range(LUT_GRID_SIZE):
            gf = g / (LUT_GRID_SIZE - 1)
            for r in range(LUT_GRID_SIZE):
                if exact_17:
                    rf_out, gf_out, bf_out = lut.data[(b * LUT_GRID_SIZE + g) * LUT_GRID_SIZE + r]
                else:
                    rf_out, gf_out, bf_out = _tetrahedral_sample(lut, r / (LUT_GRID_SIZE - 1), gf, bf)
                r12 = min(LUT_MAX_12B, max(0, int(round(rf_out * LUT_MAX_12B))))
                g12 = min(LUT_MAX_12B, max(0, int(round(gf_out * LUT_MAX_12B))))
                b12 = min(LUT_MAX_12B, max(0, int(round(bf_out * LUT_MAX_12B))))
                out.append((r12, g12, b12))
    return out


def build_unpacked_18cube(grid_17: Sequence[Tuple[int, int, int]]) -> bytes:
    """Lay out `17^3` 12-bit `(R, G, B)` nodes into GFX100 II's unpacked `18^3 * 8 B` (`0xB640`) format.

    Outer index = B (`stride 0xA20`), middle = G (`stride 0x90`), inner = R (`stride 8`).
    Slice 17 on any axis is zero-padded; matches GFX100 II stock Slot 0 (`0x01D9C0A8`).
    """
    if len(grid_17) != LUT_GRID_SIZE ** 3:
        raise ValueError(f"Expected 17^3 = 4913 nodes, got {len(grid_17)}")
    buf = bytearray(LUT_PACKED_BYTES)
    for b in range(LUT_GRID_SIZE):
        b_off = b * 0xA20
        for g in range(LUT_GRID_SIZE):
            bg_off = b_off + g * 0x90
            for r in range(LUT_GRID_SIZE):
                r12, g12, b12 = grid_17[(b * LUT_GRID_SIZE + g) * LUT_GRID_SIZE + r]
                struct.pack_into("<4H", buf, bg_off + r * 8, r12 & 0xFFF, g12 & 0xFFF, b12 & 0xFFF, 0)
    return bytes(buf)


def pack_17cube_to_xp5_8bank(grid_17: Sequence[Tuple[int, int, int]]) -> bytes:
    """Pack `17^3` 12-bit `(R, G, B)` nodes into exact XP5 8-bank hardware SRAM layout (`0xB640` B).

    Matches GFX100 II Section 4 `0x0146F768` / `0x0146F444` bit-for-bit across all 46,656 bytes.
    """
    if len(grid_17) != LUT_GRID_SIZE ** 3:
        raise ValueError(f"Expected 17^3 = 4913 nodes, got {len(grid_17)}")
    out = bytearray(LUT_PACKED_BYTES)
    pos = 0
    for b_par, g_par, r_par in XP5_OCTANT_ORDER:
        for b in range(b_par, LUT_PADDED_SIZE, 2):
            for g in range(g_par, LUT_PADDED_SIZE, 2):
                for r in range(r_par, LUT_PADDED_SIZE, 2):
                    if b < LUT_GRID_SIZE and g < LUT_GRID_SIZE and r < LUT_GRID_SIZE:
                        r12, g12, b12 = grid_17[(b * LUT_GRID_SIZE + g) * LUT_GRID_SIZE + r]
                        struct.pack_into("<4H", out, pos, r12 & 0xFFF, g12 & 0xFFF, b12 & 0xFFF, 0)
                    pos += 8
    assert pos == LUT_PACKED_BYTES
    return bytes(out)


def convert_cube_to_xp5_lut(cube_path: Union[str, Path], out_path: Union[str, Path]) -> dict:
    """Convert an Adobe `.cube` file into a camera-ready 46,656-byte `CUSTOM.LUT` binary."""
    lut = parse_cube_file(cube_path)
    grid_17 = resample_cube_to_17_u12(lut)
    packed = pack_17cube_to_xp5_8bank(grid_17)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(packed)
    return {
        "input": str(cube_path),
        "output": str(out),
        "title": lut.title,
        "input_size": lut.size,
        "output_size": LUT_GRID_SIZE,
        "output_bytes": len(packed),
    }


def make_identity_17_grid() -> List[Tuple[int, int, int]]:
    """Generate an exact 17^3 12-bit identity grid (useful for self-tests and passthrough verification)."""
    vals = [int(round(i * LUT_MAX_12B / (LUT_GRID_SIZE - 1))) for i in range(LUT_GRID_SIZE)]
    return [(vals[r], vals[g], vals[b]) for b in range(LUT_GRID_SIZE) for g in range(LUT_GRID_SIZE) for r in range(LUT_GRID_SIZE)]


# ---------------------------------------------------------------------------
# 2. On-Camera Slot 2 RAM-Only Section 5 Hooks (`CAVE_A` 0x0355D330)
# ---------------------------------------------------------------------------


def parse_lut_trigger(trigger: str) -> Tuple[str, Optional[int]]:
    """Validate `--lut-trigger` (`flog2c`, `flog2`, `all`, or `fsim:<0..255>`)."""
    t = trigger.strip().lower()
    if t in SUPPORTED_NAMED_TRIGGERS:
        return (t, None)
    if t.startswith("fsim:"):
        raw_id = t.split(":", 1)[1]
        try:
            fid = int(raw_id, 0)
        except ValueError as exc:
            raise ValueError(f"Invalid FilmSim ID in trigger {trigger!r}") from exc
        if not (0 <= fid <= 255):
            raise ValueError(f"FilmSim ID out of range (0..255) in trigger {trigger!r}")
        return ("fsim", fid)
    raise ValueError(
        f"Unsupported `--lut-trigger` value {trigger!r} "
        f"(choose from {', '.join(SUPPORTED_NAMED_TRIGGERS)}, or fsim:<id>)."
    )


def resolve_lut_fw_apis(gfx: FirmwareImage) -> Dict[str, int]:
    """Dynamically resolve non-DCF FATFS & D-cache clean Section 4 targets from verified Section 5 BLs."""
    # Verify anchor context before decoding BL targets
    assert disasm_one(0x032D9AB0, gfx.unpack("<I", 0x032D9AB0)[0]) == "mov x1, #0xb640"
    assert disasm_one(0x03048758, gfx.unpack("<I", 0x03048758)[0]) == "mov x2, #0"
    assert disasm_one(0x030487B8, gfx.unpack("<I", 0x030487B8)[0]) == "mov x3, #0"
    assert disasm_one(0x030487D0, gfx.unpack("<I", 0x030487D0)[0]) == "mov x1, #0"

    apis = {
        "cache_clean": decode_bl_target(ANCHOR_BL_CACHE_CLEAN, gfx.unpack("<I", ANCHOR_BL_CACHE_CLEAN)[0]),
        "fs_open": decode_bl_target(ANCHOR_BL_FS_OPEN, gfx.unpack("<I", ANCHOR_BL_FS_OPEN)[0]),
        "fs_read": decode_bl_target(ANCHOR_BL_FS_READ, gfx.unpack("<I", ANCHOR_BL_FS_READ)[0]),
        "fs_close": decode_bl_target(ANCHOR_BL_FS_CLOSE, gfx.unpack("<I", ANCHOR_BL_FS_CLOSE)[0]),
    }
    resolved: Dict[str, int] = {}
    for name, target in apis.items():
        if target is None or not (SEC4_RX_LO <= target < SEC4_RX_HI):
            raise ValueError(f"Failed to resolve Section 4 API `{name}`: got {target}")
        resolved[name] = target
    return resolved


def _pack_cstr_words(text: str) -> List[int]:
    raw = text.encode("ascii") + b"\x00"
    pad = (4 - (len(raw) % 4)) % 4
    padded = raw + b"\x00" * pad
    return list(struct.unpack(f"<{len(padded) // 4}I", padded))


def build_lut_3d_sec5_patches(
    gfx: FirmwareImage,
    *,
    trigger: str = "flog2c",
) -> Tuple[Dict[int, Tuple[int, int, str]], dict]:
    """Synthesize Section 5 word patches for Track 1A bake-in custom 17^3 3D LUT."""
    trig_kind, trig_id = parse_lut_trigger(trigger)
    apis = resolve_lut_fw_apis(gfx)

    sec5_map: Dict[int, Tuple[int, int, str]] = {}
    code_spans: List[Tuple[str, int, int]] = []

    def add_sec5_u32(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC5_INIT_LO <= addr < SEC5_INIT_HI, hex(addr)
        assert addr not in sec5_map, f"dup sec5 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"{desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        assert got != new_val, f"{desc} @ {addr:#x}: no-op write"
        sec5_map[addr] = (got, new_val, desc)

    def add_sec5_insn(addr: int, expected_asm: Optional[str], new_word: int, want_asm: str, desc: str) -> None:
        got = gfx.unpack("<I", addr)[0]
        if expected_asm is not None:
            got_asm = disasm_one(addr, got)
            assert got_asm == expected_asm, f"{desc} @ {addr:#x}: got '{got_asm}', want '{expected_asm}'"
        new_asm = disasm_one(addr, new_word)
        assert new_asm == want_asm, f"{desc} @ {addr:#x}: enc '{new_asm}', want '{want_asm}'"
        add_sec5_u32(addr, got, new_word, f"{desc}: -> {new_asm}")

    def emit_sec5_code(start_va: int, pairs: List[Tuple[int, str]], label: str) -> int:
        pc = start_va
        for idx, (word, want) in enumerate(pairs):
            got_asm = disasm_one(pc, word)
            assert got_asm == want, f"{label}[{idx}] @ {pc:#x}: got '{got_asm}', want '{want}'"
            add_sec5_u32(pc, 0, word, f"{label}[{idx}]: {got_asm}")
            pc += 4
        code_spans.append((label, start_va, pc))
        return pc

    # Verify both hook sites and surrounding instructions
    assert disasm_one(LUT_SETUP_EPILOGUE_HOOK, gfx.unpack("<I", LUT_SETUP_EPILOGUE_HOOK)[0]) == "ldp x19, x20, [sp, #0x10]"
    assert disasm_one(YCPI_3DLUT_DISPATCH_HOOK, gfx.unpack("<I", YCPI_3DLUT_DISPATCH_HOOK)[0]) == "ldr w0, [x19, #0x58]"
    assert disasm_one(YCPI_3DLUT_DISPATCH_RESUME, gfx.unpack("<I", YCPI_3DLUT_DISPATCH_RESUME)[0]) == "cmp w0, #1"

    work_page = LUT_WORK_BASE_PTR & ~0xFFF
    work_off = LUT_WORK_BASE_PTR & 0xFFF

    # Pre-verify CAVE_A headroom is all-zero
    assert all(b == 0 for b in gfx.read(CAVE_A_START, 0x200)), f"CAVE_A @ {CAVE_A_START:#x} not zero!"

    # -------------------------------------------------------------------------
    # A. Reset stub (`0x032DA118` epilogue hook): clears LUT_MAGIC & LUT_STATE
    # -------------------------------------------------------------------------
    reset_stub = CAVE_A_START
    reset_done = reset_stub + 6 * 4
    pc = emit_sec5_code(reset_stub, [
        (enc_adrp(reset_stub + 0x00, 0, work_page), f"adrp x0, #{work_page:#x}"),
        (enc_ldr_x_uimm(0, 0, work_off), f"ldr x0, [x0, #{work_off:#x}]"),
        (enc_cbz_x(0, reset_stub + 0x08, reset_done), f"cbz x0, #{reset_done:#x}"),
        (enc_add_x_imm_lsl12(0, 0, LUT_META_PAGE_OFF), f"add x0, x0, #{LUT_META_PAGE_OFF:#x}, lsl #12"),
        (enc_str_x_uimm(31, 0, LUT_MAGIC_OFF_IN_PAGE), f"str xzr, [x0, #{LUT_MAGIC_OFF_IN_PAGE:#x}]"),
        (enc_str_x_uimm(31, 0, LUT_STATE_OFF_IN_PAGE), f"str xzr, [x0, #{LUT_STATE_OFF_IN_PAGE:#x}]"),
        # reset_done:
        (enc_ldp_x_off(19, 20, 31, 0x10), "ldp x19, x20, [sp, #0x10]"),
        (enc_b(reset_done + 0x04, LUT_SETUP_EPILOGUE_RESUME), f"b #{LUT_SETUP_EPILOGUE_RESUME:#x}"),
    ], "lut3d_reset")

    # -------------------------------------------------------------------------
    # B. Selector + One-Shot Lazy Loader stub (`0x032CC61C` dispatch hook)
    #    Live on entry: x19 = ycpi_in, x21 = ycpi_3dlut_out (`x20 + 0x4a0`).
    #    x0..x7 are dead/caller-saved (immediately after `bl 0x032D9C98`).
    # -------------------------------------------------------------------------
    sel_stub = pc

    # Compute exact block offsets first (purely deterministic instruction counts)
    if trig_kind == "all":
        trig_n = 0
    elif trig_kind == "flog2":
        trig_n = 3
    elif trig_kind == "flog2c":
        trig_n = 6
    else:  # fsim:<id>
        trig_n = 5

    # Layout inside selector_stub:
    #   [0 .. trig_n):           trigger check (branches to `fallback` on mismatch)
    #   [check_base .. +11):     work area ptr + LUT_MAGIC check -> b.eq `apply_lut`
    #   [state_base .. +4):      LUT_STATE check (cbnz -> `fallback`), set LUT_STATE = 1
    #   [load_base .. +47):      save x29/30, x22..x25; open B: -> fallback A: -> read 0xB640 -> close -> cache_clean -> store magic -> restore -> b.ne `fallback`
    #   [apply_lut .. +6):       [x21+0]=1, [x21+0x30]=1, [x21+0x28]=base+0xA0000, b 0x032CC628
    #   [fallback .. +2):        ldr w0, [x19, #0x58]; b 0x032CC620
    #   [path_b_va .. +4 words): "B:\CUSTOM.LUT\0"
    #   [path_a_va .. +4 words): "A:\CUSTOM.LUT\0"
    check_base = sel_stub + trig_n * 4
    state_base = check_base + 11 * 4
    load_base = state_base + 4 * 4
    opened_va = load_base + 21 * 4
    load_done = load_base + 40 * 4
    apply_lut = load_base + 47 * 4
    fallback = apply_lut + 6 * 4
    path_b_va = fallback + 2 * 4
    path_b_words = _pack_cstr_words(PATH_SLOT2_B)
    path_a_va = path_b_va + len(path_b_words) * 4
    path_a_words = _pack_cstr_words(PATH_SLOT1_A)
    cave_a_end_used = path_a_va + len(path_a_words) * 4
    assert cave_a_end_used <= CAVE_A_END, f"CAVE_A overflow: {cave_a_end_used:#x} > {CAVE_A_END:#x}"

    m0 = (LUT_MAGIC_U64 >> 0) & 0xFFFF
    m1 = (LUT_MAGIC_U64 >> 16) & 0xFFFF
    m2 = (LUT_MAGIC_U64 >> 32) & 0xFFFF
    m3 = (LUT_MAGIC_U64 >> 48) & 0xFFFF

    insns: List[Tuple[int, str]] = []
    p = sel_stub

    def emit(word: int, want: str) -> None:
        nonlocal p
        insns.append((word, want))
        p += 4
    # 1. Trigger check
    if trig_kind == "flog2":
        emit(enc_ldr_w_uimm(4, 19, 0x2A0), "ldr w4, [x19, #0x2a0]")
        emit(enc_cmp_w_imm(4, 2), "cmp w4, #2")
        emit(enc_bcond(p, fallback, 1), f"b.ne #{fallback:#x}")
    elif trig_kind == "flog2c":
        emit(enc_ldr_w_uimm(4, 19, 0x2A0), "ldr w4, [x19, #0x2a0]")
        emit(enc_cmp_w_imm(4, 2), "cmp w4, #2")
        emit(enc_bcond(p, fallback, 1), f"b.ne #{fallback:#x}")
        emit(enc_ldr_w_uimm(4, 19, 0x300), "ldr w4, [x19, #0x300]")
        emit(enc_cmp_w_imm(4, 1), "cmp w4, #1")
        emit(enc_bcond(p, fallback, 1), f"b.ne #{fallback:#x}")
    elif trig_kind == "fsim":
        assert trig_id is not None
        imm_str = f"#{trig_id}" if trig_id < 10 else f"#{trig_id:#x}"
        emit(enc_ldr_w_uimm(4, 19, 0x2A0), "ldr w4, [x19, #0x2a0]")
        emit(enc_cbnz_w(4, p, fallback), f"cbnz w4, #{fallback:#x}")
        emit(enc_ldr_w_uimm(4, 19, 0x130), "ldr w4, [x19, #0x130]")
        emit(enc_cmp_w_imm(4, trig_id), f"cmp w4, {imm_str}")
        emit(enc_bcond(p, fallback, 1), f"b.ne #{fallback:#x}")
    assert p == check_base

    # 2. Work area ptr + LUT_MAGIC check (11 insns)
    emit(enc_adrp(p, 4, work_page), f"adrp x4, #{work_page:#x}")
    emit(enc_ldr_x_uimm(4, 4, work_off), f"ldr x4, [x4, #{work_off:#x}]")
    emit(enc_cbz_x(4, p, fallback), f"cbz x4, #{fallback:#x}")
    emit(enc_add_x_imm_lsl12(5, 4, LUT_META_PAGE_OFF), f"add x5, x4, #{LUT_META_PAGE_OFF:#x}, lsl #12")
    emit(enc_ldr_x_uimm(6, 5, LUT_MAGIC_OFF_IN_PAGE), f"ldr x6, [x5, #{LUT_MAGIC_OFF_IN_PAGE:#x}]")
    emit(enc_movz_x(7, m0), f"mov x7, #{m0:#x}")
    emit(enc_movk_x(7, m1, 16), f"movk x7, #{m1:#x}, lsl #16")
    emit(enc_movk_x(7, m2, 32), f"movk x7, #{m2:#x}, lsl #32")
    emit(enc_movk_x(7, m3, 48), f"movk x7, #{m3:#x}, lsl #48")
    emit(enc_cmp_x_reg(6, 7), "cmp x6, x7")
    emit(enc_bcond(p, apply_lut, 0), f"b.eq #{apply_lut:#x}")
    assert p == state_base

    # 3. One-shot attempt check (4 insns)
    emit(enc_ldr_x_uimm(6, 5, LUT_STATE_OFF_IN_PAGE), f"ldr x6, [x5, #{LUT_STATE_OFF_IN_PAGE:#x}]")
    emit(enc_cbnz_x(6, p, fallback), f"cbnz x6, #{fallback:#x}")
    emit(enc_movz_x(6, 1), "mov x6, #1")
    emit(enc_str_x_uimm(6, 5, LUT_STATE_OFF_IN_PAGE), f"str x6, [x5, #{LUT_STATE_OFF_IN_PAGE:#x}]")
    assert p == load_base

    # 4a. Prologue (9 insns)
    emit(enc_stp_x_pre(29, 30, 31, -0x40), "stp x29, x30, [sp, #-0x40]!")
    emit(enc_add_x_imm(29, 31, 0), "mov x29, sp")
    emit(enc_stp_x_off(22, 23, 31, 0x10), "stp x22, x23, [sp, #0x10]")
    emit(enc_stp_x_off(24, 25, 31, 0x20), "stp x24, x25, [sp, #0x20]")
    emit(enc_mov_x(22, 4), "mov x22, x4")
    emit(enc_mov_x(23, 5), "mov x23, x5")
    emit(enc_mov_x(24, 7), "mov x24, x7")
    emit(enc_str_w_uimm(31, 31, 0x30), "str wzr, [sp, #0x30]")
    emit(enc_str_w_uimm(31, 31, 0x34), "str wzr, [sp, #0x34]")

    # 4b. Open Slot 2 `B:\CUSTOM.LUT` (6 insns)
    emit(enc_adr(p, 0, path_b_va), f"adr x0, #{path_b_va:#x}")
    emit(enc_movz_w(1, 0), "mov w1, #0")
    emit(enc_movz_x(2, 0), "mov x2, #0")
    emit(enc_add_x_imm(3, 31, 0x30), "add x3, sp, #0x30")
    emit(enc_bl(p, apis["fs_open"]), f"bl #{apis['fs_open']:#x}")
    emit(enc_cbz_w(0, p, opened_va), f"cbz w0, #{opened_va:#x}")

    # 4c. Fallback Slot 1 `A:\CUSTOM.LUT` (6 insns)
    emit(enc_adr(p, 0, path_a_va), f"adr x0, #{path_a_va:#x}")
    emit(enc_movz_w(1, 0), "mov w1, #0")
    emit(enc_movz_x(2, 0), "mov x2, #0")
    emit(enc_add_x_imm(3, 31, 0x30), "add x3, sp, #0x30")
    emit(enc_bl(p, apis["fs_open"]), f"bl #{apis['fs_open']:#x}")
    emit(enc_cbnz_w(0, p, load_done), f"cbnz w0, #{load_done:#x}")
    assert p == opened_va, (hex(p), hex(opened_va))

    # 4d. Read 0xB640 bytes into base + 0xA0000 (7 insns)
    emit(enc_add_x_imm_lsl12(0, 22, LUT_BUF_PAGE_OFF), f"add x0, x22, #{LUT_BUF_PAGE_OFF:#x}, lsl #12")
    emit(enc_movz_w(1, LUT_PACKED_BYTES), f"mov w1, #{LUT_PACKED_BYTES:#x}")
    emit(enc_ldr_w_uimm(2, 31, 0x30), "ldr w2, [sp, #0x30]")
    emit(enc_movz_x(3, 0), "mov x3, #0")
    emit(enc_add_x_imm(4, 31, 0x34), "add x4, sp, #0x34")
    emit(enc_bl(p, apis["fs_read"]), f"bl #{apis['fs_read']:#x}")
    emit(enc_mov_w(25, 0), "mov w25, w0")

    # 4e. Close file descriptor (3 insns)
    emit(enc_ldr_w_uimm(0, 31, 0x30), "ldr w0, [sp, #0x30]")
    emit(enc_movz_x(1, 0), "mov x1, #0")
    emit(enc_bl(p, apis["fs_close"]), f"bl #{apis['fs_close']:#x}")

    # 4f. Verify read_rc == 0 && bytes_read == 0xB640 (5 insns)
    emit(enc_cbnz_w(25, p, load_done), f"cbnz w25, #{load_done:#x}")
    emit(enc_ldr_w_uimm(0, 31, 0x34), "ldr w0, [sp, #0x34]")
    emit(enc_movz_w(1, LUT_PACKED_BYTES), f"mov w1, #{LUT_PACKED_BYTES:#x}")
    emit(enc_cmp_w_reg(0, 1), "cmp w0, w1")
    emit(enc_bcond(p, load_done, 1), f"b.ne #{load_done:#x}")

    # 4g. Clean D-cache & publish LUT_MAGIC (4 insns)
    emit(enc_add_x_imm_lsl12(0, 22, LUT_BUF_PAGE_OFF), f"add x0, x22, #{LUT_BUF_PAGE_OFF:#x}, lsl #12")
    emit(enc_movz_x(1, LUT_PACKED_BYTES), f"mov x1, #{LUT_PACKED_BYTES:#x}")
    emit(enc_bl(p, apis["cache_clean"]), f"bl #{apis['cache_clean']:#x}")
    emit(enc_str_x_uimm(24, 23, LUT_MAGIC_OFF_IN_PAGE), f"str x24, [x23, #{LUT_MAGIC_OFF_IN_PAGE:#x}]")
    assert p == load_done, (hex(p), hex(load_done))

    # 4h. Epilogue (7 insns; ldp preserves NZCV flags from cmp x6, x24!)
    emit(enc_mov_x(4, 22), "mov x4, x22")
    emit(enc_ldr_x_uimm(6, 23, LUT_MAGIC_OFF_IN_PAGE), f"ldr x6, [x23, #{LUT_MAGIC_OFF_IN_PAGE:#x}]")
    emit(enc_cmp_x_reg(6, 24), "cmp x6, x24")
    emit(enc_ldp_x_off(24, 25, 31, 0x20), "ldp x24, x25, [sp, #0x20]")
    emit(enc_ldp_x_off(22, 23, 31, 0x10), "ldp x22, x23, [sp, #0x10]")
    emit(enc_ldp_x_post(29, 30, 31, 0x40), "ldp x29, x30, [sp], #0x40")
    emit(enc_bcond(p, fallback, 1), f"b.ne #{fallback:#x}")
    assert p == apply_lut, (hex(p), hex(apply_lut))

    # 5. Apply custom 3D LUT to YCPI descriptor `[x21]` (6 insns)
    emit(enc_movz_w(5, 1), "mov w5, #1")
    emit(enc_strb_w_uimm(5, 21, 0x00), "strb w5, [x21]")
    emit(enc_strb_w_uimm(5, 21, 0x30), "strb w5, [x21, #0x30]")
    emit(enc_add_x_imm_lsl12(4, 4, LUT_BUF_PAGE_OFF), f"add x4, x4, #{LUT_BUF_PAGE_OFF:#x}, lsl #12")
    emit(enc_str_x_uimm(4, 21, 0x28), "str x4, [x21, #0x28]")
    emit(enc_b(p, YCPI_3DLUT_DISPATCH_DONE), f"b #{YCPI_3DLUT_DISPATCH_DONE:#x}")
    assert p == fallback, (hex(p), hex(fallback))

    # 6. Stock fallback (2 insns)
    emit(enc_ldr_w_uimm(0, 19, 0x58), "ldr w0, [x19, #0x58]")
    emit(enc_b(p, YCPI_3DLUT_DISPATCH_RESUME), f"b #{YCPI_3DLUT_DISPATCH_RESUME:#x}")
    assert p == path_b_va

    pc = emit_sec5_code(sel_stub, insns, "lut3d_selector")
    assert pc == path_b_va

    # Emit ASCII paths in CAVE_A
    for idx, w in enumerate(path_b_words):
        add_sec5_u32(path_b_va + idx * 4, 0, w, f"lut3d.path_b[{idx}]")
    for idx, w in enumerate(path_a_words):
        add_sec5_u32(path_a_va + idx * 4, 0, w, f"lut3d.path_a[{idx}]")

    # Install the 2 Section 5 branch hooks
    add_sec5_insn(
        LUT_SETUP_EPILOGUE_HOOK,
        "ldp x19, x20, [sp, #0x10]",
        enc_b(LUT_SETUP_EPILOGUE_HOOK, reset_stub),
        f"b #{reset_stub:#x}",
        "lut3d.reset_hook",
    )
    code_spans.append(("lut3d_reset_hook", LUT_SETUP_EPILOGUE_HOOK, LUT_SETUP_EPILOGUE_HOOK + 4))

    add_sec5_insn(
        YCPI_3DLUT_DISPATCH_HOOK,
        "ldr w0, [x19, #0x58]",
        enc_b(YCPI_3DLUT_DISPATCH_HOOK, sel_stub),
        f"b #{sel_stub:#x}",
        "lut3d.selector_hook",
    )
    code_spans.append(("lut3d_selector_hook", YCPI_3DLUT_DISPATCH_HOOK, YCPI_3DLUT_DISPATCH_HOOK + 4))

    # Zero FP/SIMD audit across every emitted code span
    for name, start_va, end_va in code_spans:
        raw_code = b"".join(struct.pack("<I", sec5_map[a][1]) for a in range(start_va, end_va, 4))
        errs = validate_cave_instructions(start_va, raw_code, require_no_fp=True)
        assert not errs, f"{name} FP/alignment check failed: {errs}"

    meta = {
        "trigger": trigger.strip().lower(),
        "reset_stub": hex(reset_stub),
        "selector_stub": hex(sel_stub),
        "path_b": PATH_SLOT2_B,
        "path_a": PATH_SLOT1_A,
        "apis": {k: hex(v) for k, v in apis.items()},
        "cave_a_used_bytes": cave_a_end_used - CAVE_A_START,
        "cave_a_free_bytes": CAVE_A_END - cave_a_end_used,
        "sec5_writes": len(sec5_map),
    }
    return sec5_map, meta


def build_lut_3d(
    gfx: FirmwareImage,
    *,
    version: str = "2.51",
    trigger: str = "flog2c",
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize standalone Section 4 RAM patch words for Track 1A `lut-3d`."""
    layout = video_layout(gfx, version)
    sec5_map, sec5_meta = build_lut_3d_sec5_patches(gfx, trigger=trigger)
    sec5_pairs = [(addr, new_val, desc) for addr, (_old, new_val, desc) in sorted(sec5_map.items())]

    sec4_map: Dict[int, Tuple[int, int, str]] = {}

    def add_sec4(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC4_INIT_LO <= addr < SEC4_INIT_HI, hex(addr)
        assert addr not in sec4_map, f"dup sec4 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"[{layout.tag}] {desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        sec4_map[addr] = (got, new_val, desc)

    tramp_addr = TRAMPOLINE_ADDR
    tramp_words = build_compact_trampoline_words(tramp_addr, layout.sec5_loader_target, tramp_addr + 14 * 4)
    pc = tramp_addr
    for word, want_asm in tramp_words:
        got_asm = disasm_one(pc, word)
        assert got_asm == want_asm, f"[{layout.tag}] sec5_tramp @ {pc:#x}: got '{got_asm}', want '{want_asm}'"
        add_sec4(pc, 0, word, f"lut3d.sec5_tramp@{pc:#x}")
        pc += 4
    tramp_end = pc

    hook = layout.sec5_hook_addr
    old_hook = gfx.unpack("<I", hook)[0]
    assert disasm_one(hook, old_hook) == f"bl #{layout.sec5_loader_target:#x}"
    new_hook = enc_bl(hook, tramp_addr)
    assert disasm_one(hook, new_hook) == f"bl #{tramp_addr:#x}"
    add_sec4(hook, old_hook, new_hook, "lut3d.sec5_hook")

    table_start = pc
    for addr, val, desc in sec5_pairs:
        add_sec4(pc, 0, addr, f"lut3d.tbl.addr({desc})")
        add_sec4(pc + 4, 0, val, f"lut3d.tbl.val({desc})")
        pc += 8
    terminator = pc
    table_end = pc + 8
    assert table_end <= CAVE_END, f"lut-3d RX cave overflow: {table_end:#x} > {CAVE_END:#x}"
    assert gfx.unpack("<2I", terminator) == (0, 0)

    raw_tramp = b"".join(struct.pack("<I", sec4_map[a][1]) for a in range(tramp_addr, tramp_end, 4))
    errs = validate_cave_instructions(tramp_addr, raw_tramp, require_no_fp=True)
    assert not errs, f"lut3d sec5_tramp FP/alignment check failed: {errs}"

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n, _) in sorted(sec4_map.items())]
    meta = {
        "version": version,
        "words": len(all_words),
        "table_start": hex(table_start),
        "terminator": hex(terminator),
        "cave_free_bytes": CAVE_END - table_end,
        **sec5_meta,
    }
    return all_words, sec5_pairs, meta
