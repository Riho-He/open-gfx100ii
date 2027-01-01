"""Clean-room builder for GFX100 II v2.50/v2.51 5-Framerate True 12-bit Open Gate 48P.

Extends the `35mm 4.8K 3:2` menu slot (`movie_size = 15`, `movie_aspect = 1`) into a 5-framerate
full-sensor 4:3 Open Gate (`3840x2880`) pipeline:
  - `23.98P / 24.00P / 25.00P / 29.97P` on `CCD 348 / PROF 60 / TROW 113 / SPI 46` (full PDAF,
    0.000 ppm dual-HTS timing via `ET_RB[81]`).
  - `48.00P` (or optional `47.95P`, selected on the hijacked `50P` menu slot `ui_fps = 5`) on
    `CCD 347 / PROF 61 / TROW 137 / SPI 45` (true 12-bit ETERNA 55 48P sensor readout, 0.000 ppm
    dual-HTS timing, native H.265 4:2:2 10-bit & ProRes 422/HQ/LT recording, Section 6 playback,
    no phase rows, using the native no-phase selector. Lens operation needs camera verification).

ZERO copyrighted vendor data is stored in this repository: all reference sensor/ISP/PDAF/receiver
parameters are extracted dynamically at build time from user-supplied official Fujifilm
`GXUP0006.DAT` (GFX100 II v2.50/v2.51) and `GXUP0009.DAT` (GFX ETERNA 55 v1.10/v1.20).
"""

from __future__ import annotations

import hashlib
import struct
from typing import Dict, List, NamedTuple, Optional, Tuple

from .aarch64 import (
    CAVE_END,
    CAVE_PRE_START,
    SEC4_INIT_HI,
    SEC4_INIT_LO,
    SEC5_INIT_HI,
    SEC5_INIT_LO,
    TRAMPOLINE_ADDR,
    build_compact_trampoline_words,
    disasm_one,
    enc_add_w_imm,
    enc_add_x_imm,
    enc_add_x_reg,
    enc_adr,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_br,
    enc_cbnz_w,
    enc_cbz_w,
    enc_ccmp_w_imm,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldr_w_uimm,
    enc_ldr_x_uimm,
    enc_mov_w,
    enc_mov_x,
    enc_movk_w_lsl16,
    enc_movn_w,
    enc_movz_w,
    enc_movz_x,
    enc_nop,
    enc_str_w_uimm,
    enc_sub_w_imm,
    enc_sub_w_imm_lsl12,
    enc_subs_w_imm,
    enc_tbnz,
    validate_cave_instructions,
)
from .firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES
from .opengate_24p import (
    CCD_FPS_DEN_FN,
    CCD_FPS_NUM_FN,
    CCD_FPS_TIER_FN,
    CCD_INDICES,
    CCD_PAIR_KEY_LOAD,
    CCD_RECEIVER_MAP,
    CCD_SENSOR_MODE_TBL,
    CCD_TIMING_ROWS,
    CODEC_TABLE,
    DIM_HEIGHT_TABLE,
    DIM_WIDTH_TABLE,
    DPC_TABLE_END,
    DPC_TABLE_START,
    GEOMETRY_TABLE,
    GFX_ISP_GEOM_TABLE,
    HDMI_SEC4_25P_BRANCH,
    HDMI_SEC4_2997P_BRANCH,
    HDMI_SEC5_25P_BRANCH,
    HDMI_SEC5_2997P_BRANCH,
    MOVIE_CCD_PAIRS,
    MOVIE_FMT_TABLE,
    OB_Y_DELTA,
    OB_Y_LOAD,
    PROF_AUX_U32,
    PROF_AUX_U8,
    PROF_T1A,
    PROF_T1B,
    PROF_T2,
    PROF_T3,
    PRORES_SEC5_FPS_BRANCH,
    RATE_BANK_0,
    RATE_BANK_1,
    RECCONT_HDMI_PRIO_BRANCH,
    SPI_BANKS_BASE,
    TARGET_PROF,
    TARGET_SPI_BANK,
    TROW_AUX0,
    TROW_AUX1,
    TROW_AUX2,
    UI_FPS_RULE_TABLE,
    read_eterna_rows,
)
from .video_layout import video_layout

# Additional Section 4 & Section 5 tables and hook sites for Open Gate 48P
H265_CODEC_TABLE = 0x01C7B3B0
HDMI_SEC4_48P_BRANCH = 0x01406720
HDMI_SEC5_48P_BRANCH = 0x02F37144
PRORES_SEC5_48P_BRANCH = 0x02D62788
RECCONT_48P_BRANCH = 0x0316B344

AUDIO_4795_MASK_SITE = 0x03215A64
HEVC_FPS_INT_FN = 0x03221D18
MASTER_FPS_X100_FN = 0x03226EEC
MASTER_FPS_NUM1_FN = 0x03226F3C
MASTER_FPS_NUM2_FN = 0x03226F8C
MASTER_FPS_DEN_FN = 0x03226FDC
MASTER_FPS_INT_FN = 0x0322702C
MASTER_AUDIO_RATE_FN = 0x0322707C
TG_FPS_FN = 0x03418C64

CCD_FPS_NUM_TBL = 0x038542F0
CCD_FPS_DEN_TBL = 0x03854328
BITRATE_KEY_TABLE = 0x042342E0

# The mode table ends at word 0x4b45 inclusive. The following bytes are
# cold-start register pairs, consumed even if the movie menu is never opened.
SPI_WORDS = 410
SPI_BYTES = SPI_WORDS * 4
SPI_LAST_WORD = 0x4B45
SPI_INIT_BASE = 0x0429A648
SPI_INIT_BYTES = 0xBC0
TARGET_SPI_BANK_48P = 45  # in-range aux_mode 9 slot, stock CCD 517 only
TARGET_PROF_48P = 61      # 0 stock CCDs reference profile 61
TARGET_TROW_48P = 137     # 0 stock CCDs reference timing row 137
TARGET_CCD_48P = 347      # paired with Pair 55 (`ek=0x15ee7 -> 0x15ee4`)
AF_NO_PHASE = 25          # GFX terminal AF profile, equivalent to ETERNA 26
TARGET_FPS_TIER_48P = 12  # 0 stock CCDs reference fps tier 12
OB_Y_DELTA_48P = 106      # GFX stock PROF[26] (110, 108) -> ET_PROF[27] (4, 2)

SUPPORTED_OG48_FPS_MODES = ("48.00", "47.95")


class Eterna48pRows(NamedTuple):
    t1a: bytes
    t1b: bytes
    t2: bytes
    t3: bytes
    spi: bytes
    rate_bank_4795: Tuple[int, ...]
    rate_bank_4800: Tuple[int, ...]


def read_eterna_48p_rows(et: FirmwareImage) -> Eterna48pRows:
    """Dynamically extract ETERNA 55 48P Open Gate receiver profile (`PROF[27]`), `SPI[16]`, and `RB[82]`."""
    if et.spec == SUPPORTED_FIRMWARES["eterna55-1.10"]:
        receiver, timing, sensor = 0, 0, 0
    elif et.spec == SUPPORTED_FIRMWARES["eterna55-1.20"]:
        receiver, timing, sensor = 0x11E420, 0x11E410, 0x124718
    else:
        raise ValueError("Unsupported ETERNA 55 firmware for Open Gate 48P")

    core48 = (
        et.read(0x03AE9230 + receiver + 27 * 0x20, 0x20),
        et.read(0x03AE9B30 + receiver + 27 * 0x20, 0x20),
        et.read(0x03AEA430 + receiver + 27 * 0x28, 0x28),
        et.read(0x03AEAF70 + receiver + 27 * 0x16, 0x16),
        et.read(0x04A66B58 + sensor + 16 * 1640, 1640),
    )
    digest = hashlib.sha256(b"".join(core48)).hexdigest()
    if digest != "d42853f9fb116953a5823209a99bb9c53c1d308e1de6df0815c36236b42d1277":
        raise ValueError(f"ETERNA 55 v{et.spec.version} Open Gate 48P table SHA-256 mismatch: {digest}")

    if (et.unpack("<I", 0x03AEB7A8 + receiver + 27 * 4) != (26,)
            or et.unpack("<4I", 0x047042B0 + timing) != (82, 0x8000, 82, 0x8000)):
        raise ValueError("Unexpected ETERNA 48P AF selector or phase flag")

    rb_4795 = et.unpack("<8I", 0x046FF7B8 + timing + 82 * 32)
    if rb_4795 != (3038, 3038, 494, 496, 2674, 47952, 68, 20378):
        raise ValueError(f"Unexpected ETERNA 55 Open Gate 48P RATE_BANK[82]: {rb_4795}")
    # Exact 48.000 fps dual-HTS row preserving active = VTS - blank = 2970 and 0.000 ppm (1,500,000 ticks):
    #   2928 * 494 + (3036 - 2928) * 496 = 1,446,432 + 53,568 = 1,500,000 (72 MHz / 1.5M = 48.000000 fps)
    rb_4800 = (3036, 3036, 494, 496, 2928, 48000, 66, rb_4795[7])
    assert (
        2674 * 494 + (3038 - 2674) * 496 == 1_501_500
        and 2928 * 494 + (3036 - 2928) * 496 == 1_500_000
        and rb_4795[0] - rb_4795[6] == 2970
        and rb_4800[0] - rb_4800[6] == 2970
    )
    return Eterna48pRows(*core48, rate_bank_4795=rb_4795, rate_bank_4800=rb_4800)


SEC4_DATA_CAVE_START = 0x01CABC70
SEC4_DATA_CAVE_END = 0x01CAC000  # 912 B verified all-zero Section 4 data cave (v2.50 & v2.51)


