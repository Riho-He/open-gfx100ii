"""Clean-room builder for GFX100 II 8K 1x1 -> 4K 30P hardware oversampling (v2.50 & v2.51).

Rewires the isolated `Premista 5.4K` menu slot (`movie_size = 16`, `movie_aspect = 7`) to drive
unmodified stock `SPI 12` (`CCD 301..304`, `7680x4320`, true `1x1` zero line-skipping,
APS-H `1.5167x` crop) and hardware-downscale `7680x4320 -> 3840x2160` (`2.000x` exact integer
2x2 RZL2 box pre-decimation) at `23.98 / 24.00 / 25.00 / 29.97P` in both H.265 4:2:2 10-bit
and Apple ProRes (HQ / 422 / LT).

Zero vendor binaries embedded; operates purely on the user's locally supplied official `.DAT`.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Dict, List, Tuple

from .aarch64 import (
    CAVE_END,
    CAVE_PRE_START,
    SEC4_INIT_HI,
    SEC4_INIT_LO,
    SEC5_INIT_HI,
    SEC5_INIT_LO,
    TRAMPOLINE_ADDR,
    TRAMPOLINE_TABLE,
    build_trampoline_words,
    disasm_one,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldr_w_uimm,
    enc_mov_w,
    enc_movz_w,
    enc_ubfiz_x,
    validate_cave_instructions,
)
from .firmware_dat import FirmwareImage

# Shared DRAM globals (identical in v2.50 & v2.51)
DRAM_MODE_ADDR = 0x0297C028        # 0x2D == Movie
DRAM_MOVIE_SIZE_ADDR = 0x0297C13C  # 16 == Premista 5.4K

# Section 4 data tables (byte-identical at same VAs in v2.50 & v2.51)
GEOMETRY_TABLE = 0x01B32450   # stride 40; row 3 = 8K UHD, row 13 = Premista 5.4K (exclusive)
DIM_WIDTH_TABLE = 0x01C7A220  # [size * 11 + asp] u32
DIM_HEIGHT_TABLE = 0x01C7A778 # [size * 11 + asp] u32
CODEC_TABLE = 0x01C7E638      # stride 0x40; rows 120..131 = Premista 5.4K ProRes

# Section 5 code & data tables (0-byte delta between v2.50 & v2.51)
MOVIE_CCD_PAIRS = 0x03869608       # stride 8; pairs 17..20 = Premista 5.4K (23.98/24/25/29.97P)
GEOM_PICK_SPI12_HOOK = 0x03094228  # `mov w20, #3` inside geometry selector 0x03094140
GEOM_PICK_RET = 0x030941E4
GEOM_PICK_NEXT = 0x03094234
FOV_PREMISTA_DIS = 0x03302C58      # `mov w20, #0xc` -> `#0x11` (row 17 = 1.5167x)
FOV_PREMISTA_STD = 0x03302C5C      # `mov w0, #3`    -> `#8`    (row 8  = 1.5167x)
AF_BOX_SEC5_HOOK = 0x0313F1A0      # `mov w21, w5` inside 0x0313F16C


@dataclass(frozen=True)
class VersionLayout:
    version: str
    tag: str
    sec5_hook_addr: int
    sec5_loader_target: int
    asp_hook_addr: int
    asp_16_9_target: int
    af_box_sec4_hook: int


LAYOUTS: Dict[str, VersionLayout] = {
    "2.50": VersionLayout(
        version="2.50",
        tag="v250",
        sec5_hook_addr=0x015D71FC,
        sec5_loader_target=0x0158F288,
        asp_hook_addr=0x015EA0EC,
        asp_16_9_target=0x015EA114,
        af_box_sec4_hook=0x015E8164,
    ),
    "2.51": VersionLayout(
        version="2.51",
        tag="v251",
        sec5_hook_addr=0x015D7204,
        sec5_loader_target=0x0158F290,
        asp_hook_addr=0x015EA0F4,
        asp_16_9_target=0x015EA11C,
        af_box_sec4_hook=0x015E816C,
    ),
}


def build_oversampled_4k(gfx: FirmwareImage, version: str) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize standalone Section 4 RAM patch words for `8K 1x1 -> 4K 30P`."""
    if version not in LAYOUTS:
        raise ValueError(f"Unsupported firmware version for oversampled-4k: {version}")
    layout = LAYOUTS[version]
    sec4_map: Dict[int, Tuple[int, int, str]] = {}
    sec5_map: Dict[int, Tuple[int, int, str]] = {}

    def add_sec4(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC4_INIT_LO <= addr < SEC4_INIT_HI, hex(addr)
        assert addr not in sec4_map, f"dup sec4 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"[{layout.tag}] {desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        sec4_map[addr] = (got, new_val, desc)

    def add_sec4_insn(addr: int, expected_asm: str, new_word: int, want_asm: str, desc: str) -> None:
        got = gfx.unpack("<I", addr)[0]
        got_asm = disasm_one(addr, got)
        assert got_asm == expected_asm, f"[{layout.tag}] {desc} @ {addr:#x}: got '{got_asm}', want '{expected_asm}'"
        new_asm = disasm_one(addr, new_word)
        assert new_asm == want_asm, f"[{layout.tag}] {desc} @ {addr:#x}: enc '{new_asm}', want '{want_asm}'"
        add_sec4(addr, got, new_word, f"{desc}: {got_asm} -> {new_asm}")

    def emit_cave_insns(start_addr: int, pairs: List[Tuple[int, str]], label: str) -> int:
        pc = start_addr
        for word, want_asm in pairs:
            got_asm = disasm_one(pc, word)
            assert got_asm == want_asm, f"[{layout.tag}] {label} @ {pc:#x}: got '{got_asm}', want '{want_asm}'"
            add_sec4(pc, 0, word, f"{label}@{pc:#x}")
            pc += 4
        return pc

    def add_sec5_u32(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC5_INIT_LO <= addr < SEC5_INIT_HI, hex(addr)
        assert addr not in sec5_map, f"dup sec5 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"[{layout.tag}] {desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        assert got != new_val, f"[{layout.tag}] {desc}: no-op"
        sec5_map[addr] = (got, new_val, desc)

    def add_sec5_insn(addr: int, expected_asm: str, new_word: int, want_asm: str, desc: str) -> None:
        got = gfx.unpack("<I", addr)[0]
        got_asm = disasm_one(addr, got)
        assert got_asm == expected_asm, f"[{layout.tag}] {desc} @ {addr:#x}: got '{got_asm}', want '{expected_asm}'"
        new_asm = disasm_one(addr, new_word)
        assert new_asm == want_asm, f"[{layout.tag}] {desc} @ {addr:#x}: enc '{new_asm}', want '{want_asm}'"
        add_sec5_u32(addr, got, new_word, f"{desc}: {got_asm} -> {new_asm}")

    # 1. Section 4 pre-trampoline cave (0x016F5368 .. 0x016F5400): LiveView 16:9 + AF Box 16:9
    pre_pc = CAVE_PRE_START

    s_asp = pre_pc
    s_asp_orig = s_asp + 8 * 4
    pre_pc = emit_cave_insns(s_asp, [
        (enc_adrp(s_asp + 0x00, 2, 0x0297C000), "adrp x2, #0x297c000"),
        (enc_ldr_w_uimm(3, 2, 0x28), "ldr w3, [x2, #0x28]"),
        (enc_cmp_w_imm(3, 0x2D), "cmp w3, #0x2d"),
        (enc_bcond(s_asp + 0x0C, s_asp_orig, 1), f"b.ne #{s_asp_orig:#x}"),
        (enc_ldr_w_uimm(3, 2, 0x13C), "ldr w3, [x2, #0x13c]"),
        (enc_cmp_w_imm(3, 16), "cmp w3, #0x10"),
        (enc_bcond(s_asp + 0x18, s_asp_orig, 1), f"b.ne #{s_asp_orig:#x}"),
        (enc_b(s_asp + 0x1C, layout.asp_16_9_target), f"b #{layout.asp_16_9_target:#x}"),
        (enc_movz_w(1, 9), "mov w1, #9"),
        (enc_b(s_asp + 0x24, layout.asp_hook_addr + 4), f"b #{layout.asp_hook_addr + 4:#x}"),
    ], "asp_16_9_stub")
    add_sec4_insn(
        layout.asp_hook_addr,
        "mov w1, #9",
        enc_b(layout.asp_hook_addr, s_asp),
        f"b #{s_asp:#x}",
        "sec4.asp_16_9_hook",
    )

    s_af4 = pre_pc
    s_af4_done = s_af4 + 10 * 4
    pre_pc = emit_cave_insns(s_af4, [
        (enc_cmp_w_imm(21, 7), "cmp w21, #7"),
        (enc_bcond(s_af4 + 0x04, s_af4_done, 1), f"b.ne #{s_af4_done:#x}"),
        (enc_adrp(s_af4 + 0x08, 2, 0x0297C000), "adrp x2, #0x297c000"),
        (enc_ldr_w_uimm(6, 2, 0x28), "ldr w6, [x2, #0x28]"),
        (enc_cmp_w_imm(6, 0x2D), "cmp w6, #0x2d"),
        (enc_bcond(s_af4 + 0x14, s_af4_done, 1), f"b.ne #{s_af4_done:#x}"),
        (enc_ldr_w_uimm(6, 2, 0x13C), "ldr w6, [x2, #0x13c]"),
        (enc_cmp_w_imm(6, 16), "cmp w6, #0x10"),
        (enc_bcond(s_af4 + 0x20, s_af4_done, 1), f"b.ne #{s_af4_done:#x}"),
        (enc_movz_w(21, 2), "mov w21, #2"),
        (enc_ubfiz_x(21, 21, 4, 32), "ubfiz x21, x21, #4, #0x20"),
        (enc_b(s_af4 + 0x2C, layout.af_box_sec4_hook + 4), f"b #{layout.af_box_sec4_hook + 4:#x}"),
    ], "af_box_sec4_stub")
    add_sec4_insn(
        layout.af_box_sec4_hook,
        "ubfiz x21, x21, #4, #0x20",
        enc_b(layout.af_box_sec4_hook, s_af4),
        f"b #{s_af4:#x}",
        "sec4.af_box_hook",
    )
    assert pre_pc <= TRAMPOLINE_ADDR, f"Pre-trampoline cave overflow: {pre_pc:#x} > {TRAMPOLINE_ADDR:#x}"

    # 2. Section 5 post-decompression trampoline (0x016F5400 .. 0x016F5450)
    tramp_end = emit_cave_insns(
        TRAMPOLINE_ADDR,
        build_trampoline_words(TRAMPOLINE_ADDR, layout.sec5_loader_target, TRAMPOLINE_TABLE),
        "sec5_tramp",
    )
    assert tramp_end == TRAMPOLINE_TABLE
    add_sec4_insn(
        layout.sec5_hook_addr,
        f"bl #{layout.sec5_loader_target:#x}",
        enc_bl(layout.sec5_hook_addr, TRAMPOLINE_ADDR),
        f"bl #{TRAMPOLINE_ADDR:#x}",
        "sec4.sec5_loader_hook",
    )

    # 3. Section 5 data & code patches (12 words total)
    for pair_idx, old_ccd, new_ccd, rate in (
        (17, 352, 304, "23.98p"),
        (18, 351, 303, "24.00p"),
        (19, 350, 302, "25.00p"),
        (20, 349, 301, "29.97p"),
    ):
        base = MOVIE_CCD_PAIRS + pair_idx * 8
        add_sec5_u32(base + 0, old_ccd, new_ccd, f"pair{pair_idx}[0]_{rate}:{old_ccd}->{new_ccd}")
        add_sec5_u32(base + 4, old_ccd, new_ccd, f"pair{pair_idx}[1]_{rate}:{old_ccd}->{new_ccd}")

    add_sec5_insn(FOV_PREMISTA_DIS, "mov w20, #0xc", enc_movz_w(20, 0x11), "mov w20, #0x11", "fov.premista_dis")
    add_sec5_insn(FOV_PREMISTA_STD, "mov w0, #3", enc_movz_w(0, 8), "mov w0, #8", "fov.premista_std")

    expected_sec5_count = 12
    sec5_tbl_end = TRAMPOLINE_TABLE + expected_sec5_count * 8 + 8
    stub_pc = (sec5_tbl_end + 15) & ~15

    s_geom = stub_pc
    s_geom_spi12 = s_geom + 3 * 4
    stub_pc = emit_cave_insns(s_geom, [
        (enc_cmp_w_imm(19, 0x24), "cmp w19, #0x24"),
        (enc_bcond(s_geom + 0x04, s_geom_spi12, 9), f"b.ls #{s_geom_spi12:#x}"),
        (enc_b(s_geom + 0x08, GEOM_PICK_NEXT), f"b #{GEOM_PICK_NEXT:#x}"),
        (enc_movz_w(20, 3), "mov w20, #3"),
        (enc_cmp_w_imm(23, 6), "cmp w23, #6"),
        (enc_movz_w(2, 13), "mov w2, #0xd"),
        (enc_csel_w(20, 2, 20, 0), "csel w20, w2, w20, eq"),
        (enc_b(s_geom + 0x1C, GEOM_PICK_RET), f"b #{GEOM_PICK_RET:#x}"),
    ], "geom_pick_spi12_stub")
    add_sec5_insn(
        GEOM_PICK_SPI12_HOOK,
        "mov w20, #3",
        enc_b(GEOM_PICK_SPI12_HOOK, s_geom),
        f"b #{s_geom:#x}",
        "sec5.geom_pick_spi12_hook",
    )

    s_af5 = stub_pc
    s_af5_done = s_af5 + 10 * 4
    stub_pc = emit_cave_insns(s_af5, [
        (enc_cmp_w_imm(5, 7), "cmp w5, #7"),
        (enc_bcond(s_af5 + 0x04, s_af5_done, 1), f"b.ne #{s_af5_done:#x}"),
        (enc_adrp(s_af5 + 0x08, 1, 0x0297C000), "adrp x1, #0x297c000"),
        (enc_ldr_w_uimm(2, 1, 0x28), "ldr w2, [x1, #0x28]"),
        (enc_cmp_w_imm(2, 0x2D), "cmp w2, #0x2d"),
        (enc_bcond(s_af5 + 0x14, s_af5_done, 1), f"b.ne #{s_af5_done:#x}"),
        (enc_ldr_w_uimm(2, 1, 0x13C), "ldr w2, [x1, #0x13c]"),
        (enc_cmp_w_imm(2, 16), "cmp w2, #0x10"),
        (enc_bcond(s_af5 + 0x20, s_af5_done, 1), f"b.ne #{s_af5_done:#x}"),
        (enc_movz_w(5, 2), "mov w5, #2"),
        (enc_mov_w(21, 5), "mov w21, w5"),
        (enc_b(s_af5 + 0x2C, AF_BOX_SEC5_HOOK + 4), f"b #{AF_BOX_SEC5_HOOK + 4:#x}"),
    ], "af_box_sec5_stub")
    add_sec5_insn(
        AF_BOX_SEC5_HOOK,
        "mov w21, w5",
        enc_b(AF_BOX_SEC5_HOOK, s_af5),
        f"b #{s_af5:#x}",
        "sec5.af_box_hook",
    )
    assert stub_pc <= CAVE_END, f"Cave overflow: {stub_pc:#x} > {CAVE_END:#x}"

    sec5_pairs = [(addr, val, desc) for addr, (_, val, desc) in sorted(sec5_map.items())]
    assert len(sec5_pairs) == expected_sec5_count
    cur = TRAMPOLINE_TABLE
    for addr, val, desc in sec5_pairs:
        add_sec4(cur, 0, addr, f"sec5_tbl.addr({desc})")
        add_sec4(cur + 4, 0, val, f"sec5_tbl.val({desc})")
        cur += 8
    assert cur + 8 == sec5_tbl_end and gfx.unpack("<2I", cur) == (0, 0)

    # 4. Direct Section 4 table edits (100% exclusive to Premista 5.4K)
    g13 = GEOMETRY_TABLE + 13 * 40
    assert gfx.unpack("<10I", g13) == (0, 10880, 2868, 5440, 2868, 1, 2, 1, 13, 206640)
    assert gfx.unpack("<10I", GEOMETRY_TABLE + 3 * 40) == (0, 7680, 4320, 7680, 4320, 1, 1, 1, 3, 205968)
    add_sec4(g13 + 0x04, 10880, 7680, "geom13.src_w")
    add_sec4(g13 + 0x08, 2868, 4320, "geom13.src_h")
    add_sec4(g13 + 0x0C, 5440, 3840, "geom13.dst_w")
    add_sec4(g13 + 0x10, 2868, 2160, "geom13.dst_h")
    add_sec4(g13 + 0x18, 2, 1, "geom13.v_sub")
    add_sec4(g13 + 0x24, 206640, 205968, "geom13.eeprom")

    add_sec4(DIM_WIDTH_TABLE + (16 * 11 + 7) * 4, 5440, 3840, "dim_w[16,7]")
    add_sec4(DIM_HEIGHT_TABLE + (16 * 11 + 7) * 4, 2868, 2160, "dim_h[16,7]")

    for row_idx in range(120, 132):
        row = CODEC_TABLE + row_idx * 0x40
        add_sec4(row + 0x10, 5440, 3840, f"codec[{row_idx}].w")
        add_sec4(row + 0x14, 2868, 2160, f"codec[{row_idx}].h")

    for name, start_va, end_va in (
        ("pre_cave", CAVE_PRE_START, pre_pc),
        ("trampoline", TRAMPOLINE_ADDR, TRAMPOLINE_TABLE),
        ("sec5_stubs", (sec5_tbl_end + 15) & ~15, stub_pc),
    ):
        raw_cave = b"".join(struct.pack("<I", sec4_map[a][1]) for a in range(start_va, end_va, 4))
        errs = validate_cave_instructions(start_va, raw_cave, require_no_fp=True)
        assert not errs, f"[{layout.tag}] {name} FP/alignment check failed: {errs}"

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n, _) in sorted(sec4_map.items())]
    meta = {
        "version": version,
        "words": len(all_words),
        "sec5_writes": len(sec5_pairs),
        "cave_end": hex(stub_pc),
        "cave_free_bytes": CAVE_END - stub_pc,
    }
    return all_words, sec5_pairs, meta
