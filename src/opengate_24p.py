"""Clean-room builder for GFX100 II v2.50/v2.51 True Open Gate 4:3 (3840x2880 @ 23.98P / 24.00P / 25.00P / 29.97P).

Rewires the `35mm 4.8K 3:2` menu slot (`movie_size = 15`, `movie_aspect = 1`) into true
full-sensor 4:3 Open Gate (`3840x2880`, 23.98P / 24.00P / 25.00P / 29.97P at 0.000 ppm dual-HTS
sensor timing, zero S1/AF-ON FOV jump, full PDAF, native Section 6 in-camera playback).

ZERO copyrighted vendor data is stored in this repository: all reference sensor/ISP/PDAF
configuration parameters are read dynamically at build time from the user's locally supplied
official Fujifilm `GXUP0006.DAT` (GFX100 II v2.50/v2.51) and `GXUP0009.DAT` (GFX ETERNA 55 v1.10/v1.20).
"""

from __future__ import annotations

import hashlib
import struct
from typing import Dict, List, NamedTuple, Tuple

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
    enc_add_x_reg,
    enc_adr,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_ccmp_w_imm,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldr_w_uimm,
    enc_mov_w,
    enc_mov_x,
    enc_movn_w,
    enc_movz_w,
    enc_movz_x,
    enc_nop,
    enc_str_w_uimm,
    enc_sub_w_imm,
    enc_sub_w_imm_lsl12,
    validate_cave_instructions,
)
from .firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES
from .video_layout import video_layout

# GFX100 II v2.50/v2.51 Section 4 tables & HDMI selector branches
UI_FPS_RULE_TABLE = 0x01709CF0
HDMI_SEC4_2997P_BRANCH = 0x01406730
HDMI_SEC4_25P_BRANCH = 0x01406750
GEOMETRY_TABLE = 0x01B32450
MOVIE_FMT_TABLE = 0x01C6DB30
DIM_WIDTH_TABLE = 0x01C7A220
DIM_HEIGHT_TABLE = 0x01C7A778
CODEC_TABLE = 0x01C7E638

# GFX100 II v2.50/v2.51 Section 5 tables & hook sites
DPC_TABLE_START = 0x037A66E0  # PDAF T2, then imaging T1 pointer/count/offset tables
DPC_TABLE_END = 0x037A9070
OG_SEC5_TERMINATOR = 0x016F5844
OG_SEC6_TERMINATOR = 0x016F5990
PRORES_SEC5_FPS_BRANCH = 0x02D626EC
HDMI_SEC5_2997P_BRANCH = 0x02F37158
HDMI_SEC5_25P_BRANCH = 0x02F3717C
RECCONT_HDMI_PRIO_BRANCH = 0x0316B31C
CCD_FPS_NUM_FN = 0x03337A10
CCD_FPS_DEN_FN = 0x03337A44
CCD_FPS_TIER_FN = 0x03337AE4
CCD_PAIR_KEY_LOAD = 0x0340A4A8
OB_Y_LOAD = 0x03303790
OB_Y_DELTA = 414
CCD_SENSOR_MODE_TBL = 0x03843070
PROF_T1A = 0x03855D50
PROF_T1B = 0x03856650
PROF_T2 = 0x03856F50
PROF_T3 = 0x03857A90
PROF_AUX_U8 = 0x038580C0
AF_REGION_TABLE = 0x03858108
PROF_AUX_U32 = 0x038582C8
MOVIE_CCD_PAIRS = 0x03869608
TROW_AUX0 = 0x041912E0
TROW_AUX1 = 0x04191508
TROW_AUX2 = 0x04191730
RATE_BANK_0 = 0x04195A80
RATE_BANK_1 = 0x04196BC0
CCD_TIMING_ROWS = 0x04197D00
CCD_INDICES = 0x04199B88
GFX_ISP_GEOM_TABLE = 0x04281668
CCD_RECEIVER_MAP = 0x04282E68
SPI_BANKS_BASE = 0x04287930

TARGET_SPI_BANK = 46  # offset 18860 <= 0x4B45, unused by all normal shooting modes
TARGET_PROF = 60      # 0 stock CCDs reference profile 60


class EternaRows(NamedTuple):
    t1a: bytes
    t1b: bytes
    t2: bytes
    t3: bytes
    pdaf_5190: bytes
    pdaf_5330: bytes
    pdaf_54d0: bytes
    geometry: bytes
    spi: bytes
    rate_bank: Tuple[int, ...]


def read_eterna_rows(et: FirmwareImage) -> EternaRows:
    # Relative to GXUP0009 v1.10, receiver/PDAF, timing/RATE_BANK, and ISP/SPI moved independently.
    if et.spec == SUPPORTED_FIRMWARES["eterna55-1.10"]:
        receiver, timing, sensor = 0, 0, 0
    elif et.spec == SUPPORTED_FIRMWARES["eterna55-1.20"]:
        receiver, timing, sensor = 0x11E420, 0x11E410, 0x124718
    else:
        raise ValueError("Unsupported ETERNA 55 firmware for Open Gate")

    core = (
        et.read(0x03AE9230 + receiver + 26 * 0x20, 0x20),
        et.read(0x03AE9B30 + receiver + 26 * 0x20, 0x20),
        et.read(0x03AEA430 + receiver + 26 * 0x28, 0x28),
        et.read(0x03AEAF70 + receiver + 26 * 0x16, 0x16),
        et.read(0x03AECD80 + receiver + 7 * 16, 16),
        et.read(0x03AECF30 + receiver + 7 * 16, 16),
        et.read(0x03AED0E0 + receiver + 7 * 16, 16),
        et.read(0x04A5FEE0 + sensor + 15 * 12, 12),
        et.read(0x04A66B58 + sensor + 15 * 1640, 1640),
    )
    # Pin the exact 1,826 bytes consumed by the original v1.10 builder.
    digest = hashlib.sha256(b"".join(core)).hexdigest()
    if digest != "650a3ff6fcbf81e484fe72b9ccc6c1e0df89ef6531ff0ac7722e609be815571b":
        raise ValueError(f"ETERNA 55 v{et.spec.version} Open Gate table SHA-256 mismatch: {digest}")
    rate_bank = et.unpack("<8I", 0x046FF7B8 + timing + 81 * 32)
    if rate_bank != (4862, 4862, 494, 496, 4576, 29970, 1373, 23939):
        raise ValueError(f"Unexpected ETERNA 55 Open Gate RATE_BANK[81]: {rate_bank}")
    return EternaRows(*core, rate_bank=rate_bank)


