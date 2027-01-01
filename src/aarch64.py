"""Pure-Python AArch64 instruction encoders, Capstone verifier, and memory-safety guards.

Zero vendor firmware bytes. Every emitted instruction is round-trip disassembled via Capstone
and verified to contain zero FP/AdvSIMD instructions (XP5 firmware runs with lazy/restricted
FP context in interrupt and early-boot paths).
"""

from __future__ import annotations

import struct
from typing import Iterable, List, Optional, Tuple

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs

_CS = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)

# GFX100 II (GXUP0006) Section 4 & Section 5 verified initialized address windows
SEC4_INIT_LO = 0x011C1000
SEC4_INIT_HI = 0x01DF6000
SEC4_RX_LO = 0x011C1000
SEC4_RX_HI = 0x016F6000
SEC5_INIT_LO = 0x02D13000
SEC5_INIT_HI = 0x0429F000

# Proven Section 4 all-zero RX code cave (identical in v2.50 & v2.51)
CAVE_PRE_START = 0x016F5368
TRAMPOLINE_ADDR = 0x016F5400
TRAMPOLINE_TABLE = 0x016F5450
CAVE_END = 0x016F6000

# Known firmware hazard windows that patches must never overlap
HAZARD_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x01DF6000, 0x02D12658),  # stream_00 active bump heap
    (0x05FA0200, 0x05FAE068),  # stream_02 boot-time memset(0) window
)