def _check_spi_layout(gfx: FirmwareImage) -> None:
    """Reject an out-of-bounds bank or unexpected sharing with a shooting mode."""
    if SPI_BANKS_BASE + (SPI_LAST_WORD + 1) * 4 != SPI_INIT_BASE:
        raise ValueError("SPI mode and initialization boundaries disagree")
    if not 0 <= TARGET_SPI_BANK_48P < TARGET_SPI_BANK or (TARGET_SPI_BANK + 1) * SPI_WORDS - 1 > SPI_LAST_WORD:
        raise ValueError("SPI bank outside the stock mode table or overlapping the source")
    # Guard against a change to the copy limit, the startup address or the
    # second startup pass. Never extend the stock bounds or redirect startup.
    for pc, expected in (
        (0x034B6D08, "mov w1, #0x4b45"),
        (0x034B6D0C, "cmp w0, w1"),
        (0x034B6D10, "b.hi #0x34b6d98"),
        (0x034AC4F4, "adrp x0, #0x429a000"),
        (0x034AC4F8, "add x0, x0, #0x648"),
        (0x034AC770, "adrp x0, #0x429a000"),
        (0x034AC774, "add x0, x0, #0x64c"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected sensor table consumer at {pc:#x}")
    # Rows 135/136 are the two aux_mode 9 profiles. Neither slot is free.
    # Abort if any other CCD consumes even part of the intended SPI range.
    offsets = gfx.unpack(f"<{138 * 14}I", CCD_TIMING_ROWS)[::14]
    users = []
    for ccd, timing in enumerate(gfx.unpack(f"<{519 * 2}I", CCD_INDICES)[::2]):
        if timing >= len(offsets):
            raise ValueError(f"Invalid CCD {ccd} timing index")
        off = offsets[timing]
        if off < SPI_LAST_WORD + 1 and off + SPI_WORDS > TARGET_SPI_BANK_48P * SPI_WORDS:
            users.append((ccd, timing, off, gfx.unpack("<I", CCD_SENSOR_MODE_TBL + 16 * ccd + 12)[0]))
    if users != [(517, 135, 45 * SPI_WORDS, 9), (518, 136, 46 * SPI_WORDS, 9)]:
        raise ValueError("Unexpected stock SPI users for the Open Gate banks")


def _check_focus_layout(gfx: FirmwareImage, et: FirmwareImage) -> None:
    # The sensor flag and the AF task's profile lookup are independent.
    # Both targets must be unshared, including by the special modes.
    if any(p in (TARGET_PROF, TARGET_PROF_48P)
           for p in gfx.unpack("<3114I", CCD_RECEIVER_MAP)[1::6]):
        raise ValueError("Open Gate receiver profile shared by a stock CCD")
    for pc, expected in (
        (0x03339864, "ldr w0, [x0, x1, lsl #2]"),
        (0x03339868, "cmp w0, #0x19"),
        (0x033CDB1C, "cmp w1, #0x19"),
        (0x033CDB20, "b.eq #0x33cdb34"),
        (0x033DFDCC, "cmp w0, #0x19"),
        (0x0333A57C, "sub w0, w0, #0x3a"),
        (0x0333A584, "csel w0, w0, wzr, lo"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected AF selector at {pc:#x}")
    # ETERNA inserts a row before its terminal entry. Match all three
    # coordinate tables and the grouping parameters, never copy index 26.
    delta = 0 if et.spec.version == "1.10" else 0x11E420
    for dst, src, size in (
        (0x041C5190, 0x03AECD80, 16),
        (0x041C5330, 0x03AECF30, 16),
        (0x041C54D0, 0x03AED0E0, 16),
        (0x041C5670, 0x03AED290, 36),
    ):
        if gfx.read(dst + AF_NO_PHASE * size, size) != et.read(src + delta + 26 * size, size):
            raise ValueError("48P AF fallback differs from the reference")


def build_opengate_48p(
    gfx: FirmwareImage,
    et: FirmwareImage,
    version: str = "2.50",
    fps_mode: str = "48.00",
    extra_sec5_patches: Optional[Dict[int, Tuple[int, int, str]]] = None,
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize standalone Section 4 RAM patch words for 5-framerate Open Gate 3840x2880 (23.98..29.97 + 48P)."""
    if fps_mode not in SUPPORTED_OG48_FPS_MODES:
        raise ValueError(f"Unsupported Open Gate 48P fps_mode: {fps_mode!r} (expected one of {SUPPORTED_OG48_FPS_MODES})")
    is_4795 = fps_mode == "47.95"

    _check_spi_layout(gfx)
    layout = video_layout(gfx, version)
    af_hook = layout.af_box_sec4_hook
    lv_hook = layout.og_asp_hook

    ref24 = read_eterna_rows(et)
    ref48 = read_eterna_48p_rows(et)
    _check_focus_layout(gfx, et)
    assert ref24.pdaf_5190 == ref24.pdaf_54d0
    assert gfx.read(GFX_ISP_GEOM_TABLE + 14 * 12, 12) == gfx.read(GFX_ISP_GEOM_TABLE + 15 * 12, 12)

    # Compute exact compact SPI[46] -> SPI[45] word diffs dynamically from official ETERNA 55 banks.
    spi15_words = struct.unpack("<410I", ref24.spi)
    spi16_words = struct.unpack("<410I", ref48.spi)
    spi48p_diffs: List[Tuple[int, int]] = []
    for word_idx in range(410):
        if spi15_words[word_idx] != spi16_words[word_idx]:
            val = spi16_words[word_idx]
            if not (0 <= word_idx <= 255 and 0 <= val <= 0xFF):
                raise ValueError(f"SPI[45] diff out of compact u16 range: idx={word_idx}, val={val:#x}")
            spi48p_diffs.append((word_idx, val))
    assert len(spi48p_diffs) == 9, f"Expected 9 SPI[15]->SPI[16] diffs, got {len(spi48p_diffs)}"

    sec4_map: Dict[int, Tuple[int, int, str]] = {}
    sec5_map: Dict[int, Tuple[int, int, str]] = {}
    code_spans: List[Tuple[str, int, int]] = []

    def add_sec4(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC4_INIT_LO <= addr < SEC4_INIT_HI, hex(addr)
        assert addr not in sec4_map, f"dup sec4 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"{desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        sec4_map[addr] = (got, new_val, desc)

    def add_sec4_insn(addr: int, expected_asm: str, new_word: int, want_asm: str, desc: str) -> None:
        got = gfx.unpack("<I", addr)[0]
        assert disasm_one(addr, got) == expected_asm, (hex(addr), disasm_one(addr, got), expected_asm)
        assert disasm_one(addr, new_word) == want_asm, (hex(addr), disasm_one(addr, new_word), want_asm)
        add_sec4(addr, got, new_word, desc)

    def emit_cave_insns(start_addr: int, pairs: List[Tuple[int, str]], label: str) -> int:
        pc = start_addr
        for word, want_asm in pairs:
            got_asm = disasm_one(pc, word)
            assert got_asm == want_asm, f"{label} @ {pc:#x}: got '{got_asm}', want '{want_asm}'"
            add_sec4(pc, 0, word, f"{label}@{pc:#x}")
            pc += 4
        code_spans.append((label, start_addr, pc))
        return pc

    def add_sec5_u32(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC5_INIT_LO <= addr < SEC5_INIT_HI, hex(addr)
        assert addr not in sec5_map, f"dup sec5 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"{desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        assert got != new_val, f"{desc}: no-op"
        sec5_map[addr] = (got, new_val, desc)

    def add_sec5_insn(addr: int, expected_asm: str, new_word: int, want_asm: str, desc: str) -> None:
        got = gfx.unpack("<I", addr)[0]
        assert disasm_one(addr, got) == expected_asm, (hex(addr), disasm_one(addr, got), expected_asm)
        assert disasm_one(addr, new_word) == want_asm, (hex(addr), disasm_one(addr, new_word), want_asm)
        add_sec5_u32(addr, got, new_word, desc)

    def patch_sec5_bytes(base_addr: int, new_bytes: bytes, label: str) -> None:
        old_bytes = gfx.read(base_addr, len(new_bytes))
        if old_bytes == new_bytes:
            return
        start_aligned = base_addr & ~3
        end_aligned = (base_addr + len(new_bytes) + 3) & ~3
        buf_old = bytearray(gfx.read(start_aligned, end_aligned - start_aligned))
        buf_new = bytearray(buf_old)
        rel = base_addr - start_aligned
        buf_new[rel : rel + len(new_bytes)] = new_bytes
        for off in range(0, len(buf_old), 4):
            o = struct.unpack_from("<I", buf_old, off)[0]
            n = struct.unpack_from("<I", buf_new, off)[0]
            if o != n:
                add_sec5_u32(start_aligned + off, o, n, f"{label}[+{off:#x}]")

    # =========================================================================
    # A. Pre-cave LiveView 4:3 aspect & AF Box scaling stubs (0x016F5368..0x016F53F0)
    # =========================================================================
    pre_pc = CAVE_PRE_START
    stub_lv_asp = pre_pc
    lv_orig = stub_lv_asp + 8 * 4
    pre_pc = emit_cave_insns(stub_lv_asp, [
        (enc_adrp(stub_lv_asp + 0x00, 1, 0x0297C000), "adrp x1, #0x297c000"),
        (enc_ldr_w_uimm(2, 1, 0x28), "ldr w2, [x1, #0x28]"),
        (enc_cmp_w_imm(2, 0x2D), "cmp w2, #0x2d"),
        (enc_bcond(stub_lv_asp + 0x0C, lv_orig, 1), f"b.ne #{lv_orig:#x}"),
        (enc_ldr_w_uimm(2, 1, 0x13C), "ldr w2, [x1, #0x13c]"),
        (enc_cmp_w_imm(2, 15), "cmp w2, #0xf"),
        (enc_bcond(stub_lv_asp + 0x18, lv_orig, 1), f"b.ne #{lv_orig:#x}"),
        (enc_b(stub_lv_asp + 0x1C, layout.asp_4_3_target), f"b #{layout.asp_4_3_target:#x}"),
        (enc_movz_w(1, 2), "mov w1, #2"),
        (enc_b(stub_lv_asp + 0x24, lv_hook + 4), f"b #{lv_hook + 4:#x}"),
    ], "stub_lv_asp")
    add_sec4_insn(lv_hook, "mov w1, #2", enc_b(lv_hook, stub_lv_asp), f"b #{stub_lv_asp:#x}", "lv_asp_hook")

    stub_afbox1 = pre_pc
    af1_done = stub_afbox1 + 10 * 4
    pre_pc = emit_cave_insns(stub_afbox1, [
        (enc_cmp_w_imm(5, 1), "cmp w5, #1"),
        (enc_bcond(stub_afbox1 + 0x04, af1_done, 1), f"b.ne #{af1_done:#x}"),
        (enc_adrp(stub_afbox1 + 0x08, 1, 0x0297C000), "adrp x1, #0x297c000"),
        (enc_ldr_w_uimm(2, 1, 0x28), "ldr w2, [x1, #0x28]"),
        (enc_cmp_w_imm(2, 0x2D), "cmp w2, #0x2d"),
        (enc_bcond(stub_afbox1 + 0x14, af1_done, 1), f"b.ne #{af1_done:#x}"),
        (enc_ldr_w_uimm(2, 1, 0x13C), "ldr w2, [x1, #0x13c]"),
        (enc_cmp_w_imm(2, 15), "cmp w2, #0xf"),
        (enc_bcond(stub_afbox1 + 0x20, af1_done, 1), f"b.ne #{af1_done:#x}"),
        (enc_movz_w(5, 0), "mov w5, #0"),
        (enc_mov_w(21, 5), "mov w21, w5"),
        (enc_b(stub_afbox1 + 0x2C, 0x0313F1A4), "b #0x313f1a4"),
    ], "stub_afbox1")
    add_sec5_insn(0x0313F1A0, "mov w21, w5", enc_b(0x0313F1A0, stub_afbox1), f"b #{stub_afbox1:#x}", "afbox1_hook")

    orig_ubfiz_x21 = gfx.unpack("<I", af_hook)[0]
    assert disasm_one(af_hook, orig_ubfiz_x21) == "ubfiz x21, x21, #4, #0x20"
    stub_afbox2 = pre_pc
    af2_done = stub_afbox2 + 10 * 4
    pre_pc = emit_cave_insns(stub_afbox2, [
        (enc_cmp_w_imm(21, 1), "cmp w21, #1"),
        (enc_bcond(stub_afbox2 + 0x04, af2_done, 1), f"b.ne #{af2_done:#x}"),
        (enc_adrp(stub_afbox2 + 0x08, 2, 0x0297C000), "adrp x2, #0x297c000"),
        (enc_ldr_w_uimm(6, 2, 0x28), "ldr w6, [x2, #0x28]"),
        (enc_cmp_w_imm(6, 0x2D), "cmp w6, #0x2d"),
        (enc_bcond(stub_afbox2 + 0x14, af2_done, 1), f"b.ne #{af2_done:#x}"),
        (enc_ldr_w_uimm(6, 2, 0x13C), "ldr w6, [x2, #0x13c]"),
        (enc_cmp_w_imm(6, 15), "cmp w6, #0xf"),
        (enc_bcond(stub_afbox2 + 0x20, af2_done, 1), f"b.ne #{af2_done:#x}"),
        (enc_movz_w(21, 0), "mov w21, #0"),
        (orig_ubfiz_x21, "ubfiz x21, x21, #4, #0x20"),
        (enc_b(stub_afbox2 + 0x2C, af_hook + 4), f"b #{af_hook + 4:#x}"),
    ], "stub_afbox2")
    add_sec4_insn(af_hook, "ubfiz x21, x21, #4, #0x20", enc_b(af_hook, stub_afbox2), f"b #{stub_afbox2:#x}", "afbox2_hook")
    assert pre_pc <= TRAMPOLINE_ADDR

    # =========================================================================
    # B. Section 5 Hardware Tables (24P-29.97P on CCD 348 + 48P on CCD 347)
    # =========================================================================
    # B1. Timing Row 113 (23.98..29.97P) + Timing Row 137 (48P) — both inherit row 79 HTS=494/496 AUX clocks.
    for base, tname in ((TROW_AUX0, "trow_aux0"), (TROW_AUX1, "trow_aux1"), (TROW_AUX2, "trow_aux2")):
        v79 = gfx.unpack("<I", base + 79 * 4)[0]
        v113 = gfx.unpack("<I", base + 113 * 4)[0]
        v137 = gfx.unpack("<I", base + TARGET_TROW_48P * 4)[0]
        assert v137 == 0, f"Unexpected non-zero {tname}[{TARGET_TROW_48P}]: {v137:#x}"
        add_sec5_u32(base + 113 * 4, v113, v79, f"{tname}[113]<-row79")
        add_sec5_u32(base + TARGET_TROW_48P * 4, v137, v79, f"{tname}[137]<-row79")

    # Rate bank rows [113] (23.98..29.97P) and [137] (48.00P or 47.95P)
    rb24 = ref24.rate_bank
    rb48 = ref48.rate_bank_4795 if is_4795 else ref48.rate_bank_4800
    for base, rname in ((RATE_BANK_0, "rate_bank0"), (RATE_BANK_1, "rate_bank1")):
        row113 = base + 113 * 32
        stock113 = gfx.unpack("<8I", row113)
        assert stock113 == (65500, 2022, 510, 512, 65500, 69820, 0, 14323)
        for idx in range(8):
            if stock113[idx] != rb24[idx]:
                add_sec5_u32(row113 + idx * 4, stock113[idx], rb24[idx], f"{rname}[113][{idx}]")
        row137 = base + TARGET_TROW_48P * 32
        stock137 = gfx.unpack("<8I", row137)
        assert stock137 == (0,) * 8, f"Unexpected non-zero {rname}[137]: {stock137}"
        for idx in range(8):
            add_sec5_u32(row137 + idx * 4, 0, rb48[idx], f"{rname}[137][{idx}]")

    # CCD_TIMING_ROWS[113] (24P..29.97P) & [137] (48P)
    t113_old = gfx.unpack("<14I", CCD_TIMING_ROWS + 113 * 0x38)
    assert t113_old == (13120, 1, 1, 1, 720949, 7840, 10, 101922, 0, 0, 1, 514, 32, 1)
    t113_new = (TARGET_SPI_BANK * 410, 2, 3, 3, 1048634, 7376, 16, 101922, 0, 0, 1, 514, 15, 1)
    for idx in range(14):
        if t113_old[idx] != t113_new[idx]:
            add_sec5_u32(CCD_TIMING_ROWS + 113 * 0x38 + idx * 4, t113_old[idx], t113_new[idx], f"trow113[+{idx*4:#x}]")

    t137_old = gfx.unpack("<14I", CCD_TIMING_ROWS + TARGET_TROW_48P * 0x38)
    assert t137_old == (19680, 2, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    t137_new = (TARGET_SPI_BANK_48P * SPI_WORDS, 2, 3, 3, 1048600, 3920, 16, 101922, 0, 0, 1, 514, 15, 1)
    for idx in range(14):
        if t137_old[idx] != t137_new[idx]:
            add_sec5_u32(
                CCD_TIMING_ROWS + TARGET_TROW_48P * 0x38 + idx * 4,
                t137_old[idx],
                t137_new[idx],
                f"trow137[+{idx*4:#x}]",
            )

    # B2. SPI[46] (via sec5 u16 stream), PROF[60] <- ET_PROF[26], PROF[61] <- ET_PROF[27]
    # Note: SPI[45] is synthesized at boot by `spi48p_helper` (copy SPI[46] + apply 9 u16 diffs).
    patch_sec5_bytes(SPI_BANKS_BASE + TARGET_SPI_BANK * 410 * 4, ref24.spi, "spi46<-et15")
    patch_sec5_bytes(PROF_T1A + TARGET_PROF * 0x20, ref24.t1a, "prof60.t1a<-et26")
    patch_sec5_bytes(PROF_T1B + TARGET_PROF * 0x20, ref24.t1b, "prof60.t1b<-et26")
    patch_sec5_bytes(PROF_T2 + TARGET_PROF * 0x28, ref24.t2, "prof60.t2<-et26")
    patch_sec5_bytes(PROF_T3 + TARGET_PROF * 0x16, ref24.t3, "prof60.t3<-et26")
    patch_sec5_bytes(PROF_T1A + TARGET_PROF_48P * 0x20, ref48.t1a, "prof61.t1a<-et27")
    patch_sec5_bytes(PROF_T1B + TARGET_PROF_48P * 0x20, ref48.t1b, "prof61.t1b<-et27")
    patch_sec5_bytes(PROF_T2 + TARGET_PROF_48P * 0x28, ref48.t2, "prof61.t2<-et27")
    patch_sec5_bytes(PROF_T3 + TARGET_PROF_48P * 0x16, ref48.t3, "prof61.t3<-et27")
    # Combine PROF_AUX_U8[60] (15) & PROF_AUX_U8[61] (15) cleanly via patch_sec5_bytes on adjacent bytes
    patch_sec5_bytes(PROF_AUX_U8 + TARGET_PROF, bytes([15, 15]), "prof60_61.aux_u8<-15")
    assert gfx.unpack("<I", PROF_AUX_U32 + TARGET_PROF * 4)[0] == 0x0E
    add_sec5_u32(PROF_AUX_U32 + TARGET_PROF_48P * 4, 14, AF_NO_PHASE, "prof61.af_no_phase")

    # B3. CCD 348 (23.98..29.97P, PDAF enabled) & CCD 347 (48P, PDAF bit 10 cleared)
    add_sec5_u32(CCD_INDICES + 348 * 8 + 0, 86, 113, "ccd348.timing_row")
    add_sec5_u32(CCD_INDICES + TARGET_CCD_48P * 8 + 0, 86, TARGET_TROW_48P, "ccd347.timing_row")
    add_sec5_u32(CCD_INDICES + TARGET_CCD_48P * 8 + 4, 0x8400, 0x8000, "ccd347.flags_no_pdaf")

    add_sec5_u32(CCD_RECEIVER_MAP + 348 * 24 + 4, 29, TARGET_PROF, "ccd348.rec_profile")
    add_sec5_u32(CCD_RECEIVER_MAP + TARGET_CCD_48P * 24 + 4, 29, TARGET_PROF_48P, "ccd347.rec_profile")
    add_sec5_u32(CCD_RECEIVER_MAP + TARGET_CCD_48P * 24 + 12, 0x05, TARGET_FPS_TIER_48P, "ccd347.fps_tier12")

    # Populate unused fps tier 12 (`CCD_FPS_NUM[12]` / `CCD_FPS_DEN[12]`) identically to ETERNA 55:
    #   48.00P -> (48, 4800), 47.95P -> (47, 4795)
    tier12_num = 47 if is_4795 else 48
    tier12_den = 4795 if is_4795 else 4800
    add_sec5_u32(CCD_FPS_NUM_TBL + TARGET_FPS_TIER_48P * 2, (50 << 16) | 46, (50 << 16) | tier12_num, "ccd_fps_num[12]")
    add_sec5_u32(CCD_FPS_DEN_TBL + TARGET_FPS_TIER_48P * 2, (5000 << 16) | 4600, (5000 << 16) | tier12_den, "ccd_fps_den[12]")

    # Subtype 0x29 (0x32 byte in 0x037ABA60) for BOTH CCD 347 (byte +2) and CCD 348 (byte +3)
    add_sec5_u32(0x037ABA60, 0x38383838, 0x32323838, "ccd347_348.subtype_0x29")

    add_sec5_u32(CCD_SENSOR_MODE_TBL + 348 * 16 + 0, 0x12, 0x0F, "ccd348.sm.f0")
    add_sec5_u32(CCD_SENSOR_MODE_TBL + 348 * 16 + 4, 0x30, 0x2A, "ccd348.sm.mode_code")
    add_sec5_u32(CCD_SENSOR_MODE_TBL + TARGET_CCD_48P * 16 + 0, 0x12, 0x0F, "ccd347.sm.f0")
    add_sec5_u32(CCD_SENSOR_MODE_TBL + TARGET_CCD_48P * 16 + 4, 0x30, 0x2A, "ccd347.sm.mode_code")

    # Pair 54 -> CCD 348 (23.98..29.97P); Pair 55 -> CCD 347 (48P via ek=0x15ee7 -> 0x15ee4)
    add_sec5_u32(MOVIE_CCD_PAIRS + 54 * 8 + 0, 356, 348, "pair54[0]->348")
    add_sec5_u32(MOVIE_CCD_PAIRS + 54 * 8 + 4, 356, 348, "pair54[1]->348")
    add_sec5_u32(MOVIE_CCD_PAIRS + 55 * 8 + 0, 355, TARGET_CCD_48P, "pair55[0]->347")
    add_sec5_u32(MOVIE_CCD_PAIRS + 55 * 8 + 4, 355, TARGET_CCD_48P, "pair55[1]->347")

    # Repurpose dead X-H2S sz=11 bitrate-key row [18] (`0x04234400`) to prevent `0x03227364` while(1) hang
    # when recording `(movie_size=15, ui_fps=5)` -> 4K 50P EEPROM bitrate keys `(36463, 36475)`.
    br18 = BITRATE_KEY_TABLE + 18 * 16
    assert gfx.unpack("<4I", br18) == (11, 1, 36451, 36459)
    add_sec5_u32(br18 + 0x00, 11, 15, "br_key[18].size")
    add_sec5_u32(br18 + 0x04, 1, 5, "br_key[18].fps")
    add_sec5_u32(br18 + 0x08, 36451, 36463, "br_key[18].ek0")
    add_sec5_u32(br18 + 0x0C, 36459, 36475, "br_key[18].ek1")

    # Section 5 HDMI 25P/29.97P aspect widening, RECCONT aspect=1 ladder, ProRes 25P/29.97P branch
    add_sec5_insn(
        HDMI_SEC5_2997P_BRANCH,
        "b.ne #0x2f36ca8",
        enc_bcond(HDMI_SEC5_2997P_BRANCH, 0x02F36CA8, 8),
        "b.hi #0x2f36ca8",
        "hdmi_sec5.2997p_asp",
    )
    add_sec5_insn(
        HDMI_SEC5_25P_BRANCH,
        "b.ne #0x2f36ca8",
        enc_bcond(HDMI_SEC5_25P_BRANCH, 0x02F36CA8, 8),
        "b.hi #0x2f36ca8",
        "hdmi_sec5.25p_asp",
    )
    add_sec5_insn(
        RECCONT_HDMI_PRIO_BRANCH,
        "b.eq #0x316b354",
        enc_bcond(RECCONT_HDMI_PRIO_BRANCH, 0x0316B328, 0),
        "b.eq #0x316b328",
        "reccont.hdmi_prio_asp1",
    )
    add_sec5_insn(
        PRORES_SEC5_FPS_BRANCH,
        "b.ne #0x2d619a4",
        enc_bcond(PRORES_SEC5_FPS_BRANCH, 0x02D62740, 1),
        "b.ne #0x2d62740",
        "prores_sec5.25p_2997p",
    )

    # ISP crop/margin geometry for subtype 0x29 (shared cleanly by both CCD 347 & CCD 348)
    add_sec5_insn(0x0308E360, "cbnz w0, #0x308e45c", enc_nop(), "nop", "d6b0.flag")
    add_sec5_insn(0x0308E37C, "mov w0, #0x880", enc_movz_w(0, 0xB54), "mov w0, #0xb54", "d6b0.r0.h")
    add_sec5_insn(0x0308E390, "mov w0, #-8", enc_movn_w(0, -10), "mov w0, #-0xa", "d6b0.r1.tb")
    add_sec5_insn(0x0308E3A4, "mov w0, #0x870", enc_movz_w(0, 0xB40), "mov w0, #0xb40", "d6b0.r1.h")
    add_sec5_insn(0x0308E3B8, "mov w0, #0x10", enc_movz_w(0, 8), "mov w0, #8", "d6b0.r2.tb")
    add_sec5_insn(0x0308E3CC, "mov w2, #0x8a0", enc_movz_w(2, 0xB64), "mov w2, #0xb64", "d6b0.r2.h")
    add_sec5_insn(0x0308E3E0, "mov w2, #0x2c", enc_movz_w(2, 0x24), "mov w2, #0x24", "d6b0.r3.top")
    add_sec5_insn(0x0308E3E8, "mov w2, #0x16", enc_movz_w(2, 8), "mov w2, #8", "d6b0.r3.bot")
    add_sec5_insn(0x0308E3F8, "mov w3, #0x8c2", enc_movz_w(3, 0xB80), "mov w3, #0xb80", "d6b0.r3.h")
    add_sec5_insn(0x0308E41C, "mov w1, #0x8a6", enc_movz_w(1, 0xB64), "mov w1, #0xb64", "d6b0.r4r5.h")

    add_sec5_insn(0x0308FEF8, "mov w0, #0x10", enc_movz_w(0, 8), "mov w0, #8", "f8fc.tb")
    add_sec5_insn(0x0308FF0C, "mov w0, #0x8a0", enc_movz_w(0, 0xB64), "mov w0, #0xb64", "f8fc.h")

    add_sec5_insn(0x03090AF0, "cbnz w22, #0x3090b48", enc_nop(), "nop", "0318.flag")
    add_sec5_insn(0x03090B00, "mov w1, #0x20", enc_movz_w(1, 0x10), "mov w1, #0x10", "0318.r0.tb")
    add_sec5_insn(0x03090B14, "mov w1, #0x880", enc_movz_w(1, 0xB54), "mov w1, #0xb54", "0318.r0.h")
    add_sec5_insn(0x03090B2C, "str w0, [x19, #0x20]", enc_movz_w(0, 0xC), "mov w0, #0xc", "0318.r1.top_imm")
    add_sec5_insn(0x03090B30, "str w1, [x19, #0x24]", enc_str_w_uimm(0, 19, 0x20), "str w0, [x19, #0x20]", "0318.r1.top")
    add_sec5_insn(0x03090B34, "mov w0, #0xfc0", enc_str_w_uimm(0, 19, 0x24), "str w0, [x19, #0x24]", "0318.r1.bot")
    add_sec5_insn(0x03090B38, "str w0, [x19, #0x28]", enc_movz_w(0, 0xFC0), "mov w0, #0xfc0", "0318.r1.w_imm")
    add_sec5_insn(0x03090B3C, "mov w0, #0x8ae", enc_str_w_uimm(0, 19, 0x28), "str w0, [x19, #0x28]", "0318.r1.w")
    add_sec5_insn(0x03090B40, "str w0, [x19, #0x2c]", enc_movz_w(0, 0xB6C), "mov w0, #0xb6c", "0318.r1.h_imm")
    add_sec5_insn(0x03090B44, "b #0x3090408", enc_str_w_uimm(0, 19, 0x2C), "str w0, [x19, #0x2c]", "0318.r1.h")
    add_sec5_insn(0x03090B48, "mov w0, #0x14", enc_b(0x03090B48, 0x03090408), "b #0x3090408", "0318.epilogue")

    add_sec5_insn(0x03094428, "mov w20, #0", enc_movz_w(20, 0xE), "mov w20, #0xe", "4140.row14")
    add_sec5_insn(0x0309442C, "b #0x30942d0", enc_b(0x0309442C, 0x030941E4), "b #0x30941e4", "4140.ret")

    add_sec5_insn(0x03091D74, "bl #0x308d300", enc_bl(0x03091D74, 0x0308E45C), "bl #0x308e45c", "1d5c.d300")
    add_sec5_insn(0x0308E45C, "str wzr, [x19]", enc_cmp_w_imm(0, 0x29), "cmp w0, #0x29", "d300.cmp")
    add_sec5_insn(0x0308E460, "str wzr, [x19, #4]", enc_movz_w(1, 0x25), "mov w1, #0x25", "d300.mov")
    add_sec5_insn(0x0308E464, "str wzr, [x19, #8]", enc_csel_w(0, 1, 0, 0), "csel w0, w1, w0, eq", "d300.csel")
    add_sec5_insn(0x0308E468, "str wzr, [x19, #0xc]", enc_b(0x0308E468, 0x0308D300), "b #0x308d300", "d300.tail")
    patch_sec5_bytes(0x037AB60C + 0x29, bytes([0x18]), "d3fc[0x29]<-0x25")
    patch_sec5_bytes(0x037ABD68 + 0x29 * 2, struct.pack("<h", 0xB9), "53c8[0x29]<-0x25")
    patch_sec5_bytes(0x037ABDF4 + 0x29, bytes([0x18]), "59d4[0x29]<-0x25")

    # The AF region selector below handles profiles 60 and 61 without
    # overwriting either of the stock AF region descriptors.
    add_sec5_insn(0x03302974, "mov w0, #0x1236", enc_movz_w(0, 0), "mov w0, #0", "prof60.col4_3302974")
    add_sec5_insn(0x03302958, "mov w0, #0xb64", enc_movz_w(0, 0), "mov w0, #0", "prof61.col4_3302958")
    add_sec5_insn(0x03302338, "mov w0, #0xf", enc_movz_w(0, 0xE), "mov w0, #0xe", "prof60.col6_prof1a_to_row14")
    patch_sec5_bytes(GFX_ISP_GEOM_TABLE + 15 * 12, ref24.geometry, "prof60.col6_geom_row15<-et15")

    # =========================================================================
    # C. Main RX Cave Layout `[0x016F5400, 0x016F6000)`
    #    [0x016F5400..0x016F54B4): sec5_tramp (emitted after stubs once table_va is known)
    #    [0x016F54B4..          ): spi48p_helper + spi48p_diffs + all stubs + sec6_tramp
    #    [table_va  .. table_end): dynamic sec5 run table + spi46 u16 stream + 8B null
    # =========================================================================
    SEC5_TRAMP_SIZE = 45 * 4  # 0xB4 bytes
    pc = TRAMPOLINE_ADDR + SEC5_TRAMP_SIZE

    # C1. `spi48p_helper` — copies SPI[46] (0x04299FE0) -> SPI[45] (0x04299978) with `dc cvac`
    #     and applies the 9 compact `(word_idx << 8) | byte_val` u16 diffs for ET_SPI[16].
    spi46_va = SPI_BANKS_BASE + TARGET_SPI_BANK * SPI_BYTES
    spi48p_va = SPI_BANKS_BASE + TARGET_SPI_BANK_48P * SPI_BYTES
    if spi48p_va + SPI_BYTES != spi46_va or spi46_va + SPI_BYTES != SPI_INIT_BASE:
        raise ValueError("Open Gate SPI banks would extend into a different table")

    spi48p_helper = pc
    copy_loop = spi48p_helper + 6 * 4
    diff_loop = spi48p_helper + 13 * 4
    diff_done = spi48p_helper + 21 * 4
    spi48p_diffs_va = spi48p_helper + 22 * 4
    pc = emit_cave_insns(spi48p_helper, [
        (enc_adrp(spi48p_helper + 0x00, 1, spi46_va & ~0xFFF), f"adrp x1, #{spi46_va & ~0xFFF:#x}"),
        (enc_add_x_imm(1, 1, spi46_va & 0xFFF), f"add x1, x1, #{spi46_va & 0xFFF:#x}"),
        (enc_adrp(spi48p_helper + 0x08, 2, spi48p_va & ~0xFFF), f"adrp x2, #{spi48p_va & ~0xFFF:#x}"),
        (enc_add_x_imm(2, 2, spi48p_va & 0xFFF), f"add x2, x2, #{spi48p_va & 0xFFF:#x}"),
        (enc_mov_x(5, 2), "mov x5, x2"),
        (enc_movz_w(3, SPI_WORDS), "mov w3, #0x19a"),
        # copy_loop:
        (0xB8404424, "ldr w4, [x1], #4"),
        (0xB9000044, "str w4, [x2]"),
        (0xD50B7A22, "dc cvac, x2"),
        (enc_add_x_imm(2, 2, 4), "add x2, x2, #4"),
        (enc_subs_w_imm(3, 3, 1), "subs w3, w3, #1"),
        (enc_bcond(copy_loop + 0x14, copy_loop, 1), f"b.ne #{copy_loop:#x}"),
        (enc_adr(spi48p_helper + 0x30, 0, spi48p_diffs_va), f"adr x0, #{spi48p_diffs_va:#x}"),
        # diff_loop:
        (0x78402402, "ldrh w2, [x0], #2"),
        (enc_cbz_w(2, diff_loop + 0x04, diff_done), f"cbz w2, #{diff_done:#x}"),
        (0x53087C44, "lsr w4, w2, #8"),
        (0x12001C42, "and w2, w2, #0xff"),
        (0x8B2448A1, "add x1, x5, w4, uxtw #2"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (enc_b(diff_loop + 0x1C, diff_loop), f"b #{diff_loop:#x}"),
        # diff_done:
        (0xD65F03C0, "ret"),
    ], "spi48p_helper")
    assert pc == spi48p_diffs_va

    spi48p_u16 = [(idx << 8) | val for idx, val in spi48p_diffs] + [0]
    if len(spi48p_u16) % 2:
        spi48p_u16.append(0)
    for idx in range(0, len(spi48p_u16), 2):
        add_sec4(pc, 0, spi48p_u16[idx] | (spi48p_u16[idx + 1] << 16), f"spi48p_diffs[{idx // 2}]")
        pc += 4

    # C2. F10 OB window Y correction (`0x03303790`): CCD 348 -> +414, CCD 347 -> max(0, y - 106)
    for check_pc, expected in (
        (0x03303738, "stp x29, x30, [sp, #-0x60]!"),
        (0x0330374C, "mov w22, w0"),
        (0x03303750, "mov x19, x1"),
        (0x0330378C, "ldr w1, [sp, #0x58]"),
        (0x03303794, "ldr w2, [x19, #8]"),
        (0x03303798, "add w0, w0, w2"),
        (0x0330379C, "cmp w1, w0"),
    ):
        if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
            raise ValueError(f"Unexpected OB window convention at {check_pc:#x}")
    old_receiver = gfx.unpack("<20H", PROF_T2 + 26 * 40)
    og24_receiver = struct.unpack("<20H", ref24.t2)
    og48_receiver = struct.unpack("<20H", ref48.t2)
    if any(og24_receiver[k] - old_receiver[k] != OB_Y_DELTA for k in (3, 7)):
        raise ValueError("Unexpected Open Gate 24P OB receiver origin")
    if any(old_receiver[k] - og48_receiver[k] != OB_Y_DELTA_48P for k in (3, 7)):
        raise ValueError("Unexpected Open Gate 48P OB receiver origin")

    ob_stub = pc
    ob_348 = ob_stub + 8 * 4
    ob_store = ob_stub + 9 * 4
    ob_ret = ob_stub + 10 * 4
    pc = emit_cave_insns(ob_stub, [
        (enc_ldr_w_uimm(0, 19, 4), "ldr w0, [x19, #4]"),
        (enc_cmp_w_imm(22, 348), "cmp w22, #0x15c"),
        (enc_bcond(ob_stub + 0x08, ob_348, 0), f"b.eq #{ob_348:#x}"),
        (enc_cmp_w_imm(22, TARGET_CCD_48P), "cmp w22, #0x15b"),
        (enc_bcond(ob_stub + 0x10, ob_ret, 1), f"b.ne #{ob_ret:#x}"),
        (enc_subs_w_imm(0, 0, OB_Y_DELTA_48P), f"subs w0, w0, #{OB_Y_DELTA_48P:#x}"),
        (enc_csel_w(0, 0, 31, 10), "csel w0, w0, wzr, ge"),
        (enc_b(ob_stub + 0x1C, ob_store), f"b #{ob_store:#x}"),
        (enc_add_w_imm(0, 0, OB_Y_DELTA), f"add w0, w0, #{OB_Y_DELTA:#x}"),
        (enc_str_w_uimm(0, 19, 4), "str w0, [x19, #4]"),
        (0xD65F03C0, "ret"),
    ], "ccd347_348.ob_y")
    add_sec5_insn(OB_Y_LOAD, "ldr w0, [x19, #4]", enc_bl(OB_Y_LOAD, ob_stub), f"bl #{ob_stub:#x}", "ccd347_348.ob_y")

    # C3. F03 GF optical-axis dimensions (`0x0157DBB8+shift`, `0x0157DCFC+shift`) for CCD in {347, 348}
    shift = 8 if version == "2.51" else 0
    getter = 0x0157DBB8 + shift
    radial = 0x0157DCFC + shift
    for check_pc, size, digest in (
        (0x032F9B48, 0x444, ("7279a48749763cb2d3dc524710237567164798efc9a40f1269bce129e00300e0" if shift else
                             "a2f909cc8d9199b65825959f68004759e67098adde0b73bd905361d1263ea72e")),
        (getter, 0x3E0, "06110606fb50bcb33c877c7bd632394b4e6a1c71d1a37cec8dd8fda5439b79f0"),
        (0x0158E1C8 + shift, 0xBC, "9169498f8aebf8919e11edd9805f4354305c5654f4dcd4f6e467ea0a1b134f39"),
    ):
        if hashlib.sha256(gfx.read(check_pc, size)).hexdigest() != digest:
            raise ValueError(f"Unexpected GF dimension path at {check_pc:#x}")

    gf = pc
    direct, check, stock = gf + 0x10, gf + 0x18, gf + 0x64
    prologue = "stp x29, x30, [sp, #-0x40]!"
    pc = emit_cave_insns(gf, [
        (0xF94047E9, "ldr x9, [sp, #0x88]"),
        (0xD1019129, "sub x9, x9, #0x64"),
        (0x910383EA, "add x10, sp, #0xe0"),
        (enc_b(gf + 0x0C, check), f"b #{check:#x}"),
        (enc_mov_x(9, 30), "mov x9, x30"),
        (0x910003EA, "mov x10, sp"),
        (enc_adrp(check, 11, 0x032F9000), "adrp x11, #0x32f9000"),
        (enc_add_x_imm(11, 11, 0xCE4), "add x11, x11, #0xce4"),
        (0xEB0B013F, "cmp x9, x11"),
        (enc_bcond(gf + 0x24, stock, 1), f"b.ne #{stock:#x}"),
        (0xB9409D49, "ldr w9, [x10, #0x9c]"),
        (enc_sub_w_imm(9, 9, TARGET_CCD_48P), "sub w9, w9, #0x15b"),
        (enc_cmp_w_imm(9, 1), "cmp w9, #1"),
        (enc_bcond(gf + 0x34, stock, 8), f"b.hi #{stock:#x}"),
        (enc_adrp(gf + 0x38, 9, 0x02266000), "adrp x9, #0x2266000"),
        (0xF940ED29, "ldr x9, [x9, #0x1d8]"),
        (0xD2A020CA, "mov x10, #0x1060000"),
        (enc_add_x_reg(9, 9, 10), "add x9, x9, x10"),
        (0x39402529, "ldrb w9, [x9, #9]"),
        (enc_cbnz_w(9, gf + 0x4C, stock), f"cbnz w9, #{stock:#x}"),
        (enc_movz_w(0, 11604), "mov w0, #0x2d54"),
        (0x79000040, "strh w0, [x2]"),
        (enc_movz_w(0, 8700), "mov w0, #0x21fc"),
        (0x79000060, "strh w0, [x3]"),
        (0xD65F03C0, "ret"),
        (0xA9BC7BFD, prologue),
        (enc_b(stock + 4, getter + 4), f"b #{getter + 4:#x}"),
    ], "ccd347_348.gf")
    add_sec4_insn(getter, prologue, enc_b(getter, direct), f"b #{direct:#x}", "ccd347_348.gf.frame")
    add_sec4_insn(radial, f"bl #{getter:#x}", enc_bl(radial, gf), f"bl #{gf:#x}", "ccd347_348.gf.radial")

    # C4. F02 ISP optical-center overrides for CCD in {347, 348}
    isp_stub = pc
    select = isp_stub + 20
    for i, (site, off, dest) in enumerate((
        (0x03076970, 0x3A, 0), (0x03076A2C, 0x3E, 4), (0x03076854, 0x2A, 4),
    )):
        entry = isp_stub + i * 8
        ops = [(0x910003E9 | (off << 10), f"add x9, sp, #{off:#x}")]
        if entry + 4 != select:
            ops.append((enc_b(entry + 4, select), f"b #{select:#x}"))
        pc = emit_cave_insns(entry, ops, f"ccd347_348.isp.full[{i}]")
        add_sec5_insn(site, f"ldrh w0, [sp, #{off:#x}]", enc_bl(site, entry), f"bl #{entry:#x}", f"ccd347_348.isp.full[{i}]")
        for j, expected in enumerate((
            "strh w0, [x19]" if not dest else "strh w0, [x19, #4]",
            f"ldrh w0, [sp, #{off + 2:#x}]",
            f"strh w0, [x19, #{dest + 2}]",
        ), 1):
            check_pc = site + 4 * j
            if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
                raise ValueError(f"Unexpected ISP center copy at {check_pc:#x}")

    def ccd_guard_347_348(guard_pc: int, miss: int) -> List[Tuple[int, str]]:
        return [
            (enc_adrp(guard_pc, 10, 0x05873000), "adrp x10, #0x5873000"),
            (enc_ldr_w_uimm(10, 10, 0x938), "ldr w10, [x10, #0x938]"),
            (enc_sub_w_imm(10, 10, TARGET_CCD_48P), "sub w10, w10, #0x15b"),
            (enc_cmp_w_imm(10, 1), "cmp w10, #1"),
            (enc_bcond(guard_pc + 16, miss, 8), f"b.hi #{miss:#x}"),
        ]

    single = emit_cave_insns(select, [
        *ccd_guard_347_348(select, select + 36),
        (enc_movz_w(0, 1943), "mov w0, #0x797"),
        (enc_movz_w(10, 1486), "mov w10, #0x5ce"),
        (0x7900052A, "strh w10, [x9, #2]"),
        (0xD65F03C0, "ret"),
        (0x79400120, "ldrh w0, [x9]"),
        (0xD65F03C0, "ret"),
    ], "ccd347_348.isp.full.select")

    pack = "orr w0, w20, w1, lsl #16"
    pc = emit_cave_insns(single, [
        (0x2A014280, pack),
        *ccd_guard_347_348(single + 4, single + 32),
        (enc_movz_w(0, 1943), "mov w0, #0x797"),
        (enc_movk_w_lsl16(0, 1486), "movk w0, #0x5ce, lsl #16"),
        (0xD65F03C0, "ret"),
    ], "ccd347_348.isp.single")
    for i, site in enumerate((0x03082BC0, 0x03082C44, 0x03082CD4)):
        for j, expected in enumerate(("ldp x19, x20, [sp, #0x10]", "ldp x29, x30, [sp], #0x20", "ret"), 1):
            check_pc = site + 4 * j
            if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
                raise ValueError(f"Unexpected ISP center epilogue at {check_pc:#x}")
        add_sec5_insn(site, pack, enc_bl(site, single), f"bl #{single:#x}", f"ccd347_348.isp.single[{i}]")

    # C5. Imaging DPC mode-code override (`0x03318710`) for CCD in {347, 348}
    for check_pc, expected in (
        (0x03318564, "mov w20, w0"),
        (0x033186FC, "mov w0, w20"),
        (0x03318700, "bl #0x32ec2ac"),
        (0x03318704, "mov x3, x19"),
        (0x03318708, "mov w2, w22"),
        (0x0331870C, "mov w1, w21"),
        (0x03081020, "cmp w0, #0x5e"),
    ):
        if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
            raise ValueError(f"Unexpected imaging DPC call convention at {check_pc:#x}")
    dpc_stub = pc
    dpc_tail = dpc_stub + 6 * 4
    pc = emit_cave_insns(dpc_stub, [
        (enc_sub_w_imm(9, 20, TARGET_CCD_48P), "sub w9, w20, #0x15b"),
        (enc_cmp_w_imm(9, 1), "cmp w9, #1"),
        (enc_bcond(dpc_stub + 0x08, dpc_tail, 8), f"b.hi #{dpc_tail:#x}"),
        (enc_cmp_w_imm(0, 0x2A), "cmp w0, #0x2a"),
        (enc_bcond(dpc_stub + 0x10, dpc_tail, 1), f"b.ne #{dpc_tail:#x}"),
        (enc_movz_w(0, 0x3C), "mov w0, #0x3c"),
        (enc_b(dpc_tail, 0x03081020), "b #0x3081020"),
    ], "ccd347_348.dpc")
    add_sec5_insn(0x03318710, "bl #0x3081020", enc_bl(0x03318710, dpc_stub), f"bl #{dpc_stub:#x}", "ccd347_348.imaging_dpc")

    # C6. Section 6 in-camera playback mini-trampoline (3840x2880 4:3, dynamic FPS from MOV mdhd/stts)
    sec6_tramp_addr = pc
    sec6_tbl_addr = sec6_tramp_addr + 15 * 4
    sec6_pairs = [
        (0x068F6E6C, enc_movz_w(0, 0), "sec6.068f6e6c"),
        (0x069F60DC, (2880 << 16) | 3840, "sec6.069f60dc"),
        (0x069F7118, (2880 << 16) | 3840, "sec6.069f7118"),
    ]
    stock_size = (3184 << 16) | 4776
    for (addr, _, label), expected in zip(sec6_pairs, (enc_movz_w(0, 1), stock_size, stock_size), strict=True):
        if gfx.unpack("<I", addr)[0] != expected:
            raise ValueError(f"Unexpected playback word at {label}")
    pc = emit_cave_insns(
        sec6_tramp_addr,
        build_compact_trampoline_words(sec6_tramp_addr, layout.sec6_loader_target, sec6_tbl_addr, guard_loader=True),
        "sec6_tramp",
    )
    assert pc == sec6_tbl_addr
    add_sec4_insn(
        layout.sec6_hook_addr,
        f"bl #{layout.sec6_loader_target:#x}",
        enc_bl(layout.sec6_hook_addr, sec6_tramp_addr),
        f"bl #{sec6_tramp_addr:#x}",
        "sec6_hook",
    )
    for addr, val, desc in sec6_pairs:
        add_sec4(pc, 0, addr, f"sec6_tbl.addr({desc})")
        add_sec4(pc + 4, 0, val, f"sec6_tbl.val({desc})")
        pc += 8
    sec6_terminator = pc
    assert gfx.unpack("<2I", sec6_terminator) == (0, 0)
    pc += 8  # null terminator (remains zero in cave)

    # C7. PDAF geometry structs + 9 CCD 348-only PDAF stubs (CCD 347 has PDAF bit 10 cleared)
    et_5190_54d0_addr = pc
    for i, val in enumerate(struct.unpack("<4I", ref24.pdaf_5190)):
        add_sec4(pc + i * 4, 0, val, f"et_5190_54d0[{i}]")
    pc += 16
    et_5330_addr = pc
    for i, val in enumerate(struct.unpack("<4I", ref24.pdaf_5330)):
        add_sec4(pc + i * 4, 0, val, f"et_5330[{i}]")
    pc += 16

    s1 = pc
    s1_hit = s1 + 4 * 4
    pc = emit_cave_insns(s1, [
        (enc_cmp_w_imm(21, 348), "cmp w21, #0x15c"),
        (enc_bcond(s1 + 0x04, s1_hit, 0), f"b.eq #{s1_hit:#x}"),
        (enc_add_x_reg(2, 2, 19), "add x2, x2, x19"),
        (enc_b(s1 + 0x0C, 0x03516D28), "b #0x3516d28"),
        (enc_adr(s1_hit + 0x00, 2, et_5190_54d0_addr), f"adr x2, #{et_5190_54d0_addr:#x}"),
        (enc_b(s1_hit + 0x04, 0x03516D28), "b #0x3516d28"),
    ], "pdaf_site1")
    add_sec5_insn(0x03516D24, "add x2, x2, x19", enc_b(0x03516D24, s1), f"b #{s1:#x}", "pdaf.site1")

    s2 = pc
    s2_hit = s2 + 4 * 4
    pc = emit_cave_insns(s2, [
        (enc_mov_x(19, 1), "mov x19, x1"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s2 + 0x08, s2_hit, 0), f"b.eq #{s2_hit:#x}"),
        (enc_b(s2 + 0x0C, 0x03517EDC), "b #0x3517edc"),
        (enc_adr(s2 + 0x10, 0, et_5190_54d0_addr), f"adr x0, #{et_5190_54d0_addr:#x}"),
        (enc_b(s2 + 0x14, 0x03517EF0), "b #0x3517ef0"),
    ], "pdaf_p2")
    add_sec5_insn(0x03517ED8, "mov x19, x1", enc_b(0x03517ED8, s2), f"b #{s2:#x}", "pdaf.p2")

    s3 = pc
    s3_miss = s3 + 4 * 4
    pc = emit_cave_insns(s3, [
        (enc_cmp_w_imm(21, 348), "cmp w21, #0x15c"),
        (enc_bcond(s3 + 0x04, s3_miss, 1), f"b.ne #{s3_miss:#x}"),
        (enc_adr(s3 + 0x08, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s3 + 0x14, 0x0350DC9C), "b #0x350dc9c"),
    ], "pdaf_p3")
    add_sec5_insn(0x0350DC98, "add x2, x0, x1", enc_b(0x0350DC98, s3), f"b #{s3:#x}", "pdaf.p3")

    s4 = pc
    s4_miss = s4 + 4 * 4
    pc = emit_cave_insns(s4, [
        (enc_cmp_w_imm(25, 348), "cmp w25, #0x15c"),
        (enc_bcond(s4 + 0x04, s4_miss, 1), f"b.ne #{s4_miss:#x}"),
        (enc_adr(s4 + 0x08, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(3, 0), "mov x3, #0"),
        (enc_add_x_reg(2, 3, 1), "add x2, x3, x1"),
        (enc_b(s4 + 0x14, 0x03511874), "b #0x3511874"),
    ], "pdaf_p4")
    add_sec5_insn(0x03511870, "add x2, x3, x1", enc_b(0x03511870, s4), f"b #{s4:#x}", "pdaf.p4")

    s5 = pc
    s5_miss = s5 + 4 * 4
    pc = emit_cave_insns(s5, [
        (enc_cmp_w_imm(25, 348), "cmp w25, #0x15c"),
        (enc_bcond(s5 + 0x04, s5_miss, 1), f"b.ne #{s5_miss:#x}"),
        (enc_adr(s5 + 0x08, 2, et_5190_54d0_addr), f"adr x2, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(3, 0, 2), "add x3, x0, x2"),
        (enc_b(s5 + 0x14, 0x03511944), "b #0x3511944"),
    ], "pdaf_p5")
    add_sec5_insn(0x03511940, "add x3, x0, x2", enc_b(0x03511940, s5), f"b #{s5:#x}", "pdaf.p5")

    s6 = pc
    s6_miss = s6 + 5 * 4
    pc = emit_cave_insns(s6, [
        (enc_ldr_w_uimm(4, 21, 0x40), "ldr w4, [x21, #0x40]"),
        (enc_cmp_w_imm(4, 348), "cmp w4, #0x15c"),
        (enc_bcond(s6 + 0x08, s6_miss, 1), f"b.ne #{s6_miss:#x}"),
        (enc_adr(s6 + 0x0C, 1, et_5190_54d0_addr), f"adr x1, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s6 + 0x18, 0x03512450), "b #0x3512450"),
    ], "pdaf_p6")
    add_sec5_insn(0x0351244C, "add x2, x0, x1", enc_b(0x0351244C, s6), f"b #{s6:#x}", "pdaf.p6")

    s7 = pc
    s7_miss = s7 + 5 * 4
    pc = emit_cave_insns(s7, [
        (enc_ldr_w_uimm(4, 21, 0x40), "ldr w4, [x21, #0x40]"),
        (enc_cmp_w_imm(4, 348), "cmp w4, #0x15c"),
        (enc_bcond(s7 + 0x08, s7_miss, 1), f"b.ne #{s7_miss:#x}"),
        (enc_adr(s7 + 0x0C, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s7 + 0x18, 0x03512488), "b #0x3512488"),
    ], "pdaf_p7")
    add_sec5_insn(0x03512484, "add x2, x0, x1", enc_b(0x03512484, s7), f"b #{s7:#x}", "pdaf.p7")

    s8 = pc
    s8_miss = s8 + 5 * 4
    pc = emit_cave_insns(s8, [
        (enc_ldr_w_uimm(2, 21, 0x40), "ldr w2, [x21, #0x40]"),
        (enc_cmp_w_imm(2, 348), "cmp w2, #0x15c"),
        (enc_bcond(s8 + 0x08, s8_miss, 1), f"b.ne #{s8_miss:#x}"),
        (enc_adr(s8 + 0x0C, 0, et_5330_addr), f"adr x0, #{et_5330_addr:#x}"),
        (enc_movz_x(1, 0), "mov x1, #0"),
        (enc_add_x_reg(2, 1, 0), "add x2, x1, x0"),
        (enc_b(s8 + 0x18, 0x03514934), "b #0x3514934"),
    ], "pdaf_p8")
    add_sec5_insn(0x03514930, "add x2, x1, x0", enc_b(0x03514930, s8), f"b #{s8:#x}", "pdaf.p8")

    s9 = pc
    s9_miss = s9 + 5 * 4
    pc = emit_cave_insns(s9, [
        (enc_ldr_w_uimm(2, 28, 0x14), "ldr w2, [x28, #0x14]"),
        (enc_cmp_w_imm(2, 348), "cmp w2, #0x15c"),
        (enc_bcond(s9 + 0x08, s9_miss, 1), f"b.ne #{s9_miss:#x}"),
        (enc_adr(s9 + 0x0C, 1, et_5190_54d0_addr), f"adr x1, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s9 + 0x18, 0x0352A8E4), "b #0x352a8e4"),
    ], "pdaf_p9")
    add_sec5_insn(0x0352A8E0, "add x2, x0, x1", enc_b(0x0352A8E0, s9), f"b #{s9:#x}", "pdaf.p9")

    # C8. Profile {60, 61} / CCD {347, 348} AF & geometry stubs
    s_c2 = pc
    s_c2_hit = s_c2 + 5 * 4
    pc = emit_cave_insns(s_c2, [
        (enc_sub_w_imm(1, 0, TARGET_PROF), "sub w1, w0, #0x3c"),
        (enc_cmp_w_imm(1, 1), "cmp w1, #1"),
        (enc_bcond(s_c2 + 0x08, s_c2_hit, 9), f"b.ls #{s_c2_hit:#x}"),
        (enc_sub_w_imm(0, 0, 0x16), "sub w0, w0, #0x16"),
        (enc_b(s_c2 + 0x10, 0x0333B7F4), "b #0x333b7f4"),
        (enc_movz_w(0, 1), "mov w0, #1"),
        (enc_b(s_c2_hit + 0x04, 0x0333B7FC), "b #0x333b7fc"),
    ], "prof60_61_col2_is_movie_af")
    add_sec5_insn(0x0333B7F0, "sub w0, w0, #0x16", enc_b(0x0333B7F0, s_c2), f"b #{s_c2:#x}", "prof60_61.col2")

    s_c3 = pc
    s_c3_hit = s_c3 + 5 * 4
    pc = emit_cave_insns(s_c3, [
        (enc_sub_w_imm(0, 2, TARGET_PROF), "sub w0, w2, #0x3c"),
        (enc_cmp_w_imm(0, 1), "cmp w0, #1"),
        (enc_bcond(s_c3 + 0x08, s_c3_hit, 9), f"b.ls #{s_c3_hit:#x}"),
        (enc_sub_w_imm(2, 2, 0x21), "sub w2, w2, #0x21"),
        (enc_b(s_c3 + 0x10, 0x0333B7CC), "b #0x333b7cc"),
        (enc_movz_w(0, 0xFC0), "mov w0, #0xfc0"),
        (enc_b(s_c3_hit + 0x04, 0x0333B7B0), "b #0x333b7b0"),
    ], "prof60_61_col3_333b764")
    add_sec5_insn(0x0333B7C8, "sub w2, w2, #0x21", enc_b(0x0333B7C8, s_c3), f"b #{s_c3:#x}", "prof60_61.col3")

    # Only the four slow rates have the 485-row phase readout. For 347
    # let the stock selector return 25 and take its default calibration.
    s_c5 = pc
    pc = emit_cave_insns(s_c5, [
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_c5 + 0x04, s_c5 + 0x10, 0), f"b.eq #{s_c5 + 0x10:#x}"),
        (enc_bl(s_c5 + 0x08, 0x03339828), "bl #0x3339828"),
        (enc_b(s_c5 + 0x0C, 0x0352A5DC), "b #0x352a5dc"),
        (enc_b(s_c5 + 0x10, 0x0352A6A4), "b #0x352a6a4"),
    ], "ccd348_col5_52a5c4")
    add_sec5_insn(0x0352A5D8, "bl #0x3339828", enc_b(0x0352A5D8, s_c5), f"b #{s_c5:#x}", "ccd348.col5")

    # Stock subtracts 58, then clamps indices >=14 to the movie default
    # (row 0). Keep the clamp, also map 60/61 to 0 instead of rows 2/3
    # for CCD 413/415. Preserve the stock flags and all scratch registers.
    region = pc
    pc = emit_cave_insns(region, [
        (enc_cmp_w_imm(0, 2), "cmp w0, #2"),
        (enc_ccmp_w_imm(0, 3, 4, 1), "ccmp w0, #3, #4, ne"),
        (enc_csel_w(0, 31, 0, 0), "csel w0, wzr, w0, eq"),
        (enc_cmp_w_imm(0, 14), "cmp w0, #0xe"),
        (enc_b(region + 0x10, 0x0333A584), "b #0x333a584"),
    ], "og_movie_af_region")
    add_sec5_insn(0x0333A580, "cmp w0, #0xe", enc_b(0x0333A580, region), f"b #{region:#x}", "og.af_region")

    s_c6 = pc
    s_c6_hit = s_c6 + 5 * 4
    pc = emit_cave_insns(s_c6, [
        (enc_sub_w_imm(0, 19, TARGET_PROF), "sub w0, w19, #0x3c"),
        (enc_cmp_w_imm(0, 1), "cmp w0, #1"),
        (enc_bcond(s_c6 + 0x08, s_c6_hit, 9), f"b.ls #{s_c6_hit:#x}"),
        (enc_cmp_w_imm(19, 0x22), "cmp w19, #0x22"),
        (enc_b(s_c6 + 0x10, 0x0330231C), "b #0x330231c"),
        (enc_movz_w(0, 0xF), "mov w0, #0xf"),
        (enc_b(s_c6_hit + 0x04, 0x0330212C), "b #0x330212c"),
    ], "prof60_61_col6_3302098")
    add_sec5_insn(0x03302318, "cmp w19, #0x22", enc_b(0x03302318, s_c6), f"b #{s_c6:#x}", "prof60_61.col6")

    # C9. Movie + S1/AF-ON FOV Crop Fix for CCD in {347, 348} and ui_fps in {1..5}
    s_fov = pc
    s_fov_hit = s_fov + 18 * 4
    s_fov_orig = s_fov + 19 * 4
    pc = emit_cave_insns(s_fov, [
        (enc_cmp_w_imm(19, 0x13), "cmp w19, #0x13"),
        (enc_bcond(s_fov + 0x04, s_fov_orig, 1), f"b.ne #{s_fov_orig:#x}"),
        (enc_adrp(s_fov + 0x08, 0, 0x05873000), "adrp x0, #0x5873000"),
        (enc_ldr_w_uimm(0, 0, 0x938), "ldr w0, [x0, #0x938]"),
        (enc_sub_w_imm(0, 0, TARGET_CCD_48P), "sub w0, w0, #0x15b"),
        (enc_cmp_w_imm(0, 1), "cmp w0, #1"),
        (enc_bcond(s_fov + 0x18, s_fov_hit, 9), f"b.ls #{s_fov_hit:#x}"),
        (enc_adrp(s_fov + 0x1C, 0, 0x0297C000), "adrp x0, #0x297c000"),
        (enc_ldr_w_uimm(1, 0, 0x28), "ldr w1, [x0, #0x28]"),
        (enc_cmp_w_imm(1, 0x2D), "cmp w1, #0x2d"),
        (enc_ldr_w_uimm(1, 0, 0x13C), "ldr w1, [x0, #0x13c]"),
        (enc_ccmp_w_imm(1, 15, 0, 0), "ccmp w1, #0xf, #0, eq"),
        (enc_ldr_w_uimm(1, 0, 0x144), "ldr w1, [x0, #0x144]"),
        (enc_ccmp_w_imm(1, 1, 0, 0), "ccmp w1, #1, #0, eq"),
        (enc_ldr_w_uimm(1, 0, 0x690), "ldr w1, [x0, #0x690]"),
        (enc_sub_w_imm(1, 1, 1), "sub w1, w1, #1"),
        (enc_ccmp_w_imm(1, 4, 2, 0), "ccmp w1, #4, #2, eq"),
        (enc_bcond(s_fov + 0x44, s_fov_orig, 8), f"b.hi #{s_fov_orig:#x}"),
        (enc_b(s_fov_hit, 0x03302C34), "b #0x3302c34"),
        (enc_cmp_w_imm(19, 0x13), "cmp w19, #0x13"),
        (enc_b(s_fov_orig + 4, 0x03302C28), "b #0x3302c28"),
    ], "og48_fov_3302bd8")
    add_sec5_insn(0x03302C24, "cmp w19, #0x13", enc_b(0x03302C24, s_fov), f"b #{s_fov:#x}", "og48_fov_3302c24")

    # C10. CCD-pair router (`0x0340A4A8`):
    #      ek in {0x15ee3..0x15ee6} (23.98..29.97P) -> 0x15ee3 (Pair 54 -> CCD 348)
    #      ek == 0x15ee7 (50P slot = 48P)           -> 0x15ee4 (Pair 55 -> CCD 347)
    for check_pc, expected in (
        (CCD_PAIR_KEY_LOAD + 0x00, "ldr w3, [x2, #0xc]"),
        (CCD_PAIR_KEY_LOAD + 0x04, "mov x1, #0"),
        (CCD_PAIR_KEY_LOAD + 0x08, "bfxil x1, x3, #0, #0x20"),
    ):
        if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
            raise ValueError(f"Unexpected CCD pair key load at {check_pc:#x}")
    s_ccd = pc
    chk_48p = s_ccd + 8 * 4
    pc = emit_cave_insns(s_ccd, [
        (enc_ldr_w_uimm(3, 2, 0x0C), "ldr w3, [x2, #0xc]"),
        (enc_sub_w_imm_lsl12(1, 3, 0x15), "sub w1, w3, #0x15, lsl #12"),
        (enc_sub_w_imm(1, 1, 0xEE4), "sub w1, w1, #0xee4"),
        (enc_cmp_w_imm(1, 2), "cmp w1, #2"),
        (enc_bcond(s_ccd + 0x10, chk_48p, 8), f"b.hi #{chk_48p:#x}"),
        (enc_movz_w(3, 0x5EE3), "mov w3, #0x5ee3"),
        (enc_movk_w_lsl16(3, 1), "movk w3, #1, lsl #16"),
        (enc_b(s_ccd + 0x1C, CCD_PAIR_KEY_LOAD + 4), f"b #{CCD_PAIR_KEY_LOAD + 4:#x}"),
        (enc_cmp_w_imm(1, 3), "cmp w1, #3"),
        (enc_sub_w_imm(4, 3, 3), "sub w4, w3, #3"),
        (enc_csel_w(3, 4, 3, 0), "csel w3, w4, w3, eq"),
        (enc_b(chk_48p + 0x0C, CCD_PAIR_KEY_LOAD + 4), f"b #{CCD_PAIR_KEY_LOAD + 4:#x}"),
    ], "og48_ccd_pair_340a4a8")
    add_sec5_insn(
        CCD_PAIR_KEY_LOAD,
        "ldr w3, [x2, #0xc]",
        enc_b(CCD_PAIR_KEY_LOAD, s_ccd),
        f"b #{s_ccd:#x}",
        "og48_ccd_pair_340a4a8",
    )

    # C11. Dynamic CCD 348 fps_tier override (CCD 347 statically uses tier 12 in CCD_RECEIVER_MAP!)
    for check_pc, expected in (
        (CCD_FPS_NUM_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_NUM_FN + 0x18, "cmp w0, #0x1a"),
        (CCD_FPS_DEN_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_DEN_FN + 0x18, "cmp w0, #0x1a"),
        (CCD_FPS_TIER_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_TIER_FN + 0x18, "ret"),
    ):
        if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
            raise ValueError(f"Unexpected fps_tier getter at {check_pc:#x}")
    s_fps_num = pc
    s_fps_den = s_fps_num + 0x14
    s_fps_tier = s_fps_num + 0x28
    og_tier = s_fps_num + 0x34
    chk_4 = s_fps_num + 0x4C
    disp = s_fps_num + 0x58
    to_num = s_fps_num + 0x68
    to_den = s_fps_num + 0x6C
    miss_tier = s_fps_num + 0x70
    pc = emit_cave_insns(s_fps_num, [
        (enc_movz_w(2, 0), "mov w2, #0"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_fps_num + 0x08, og_tier, 0), f"b.eq #{og_tier:#x}"),
        (enc_mov_w(0, 0), "mov w0, w0"),
        (enc_b(s_fps_num + 0x10, CCD_FPS_NUM_FN + 4), f"b #{CCD_FPS_NUM_FN + 4:#x}"),
        (enc_movz_w(2, 1), "mov w2, #1"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_fps_den + 0x08, og_tier, 0), f"b.eq #{og_tier:#x}"),
        (enc_mov_w(0, 0), "mov w0, w0"),
        (enc_b(s_fps_den + 0x10, CCD_FPS_DEN_FN + 4), f"b #{CCD_FPS_DEN_FN + 4:#x}"),
        (enc_movz_w(2, 2), "mov w2, #2"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_fps_tier + 0x08, miss_tier, 1), f"b.ne #{miss_tier:#x}"),
        (enc_adrp(og_tier + 0x00, 1, 0x0297C000), "adrp x1, #0x297c000"),
        (enc_ldr_w_uimm(1, 1, 0x690), "ldr w1, [x1, #0x690]"),
        (enc_movz_w(0, 5), "mov w0, #5"),
        (enc_cmp_w_imm(1, 3), "cmp w1, #3"),
        (enc_bcond(og_tier + 0x10, chk_4, 1), f"b.ne #{chk_4:#x}"),
        (enc_movz_w(0, 6), "mov w0, #6"),
        (enc_cmp_w_imm(1, 4), "cmp w1, #4"),
        (enc_bcond(chk_4 + 0x04, disp, 1), f"b.ne #{disp:#x}"),
        (enc_movz_w(0, 8), "mov w0, #8"),
        (enc_cbz_w(2, disp, to_num), f"cbz w2, #{to_num:#x}"),
        (enc_cmp_w_imm(2, 1), "cmp w2, #1"),
        (enc_bcond(disp + 0x08, to_den, 0), f"b.eq #{to_den:#x}"),
        (0xD65F03C0, "ret"),
        (enc_b(to_num, CCD_FPS_NUM_FN + 0x18), f"b #{CCD_FPS_NUM_FN + 0x18:#x}"),
        (enc_b(to_den, CCD_FPS_DEN_FN + 0x18), f"b #{CCD_FPS_DEN_FN + 0x18:#x}"),
        (enc_mov_w(0, 0), "mov w0, w0"),
        (enc_b(miss_tier + 0x04, CCD_FPS_TIER_FN + 4), f"b #{CCD_FPS_TIER_FN + 4:#x}"),
    ], "og_ccd348_fps_tier")
    add_sec5_insn(CCD_FPS_NUM_FN, "mov w0, w0", enc_b(CCD_FPS_NUM_FN, s_fps_num), f"b #{s_fps_num:#x}", "ccd348.fps_num")
    add_sec5_insn(CCD_FPS_DEN_FN, "mov w0, w0", enc_b(CCD_FPS_DEN_FN, s_fps_den), f"b #{s_fps_den:#x}", "ccd348.fps_den")
    add_sec5_insn(CCD_FPS_TIER_FN, "mov w0, w0", enc_b(CCD_FPS_TIER_FN, s_fps_tier), f"b #{s_fps_tier:#x}", "ccd348.fps_tier")

    # C12. Shared `check_og48` leaf helper: sets EQ iff mode==0x2D && size==15 && asp==1 && ui_fps==5.
    #      Clobbers ONLY x9, x10 and NZCV; preserves x0..x8, x11..x30, sp.
    check_og48 = pc
    pc = emit_cave_insns(check_og48, [
        (enc_adrp(check_og48 + 0x00, 9, 0x0297C000), "adrp x9, #0x297c000"),
        (enc_ldr_w_uimm(10, 9, 0x28), "ldr w10, [x9, #0x28]"),
        (enc_cmp_w_imm(10, 0x2D), "cmp w10, #0x2d"),
        (enc_ldr_w_uimm(10, 9, 0x13C), "ldr w10, [x9, #0x13c]"),
        (enc_ccmp_w_imm(10, 15, 0, 0), "ccmp w10, #0xf, #0, eq"),
        (enc_ldr_w_uimm(10, 9, 0x144), "ldr w10, [x9, #0x144]"),
        (enc_ccmp_w_imm(10, 1, 0, 0), "ccmp w10, #1, #0, eq"),
        (enc_ldr_w_uimm(10, 9, 0x690), "ldr w10, [x9, #0x690]"),
        (enc_ccmp_w_imm(10, 5, 0, 0), "ccmp w10, #5, #0, eq"),
        (0xD65F03C0, "ret"),
    ], "check_og48")

    # C13. TG FPS rational getter (`0x03418C64`, single caller `0x034B3558`):
    #      stores `(den, num)` = `(1000, 48000)` or `(1001, 48000)` to `[x1]` / `[x1, #4]` on OG48.
    # A caller may compare current and candidate rates while the UI stays on
    # 50P. Read the same unmodified movie row key as C10, even mid-transition.
    # Mirror the stock unsigned W0 * 76 table lookup and verify its layout.
    for check_pc, expected in (
        (0x0340A484, "adrp x2, #0x396a000"),
        (0x0340A488, "add x2, x2, #0xe18"),
        (0x0340A48C, "mov x4, #0x4c"),
        (0x0340A490, "madd x2, x19, x4, x2"),
    ):
        if disasm_one(check_pc, gfx.unpack("<I", check_pc)[0]) != expected:
            raise ValueError(f"Unexpected movie row layout at {check_pc:#x}")
    tg_den = 1001 if is_4795 else 1000
    tg_orig_word = gfx.unpack("<I", TG_FPS_FN)[0]
    assert disasm_one(TG_FPS_FN, tg_orig_word) == "stp x29, x30, [sp, #-0x30]!"
    s_tg_fps = pc
    s_tg_miss = s_tg_fps + 11 * 4
    pc = emit_cave_insns(s_tg_fps, [
        (enc_adrp(s_tg_fps, 9, 0x0396A000), "adrp x9, #0x396a000"),
        (enc_movz_w(10, 76), "mov w10, #0x4c"),
        (0x9BAA2409, "umaddl x9, w0, w10, x9"),
        (enc_ldr_w_uimm(9, 9, 0xE18 + 0xC), "ldr w9, [x9, #0xe24]"),
        (enc_sub_w_imm_lsl12(9, 9, 0x15), "sub w9, w9, #0x15, lsl #12"),
        (enc_cmp_w_imm(9, 0xEE7), "cmp w9, #0xee7"),
        (enc_bcond(s_tg_fps + 0x18, s_tg_miss, 1), f"b.ne #{s_tg_miss:#x}"),
        (enc_movz_w(9, tg_den), f"mov w9, #{tg_den:#x}"),
        (enc_movz_w(10, 48000), "mov w10, #0xbb80"),
        (0x29002829, "stp w9, w10, [x1]"),
        (0xD65F03C0, "ret"),
        (tg_orig_word, "stp x29, x30, [sp, #-0x30]!"),
        (enc_b(s_tg_miss + 4, TG_FPS_FN + 4), f"b #{TG_FPS_FN + 4:#x}"),
    ], "og48_tg_fps")
    add_sec5_insn(TG_FPS_FN, "stp x29, x30, [sp, #-0x30]!", enc_b(TG_FPS_FN, s_tg_fps), f"b #{s_tg_fps:#x}", "og48.tg_fps")

    # C14. Compact shared Master FPS dispatcher (`0x03226EEC..0x0322707C`):
    #      All 6 getters sit at exact 0x50-byte steps from 0x03226EEC, start with `mov w2, w0`,
    #      and only override when `w0 == 5` AND `check_og48` hits.
    #      Note: `0x03226F3C` & `0x03226F8C` read identical columns across all 6 rows of `0x04234148`.
    master_fps_specs: List[Tuple[str, List[int], int, int]] = [
        ("m_x100", [MASTER_FPS_X100_FN], 4795 if is_4795 else 4800, 0x00),
        ("m_num", [MASTER_FPS_NUM1_FN, MASTER_FPS_NUM2_FN], 48000, 0x50),
        ("m_int", [MASTER_FPS_INT_FN], 48, 0x140),
    ]
    if is_4795:
        master_fps_specs.extend([
            ("m_den", [MASTER_FPS_DEN_FN], 1001, 0xF0),
            ("m_aud", [MASTER_AUDIO_RATE_FN], 48048, 0x190),
        ])
    # Keep room for the fractional preset's 16-byte extension jump. The
    # final case falls through and every miss already knows its page offset.
    m_common = pc + len(master_fps_specs) * 12 - 4
    for label, sites, val, off in master_fps_specs:
        entry = pc
        resume_offset = 0xEF0 + off
        insns = [
            (enc_movz_w(12, val), f"mov w12, #{val:#x}"),
            (enc_movz_w(13, resume_offset), f"mov w13, #{resume_offset:#x}"),
        ]
        if entry + 8 != m_common:
            insns.append((enc_b(entry + 8, m_common), f"b #{m_common:#x}"))
        pc = emit_cave_insns(entry, insns, f"og48_{label}")
        for site in sites:
            add_sec5_insn(site, "mov w2, w0", enc_b(site, entry), f"b #{entry:#x}", f"og48.{label}@{site:#x}")
    assert pc == m_common
    m_miss = m_common + 8 * 4
    pc = emit_cave_insns(m_common, [
        (enc_cmp_w_imm(0, 5), "cmp w0, #5"),
        (enc_bcond(m_common + 0x04, m_miss, 1), f"b.ne #{m_miss:#x}"),
        (enc_mov_x(11, 30), "mov x11, x30"),
        (enc_bl(m_common + 0x0C, check_og48), f"bl #{check_og48:#x}"),
        (enc_mov_x(30, 11), "mov x30, x11"),
        (enc_bcond(m_common + 0x14, m_miss, 1), f"b.ne #{m_miss:#x}"),
        (enc_mov_w(0, 12), "mov w0, w12"),
        (0xD65F03C0, "ret"),
        # m_miss:
        (enc_mov_w(2, 0), "mov w2, w0"),
        (enc_adrp(m_miss + 0x04, 9, 0x03226000), "adrp x9, #0x3226000"),
        (enc_add_x_reg(9, 9, 13), "add x9, x9, x13"),
        (enc_br(9), "br x9"),
    ], "og48_m_common")

    # C15. HEVC / Audio integer FPS getter (`0x03221D18`, 35 callers): 50 -> 48 on OG48
    s_hevc_fps = pc
    s_hevc_miss = s_hevc_fps + 8 * 4
    pc = emit_cave_insns(s_hevc_fps, [
        (enc_cmp_w_imm(0, 5), "cmp w0, #5"),
        (enc_bcond(s_hevc_fps + 0x04, s_hevc_miss, 1), f"b.ne #{s_hevc_miss:#x}"),
        (enc_mov_x(11, 30), "mov x11, x30"),
        (enc_bl(s_hevc_fps + 0x0C, check_og48), f"bl #{check_og48:#x}"),
        (enc_mov_x(30, 11), "mov x30, x11"),
        (enc_bcond(s_hevc_fps + 0x14, s_hevc_miss, 1), f"b.ne #{s_hevc_miss:#x}"),
        (enc_movz_w(0, 48), "mov w0, #0x30"),
        (0xD65F03C0, "ret"),
        (enc_mov_w(1, 0), "mov w1, w0"),
        (enc_b(s_hevc_miss + 4, HEVC_FPS_INT_FN + 4), f"b #{HEVC_FPS_INT_FN + 4:#x}"),
    ], "og48_hevc_fps")
    add_sec5_insn(HEVC_FPS_INT_FN, "mov w1, w0", enc_b(HEVC_FPS_INT_FN, s_hevc_fps), f"b #{s_hevc_fps:#x}", "og48.hevc_fps")

    # C16. Optional 47.95P audio-clock bitmask override (`0x03215A64`: 0x52 -> 0x72 -> 48048 Hz)
    if is_4795:
        s_aud4795 = pc
        pc = emit_cave_insns(s_aud4795, [
            (enc_mov_x(11, 30), "mov x11, x30"),
            (enc_bl(s_aud4795 + 0x04, check_og48), f"bl #{check_og48:#x}"),
            (enc_mov_x(30, 11), "mov x30, x11"),
            (enc_movz_w(1, 0x52), "mov w1, #0x52"),
            (enc_movz_w(9, 0x72), "mov w9, #0x72"),
            (enc_csel_w(1, 9, 1, 0), "csel w1, w9, w1, eq"),
            (enc_b(s_aud4795 + 0x18, AUDIO_4795_MASK_SITE + 4), f"b #{AUDIO_4795_MASK_SITE + 4:#x}"),
        ], "og48_aud4795")
        add_sec5_insn(
            AUDIO_4795_MASK_SITE,
            "mov x1, #0x52",
            enc_b(AUDIO_4795_MASK_SITE, s_aud4795),
            f"b #{s_aud4795:#x}",
            "og48.aud4795",
        )

    # C17. RECCONT bus/HDMI priority (`0x0316B344`): w21 == 5 -> 0x27 (matches 4K 50P priority)
    s_reccont = pc
    rc_chk5 = s_reccont + 2 * 4
    rc_hit5 = s_reccont + 5 * 4
    pc = emit_cave_insns(s_reccont, [
        (enc_bcond(s_reccont + 0x00, rc_chk5, 1), f"b.ne #{rc_chk5:#x}"),
        (enc_b(s_reccont + 0x04, 0x0316B348), "b #0x316b348"),
        (enc_cmp_w_imm(21, 5), "cmp w21, #5"),
        (enc_bcond(rc_chk5 + 0x04, rc_hit5, 0), f"b.eq #{rc_hit5:#x}"),
        (enc_b(rc_chk5 + 0x08, 0x0316AA8C), "b #0x316aa8c"),
        (enc_movz_w(0, 0x27), "mov w0, #0x27"),
        (enc_ldr_x_uimm(21, 31, 0x20), "ldr x21, [sp, #0x20]"),
        (enc_b(rc_hit5 + 0x08, 0x0316A998), "b #0x316a998"),
    ], "og48_reccont")
    add_sec5_insn(RECCONT_48P_BRANCH, "b.ne #0x316aa8c", enc_b(RECCONT_48P_BRANCH, s_reccont), f"b #{s_reccont:#x}", "og48.reccont")

    # C18. ProRes Section 5 format-index lookup (`0x02D62788`): w21 == 5 -> repurposed rows 296/297/298
    s_prores5 = pc
    pr_chk5 = s_prores5 + 2 * 4
    pr_ret = s_prores5 + 13 * 4
    pc = emit_cave_insns(s_prores5, [
        (enc_bcond(s_prores5 + 0x00, pr_chk5, 1), f"b.ne #{pr_chk5:#x}"),
        (enc_b(s_prores5 + 0x04, 0x02D6278C), "b #0x2d6278c"),
        (enc_cmp_w_imm(21, 5), "cmp w21, #5"),
        (enc_bcond(pr_chk5 + 0x04, pr_ret, 1), f"b.ne #{pr_ret:#x}"),
        (enc_movz_w(1, 0x128), "mov w1, #0x128"),
        (enc_cmp_w_imm(24, 1), "cmp w24, #1"),
        (enc_csel_w(0, 1, 0, 0), "csel w0, w1, w0, eq"),
        (enc_movz_w(1, 0x129), "mov w1, #0x129"),
        (enc_cmp_w_imm(24, 0), "cmp w24, #0"),
        (enc_csel_w(0, 1, 0, 0), "csel w0, w1, w0, eq"),
        (enc_movz_w(1, 0x12A), "mov w1, #0x12a"),
        (enc_cmp_w_imm(24, 2), "cmp w24, #2"),
        (enc_csel_w(0, 1, 0, 0), "csel w0, w1, w0, eq"),
        (enc_b(pr_ret, 0x02D619A4), "b #0x2d619a4"),
    ], "og48_prores5")
    add_sec5_insn(
        PRORES_SEC5_48P_BRANCH,
        "b.ne #0x2d619a4",
        enc_b(PRORES_SEC5_48P_BRANCH, s_prores5),
        f"b #{s_prores5:#x}",
        "og48.prores5",
    )

    # C19. HDMI Section 4 (`0x01406720`) & Section 5 (`0x02F37144`) 50P-slot selectors for aspect == 1
    assert disasm_one(0x01406780, gfx.unpack("<I", 0x01406780)[0]) == "b #0x14069c8"
    s_hdmi4 = pc
    h4_chk5 = s_hdmi4 + 2 * 4
    h4_rej = s_hdmi4 + 12 * 4
    pc = emit_cave_insns(s_hdmi4, [
        (enc_bcond(s_hdmi4 + 0x00, h4_chk5, 1), f"b.ne #{h4_chk5:#x}"),
        (enc_b(s_hdmi4 + 0x04, 0x01406724), "b #0x1406724"),
        (enc_cmp_w_imm(0, 5), "cmp w0, #5"),
        (enc_bcond(h4_chk5 + 0x04, h4_rej, 1), f"b.ne #{h4_rej:#x}"),
        (enc_adrp(h4_chk5 + 0x08, 0, 0x0297C000), "adrp x0, #0x297c000"),
        (enc_ldr_w_uimm(0, 0, 0x144), "ldr w0, [x0, #0x144]"),
        (enc_cmp_w_imm(0, 1), "cmp w0, #1"),
        (enc_bcond(h4_chk5 + 0x14, h4_rej, 1), f"b.ne #{h4_rej:#x}"),
        (enc_movz_w(5, 0xEC), "mov w5, #0xec"),
        (enc_movz_w(4, 0xF4), "mov w4, #0xf4"),
        (enc_movz_w(2, 0xE3), "mov w2, #0xe3"),
        (enc_b(h4_chk5 + 0x24, 0x014069C8), "b #0x14069c8"),
        (enc_b(h4_rej, 0x014067A8), "b #0x14067a8"),
    ], "og48_hdmi4")
    add_sec4_insn(HDMI_SEC4_48P_BRANCH, "b.ne #0x14067a8", enc_b(HDMI_SEC4_48P_BRANCH, s_hdmi4), f"b #{s_hdmi4:#x}", "og48.hdmi4")

    s_hdmi5 = pc
    h5_chk5 = s_hdmi5 + 2 * 4
    h5_rej = s_hdmi5 + 12 * 4
    pc = emit_cave_insns(s_hdmi5, [
        (enc_bcond(s_hdmi5 + 0x00, h5_chk5, 1), f"b.ne #{h5_chk5:#x}"),
        (enc_b(s_hdmi5 + 0x04, 0x02F37148), "b #0x2f37148"),
        (enc_cmp_w_imm(19, 5), "cmp w19, #5"),
        (enc_bcond(h5_chk5 + 0x04, h5_rej, 1), f"b.ne #{h5_rej:#x}"),
        (enc_adrp(h5_chk5 + 0x08, 0, 0x0297C000), "adrp x0, #0x297c000"),
        (enc_ldr_w_uimm(0, 0, 0x144), "ldr w0, [x0, #0x144]"),
        (enc_cmp_w_imm(0, 1), "cmp w0, #1"),
        (enc_bcond(h5_chk5 + 0x14, h5_rej, 1), f"b.ne #{h5_rej:#x}"),
        (enc_movz_w(3, 0xE3), "mov w3, #0xe3"),
        (enc_movz_w(4, 0xEC), "mov w4, #0xec"),
        (enc_movz_w(5, 0xF4), "mov w5, #0xf4"),
        (enc_b(h5_chk5 + 0x24, 0x02F36FF4), "b #0x2f36ff4"),
        (enc_b(h5_rej, 0x02F36CAC), "b #0x2f36cac"),
    ], "og48_hdmi5")
    add_sec5_insn(HDMI_SEC5_48P_BRANCH, "b.ne #0x2f36cac", enc_b(HDMI_SEC5_48P_BRANCH, s_hdmi5), f"b #{s_hdmi5:#x}", "og48.hdmi5")

    # =========================================================================
    # D. Section 5 Post-Decompression Trampoline (`0x016F5400..0x016F54B4`) + Dynamic Run Table
    # =========================================================================
    def _validate_sec5_dest(addr: int) -> None:
        if spi48p_va <= addr < spi46_va or SPI_INIT_BASE <= addr < SPI_INIT_BASE + 2 * SPI_INIT_BYTES:
            raise ValueError(f"Reserved SPI destination {addr:#x}")
        if not 0 < addr < 1 << 27 or DPC_TABLE_START <= addr < DPC_TABLE_END or 0x0379AFC0 <= addr < 0x0379C608:
            raise ValueError(f"Invalid or protected Section 5 destination {addr:#x}")

    def _encode_sec5_table(pairs: List[Tuple[int, int, str]]) -> List[Tuple[int, str]]:
        spi_lo = SPI_BANKS_BASE + TARGET_SPI_BANK * 410 * 4
        spi_hi = spi_lo + 410 * 4
        non_spi = [p for p in pairs if not (spi_lo <= p[0] < spi_hi)]
        spi_only = [p for p in pairs if spi_lo <= p[0] < spi_hi]
        out: List[Tuple[int, str]] = []
        i = 0
        while i < len(non_spi):
            start = non_spi[i][0]
            end = i + 1
            stride = 4
            if end < len(non_spi) and (non_spi[end][0] - start) in (4, 8, 12, 16):
                stride = non_spi[end][0] - start
            while end < min(i + 31, len(non_spi)) and non_spi[end][0] == start + stride * (end - i):
                end += 1
            out.append((((end - i) << 27) | start | ((stride // 4) - 1), f"sec5_run@{start:#x}"))
            for _addr, val, desc in non_spi[i:end]:
                out.append((val, f"sec5_tbl.val({desc})"))
            i = end
        if spi_only:
            u16_items: List[int] = []
            prev_addr = spi_lo - 4
            for addr, val, desc in spi_only:
                delta_words = (addr - prev_addr) // 4
                if not (1 <= delta_words <= 255 and 0 <= val <= 0xFF):
                    raise ValueError(f"SPI u16 out of range for {desc}: delta={delta_words} val={val:#x}")
                u16_items.append((delta_words << 8) | val)
                prev_addr = addr
            u16_items.append(0)
            if len(u16_items) % 2:
                u16_items.append(0)
            out.append((spi_lo - 4, "sec5_u16_spi46.hdr"))
            for idx in range(0, len(u16_items), 2):
                out.append((u16_items[idx] | (u16_items[idx + 1] << 16), f"sec5_u16_spi46[{idx // 2}]"))
        return out

    base_sec5_pairs = [(addr, val, desc) for addr, (_, val, desc) in sorted(sec5_map.items())]
    extra_sec5_pairs: List[Tuple[int, int, str]] = []
    if extra_sec5_patches:
        for addr, (old_v, new_v, desc) in sorted(extra_sec5_patches.items()):
            assert addr % 4 == 0 and SEC5_INIT_LO <= addr < SEC5_INIT_HI, hex(addr)
            assert addr not in sec5_map, f"extra_sec5_patches conflict @ {addr:#x}: {desc}"
            got = gfx.unpack("<I", addr)[0]
            assert got == old_v, f"extra_sec5 {desc} @ {addr:#x}: got {got:#x}, want {old_v:#x}"
            extra_sec5_pairs.append((addr, new_v, desc))

    sec5_pairs = sorted(base_sec5_pairs + extra_sec5_pairs)
    for addr, _val, _desc in sec5_pairs:
        _validate_sec5_dest(addr)

    table_va = pc
    merged_words = _encode_sec5_table(sec5_pairs)
    spill_to_data_cave = bool(extra_sec5_pairs) and (table_va + len(merged_words) * 4 + 8 > CAVE_END)

    rx_table_words = _encode_sec5_table(base_sec5_pairs) if spill_to_data_cave else merged_words
    cur = table_va
    for val, desc in rx_table_words:
        add_sec4(cur, 0, val, desc)
        cur += 4
    sec5_terminator = cur
    table_end = cur + 8  # null terminator remains zero in cave
    assert gfx.unpack("<2I", sec5_terminator) == (0, 0)

    t = TRAMPOLINE_ADDR
    loader = layout.sec5_loader_target
    cbz_done_target = t + 0x30
    data_cave_used = 0
    if spill_to_data_cave:
        extra_stub = table_end
        cbz_done_target = extra_stub
        table_end = emit_cave_insns(extra_stub, [
            (enc_tbnz(0, 23, extra_stub + 0x00, t + 0x30), f"tbnz w0, #0x17, #{t + 0x30:#x}"),
            (enc_adrp(extra_stub + 0x04, 0, SEC4_DATA_CAVE_START & ~0xFFF), f"adrp x0, #{SEC4_DATA_CAVE_START & ~0xFFF:#x}"),
            (enc_add_x_imm(0, 0, SEC4_DATA_CAVE_START & 0xFFF), f"add x0, x0, #{SEC4_DATA_CAVE_START & 0xFFF:#x}"),
            (enc_b(extra_stub + 0x0C, t + 0x18), f"b #{t + 0x18:#x}"),
        ], "sec5_extra_chain")
        extra_words = _encode_sec5_table(extra_sec5_pairs)
        dcur = SEC4_DATA_CAVE_START
        for val, desc in extra_words:
            add_sec4(dcur, 0, val, f"extra.{desc}")
            dcur += 4
        if dcur + 8 > SEC4_DATA_CAVE_END:
            raise ValueError(f"Section 4 DATA cave overflow: {dcur + 8:#x} > {SEC4_DATA_CAVE_END:#x}")
        assert gfx.unpack("<2I", dcur) == (0, 0)
        data_cave_used = (dcur + 8) - SEC4_DATA_CAVE_START

    if table_end > CAVE_END:
        raise ValueError(f"Open Gate 48P RX cave overflow: {table_end:#x} > {CAVE_END:#x}")

    tramp_end = emit_cave_insns(t, [
        (0xA9BE7BFD, "stp x29, x30, [sp, #-0x20]!"),
        (0x910003FD, "mov x29, sp"),
        (0xF9000BF3, "str x19, [sp, #0x10]"),
        (enc_bl(t + 0x0C, loader), f"bl #{loader:#x}"),
        # A nonzero loader result means the overlay is invalid. Preserve w0
        # and skip both the patch table and the SPI copy in this case.
        (enc_cbnz_w(0, t + 0x10, t + 0x48), f"cbnz w0, #{t + 0x48:#x}"),
        (enc_adr(t + 0x14, 0, table_va), f"adr x0, #{table_va:#x}"),
        # main_loop (t + 0x18):
        (0xB8404401, "ldr w1, [x0], #4"),
        (enc_cbz_w(1, t + 0x1C, cbz_done_target), f"cbz w1, #{cbz_done_target:#x}"),
        (0x531B7C23, "lsr w3, w1, #0x1b"),
        (0x12000424, "and w4, w1, #3"),
        (0x121E6021, "and w1, w1, #0x7fffffc"),
        (enc_b(t + 0x2C, t + 0x54), f"b #{t + 0x54:#x}"),
        # done (t + 0x30): synthesize SPI[45] from SPI[46], then global barrier & return
        (enc_bl(t + 0x30, spi48p_helper), f"bl #{spi48p_helper:#x}"),
        (0xD5033B9F, "dsb ish"),
        (0xD508711F, "ic ialluis"),
        (0xD5033B9F, "dsb ish"),
        (0xD5033FDF, "isb"),
        (enc_movz_w(0, 0), "mov w0, #0"),
        (0xF9400BF3, "ldr x19, [sp, #0x10]"),
        (0xA8C27BFD, "ldp x29, x30, [sp], #0x20"),
        (0xD65F03C0, "ret"),
        # run_loop (t + 0x54):
        (enc_cbz_w(3, t + 0x54, t + 0x80), f"cbz w3, #{t + 0x80:#x}"),
        (0xB8404402, "ldr w2, [x0], #4"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (0x91001021, "add x1, x1, #4"),
        (0x0B040821, "add w1, w1, w4, lsl #2"),
        (0x71000463, "subs w3, w3, #1"),
        (enc_bcond(t + 0x78, t + 0x58, 1), f"b.ne #{t + 0x58:#x}"),
        (enc_b(t + 0x7C, t + 0x18), f"b #{t + 0x18:#x}"),
        # u16_loop (t + 0x80):
        (0x78402402, "ldrh w2, [x0], #2"),
        (enc_cbz_w(2, t + 0x84, t + 0xA8), f"cbz w2, #{t + 0xA8:#x}"),
        (0x53087C44, "lsr w4, w2, #8"),
        (0x8B244821, "add x1, x1, w4, uxtw #2"),
        (0x12001C42, "and w2, w2, #0xff"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (enc_b(t + 0xA4, t + 0x80), f"b #{t + 0x80:#x}"),
        # align_u16 (t + 0xA8):
        (0x91000C00, "add x0, x0, #3"),
        (0x927EF400, "and x0, x0, #0xfffffffffffffffc"),
        (enc_b(t + 0xB0, t + 0x18), f"b #{t + 0x18:#x}"),
    ], "sec5_tramp")
    assert tramp_end == spi48p_helper
    hook = layout.sec5_hook_addr
    add_sec4_insn(hook, f"bl #{loader:#x}", enc_bl(hook, t), f"bl #{t:#x}", "sec5_hook")

    # =========================================================================
    # E. Direct Section 4 Table & Branch Edits (v2.50 & v2.51 identical VAs)
    # =========================================================================
    # 1. UI menu FPS rule matrix (`0x01709CF0`, Row 5: pixel_aspect=13 = 35mm 4.8K 3:2)
    #    Unlock 25P, 29.97P, AND 50P (hijacked to 48P), while clamping 59.94P -> 29.97P.
    rule_row5 = UI_FPS_RULE_TABLE + 5 * 9 * 4
    rule_row6 = UI_FPS_RULE_TABLE + 6 * 9 * 4
    assert gfx.unpack("<9I", rule_row5) == (0x7FFFFFFE, 13, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 1, 0, 1, 0)
    assert gfx.unpack("<9I", rule_row6) == (0x7FFFFFFE, 17, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 2, 3)
    for col, (old_v, new_v) in enumerate(((1, 0x7FFFFFFE), (0, 0x7FFFFFFE), (1, 0x7FFFFFFE), (0, 3)), 5):
        add_sec4(rule_row5 + col * 4, old_v, new_v, f"ui_fps_rule.r5[{col}]")

    # 2. Section 4 HDMI 25P/29.97P aspect widening
    add_sec4_insn(
        HDMI_SEC4_2997P_BRANCH,
        "b.eq #0x1406774",
        enc_bcond(HDMI_SEC4_2997P_BRANCH, 0x01406774, 9),
        "b.ls #0x1406774",
        "hdmi_sec4.2997p_asp",
    )
    add_sec4_insn(
        HDMI_SEC4_25P_BRANCH,
        "b.eq #0x1406764",
        enc_bcond(HDMI_SEC4_25P_BRANCH, 0x01406764, 9),
        "b.ls #0x1406764",
        "hdmi_sec4.25p_asp",
    )

    # 3. ProRes 25P/29.97P aspect wildcard (`MOVIE_FMT_TABLE` rows 362..367)
    for row_idx in range(362, 368):
        row = MOVIE_FMT_TABLE + row_idx * 0x3C
        w0, w1, w2, w3, w4, w5, w6 = gfx.unpack("<7I", row)
        assert (w0, w1, w4, w5, w6) == (2, 2, 2, 2, 15) and w2 == w3 and w2 in (0, 1, 2)
        add_sec4(row + 0x10, 2, 11, f"movie_fmt[{row_idx}].aspect_wildcard")

    # 4. Repurpose dead X-H2S sz=11 (size_idx=6) rows for 48P H.265 (`mfmt[60..64]`, `H265_CODEC_TABLE[60..64]`)
    #    and ProRes 422/HQ/LT (`mfmt[296..298]`, `CODEC_TABLE[72..74]`) with zero table growth.
    fps_packed_48 = (48 << 16) | 48
    fps_x1000_48 = 47952 if is_4795 else 48000
    for row_idx, expected_br in zip(range(60, 65), (7, 5, 4, 3, 2), strict=True):
        m_row = MOVIE_FMT_TABLE + row_idx * 0x3C
        vals = gfx.unpack("<15I", m_row)
        assert vals == (0, 0, 4, 4, 11, 6, 11, 6, 4, 2, 255, 21, expected_br, expected_br, 48000)
        add_sec4(m_row + 6 * 4, 11, 15, f"mfmt[{row_idx}].size")
        add_sec4(m_row + 7 * 4, 6, 10, f"mfmt[{row_idx}].size_idx")
        add_sec4(m_row + 8 * 4, 4, 5, f"mfmt[{row_idx}].ui_fps")
        add_sec4(m_row + 9 * 4, 2, 1, f"mfmt[{row_idx}].fps_idx")

        h_row = H265_CODEC_TABLE + row_idx * 0x38
        hvals = gfx.unpack("<14I", h_row)
        assert hvals[:8] == (6, 2, expected_br, 1966110, 29970, 8, 36445, 36453)
        add_sec4(h_row + 0 * 4, 6, 10, f"h265_codec[{row_idx}].size_idx")
        add_sec4(h_row + 1 * 4, 2, 1, f"h265_codec[{row_idx}].fps_idx")
        add_sec4(h_row + 3 * 4, 1966110, fps_packed_48, f"h265_codec[{row_idx}].fps_packed")
        add_sec4(h_row + 4 * 4, 29970, fps_x1000_48, f"h265_codec[{row_idx}].fps_x1000")
        add_sec4(h_row + 6 * 4, 36445, 36463, f"h265_codec[{row_idx}].ek0")
        add_sec4(h_row + 7 * 4, 36453, 36475, f"h265_codec[{row_idx}].ek1")

    for row_idx, codec_idx, expected_sub in zip(range(296, 299), range(72, 75), (1, 0, 2), strict=True):
        m_row = MOVIE_FMT_TABLE + row_idx * 0x3C
        vals = gfx.unpack("<15I", m_row)
        assert vals == (2, 2, expected_sub, expected_sub, 1, 0, 11, 6, 4, 2, 255, 21, 8, 8, 48000)
        add_sec4(m_row + 6 * 4, 11, 15, f"mfmt[{row_idx}].size")
        add_sec4(m_row + 7 * 4, 6, 10, f"mfmt[{row_idx}].size_idx")
        add_sec4(m_row + 8 * 4, 4, 5, f"mfmt[{row_idx}].ui_fps")
        add_sec4(m_row + 9 * 4, 2, 1, f"mfmt[{row_idx}].fps_idx")

        c_row = CODEC_TABLE + codec_idx * 0x40
        cvals = gfx.unpack("<16I", c_row)
        assert cvals[:11] == (6, 2, expected_sub, 0, 6240, 4160, 1966110, 29970, 8, 36445, 36453)
        add_sec4(c_row + 0 * 4, 6, 10, f"codec[{codec_idx}].size_idx")
        add_sec4(c_row + 1 * 4, 2, 1, f"codec[{codec_idx}].fps_idx")
        add_sec4(c_row + 4 * 4, 6240, 3840, f"codec[{codec_idx}].w")
        add_sec4(c_row + 5 * 4, 4160, 2880, f"codec[{codec_idx}].h")
        add_sec4(c_row + 6 * 4, 1966110, fps_packed_48, f"codec[{codec_idx}].fps_packed")
        add_sec4(c_row + 7 * 4, 29970, fps_x1000_48, f"codec[{codec_idx}].fps_x1000")
        add_sec4(c_row + 9 * 4, 36445, 36463, f"codec[{codec_idx}].ek0")
        add_sec4(c_row + 10 * 4, 36453, 36475, f"codec[{codec_idx}].ek1")

    # 5. GEOMETRY rows 14/18 + DIM + CODEC rows 132..137
    for grow in (14, 18):
        gbase = GEOMETRY_TABLE + grow * 40
        assert gfx.unpack("<10I", gbase) == (0, 9552, 3184, 4776, 3184, 1, 2, 1, grow, 206736)
        add_sec4(gbase + 0x04, 9552, 3868, f"row{grow}.src_w")
        add_sec4(gbase + 0x08, 3184, 2900, f"row{grow}.src_h")
        add_sec4(gbase + 0x0C, 4776, 3840, f"row{grow}.dst_w")
        add_sec4(gbase + 0x10, 3184, 2880, f"row{grow}.dst_h")
        add_sec4(gbase + 0x14, 1, 3, f"row{grow}.hs")
        add_sec4(gbase + 0x18, 2, 3, f"row{grow}.vs")
        add_sec4(gbase + 0x24, 206736, 206064, f"row{grow}.eeprom")

    add_sec4(DIM_WIDTH_TABLE + (15 * 11 + 1) * 4, 4776, 3840, "dim_w[15,1]")
    add_sec4(DIM_HEIGHT_TABLE + (15 * 11 + 1) * 4, 3184, 2880, "dim_h[15,1]")
    for row_idx in (132, 133, 134, 135, 136, 137):
        row = CODEC_TABLE + row_idx * 0x40
        add_sec4(row + 0x10, 4776, 3840, f"codec[{row_idx}].w")
        add_sec4(row + 0x14, 3184, 2880, f"codec[{row_idx}].h")

    # Validate zero FP/SIMD across every emitted cave code span
    for name, start_va, end_va in code_spans:
        raw_cave = b"".join(struct.pack("<I", sec4_map[a][1]) for a in range(start_va, end_va, 4))
        errs = validate_cave_instructions(start_va, raw_cave, require_no_fp=True)
        assert not errs, f"{name} FP/alignment check failed: {errs}"

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n, _) in sorted(sec4_map.items())]
    meta = {
        "version": version,
        "fps_mode": fps_mode,
        "words": len(all_words),
        "sec5_writes": len(sec5_pairs),
        "sec6_writes": len(sec6_pairs),
        "spi48p_bank": TARGET_SPI_BANK_48P,
        "af48p_selector": AF_NO_PHASE,
        "spi48p_diffs": len(spi48p_diffs),
        "sec5_table_start": hex(table_va),
        "sec5_terminator": hex(sec5_terminator),
        "sec6_terminator": hex(sec6_terminator),
        "cave_end": hex(table_end),
        "cave_free_bytes": CAVE_END - table_end,
    }
    if extra_sec5_pairs:
        meta["extra_sec5_writes"] = len(extra_sec5_pairs)
        meta["data_cave_used_bytes"] = data_cave_used
    return all_words, sec5_pairs, meta