def build_opengate_24p(
    gfx: FirmwareImage,
    et: FirmwareImage,
    version: str = "2.50",
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize standalone Section 4 RAM patch words for Open Gate 3840x2880 (23.98P/24.00P/25.00P/29.97P)."""
    layout = video_layout(gfx, version)
    af_hook = layout.af_box_sec4_hook
    lv_hook = layout.og_asp_hook

    reference = read_eterna_rows(et)
    assert reference.pdaf_5190 == reference.pdaf_54d0
    assert gfx.read(GFX_ISP_GEOM_TABLE + 14 * 12, 12) == gfx.read(GFX_ISP_GEOM_TABLE + 15 * 12, 12)

    sec4_map: Dict[int, Tuple[int, int, str]] = {}
    sec5_map: Dict[int, Tuple[int, int, str]] = {}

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

    # A. Movie LiveView 4:3 aspect & AF Box scaling stubs (0x016F5368 .. 0x016F53F0)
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

    # B. Dual-HTS 23.976P / 24.000P / 25.000P / 29.970P sensor timing (0.000 ppm) + SPI bank 46 + profile 60
    # Use GFX row 79 (HTS=494/496 -> FreqMode=4, AUX1=2, AUX2=408) rather than GFX row 81 (HTS=508/510 -> FreqMode=1)
    # so DC-DC PWM sync clocks and IBIS FreqMode lock cleanly to Open Gate's HTS=494/496 line rate.
    for base, tname in ((TROW_AUX0, "trow_aux0"), (TROW_AUX1, "trow_aux1"), (TROW_AUX2, "trow_aux2")):
        v79 = gfx.unpack("<I", base + 79 * 4)[0]
        v113 = gfx.unpack("<I", base + 113 * 4)[0]
        add_sec5_u32(base + 113 * 4, v113, v79, f"{tname}[113]<-row79")

    # ETERNA 55 RB[81] = (4862, 4862, 494, 496, 4576, 29970, 1373, 23939) gives exact 0.000 ppm
    # even-VTS dual-HTS timing across all 4 framerates via stock TG_DUAL_HTS_CALC (0x034B243C):
    #   29.970P: VTS=4862 (4576*494 + 286*496 = 2,402,400), blank=1373
    #   25.000P: VTS=5828 (5344*494 + 484*496 = 2,880,000), blank=2339
    #   24.000P: VTS=6072 (5856*494 + 216*496 = 3,000,000), blank=2583
    #   23.976P: VTS=6078 (5844*494 + 234*496 = 3,003,000), blank=2589
    target_rb = reference.rate_bank
    assert (
        4576 * 494 + (4862 - 4576) * 496 == 2_402_400
        and 5344 * 494 + (5828 - 5344) * 496 == 2_880_000
        and 5856 * 494 + (6072 - 5856) * 496 == 3_000_000
        and 5844 * 494 + (6078 - 5844) * 496 == 3_003_000
        and target_rb[0] - target_rb[6] == 3489
    )
    for base, rname in ((RATE_BANK_0, "rate_bank0"), (RATE_BANK_1, "rate_bank1")):
        row = base + 113 * 32
        stock = gfx.unpack("<8I", row)
        assert stock == (65500, 2022, 510, 512, 65500, 69820, 0, 14323)
        for idx in range(8):
            if stock[idx] != target_rb[idx]:
                add_sec5_u32(row + idx * 4, stock[idx], target_rb[idx], f"{rname}[113][{idx}]")

    t113_old = gfx.unpack("<14I", CCD_TIMING_ROWS + 113 * 0x38)
    assert t113_old == (13120, 1, 1, 1, 720949, 7840, 10, 101922, 0, 0, 1, 514, 32, 1)
    t113_new = (TARGET_SPI_BANK * 410, 2, 3, 3, 1048634, 7376, 16, 101922, 0, 0, 1, 514, 15, 1)
    for idx in range(14):
        if t113_old[idx] != t113_new[idx]:
            add_sec5_u32(CCD_TIMING_ROWS + 113 * 0x38 + idx * 4, t113_old[idx], t113_new[idx], f"trow113[+{idx*4:#x}]")

    # Copy reference SPI bank & receiver profile dynamically from local GXUP0009.DAT
    patch_sec5_bytes(SPI_BANKS_BASE + TARGET_SPI_BANK * 410 * 4, reference.spi, "spi46<-et15")
    patch_sec5_bytes(PROF_T1A + TARGET_PROF * 0x20, reference.t1a, "prof60.t1a<-et26")
    patch_sec5_bytes(PROF_T1B + TARGET_PROF * 0x20, reference.t1b, "prof60.t1b<-et26")
    patch_sec5_bytes(PROF_T2 + TARGET_PROF * 0x28, reference.t2, "prof60.t2<-et26")
    patch_sec5_bytes(PROF_T3 + TARGET_PROF * 0x16, reference.t3, "prof60.t3<-et26")
    patch_sec5_bytes(PROF_AUX_U8 + TARGET_PROF, bytes([15]), "prof60.aux_u8<-15")
    assert gfx.unpack("<I", PROF_AUX_U32 + TARGET_PROF * 4)[0] == 0x0E

    add_sec5_u32(CCD_INDICES + 348 * 8 + 0, 86, 113, "ccd348.timing_row")
    add_sec5_u32(CCD_RECEIVER_MAP + 348 * 24 + 4, 29, TARGET_PROF, "ccd348.rec_profile")
    add_sec5_u32(0x037ABA60, 0x38383838, 0x32383838, "ccd348.subtype_0x29")
    add_sec5_u32(CCD_SENSOR_MODE_TBL + 348 * 16 + 0, 0x12, 0x0F, "ccd348.sm.f0")
    add_sec5_u32(CCD_SENSOR_MODE_TBL + 348 * 16 + 4, 0x30, 0x2A, "ccd348.sm.mode_code")

    # Pair 54 (23.98P) & Pair 55 (24.00P) -> CCD 348.
    # Pair 52/53 belong to a separate stock mode (`ek=0x15edd/0x15ede`) and are never touched;
    # 25.00P (`ek=0x15ee5`) and 29.97P (`ek=0x15ee6`) are redirected to Pair 54/55 in `s_ccd` below.
    add_sec5_u32(MOVIE_CCD_PAIRS + 54 * 8 + 0, 356, 348, "pair54[0]->348")
    add_sec5_u32(MOVIE_CCD_PAIRS + 54 * 8 + 4, 356, 348, "pair54[1]->348")
    add_sec5_u32(MOVIE_CCD_PAIRS + 55 * 8 + 0, 355, 348, "pair55[0]->348")
    add_sec5_u32(MOVIE_CCD_PAIRS + 55 * 8 + 4, 355, 348, "pair55[1]->348")

    # Section 5 HDMI output mode selector (`0x02F370F4`, case movie_size == 15):
    # Accept aspect <= 2 (3:2 and 16:9) at 29.97P & 25.00P instead of rejecting aspect == 1 to #0xe3.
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

    # Section 5 RECCONT bus/HDMI priority table (`0x0316A96C`, case movie_size == 15):
    # Route aspect == 1 (3:2) through the aspect == 2 ladder so 23.98/24P keep stock 0x1B/0x1E
    # and 25P/29.97P return 0x21/0x24 instead of 0x7F (which stalls RECCONT init bit 0x13 on cold boot).
    add_sec5_insn(
        RECCONT_HDMI_PRIO_BRANCH,
        "b.eq #0x316b354",
        enc_bcond(RECCONT_HDMI_PRIO_BRANCH, 0x0316B328, 0),
        "b.eq #0x316b328",
        "reccont.hdmi_prio_asp1",
    )

    # Section 5 ProRes format-index lookup (`0x02D61928`, case movie_size == 15, aspect == 1):
    # Fall into the 25P/29.97P ProRes branch (`0x02D62740`) instead of returning invalid index 8.
    add_sec5_insn(
        PRORES_SEC5_FPS_BRANCH,
        "b.ne #0x2d619a4",
        enc_bcond(PRORES_SEC5_FPS_BRANCH, 0x02D62740, 1),
        "b.ne #0x2d62740",
        "prores_sec5.25p_2997p",
    )

    # ISP crop/margin geometry for subtype 0x29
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

    # Profile 60 AF region & geometry collision fixes
    af_row0 = gfx.unpack("<8I", AF_REGION_TABLE + 0 * 32)
    af_row2 = gfx.unpack("<8I", AF_REGION_TABLE + 2 * 32)
    for idx in range(8):
        if af_row2[idx] != af_row0[idx]:
            add_sec5_u32(AF_REGION_TABLE + 2 * 32 + idx * 4, af_row2[idx], af_row0[idx], f"prof60.af_row2[{idx}]")
    add_sec5_insn(0x03302974, "mov w0, #0x1236", enc_movz_w(0, 0), "mov w0, #0", "prof60.col4_3302974")
    add_sec5_insn(0x03302338, "mov w0, #0xf", enc_movz_w(0, 0xE), "mov w0, #0xe", "prof60.col6_prof1a_to_row14")
    patch_sec5_bytes(GFX_ISP_GEOM_TABLE + 15 * 12, reference.geometry, "prof60.col6_geom_row15<-et15")

    # F02. Each full-load copy is reached only after its own valid bit.
    # The caller saved LR, X9/X10 are dead, and the next flags are produced
    # locally. Point X9 at the temporary (u16 x, u16 y) on that caller's
    # stack. The displaced LDRH supplies X, the next stock LDRH still reads Y.
    isp_stub = 0x016F58CC
    select = isp_stub + 20
    for i, (site, off, dest) in enumerate((
        (0x03076970, 0x3A, 0), (0x03076A2C, 0x3E, 4), (0x03076854, 0x2A, 4),
    )):
        entry = isp_stub + i * 8
        ops = [(0x910003E9 | (off << 10), f"add x9, sp, #{off:#x}")]
        if entry + 4 != select:
            ops.append((enc_b(entry + 4, select), f"b #{select:#x}"))
        emit_cave_insns(entry, ops, "ccd348.isp.full")
        add_sec5_insn(site, f"ldrh w0, [sp, #{off:#x}]", enc_bl(site, entry),
                      f"bl #{entry:#x}", f"ccd348.isp.full[{i}]")
        for j, expected in enumerate((
            "strh w0, [x19]" if not dest else "strh w0, [x19, #4]",
            f"ldrh w0, [sp, #{off + 2:#x}]",
            f"strh w0, [x19, #{dest + 2}]",
        ), 1):
            pc = site + 4 * j
            if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
                raise ValueError(f"Unexpected ISP center copy at {pc:#x}")

    # The mode code is shared. Use the same live CCD as 0x03315E7C.
    def ccd_guard(pc, miss):
        return [
            (enc_adrp(pc, 10, 0x05873000), "adrp x10, #0x5873000"),
            (enc_ldr_w_uimm(10, 10, 0x938), "ldr w10, [x10, #0x938]"),
            (enc_cmp_w_imm(10, 348), "cmp w10, #0x15c"),
            (enc_bcond(pc + 12, miss, 1), f"b.ne #{miss:#x}"),
        ]

    single = emit_cave_insns(select, [
        *ccd_guard(select, select + 32),
        (enc_movz_w(0, 1943), "mov w0, #0x797"),
        (enc_movz_w(10, 1486), "mov w10, #0x5ce"),
        (0x7900052A, "strh w10, [x9, #2]"),
        (0xD65F03C0, "ret"),
        (0x79400120, "ldrh w0, [x9]"),
        (0xD65F03C0, "ret"),
    ], "ccd348.isp.full.select")

    # Only the three center getters used by 0x033156D8. Preserve calibration
    # reads, the original packed return on a miss, and all downstream shifts.
    pack = "orr w0, w20, w1, lsl #16"
    isp_end = emit_cave_insns(single, [
        (0x2A014280, pack),
        *ccd_guard(single + 4, single + 28),
        (enc_movz_w(0, 1943), "mov w0, #0x797"),
        (0x72A0B9C0, "movk w0, #0x5ce, lsl #16"),
        (0xD65F03C0, "ret"),
    ], "ccd348.isp.single")
    for i, site in enumerate((0x03082BC0, 0x03082C44, 0x03082CD4)):
        for j, expected in enumerate(("ldp x19, x20, [sp, #0x10]", "ldp x29, x30, [sp], #0x20", "ret"), 1):
            pc = site + 4 * j
            if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
                raise ValueError(f"Unexpected ISP center epilogue at {pc:#x}")
        add_sec5_insn(site, pack, enc_bl(site, single), f"bl #{single:#x}", f"ccd348.isp.single[{i}]")

    # F10. Ten window callers pass their own CCD and a temporary rectangle.
    # Correct Y before the Y+height check and either origin subtraction.
    # LR is stacked, W1 stays live, and the next CMP replaces NZCV.
    for pc, expected in (
        (0x03303738, "stp x29, x30, [sp, #-0x60]!"),
        (0x0330374C, "mov w22, w0"),
        (0x03303750, "mov x19, x1"),
        (0x0330378C, "ldr w1, [sp, #0x58]"),
        (0x03303794, "ldr w2, [x19, #8]"),
        (0x03303798, "add w0, w0, w2"),
        (0x0330379C, "cmp w1, w0"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected OB window convention at {pc:#x}")
    # Both receiver origins must move by the same amount from stock row 70.
    old_receiver = gfx.unpack("<20H", PROF_T2 + 26 * 40)
    og_receiver = struct.unpack("<20H", reference.t2)
    if any(og_receiver[k] - old_receiver[k] != OB_Y_DELTA for k in (3, 7)):
        raise ValueError("Unexpected Open Gate OB receiver origin")
    ob_stub = OG_SEC5_TERMINATOR + 8
    ob_end = emit_cave_insns(ob_stub, [
        (enc_ldr_w_uimm(0, 19, 4), "ldr w0, [x19, #4]"),
        (enc_cmp_w_imm(22, 348), "cmp w22, #0x15c"),
        (enc_bcond(ob_stub + 8, ob_stub + 20, 1), f"b.ne #{ob_stub + 20:#x}"),
        (0x11000000 | (OB_Y_DELTA << 10), f"add w0, w0, #{OB_Y_DELTA:#x}"),
        (enc_str_w_uimm(0, 19, 4), "str w0, [x19, #4]"),
        (0xD65F03C0, "ret"),
    ], "ccd348.ob_y")
    assert ob_end <= isp_stub
    add_sec5_insn(OB_Y_LOAD, "ldr w0, [x19, #4]", enc_bl(OB_Y_LOAD, ob_stub),
                  f"bl #{ob_stub:#x}", "ccd348.ob_y")

    # F03. Both entries resolve to the same live 0x032F9B48 invocation.
    # Its CCD argument is saved at SP+0x9C. The radial path nests two 0x70
    # frames, saving the outer LR at 0x70+0x18. Normalize 0x032F9D48 to
    # 0x032F9CE4 before inspecting the outer frame. Calibration/precompute
    # callers must fall through to the stock prologue, even with CCD 348 live.
    shift = 8 if version == "2.51" else 0
    getter = 0x0157DBB8 + shift
    radial = 0x0157DCFC + shift
    for pc, size, digest in (
        (0x032F9B48, 0x444, ("7279a48749763cb2d3dc524710237567164798efc9a40f1269bce129e00300e0" if shift else
                             "a2f909cc8d9199b65825959f68004759e67098adde0b73bd905361d1263ea72e")),
        (getter, 0x3E0, "06110606fb50bcb33c877c7bd632394b4e6a1c71d1a37cec8dd8fda5439b79f0"),
        (0x0158E1C8 + shift, 0xBC, "9169498f8aebf8919e11edd9805f4354305c5654f4dcd4f6e467ea0a1b134f39"),
    ):
        if hashlib.sha256(gfx.read(pc, size)).hexdigest() != digest:
            raise ValueError(f"Unexpected GF dimension path at {pc:#x}")

    gf = 0x016F5864
    direct, check, stock = gf + 0x10, gf + 0x18, gf + 0x60
    assert ob_end <= gf
    prologue = "stp x29, x30, [sp, #-0x40]!"
    gf_end = emit_cave_insns(gf, [
        (0xF94047E9, "ldr x9, [sp, #0x88]"),
        (0xD1019129, "sub x9, x9, #0x64"),
        (0x910383EA, "add x10, sp, #0xe0"),
        (enc_b(gf + 12, check), f"b #{check:#x}"),
        (enc_mov_x(9, 30), "mov x9, x30"),
        (0x910003EA, "mov x10, sp"),
        (enc_adrp(check, 11, 0x032F9000), "adrp x11, #0x32f9000"),
        (0x9133916B, "add x11, x11, #0xce4"),
        (0xEB0B013F, "cmp x9, x11"),
        (enc_bcond(gf + 0x24, stock, 1), f"b.ne #{stock:#x}"),
        (0xB9409D49, "ldr w9, [x10, #0x9c]"),
        (enc_cmp_w_imm(9, 348), "cmp w9, #0x15c"),
        (enc_bcond(gf + 0x30, stock, 1), f"b.ne #{stock:#x}"),
        # Read the same RAM mirror as 0x0158E25C. Only native lens key 0
        # is eligible. No changes to the shared row, zoom keys or mode code.
        (enc_adrp(gf + 0x34, 9, 0x02266000), "adrp x9, #0x2266000"),
        (0xF940ED29, "ldr x9, [x9, #0x1d8]"),
        (0xD2A020CA, "mov x10, #0x1060000"),
        (enc_add_x_reg(9, 9, 10), "add x9, x9, x10"),
        (0x39402529, "ldrb w9, [x9, #9]"),
        (0x350000C9, f"cbnz w9, #{stock:#x}"),
        (enc_movz_w(0, 11604), "mov w0, #0x2d54"),
        (0x79000040, "strh w0, [x2]"),
        (enc_movz_w(0, 8700), "mov w0, #0x21fc"),
        (0x79000060, "strh w0, [x3]"),
        (0xD65F03C0, "ret"),
        (0xA9BC7BFD, prologue),
        (enc_b(stock + 4, getter + 4), f"b #{getter + 4:#x}"),
    ], "ccd348.gf")
    assert gf_end == isp_stub
    add_sec4_insn(getter, prologue, enc_b(getter, direct), f"b #{direct:#x}", "ccd348.gf.frame")
    add_sec4_insn(radial, f"bl #{getter:#x}", enc_bl(radial, gf), f"bl #{gf:#x}", "ccd348.gf.radial")

    # Reserve the remaining hooks: 1 DPC + 9 PDAF + 4 prof60 + 1 FOV + 1 CCD-pair router + 3 fps_tier hooks.
    total_sec5_writes = len(sec5_map) + 1 + 9 + 4 + 1 + 1 + 3
    dpc_stub = isp_end
    assert dpc_stub == 0x016F5928

    # Nine other CCDs use mode 0x2A. Override only the imaging lookup for
    # Open Gate, leaving get_mode_code and both EEPROM lookup tables intact.
    # W20 holds the CCD ID. Tail-call the original function with X1-X3 and
    # LR (0x03318714) unchanged. Its initial CMP replaces the stub's flags.
    for pc, expected in (
        (0x03318564, "mov w20, w0"),
        (0x033186FC, "mov w0, w20"),
        (0x03318700, "bl #0x32ec2ac"),
        (0x03318704, "mov x3, x19"),
        (0x03318708, "mov w2, w22"),
        (0x0331870C, "mov w1, w21"),
        (0x03081020, "cmp w0, #0x5e"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected imaging DPC call convention at {pc:#x}")
    dpc_tail = dpc_stub + 0x14
    dpc_end = emit_cave_insns(dpc_stub, [
        (enc_cmp_w_imm(20, 348), "cmp w20, #0x15c"),
        (enc_bcond(dpc_stub + 0x04, dpc_tail, 1), f"b.ne #{dpc_tail:#x}"),
        (enc_cmp_w_imm(0, 0x2A), "cmp w0, #0x2a"),
        (enc_bcond(dpc_stub + 0x0C, dpc_tail, 1), f"b.ne #{dpc_tail:#x}"),
        (enc_movz_w(0, 0x3C), "mov w0, #0x3c"),
        (enc_b(dpc_tail, 0x03081020), "b #0x3081020"),
    ], "ccd348.dpc")
    add_sec5_insn(0x03318710, "bl #0x3081020", enc_bl(0x03318710, dpc_stub),
                  f"bl #{dpc_stub:#x}", "ccd348.imaging_dpc")
    assert dpc_end == 0x016F5940, f"DPC stub shifts playback/PDAF: {dpc_end:#x}"

    # D. Section 6 in-camera playback mini-trampoline (3840x2880 4:3, compact 14-insn form)
    sec6_tramp_addr = dpc_end
    sec6_tbl_addr = sec6_tramp_addr + 14 * 4
    sec6_pairs = [
        (0x068F6E6C, enc_movz_w(0, 0), "sec6.068f6e6c"),
        (0x069F60DC, (2880 << 16) | 3840, "sec6.069f60dc"),
        (0x069F7118, (2880 << 16) | 3840, "sec6.069f7118"),
    ]
    stock_size = (3184 << 16) | 4776
    for (addr, _, label), expected in zip(sec6_pairs, (enc_movz_w(0, 1), stock_size, stock_size), strict=True):
        if gfx.unpack("<I", addr)[0] != expected:
            raise ValueError(f"Unexpected playback word at {label}")
    emit_cave_insns(
        sec6_tramp_addr,
        build_compact_trampoline_words(sec6_tramp_addr, layout.sec6_loader_target, sec6_tbl_addr),
        "sec6_tramp",
    )
    add_sec4_insn(
        layout.sec6_hook_addr,
        f"bl #{layout.sec6_loader_target:#x}",
        enc_bl(layout.sec6_hook_addr, sec6_tramp_addr),
        f"bl #{sec6_tramp_addr:#x}",
        "sec6_hook",
    )

    cur = sec6_tbl_addr
    for addr, val, desc in sec6_pairs:
        add_sec4(cur, 0, addr, f"sec6_tbl.addr({desc})")
        add_sec4(cur + 4, 0, val, f"sec6_tbl.val({desc})")
        cur += 8
    assert cur == OG_SEC6_TERMINATOR and gfx.unpack("<2I", cur) == (0, 0)
    cur += 8  # null terminator

    # E. Dynamic PDAF geometry structs + 9 CCD 348 PDAF stubs (4-byte aligned, no wasted pad)
    pdaf_pc = cur
    et_5190_54d0_addr = pdaf_pc
    for i, val in enumerate(struct.unpack("<4I", reference.pdaf_5190)):
        add_sec4(pdaf_pc + i * 4, 0, val, f"et_5190_54d0[{i}]")
    pdaf_pc += 16

    et_5330_addr = pdaf_pc
    for i, val in enumerate(struct.unpack("<4I", reference.pdaf_5330)):
        add_sec4(pdaf_pc + i * 4, 0, val, f"et_5330[{i}]")
    pdaf_pc += 16

    pdaf_code_start = pdaf_pc

    s1 = pdaf_pc
    s1_hit = s1 + 4 * 4
    pdaf_pc = emit_cave_insns(s1, [
        (enc_cmp_w_imm(21, 348), "cmp w21, #0x15c"),
        (enc_bcond(s1 + 0x04, s1_hit, 0), f"b.eq #{s1_hit:#x}"),
        (enc_add_x_reg(2, 2, 19), "add x2, x2, x19"),
        (enc_b(s1 + 0x0C, 0x03516D28), "b #0x3516d28"),
        (enc_adr(s1_hit + 0x00, 2, et_5190_54d0_addr), f"adr x2, #{et_5190_54d0_addr:#x}"),
        (enc_b(s1_hit + 0x04, 0x03516D28), "b #0x3516d28"),
    ], "pdaf_site1")
    add_sec5_insn(0x03516D24, "add x2, x2, x19", enc_b(0x03516D24, s1), f"b #{s1:#x}", "pdaf.site1")

    s2 = pdaf_pc
    s2_hit = s2 + 4 * 4
    pdaf_pc = emit_cave_insns(s2, [
        (enc_mov_x(19, 1), "mov x19, x1"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s2 + 0x08, s2_hit, 0), f"b.eq #{s2_hit:#x}"),
        (enc_b(s2 + 0x0C, 0x03517EDC), "b #0x3517edc"),
        (enc_adr(s2 + 0x10, 0, et_5190_54d0_addr), f"adr x0, #{et_5190_54d0_addr:#x}"),
        (enc_b(s2 + 0x14, 0x03517EF0), "b #0x3517ef0"),
    ], "pdaf_p2")
    add_sec5_insn(0x03517ED8, "mov x19, x1", enc_b(0x03517ED8, s2), f"b #{s2:#x}", "pdaf.p2")

    s3 = pdaf_pc
    s3_miss = s3 + 4 * 4
    pdaf_pc = emit_cave_insns(s3, [
        (enc_cmp_w_imm(21, 348), "cmp w21, #0x15c"),
        (enc_bcond(s3 + 0x04, s3_miss, 1), f"b.ne #{s3_miss:#x}"),
        (enc_adr(s3 + 0x08, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s3 + 0x14, 0x0350DC9C), "b #0x350dc9c"),
    ], "pdaf_p3")
    add_sec5_insn(0x0350DC98, "add x2, x0, x1", enc_b(0x0350DC98, s3), f"b #{s3:#x}", "pdaf.p3")

    s4 = pdaf_pc
    s4_miss = s4 + 4 * 4
    pdaf_pc = emit_cave_insns(s4, [
        (enc_cmp_w_imm(25, 348), "cmp w25, #0x15c"),
        (enc_bcond(s4 + 0x04, s4_miss, 1), f"b.ne #{s4_miss:#x}"),
        (enc_adr(s4 + 0x08, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(3, 0), "mov x3, #0"),
        (enc_add_x_reg(2, 3, 1), "add x2, x3, x1"),
        (enc_b(s4 + 0x14, 0x03511874), "b #0x3511874"),
    ], "pdaf_p4")
    add_sec5_insn(0x03511870, "add x2, x3, x1", enc_b(0x03511870, s4), f"b #{s4:#x}", "pdaf.p4")

    s5 = pdaf_pc
    s5_miss = s5 + 4 * 4
    pdaf_pc = emit_cave_insns(s5, [
        (enc_cmp_w_imm(25, 348), "cmp w25, #0x15c"),
        (enc_bcond(s5 + 0x04, s5_miss, 1), f"b.ne #{s5_miss:#x}"),
        (enc_adr(s5 + 0x08, 2, et_5190_54d0_addr), f"adr x2, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(3, 0, 2), "add x3, x0, x2"),
        (enc_b(s5 + 0x14, 0x03511944), "b #0x3511944"),
    ], "pdaf_p5")
    add_sec5_insn(0x03511940, "add x3, x0, x2", enc_b(0x03511940, s5), f"b #{s5:#x}", "pdaf.p5")

    s6 = pdaf_pc
    s6_miss = s6 + 5 * 4
    pdaf_pc = emit_cave_insns(s6, [
        (enc_ldr_w_uimm(4, 21, 0x40), "ldr w4, [x21, #0x40]"),
        (enc_cmp_w_imm(4, 348), "cmp w4, #0x15c"),
        (enc_bcond(s6 + 0x08, s6_miss, 1), f"b.ne #{s6_miss:#x}"),
        (enc_adr(s6 + 0x0C, 1, et_5190_54d0_addr), f"adr x1, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s6 + 0x18, 0x03512450), "b #0x3512450"),
    ], "pdaf_p6")
    add_sec5_insn(0x0351244C, "add x2, x0, x1", enc_b(0x0351244C, s6), f"b #{s6:#x}", "pdaf.p6")

    s7 = pdaf_pc
    s7_miss = s7 + 5 * 4
    pdaf_pc = emit_cave_insns(s7, [
        (enc_ldr_w_uimm(4, 21, 0x40), "ldr w4, [x21, #0x40]"),
        (enc_cmp_w_imm(4, 348), "cmp w4, #0x15c"),
        (enc_bcond(s7 + 0x08, s7_miss, 1), f"b.ne #{s7_miss:#x}"),
        (enc_adr(s7 + 0x0C, 1, et_5330_addr), f"adr x1, #{et_5330_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s7 + 0x18, 0x03512488), "b #0x3512488"),
    ], "pdaf_p7")
    add_sec5_insn(0x03512484, "add x2, x0, x1", enc_b(0x03512484, s7), f"b #{s7:#x}", "pdaf.p7")

    s8 = pdaf_pc
    s8_miss = s8 + 5 * 4
    pdaf_pc = emit_cave_insns(s8, [
        (enc_ldr_w_uimm(2, 21, 0x40), "ldr w2, [x21, #0x40]"),
        (enc_cmp_w_imm(2, 348), "cmp w2, #0x15c"),
        (enc_bcond(s8 + 0x08, s8_miss, 1), f"b.ne #{s8_miss:#x}"),
        (enc_adr(s8 + 0x0C, 0, et_5330_addr), f"adr x0, #{et_5330_addr:#x}"),
        (enc_movz_x(1, 0), "mov x1, #0"),
        (enc_add_x_reg(2, 1, 0), "add x2, x1, x0"),
        (enc_b(s8 + 0x18, 0x03514934), "b #0x3514934"),
    ], "pdaf_p8")
    add_sec5_insn(0x03514930, "add x2, x1, x0", enc_b(0x03514930, s8), f"b #{s8:#x}", "pdaf.p8")

    s9 = pdaf_pc
    s9_miss = s9 + 5 * 4
    pdaf_pc = emit_cave_insns(s9, [
        (enc_ldr_w_uimm(2, 28, 0x14), "ldr w2, [x28, #0x14]"),
        (enc_cmp_w_imm(2, 348), "cmp w2, #0x15c"),
        (enc_bcond(s9 + 0x08, s9_miss, 1), f"b.ne #{s9_miss:#x}"),
        (enc_adr(s9 + 0x0C, 1, et_5190_54d0_addr), f"adr x1, #{et_5190_54d0_addr:#x}"),
        (enc_movz_x(0, 0), "mov x0, #0"),
        (enc_add_x_reg(2, 0, 1), "add x2, x0, x1"),
        (enc_b(s9 + 0x18, 0x0352A8E4), "b #0x352a8e4"),
    ], "pdaf_p9")
    add_sec5_insn(0x0352A8E0, "add x2, x0, x1", enc_b(0x0352A8E0, s9), f"b #{s9:#x}", "pdaf.p9")

    # Profile 60 / CCD 348 AF & geometry stubs
    s_c2 = pdaf_pc
    s_c2_hit = s_c2 + 4 * 4
    pdaf_pc = emit_cave_insns(s_c2, [
        (enc_cmp_w_imm(0, TARGET_PROF), "cmp w0, #0x3c"),
        (enc_bcond(s_c2 + 0x04, s_c2_hit, 0), f"b.eq #{s_c2_hit:#x}"),
        (enc_sub_w_imm(0, 0, 0x16), "sub w0, w0, #0x16"),
        (enc_b(s_c2 + 0x0C, 0x0333B7F4), "b #0x333b7f4"),
        (enc_movz_w(0, 1), "mov w0, #1"),
        (enc_b(s_c2_hit + 0x04, 0x0333B7FC), "b #0x333b7fc"),
    ], "prof60_col2_is_movie_af")
    add_sec5_insn(0x0333B7F0, "sub w0, w0, #0x16", enc_b(0x0333B7F0, s_c2), f"b #{s_c2:#x}", "prof60.col2")

    s_c3 = pdaf_pc
    s_c3_hit = s_c3 + 4 * 4
    pdaf_pc = emit_cave_insns(s_c3, [
        (enc_cmp_w_imm(2, TARGET_PROF), "cmp w2, #0x3c"),
        (enc_bcond(s_c3 + 0x04, s_c3_hit, 0), f"b.eq #{s_c3_hit:#x}"),
        (enc_sub_w_imm(2, 2, 0x21), "sub w2, w2, #0x21"),
        (enc_b(s_c3 + 0x0C, 0x0333B7CC), "b #0x333b7cc"),
        (enc_movz_w(0, 0xFC0), "mov w0, #0xfc0"),
        (enc_b(s_c3_hit + 0x04, 0x0333B7B0), "b #0x333b7b0"),
    ], "prof60_col3_333b764")
    add_sec5_insn(0x0333B7C8, "sub w2, w2, #0x21", enc_b(0x0333B7C8, s_c3), f"b #{s_c3:#x}", "prof60.col3")

    s_c5 = pdaf_pc
    s_c5_hit = s_c5 + 4 * 4
    pdaf_pc = emit_cave_insns(s_c5, [
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_c5 + 0x04, s_c5_hit, 0), f"b.eq #{s_c5_hit:#x}"),
        (enc_bl(s_c5 + 0x08, 0x03339828), "bl #0x3339828"),
        (enc_b(s_c5 + 0x0C, 0x0352A5DC), "b #0x352a5dc"),
        (enc_b(s_c5 + 0x10, 0x0352A6A4), "b #0x352a6a4"),
    ], "prof60_col5_52a5c4")
    add_sec5_insn(0x0352A5D8, "bl #0x3339828", enc_b(0x0352A5D8, s_c5), f"b #{s_c5:#x}", "prof60.col5")

    s_c6 = pdaf_pc
    s_c6_hit = s_c6 + 4 * 4
    pdaf_pc = emit_cave_insns(s_c6, [
        (enc_cmp_w_imm(19, TARGET_PROF), "cmp w19, #0x3c"),
        (enc_bcond(s_c6 + 0x04, s_c6_hit, 0), f"b.eq #{s_c6_hit:#x}"),
        (enc_cmp_w_imm(19, 0x22), "cmp w19, #0x22"),
        (enc_b(s_c6 + 0x0C, 0x0330231C), "b #0x330231c"),
        (enc_movz_w(0, 0xF), "mov w0, #0xf"),
        (enc_b(s_c6_hit + 0x04, 0x0330212C), "b #0x330212c"),
    ], "prof60_col6_3302098")
    add_sec5_insn(0x03302318, "cmp w19, #0x22", enc_b(0x03302318, s_c6), f"b #{s_c6:#x}", "prof60.col6")

    # Movie + S1/AF-ON FOV Crop Fix (23.98P / 24.00P / 25.00P / 29.97P -> zero FOV jump)
    # Guard ALL four UI selectors (mode=0x2d, movie_size=15, movie_aspect=1, fps=1..4) so stock
    # 35mm 4.8K 16:9 (movie_size=15, movie_aspect=2) keeps its exact 35mm crop FOV during S1/AF-ON.
    s_fov = pdaf_pc
    s_fov_hit = s_fov + 17 * 4
    s_fov_orig = s_fov + 18 * 4
    pdaf_pc = emit_cave_insns(s_fov, [
        (enc_cmp_w_imm(19, 0x13), "cmp w19, #0x13"),
        (enc_bcond(s_fov + 0x04, s_fov_orig, 1), f"b.ne #{s_fov_orig:#x}"),
        (enc_adrp(s_fov + 0x08, 0, 0x05873000), "adrp x0, #0x5873000"),
        (enc_ldr_w_uimm(0, 0, 0x938), "ldr w0, [x0, #0x938]"),
        (enc_cmp_w_imm(0, 348), "cmp w0, #0x15c"),
        (enc_bcond(s_fov + 0x14, s_fov_hit, 0), f"b.eq #{s_fov_hit:#x}"),
        (enc_adrp(s_fov + 0x18, 0, 0x0297C000), "adrp x0, #0x297c000"),
        (enc_ldr_w_uimm(1, 0, 0x28), "ldr w1, [x0, #0x28]"),
        (enc_cmp_w_imm(1, 0x2D), "cmp w1, #0x2d"),
        (enc_ldr_w_uimm(1, 0, 0x13C), "ldr w1, [x0, #0x13c]"),
        (enc_ccmp_w_imm(1, 15, 0, 0), "ccmp w1, #0xf, #0, eq"),
        (enc_ldr_w_uimm(1, 0, 0x144), "ldr w1, [x0, #0x144]"),
        (enc_ccmp_w_imm(1, 1, 0, 0), "ccmp w1, #1, #0, eq"),
        (enc_ldr_w_uimm(1, 0, 0x690), "ldr w1, [x0, #0x690]"),
        (enc_sub_w_imm(1, 1, 1), "sub w1, w1, #1"),
        (enc_ccmp_w_imm(1, 3, 2, 0), "ccmp w1, #3, #2, eq"),
        (enc_bcond(s_fov + 0x40, s_fov_orig, 8), f"b.hi #{s_fov_orig:#x}"),
        (enc_b(s_fov + 0x44, 0x03302C34), "b #0x3302c34"),
        (enc_cmp_w_imm(19, 0x13), "cmp w19, #0x13"),
        (enc_b(s_fov + 0x4C, 0x03302C28), "b #0x3302c28"),
    ], "og_fov_3302bd8")
    add_sec5_insn(0x03302C24, "cmp w19, #0x13", enc_b(0x03302C24, s_fov), f"b #{s_fov:#x}", "og_fov_3302c24")

    # 25.00P & 29.97P CCD-pair routing (`0x0340A4A8` inside `0x0340A44C`, sole reader of `[row+0xc]`).
    # Redirects `ek=0x15ee5` (25.00P) -> `0x15ee3` (Pair 54 -> CCD 348) and
    # `ek=0x15ee6` (29.97P) -> `0x15ee4` (Pair 55 -> CCD 348) across all 92x2 sub-modes without
    # touching NOR/NVRAM or Pair 52/53. W1 is dead (overwritten at 0x0340A4AC) and W4 is scratch.
    for pc, expected in (
        (CCD_PAIR_KEY_LOAD + 0x00, "ldr w3, [x2, #0xc]"),
        (CCD_PAIR_KEY_LOAD + 0x04, "mov x1, #0"),
        (CCD_PAIR_KEY_LOAD + 0x08, "bfxil x1, x3, #0, #0x20"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected CCD pair key load at {pc:#x}")
    s_ccd = pdaf_pc
    pdaf_pc = emit_cave_insns(s_ccd, [
        (enc_ldr_w_uimm(3, 2, 0x0C), "ldr w3, [x2, #0xc]"),
        (enc_sub_w_imm_lsl12(1, 3, 0x15), "sub w1, w3, #0x15, lsl #12"),
        (enc_sub_w_imm(1, 1, 0xEE5), "sub w1, w1, #0xee5"),
        (enc_cmp_w_imm(1, 1), "cmp w1, #1"),
        (enc_sub_w_imm(4, 3, 2), "sub w4, w3, #2"),
        (enc_csel_w(3, 4, 3, 9), "csel w3, w4, w3, ls"),
        (enc_b(s_ccd + 0x18, CCD_PAIR_KEY_LOAD + 4), f"b #{CCD_PAIR_KEY_LOAD + 4:#x}"),
    ], "og_ccd_pair_340a4a8")
    add_sec5_insn(
        CCD_PAIR_KEY_LOAD,
        "ldr w3, [x2, #0xc]",
        enc_b(CCD_PAIR_KEY_LOAD, s_ccd),
        f"b #{s_ccd:#x}",
        "og_ccd_pair_340a4a8",
    )

    # Dynamic CCD 348 fps_tier override for all 3 sole readers of `CCD_RECEIVER_MAP + 0x0C`:
    #   - `0x03337A10` (`get_fps_num` -> IBIS phase sync `0x03492D90`, IBIS/AE exposure `0x03494E50`)
    #   - `0x03337A44` (`get_fps_den` -> TG `0x034B37D0`)
    #   - `0x03337AE4` (`get_fps_tier` -> MOVDC `0x034CDB40`/`0x034D6468`, 10 AE/sensor callers)
    # Maps VA_UI_MOVIE_FPS (`0x0297C690`): 3 (25P) -> tier 6 (25/2500), 4 (29.97P) -> tier 8 (30/3000),
    # else -> stock tier 5 (24/2400). Preserves x3..x30 & leaves all other 518 CCDs 100% stock.
    for pc, expected in (
        (CCD_FPS_NUM_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_NUM_FN + 0x18, "cmp w0, #0x1a"),
        (CCD_FPS_DEN_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_DEN_FN + 0x18, "cmp w0, #0x1a"),
        (CCD_FPS_TIER_FN + 0x00, "mov w0, w0"),
        (CCD_FPS_TIER_FN + 0x18, "ret"),
    ):
        if disasm_one(pc, gfx.unpack("<I", pc)[0]) != expected:
            raise ValueError(f"Unexpected fps_tier getter at {pc:#x}")
    s_fps_num = pdaf_pc
    s_fps_den = s_fps_num + 0x14
    s_fps_tier = s_fps_num + 0x28
    og_tier = s_fps_num + 0x34
    chk_4 = s_fps_num + 0x4C
    disp = s_fps_num + 0x58
    to_num = s_fps_num + 0x68
    to_den = s_fps_num + 0x6C
    miss_tier = s_fps_num + 0x70
    pdaf_pc = emit_cave_insns(s_fps_num, [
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
        (0x34000082, f"cbz w2, #{to_num:#x}"),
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
    assert pdaf_pc <= 0x016F5C00 and pdaf_pc <= CAVE_END, f"Cave overflow: {pdaf_pc:#x} > 0x016f5c00"

    # Header = count[31:27] | destination[26:2] | stride_minus_1[1:0].
    # count in 1..31: 32-bit run with stride in {4, 8, 12, 16}.
    # count == 0: compact u16 `(delta_words << 8) | byte_val` stream from `destination`, ended by 0x0000.
    # Preserve the loader call at +0x0C, W19 status and chain slot at +0x34.
    # Branch past the epilogue for the inner loops. Every word still receives
    # the stock patcher's DC/DSB/IC sequence, even across cache lines.
    t = TRAMPOLINE_ADDR
    table = t + 0xB0
    loader = layout.sec5_loader_target
    tramp_end = emit_cave_insns(t, [
        (0xA9BE7BFD, "stp x29, x30, [sp, #-0x20]!"),
        (0x910003FD, "mov x29, sp"),
        (0xF9000BF3, "str x19, [sp, #0x10]"),
        (enc_bl(t + 0x0C, loader), f"bl #{loader:#x}"),
        (0x2A0003F3, "mov w19, w0"),
        (enc_adr(t + 0x14, 0, table), f"adr x0, #{table:#x}"),
        (0xB8404401, "ldr w1, [x0], #4"),
        (0x340000A1, f"cbz w1, #{t + 0x30:#x}"),
        (0x531B7C23, "lsr w3, w1, #0x1b"),
        (0x12000424, "and w4, w1, #3"),
        (0x121E6021, "and w1, w1, #0x7fffffc"),
        (enc_b(t + 0x2C, t + 0x50), f"b #{t + 0x50:#x}"),
        (0xD5033B9F, "dsb ish"),
        (0xD508711F, "ic ialluis"),
        (0xD5033B9F, "dsb ish"),
        (0xD5033FDF, "isb"),
        (0x2A1303E0, "mov w0, w19"),
        (0xF9400BF3, "ldr x19, [sp, #0x10]"),
        (0xA8C27BFD, "ldp x29, x30, [sp], #0x20"),
        (0xD65F03C0, "ret"),
        (0x34000163, f"cbz w3, #{t + 0x7c:#x}"),
        (0xB8404402, "ldr w2, [x0], #4"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (0x91001021, "add x1, x1, #4"),
        (0x0B040821, "add w1, w1, w4, lsl #2"),
        (0x71000463, "subs w3, w3, #1"),
        (enc_bcond(t + 0x74, t + 0x54, 1), f"b.ne #{t + 0x54:#x}"),
        (enc_b(t + 0x78, t + 0x18), f"b #{t + 0x18:#x}"),
        (0x78402402, "ldrh w2, [x0], #2"),
        (0x34000122, f"cbz w2, #{t + 0xa4:#x}"),
        (0x53087C44, "lsr w4, w2, #8"),
        (0x8B244821, "add x1, x1, w4, uxtw #2"),
        (0x12001C42, "and w2, w2, #0xff"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (enc_b(t + 0xA0, t + 0x7C), f"b #{t + 0x7c:#x}"),
        (0x91000C00, "add x0, x0, #3"),
        (0x927EF400, "and x0, x0, #0xfffffffffffffffc"),
        (enc_b(t + 0xAC, t + 0x18), f"b #{t + 0x18:#x}"),
    ], "sec5_tramp")
    assert tramp_end == table
    hook = layout.sec5_hook_addr
    add_sec4_insn(hook, f"bl #{loader:#x}", enc_bl(hook, t), f"bl #{t:#x}", "sec5_hook")

    sec5_pairs = [(addr, val, desc) for addr, (_, val, desc) in sorted(sec5_map.items())]
    assert len(sec5_pairs) == total_sec5_writes
    for addr, _val, _desc in sec5_pairs:
        if not 0 < addr < 1 << 27 or DPC_TABLE_START <= addr < DPC_TABLE_END or 0x0379AFC0 <= addr < 0x0379C608:
            raise ValueError(f"Invalid or protected Section 5 destination {addr:#x}")

    spi_lo = SPI_BANKS_BASE + TARGET_SPI_BANK * 410 * 4
    spi_hi = spi_lo + 410 * 4
    non_spi = [p for p in sec5_pairs if not (spi_lo <= p[0] < spi_hi)]
    spi_only = [p for p in sec5_pairs if spi_lo <= p[0] < spi_hi]

    cur = table
    i = 0
    while i < len(non_spi):
        start = non_spi[i][0]
        end = i + 1
        stride = 4
        if end < len(non_spi) and (non_spi[end][0] - start) in (4, 8, 12, 16):
            stride = non_spi[end][0] - start
        while end < min(i + 31, len(non_spi)) and non_spi[end][0] == start + stride * (end - i):
            end += 1
        if cur + 4 * (1 + end - i) > OG_SEC5_TERMINATOR:
            raise ValueError("Section 5 run table would overlap OB code")
        add_sec4(cur, 0, ((end - i) << 27) | start | ((stride // 4) - 1), f"sec5_run@{start:#x}")
        cur += 4
        for _addr, val, desc in non_spi[i:end]:
            add_sec4(cur, 0, val, f"sec5_tbl.val({desc})")
            cur += 4
        i = end

    # Emit SPI bank 46 diffs as a compact u16 `(delta_words << 8) | byte_val` stream (count == 0 header)
    if spi_only:
        u16_items: List[int] = []
        prev_addr = spi_lo - 4
        for addr, val, desc in spi_only:
            delta_words = (addr - prev_addr) // 4
            if not (1 <= delta_words <= 255 and 0 <= val <= 0xFF):
                raise ValueError(f"SPI u16 out of range for {desc}: delta={delta_words} val={val:#x}")
            u16_items.append((delta_words << 8) | val)
            prev_addr = addr
        u16_items.append(0)  # sentinel
        if len(u16_items) % 2:
            u16_items.append(0)  # pad to 4-byte boundary
        if cur + 4 + len(u16_items) * 2 > OG_SEC5_TERMINATOR:
            raise ValueError("Section 5 SPI u16 stream would overlap OB code")
        add_sec4(cur, 0, spi_lo - 4, "sec5_u16_spi46.hdr")
        cur += 4
        for idx in range(0, len(u16_items), 2):
            add_sec4(cur, 0, u16_items[idx] | (u16_items[idx + 1] << 16), f"sec5_u16_spi46[{idx//2}]")
            cur += 4
    if cur != OG_SEC5_TERMINATOR or gfx.unpack("<2I", cur) != (0, 0):
        raise ValueError(f"Invalid OG Section 5 terminator at {cur:#x}")

    # F. Direct Section 4 table & branch edits
    # 1. UI menu FPS rule matrix (`0x01709CF0`, Row 5: pixel_aspect=13 = 35mm 4.8K 3:2)
    #    Unlock 25.00P & 29.97P and clamp 50P->25P, 59.94P->29.97P identically to Row 6 (16:9).
    rule_row5 = UI_FPS_RULE_TABLE + 5 * 9 * 4
    rule_row6 = UI_FPS_RULE_TABLE + 6 * 9 * 4
    assert gfx.unpack("<9I", rule_row5) == (0x7FFFFFFE, 13, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 1, 0, 1, 0)
    assert gfx.unpack("<9I", rule_row6) == (0x7FFFFFFE, 17, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 2, 3)
    for col, (old_v, new_v) in enumerate(((1, 0x7FFFFFFE), (0, 0x7FFFFFFE), (1, 2), (0, 3)), 5):
        add_sec4(rule_row5 + col * 4, old_v, new_v, f"ui_fps_rule.r5[{col}]")

    # 2. Section 4 HDMI output mode selector (`0x014066DC`, case movie_size == 15):
    #    Accept aspect <= 2 (3:2 and 16:9) at 29.97P & 25.00P instead of rejecting aspect == 1.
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

    # 3. ProRes codec lookup (`0x01C6DB30` rows 362..367: 35mm 4.8K 29.97P/25P ProRes 422/HQ/LT)
    #    Widen aspect column (+0x10) from 2 (16:9) -> 11 (0x0B wildcard, already used by H.265 rows)
    #    so (aspect=1, 25P/29.97P) resolves cleanly without growing the 494-row table or altering 23.98/24P.
    for row_idx in range(362, 368):
        row = MOVIE_FMT_TABLE + row_idx * 0x3C
        w0, w1, w2, w3, w4, w5, w6 = gfx.unpack("<7I", row)
        assert (w0, w1, w4, w5, w6) == (2, 2, 2, 2, 15) and w2 == w3 and w2 in (0, 1, 2)
        add_sec4(row + 0x10, 2, 11, f"movie_fmt[{row_idx}].aspect_wildcard")

    # 4. GEOMETRY rows 14/18 + DIM + CODEC rows 132..137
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

    # Validate zero FP/SIMD across all emitted cave code spans
    for name, start_va, end_va in (
        ("pre_cave", CAVE_PRE_START, pre_pc),
        ("sec5_tramp", TRAMPOLINE_ADDR, table),
        ("ccd348.ob_y", ob_stub, ob_end),
        ("ccd348.gf", gf, gf_end),
        ("ccd348.isp", isp_stub, isp_end),
        ("ccd348.dpc", dpc_stub, dpc_end),
        ("sec6_tramp", sec6_tramp_addr, sec6_tbl_addr),
        ("pdaf_fov_stubs", pdaf_code_start, pdaf_pc),
    ):
        raw_cave = b"".join(struct.pack("<I", sec4_map[a][1]) for a in range(start_va, end_va, 4))
        errs = validate_cave_instructions(start_va, raw_cave, require_no_fp=True)
        assert not errs, f"{name} FP/alignment check failed: {errs}"

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n, _) in sorted(sec4_map.items())]
    meta = {
        "version": version,
        "words": len(all_words),
        "sec5_writes": len(sec5_pairs),
        "sec6_writes": len(sec6_pairs),
        "cave_end": hex(pdaf_pc),
        "cave_free_bytes": CAVE_END - pdaf_pc,
    }
    return all_words, sec5_pairs, meta