def _sign_extend(val: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (val & (sign - 1)) - (val & sign)


# ---------------------------------------------------------------------------
# Pure-Python AArch64 Encoders
# ---------------------------------------------------------------------------


def enc_nop() -> int:
    return 0xD503201F


def enc_movz_w(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 30 and 0 <= imm16 <= 0xFFFF
    return 0x52800000 | (imm16 << 5) | rd


def enc_movz_x(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 30 and 0 <= imm16 <= 0xFFFF
    return 0xD2800000 | (imm16 << 5) | rd


def enc_movn_w(rd: int, neg_val: int) -> int:
    inv = (~neg_val) & 0xFFFFFFFF
    assert 0 <= rd <= 30 and inv <= 0xFFFF
    return 0x12800000 | (inv << 5) | rd


def enc_mov_x(rd: int, rm: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rm <= 30
    return 0xAA0003E0 | (rm << 16) | rd


def enc_mov_w(rd: int, rm: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rm <= 30
    return 0x2A0003E0 | (rm << 16) | rd


def enc_add_x_reg(rd: int, rn: int, rm: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rn <= 30 and 0 <= rm <= 30
    return 0x8B000000 | (rm << 16) | (rn << 5) | rd


def enc_add_x_imm(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x91000000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_add_w_imm(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x11000000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_sub_w_imm(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x51000000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_subs_w_imm(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x71000000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_sub_w_imm_lsl12(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x51400000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_movk_w_lsl16(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 30 and 0 <= imm16 <= 0xFFFF
    return 0x72A00000 | (imm16 << 5) | rd


def enc_ccmp_w_imm(rn: int, imm5: int, nzcv: int, cond: int) -> int:
    assert 0 <= rn <= 30 and 0 <= imm5 <= 31 and 0 <= nzcv <= 15 and 0 <= cond <= 15
    return 0x7A400800 | (imm5 << 16) | (cond << 12) | (rn << 5) | nzcv


def enc_str_w_uimm(rt: int, rn: int, offset: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and offset % 4 == 0 and 0 <= offset < 0x4000
    return 0xB9000000 | ((offset >> 2) << 10) | (rn << 5) | rt


def enc_ldr_w_uimm(rt: int, rn: int, offset: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and offset % 4 == 0 and 0 <= offset < 0x4000
    return 0xB9400000 | ((offset >> 2) << 10) | (rn << 5) | rt


def enc_ldr_x_uimm(rt: int, rn: int, offset: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and offset % 8 == 0 and 0 <= offset < 0x8000
    return 0xF9400000 | ((offset >> 3) << 10) | (rn << 5) | rt


def enc_b(pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 != 0 or not (-(1 << 27) <= delta < (1 << 27)):
        raise ValueError(f"B target out of range: {pc:#x} -> {target:#x}")
    return 0x14000000 | ((delta >> 2) & 0x03FFFFFF)


def enc_bl(pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 != 0 or not (-(1 << 27) <= delta < (1 << 27)):
        raise ValueError(f"BL target out of range: {pc:#x} -> {target:#x}")
    return 0x94000000 | ((delta >> 2) & 0x03FFFFFF)


def enc_br(rn: int) -> int:
    assert 0 <= rn <= 30
    return 0xD61F0000 | (rn << 5)


def enc_bcond(pc: int, target: int, cond: int) -> int:
    delta = target - pc
    assert delta % 4 == 0 and -(1 << 20) <= delta < (1 << 20) and 0 <= cond <= 15, (hex(pc), hex(target))
    return 0x54000000 | (((delta >> 2) & 0x7FFFF) << 5) | cond


def enc_cbz_w(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    assert 0 <= rt <= 30 and delta % 4 == 0 and -(1 << 20) <= delta < (1 << 20), (hex(pc), hex(target))
    return 0x34000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def enc_cbnz_w(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    assert 0 <= rt <= 30 and delta % 4 == 0 and -(1 << 20) <= delta < (1 << 20), (hex(pc), hex(target))
    return 0x35000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def enc_cmp_w_imm(rn: int, imm12: int) -> int:
    assert 0 <= rn <= 30 and 0 <= imm12 <= 0xFFF
    return 0x7100001F | (imm12 << 10) | (rn << 5)


def enc_csel_w(rd: int, rn: int, rm: int, cond: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rn <= 31 and 0 <= rm <= 31 and 0 <= cond <= 15
    return 0x1A800000 | (rm << 16) | (cond << 12) | (rn << 5) | rd


def enc_adr(pc: int, rd: int, target: int) -> int:
    delta = target - pc
    assert -(1 << 20) <= delta < (1 << 20) and 0 <= rd <= 30, (hex(pc), hex(target))
    immlo = delta & 3
    immhi = (delta >> 2) & 0x7FFFF
    return 0x10000000 | (immlo << 29) | (immhi << 5) | rd


def enc_adrp(pc: int, rd: int, target_page: int) -> int:
    assert target_page % 0x1000 == 0 and 0 <= rd <= 30
    delta_pages = (target_page - (pc & ~0xFFF)) >> 12
    assert -(1 << 20) <= delta_pages < (1 << 20), (hex(pc), hex(target_page))
    immlo = delta_pages & 3
    immhi = (delta_pages >> 2) & 0x7FFFF
    return 0x90000000 | (immlo << 29) | (immhi << 5) | rd


def enc_ubfiz_x(rd: int, rn: int, lsb: int, width: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rn <= 30 and 1 <= lsb <= 63 and 1 <= width <= 64 - lsb
    immr = (64 - lsb) & 63
    imms = width - 1
    return 0xD3400000 | (immr << 16) | (imms << 10) | (rn << 5) | rd


def enc_ubfx_w(rd: int, rn: int, lsb: int, width: int) -> int:
    assert 0 <= rd <= 30 and 0 <= rn <= 30 and 0 <= lsb <= 31 and 1 <= width <= 32 - lsb
    return 0x53000000 | (lsb << 16) | ((lsb + width - 1) << 10) | (rn << 5) | rd


def enc_ldrb_w_reg(rt: int, rn: int, rm: int) -> int:
    assert 0 <= rt <= 30 and 0 <= rn <= 31 and 0 <= rm <= 30
    return 0x38606800 | (rm << 16) | (rn << 5) | rt


def enc_ldrh_w_post(rt: int, rn: int, imm9: int) -> int:
    assert 0 <= rt <= 30 and 0 <= rn <= 31 and -256 <= imm9 <= 255
    return 0x78400400 | ((imm9 & 0x1FF) << 12) | (rn << 5) | rt


def enc_str_x_post(rt: int, rn: int, imm9: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and -256 <= imm9 <= 255
    return 0xF8000400 | ((imm9 & 0x1FF) << 12) | (rn << 5) | rt


def enc_str_x_uimm(rt: int, rn: int, offset: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and offset % 8 == 0 and 0 <= offset < 0x8000
    return 0xF9000000 | ((offset >> 3) << 10) | (rn << 5) | rt


def enc_strb_w_uimm(rt: int, rn: int, offset: int) -> int:
    assert 0 <= rt <= 31 and 0 <= rn <= 31 and 0 <= offset < 0x1000
    return 0x39000000 | (offset << 10) | (rn << 5) | rt


def enc_add_x_imm_lsl12(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0x91400000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_sub_x_imm(rd: int, rn: int, imm12: int) -> int:
    assert 0 <= rd <= 31 and 0 <= rn <= 31 and 0 <= imm12 <= 0xFFF
    return 0xD1000000 | (imm12 << 10) | ((rn & 31) << 5) | (rd & 31)


def enc_movk_x(rd: int, imm16: int, shift: int) -> int:
    assert 0 <= rd <= 30 and 0 <= imm16 <= 0xFFFF and shift in (0, 16, 32, 48)
    return 0xF2800000 | ((shift // 16) << 21) | (imm16 << 5) | rd


def enc_cmp_x_reg(rn: int, rm: int) -> int:
    assert 0 <= rn <= 30 and 0 <= rm <= 30
    return 0xEB00001F | (rm << 16) | (rn << 5)


def enc_cbz_x(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    assert 0 <= rt <= 30 and delta % 4 == 0 and -(1 << 20) <= delta < (1 << 20), (hex(pc), hex(target))
    return 0xB4000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def enc_cbnz_x(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    assert 0 <= rt <= 30 and delta % 4 == 0 and -(1 << 20) <= delta < (1 << 20), (hex(pc), hex(target))
    return 0xB5000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def enc_cmp_w_reg(rn: int, rm: int) -> int:
    assert 0 <= rn <= 30 and 0 <= rm <= 30
    return 0x6B00001F | (rm << 16) | (rn << 5)


def enc_tbnz(rt: int, bit: int, pc: int, target: int) -> int:
    delta = target - pc
    assert 0 <= rt <= 30 and 0 <= bit <= 63 and delta % 4 == 0 and -(1 << 15) <= delta < (1 << 15), (hex(pc), hex(target))
    b5 = (bit >> 5) & 1
    b40 = bit & 0x1F
    return (b5 << 31) | 0x37000000 | (b40 << 19) | (((delta >> 2) & 0x3FFF) << 5) | rt


def enc_stp_x_pre(rt1: int, rt2: int, rn: int, offset: int) -> int:
    assert 0 <= rt1 <= 30 and 0 <= rt2 <= 30 and 0 <= rn <= 31 and offset % 8 == 0
    imm7 = offset // 8
    assert -64 <= imm7 <= 63
    return 0xA9800000 | ((imm7 & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt1


def enc_ldp_x_post(rt1: int, rt2: int, rn: int, offset: int) -> int:
    assert 0 <= rt1 <= 30 and 0 <= rt2 <= 30 and 0 <= rn <= 31 and offset % 8 == 0
    imm7 = offset // 8
    assert -64 <= imm7 <= 63
    return 0xA8C00000 | ((imm7 & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt1


def enc_stp_x_off(rt1: int, rt2: int, rn: int, offset: int) -> int:
    assert 0 <= rt1 <= 30 and 0 <= rt2 <= 30 and 0 <= rn <= 31 and offset % 8 == 0
    imm7 = offset // 8
    assert -64 <= imm7 <= 63
    return 0xA9000000 | ((imm7 & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt1


def enc_ldp_x_off(rt1: int, rt2: int, rn: int, offset: int) -> int:
    assert 0 <= rt1 <= 30 and 0 <= rt2 <= 30 and 0 <= rn <= 31 and offset % 8 == 0
    imm7 = offset // 8
    assert -64 <= imm7 <= 63
    return 0xA9400000 | ((imm7 & 0x7F) << 15) | (rt2 << 10) | (rn << 5) | rt1


def enc_ret() -> int:
    return 0xD65F03C0


def decode_b_target(pc: int, word: int) -> Optional[int]:
    if (word & 0xFC000000) != 0x14000000:
        return None
    return pc + (_sign_extend(word & 0x03FFFFFF, 26) << 2)


def decode_bl_target(pc: int, word: int) -> Optional[int]:
    if (word & 0xFC000000) != 0x94000000:
        return None
    return pc + (_sign_extend(word & 0x03FFFFFF, 26) << 2)


# ---------------------------------------------------------------------------
# Disassembly, Cache-Coherent Trampoline, & Safety Validators
# ---------------------------------------------------------------------------


def disasm_one(addr: int, word: int) -> str:
    insns = list(_CS.disasm(struct.pack("<I", word), addr))
    if len(insns) != 1:
        raise ValueError(f"Unable to disassemble AArch64 word {word:#010x} @ {addr:#x}")
    return f"{insns[0].mnemonic} {insns[0].op_str}".strip()


def disasm_block(addr: int, blob: bytes) -> dict[int, str]:
    lines = {ins.address: f"{ins.mnemonic} {ins.op_str}".strip() for ins in _CS.disasm(blob, addr)}
    if len(lines) * 4 != len(blob):
        raise ValueError(f"Undecodable AArch64 instruction in block @ {addr:#x} ({len(blob)} B)")
    return lines


def is_fp_or_simd_insn(word: int) -> bool:
    """Detect ARMv8-A FP/AdvSIMD instructions directly from raw 32-bit encoding."""
    op0 = (word >> 25) & 0xF
    if op0 in (0x7, 0xF):
        return True
    if (op0 & 0x5) == 0x4 and ((word >> 26) & 1) == 1:
        return True
    return False


def validate_cave_instructions(cave_va: int, cave_bytes: bytes, require_no_fp: bool = True) -> List[str]:
    """Verify 4-byte alignment, valid AArch64 decoding, and zero FP/SIMD usage."""
    errors: List[str] = []
    if cave_va % 4 != 0:
        errors.append(f"cave_va {cave_va:#x} is not 4-byte aligned")
    if len(cave_bytes) % 4 != 0:
        errors.append(f"cave_bytes length {len(cave_bytes)} is not 4-byte aligned")
        return errors

    if require_no_fp:
        for off in range(0, len(cave_bytes), 4):
            (word,) = struct.unpack_from("<I", cave_bytes, off)
            if word == 0:
                continue
            if is_fp_or_simd_insn(word):
                errors.append(f"FP/SIMD instruction {word:#010x} forbidden at {cave_va + off:#x}")

        fp_regs = {f"{p}{i}" for p in ("v", "q", "d", "s", "h", "b") for i in range(32)}
        for ins in _CS.disasm(cave_bytes, cave_va):
            if ins.mnemonic.startswith(("f", "scvtf", "ucvtf", "fcvt", "ld1", "st1", "umov", "dup", "ins")):
                errors.append(f"Capstone FP/NEON forbidden at {ins.address:#x}: {ins.mnemonic} {ins.op_str}")
            else:
                toks = [t.strip(" [],!") for t in ins.op_str.split(",")]
                if any(t in fp_regs for t in toks):
                    errors.append(f"Capstone FP reg forbidden at {ins.address:#x}: {ins.mnemonic} {ins.op_str}")
    return errors


def build_trampoline_words(tramp_addr: int, loader_target: int, table_addr: int) -> List[Tuple[int, str]]:
    """Generate the 20-instruction cache-coherent post-decompression patch trampoline.

    Hooks a Section 4 firmware decompression call (`bl loader_target`), runs the stock loader,
    then iterates over a null-terminated `(addr32, val32)` patch table with explicit D-cache
    clean (`dc cvac`), `dsb ish`, per-line I-cache invalidate (`ic ivau`), and global `ic ialluis; dsb ish; isb`.
    """
    loop_pc = tramp_addr + 0x18
    done_pc = tramp_addr + 0x34
    return [
        (0xA9BE7BFD, "stp x29, x30, [sp, #-0x20]!"),
        (0x910003FD, "mov x29, sp"),
        (0xF9000BF3, "str x19, [sp, #0x10]"),
        (enc_bl(tramp_addr + 0x0C, loader_target), f"bl #{loader_target:#x}"),
        (0x2A0003F3, "mov w19, w0"),
        (enc_adr(tramp_addr + 0x14, 0, table_addr), f"adr x0, #{table_addr:#x}"),
        (0x28C10801, "ldp w1, w2, [x0], #8"),
        (0x340000C1, f"cbz w1, #{done_pc:#x}"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (enc_b(tramp_addr + 0x30, loop_pc), f"b #{loop_pc:#x}"),
        (0xD508711F, "ic ialluis"),
        (0xD5033B9F, "dsb ish"),
        (0xD5033FDF, "isb"),
        (0x2A1303E0, "mov w0, w19"),
        (0xF9400BF3, "ldr x19, [sp, #0x10]"),
        (0xA8C27BFD, "ldp x29, x30, [sp], #0x20"),
        (0xD65F03C0, "ret"),
    ]


def build_compact_trampoline_words(
    tramp_addr: int, loader_target: int, table_addr: int, *, guard_loader: bool = False
) -> List[Tuple[int, str]]:
    """Generate a compact cache-coherent post-decompression patch trampoline.

    Uses `x3` as the table cursor so the stock loader's return value in `x0` is preserved untouched
    without saving/restoring `x19`, cleans every modified cache line with `dc cvac`, and finishes
    with ARMv8-A `dsb ish; ic ialluis; dsb ish; isb`.
    """
    # Experimental targets use a 15th instruction to return the original error
    # without touching a failed decompression. Preserve stable layouts byte for byte.
    cursor_pc = tramp_addr + (12 if guard_loader else 8)
    loop_pc = cursor_pc + 4
    done_pc = cursor_pc + 0x18
    restore_pc = done_pc + 0x10
    prologue = [
        (0xA9BF7BFD, "stp x29, x30, [sp, #-0x10]!"),
        (enc_bl(tramp_addr + 0x04, loader_target), f"bl #{loader_target:#x}"),
    ]
    if guard_loader:
        prologue.append((enc_cbnz_w(0, tramp_addr + 8, restore_pc), f"cbnz w0, #{restore_pc:#x}"))
    return prologue + [
        (enc_adr(cursor_pc, 3, table_addr), f"adr x3, #{table_addr:#x}"),
        (0x28C10861, "ldp w1, w2, [x3], #8"),
        (0x34000081, f"cbz w1, #{done_pc:#x}"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (enc_b(done_pc - 4, loop_pc), f"b #{loop_pc:#x}"),
        (0xD5033B9F, "dsb ish"),
        (0xD508711F, "ic ialluis"),
        (0xD5033B9F, "dsb ish"),
        (0xD5033FDF, "isb"),
        (0xA8C17BFD, "ldp x29, x30, [sp], #0x10"),
        (0xD65F03C0, "ret"),
    ]


def merge_ranges(ranges: Iterable[Tuple[int, int]]) -> List[Tuple[int, int]]:
    ordered = sorted((s, e) for s, e in ranges if e > s)
    if not ordered:
        return []
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def find_range_overlaps(
    ranges_a: Iterable[Tuple[int, int]],
    ranges_b: Iterable[Tuple[int, int]],
) -> List[Tuple[int, int]]:
    a = merge_ranges(ranges_a)
    b = merge_ranges(ranges_b)
    overlaps: List[Tuple[int, int]] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if lo < hi:
            overlaps.append((lo, hi))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return overlaps
