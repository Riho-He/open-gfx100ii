"""Clean-room builder for GFX100 II `flog2c-cinema` ISP tuning (v2.50 & v2.51).

Brings GFX ETERNA 55's softer cinema F-Log2 / F-Log2 C base sharpness curve (`[5..0]` instead
of GFX100 II's stock `[11..0]` — 2.2x softer at low/mid ISO) and an optional experimental
ETERNA 55 F-Log2 C 3x3 Sensor->Gamut matrix override to the GFX100 II via Slot 2 RAM-only
Section 5 patches.

Sharpness modes:
  - `eterna` (default): dynamically extracts ETERNA 55 v1.20's 16-entry ISO base sharpness curve
    from the user's locally supplied official `GXUP0009.DAT` IQ Tuning DB (`0x000E02BC`, XOR 0xFF).
  - `half`: pure algorithmic `stock >> 1` (`ubfx w23, w0, #1, #7`) in-place — requires NO ETERNA `.DAT`.
  - `zero`: pure `0` base sharpness (`mov w23, #0`) in-place — requires NO ETERNA `.DAT`.

Optional `--cinema-matrix` (experimental, default OFF):
  - Dynamically extracts ETERNA 55 v1.20's 9-entry 13-bit Q10 F-Log2 C (index 22) 3x3 color matrix
    from `GXUP0009.DAT` and injects it at `0x032DB9C4` via Section 5 `CAVE_C` (`0x0355CC70`),
    preserving stock sign-extension and saturation post-processing (`0x032DBA70`).
  - Caveat: ETERNA 55 has a different OLPF / IR-cut / eND optical stack than GFX100 II, so verify
    color accuracy on a 24-patch ColorChecker before relying on `--cinema-matrix` for production.

Zero vendor firmware bytes or copyrighted lookup tables are stored in this repository.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .aarch64 import (
    CAVE_END,
    SEC4_INIT_HI,
    SEC4_INIT_LO,
    SEC5_INIT_HI,
    SEC5_INIT_LO,
    TRAMPOLINE_ADDR,
    build_compact_trampoline_words,
    disasm_one,
    enc_add_x_imm,
    enc_adr,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldrb_w_reg,
    enc_ldrh_w_post,
    enc_movz_w,
    enc_str_x_post,
    enc_sub_w_imm,
    enc_subs_w_imm,
    enc_ubfx_w,
    validate_cave_instructions,
)
from .firmware_dat import FirmwareImage
from .video_layout import video_layout

SUPPORTED_SHARPNESS_MODES: Tuple[str, ...] = ("eterna", "half", "zero")

# Official Fujifilm XP5 IQ Tuning DB block inside both GXUP0006.DAT and GXUP0009.DAT
IQ_DB_DAT_OFFSET = 0x000E02BC
IQ_DB_SIZE = 0x00242C00
IQ_DB_MAGIC_OFFSET = 0x202
IQ_DB_MAGIC = 0xAA55
_INVERT_TABLE = bytes(b ^ 0xFF for b in range(256))

# GFX100 II Section 5 anchors (0-byte VA delta between v2.50 and v2.51)
SHARP_FLOG_DISPATCH = 0x032CFD90  # `b.eq #0x32cfe64` (sole entry into F-Log/2/2C base sharpness)
SHARP_FLOG_BRANCH = 0x032CFE64    # `ldr w0, [x19, #0xf4]` (92 B dead-on-patch F-Log branch)
SHARP_FLOG_END = 0x032CFEC0
SHARP_FLOG_JOIN = 0x032CFDC8
SHARP_HALF_SITES: Tuple[int, ...] = (0x032CFE88, 0x032CFEA0, 0x032CFEB8)

CMTX_HOOK_ADDR = 0x032DB9C4       # `sub w21, w21, #1` inside 0x032DB920 (3x3 color matrix loader)
CMTX_HOOK_RESUME = 0x032DB9C8
CMTX_POST_LOAD = 0x032DBA70       # stock sign-extension + saturation + [x19+2..0x12] store
FLOG2C_MATRIX_IDX = 22

# Verified all-zero Section 5 executable cave dedicated to `flog2c-cinema` (unused by all other modules)
CAVE_C_START = 0x0355CC70
CAVE_C_END = 0x0355D000

# ETERNA 55 v1.20 Section 5 key-table VAs (used strictly for clean-room dynamic extraction)
ET_V120_FLOG2_SHARP_KEYS = 0x03BD65C8
ET_V120_CMTX_KEYS_BASE = 0x03BE50C0


def load_iq_tuning_db(dat_path: Path) -> bytes:
    """Read and bitwise-unmask the 2.26 MB XP5 IQ Tuning DB from a user-supplied official `.DAT`."""
    with dat_path.open("rb") as f:
        f.seek(IQ_DB_DAT_OFFSET)
        raw = f.read(IQ_DB_SIZE)
    if len(raw) != IQ_DB_SIZE:
        raise ValueError(f"{dat_path.name}: truncated IQ DB ({len(raw)} < {IQ_DB_SIZE})")
    iq = raw.translate(_INVERT_TABLE)
    (magic,) = struct.unpack_from("<H", iq, IQ_DB_MAGIC_OFFSET)
    if magic != IQ_DB_MAGIC:
        raise ValueError(f"{dat_path.name}: unexpected IQ DB magic {magic:#06x} (want {IQ_DB_MAGIC:#06x})")
    return iq


def extract_eterna_flog2_sharpness(et: FirmwareImage) -> Tuple[int, ...]:
    """Dynamically extract ETERNA 55 v1.20's 16-entry ISO base sharpness curve for F-Log2 / F-Log2 C."""
    if et.spec.version != "1.20":
        raise ValueError(
            f"ETERNA 55 sharpness extraction requires GXUP0009.DAT v1.20 (got v{et.spec.version}). "
            f"Alternatively, use `--cinema-sharpness half` or `zero` (no ETERNA .DAT needed)."
        )
    iq = load_iq_tuning_db(et.dat_path)
    keys = et.unpack("<16I", ET_V120_FLOG2_SHARP_KEYS)
    vals: List[int] = []
    for k in keys:
        if k == 0:
            vals.append(0)
        else:
            if k >= len(iq):
                raise ValueError(f"ETERNA sharpness IQ key out of bounds: {k:#x}")
            vals.append(iq[k])
    if len(vals) != 16 or not (0 < vals[0] < 11) or vals[-1] != 0:
        raise ValueError(f"Unexpected ETERNA F-Log2 sharpness curve: {vals}")
    if any(vals[i] < vals[i + 1] for i in range(15)):
        raise ValueError(f"Non-monotonic ETERNA F-Log2 sharpness curve: {vals}")
    return tuple(vals)


def extract_eterna_flog2c_matrix(et: FirmwareImage) -> Tuple[int, ...]:
    """Dynamically extract ETERNA 55 v1.20's 9-entry 13-bit signed Q10 F-Log2 C 3x3 color matrix."""
    if et.spec.version != "1.20":
        raise ValueError(
            f"ETERNA 55 F-Log2 C matrix extraction requires GXUP0009.DAT v1.20 (got v{et.spec.version})."
        )
    iq = load_iq_tuning_db(et.dat_path)
    keys = et.unpack("<9I", ET_V120_CMTX_KEYS_BASE + (FLOG2C_MATRIX_IDX - 1) * 0x24)
    raw_u16: List[int] = []
    signed_q10: List[int] = []
    for k in keys:
        if k + 2 > len(iq):
            raise ValueError(f"ETERNA matrix IQ key out of bounds: {k:#x}")
        (v,) = struct.unpack_from("<H", iq, k)
        if not (0 <= v < 0x2000):
            raise ValueError(f"ETERNA F-Log2 C matrix entry out of 13-bit range: {v:#x}")
        raw_u16.append(v)
        signed_q10.append(v - 0x2000 if (v & 0x1000) else v)
    for row in range(3):
        rsum = sum(signed_q10[row * 3 : row * 3 + 3])
        if rsum != 1024:
            raise ValueError(f"ETERNA F-Log2 C matrix row {row} sum {rsum} != 1024: {signed_q10}")
    return tuple(raw_u16)


def build_flog2c_cinema_sec5_patches(
    gfx: FirmwareImage,
    *,
    sharpness: str = "eterna",
    cinema_matrix: bool = False,
    et: Optional[FirmwareImage] = None,
) -> Tuple[Dict[int, Tuple[int, int, str]], dict]:
    """Synthesize Section 5 word patches for `flog2c-cinema` (usable standalone or composed)."""
    if sharpness not in SUPPORTED_SHARPNESS_MODES:
        raise ValueError(f"Unsupported sharpness mode `{sharpness}` (choose from {SUPPORTED_SHARPNESS_MODES})")
    if (sharpness == "eterna" or cinema_matrix) and et is None:
        raise ValueError("`--cinema-sharpness eterna` and `--cinema-matrix` require official ETERNA 55 v1.20 `.DAT`.")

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

    # Verify sole dispatch entry into the F-Log / F-Log2 / F-Log2 C sharpness branch
    assert disasm_one(SHARP_FLOG_DISPATCH, gfx.unpack("<I", SHARP_FLOG_DISPATCH)[0]) == f"b.eq #{SHARP_FLOG_BRANCH:#x}"
    assert disasm_one(SHARP_FLOG_BRANCH, gfx.unpack("<I", SHARP_FLOG_BRANCH)[0]) == "ldr w0, [x19, #0xf4]"

    sharpness_curve: Optional[Tuple[int, ...]] = None
    if sharpness == "zero":
        add_sec5_insn(SHARP_FLOG_BRANCH + 0x00, "ldr w0, [x19, #0xf4]", enc_movz_w(23, 0), "mov w23, #0", "flog2c.sharp_zero[0]")
        add_sec5_insn(
            SHARP_FLOG_BRANCH + 0x04,
            "cmp w0, #6",
            enc_b(SHARP_FLOG_BRANCH + 0x04, SHARP_FLOG_JOIN),
            f"b #{SHARP_FLOG_JOIN:#x}",
            "flog2c.sharp_zero[1]",
        )
        code_spans.append(("sharp_zero", SHARP_FLOG_BRANCH, SHARP_FLOG_BRANCH + 8))

    elif sharpness == "half":
        for idx, addr in enumerate(SHARP_HALF_SITES):
            add_sec5_insn(
                addr,
                "and w23, w0, #0xff",
                enc_ubfx_w(23, 0, 1, 7),
                "ubfx w23, w0, #1, #7",
                f"flog2c.sharp_half[{idx}]",
            )
            code_spans.append((f"sharp_half_{idx}", addr, addr + 4))

    elif sharpness == "eterna":
        assert et is not None
        sharpness_curve = extract_eterna_flog2_sharpness(et)
        tbl_va = SHARP_FLOG_BRANCH + 6 * 4
        insns = [
            (SHARP_FLOG_BRANCH + 0x00, enc_cmp_w_imm(21, 15), "cmp w21, #0xf"),
            (SHARP_FLOG_BRANCH + 0x04, enc_movz_w(0, 15), "mov w0, #0xf"),
            (SHARP_FLOG_BRANCH + 0x08, enc_csel_w(0, 21, 0, 9), "csel w0, w21, w0, ls"),
            (SHARP_FLOG_BRANCH + 0x0C, enc_adr(SHARP_FLOG_BRANCH + 0x0C, 1, tbl_va), f"adr x1, #{tbl_va:#x}"),
            (SHARP_FLOG_BRANCH + 0x10, enc_ldrb_w_reg(23, 1, 0), "ldrb w23, [x1, x0]"),
            (SHARP_FLOG_BRANCH + 0x14, enc_b(SHARP_FLOG_BRANCH + 0x14, SHARP_FLOG_JOIN), f"b #{SHARP_FLOG_JOIN:#x}"),
        ]
        for idx, (pc, word, want) in enumerate(insns):
            add_sec5_insn(pc, None, word, want, f"flog2c.sharp_eterna[{idx}]")
        code_spans.append(("sharp_eterna", SHARP_FLOG_BRANCH, tbl_va))
        curve_bytes = bytes(sharpness_curve)
        for w_idx in range(4):
            addr = tbl_va + w_idx * 4
            (new_w,) = struct.unpack_from("<I", curve_bytes, w_idx * 4)
            old_w = gfx.unpack("<I", addr)[0]
            add_sec5_u32(addr, old_w, new_w, f"flog2c.sharp_curve[{w_idx}]")
        assert tbl_va + 16 <= SHARP_FLOG_END

    matrix_raw_u16: Optional[Tuple[int, ...]] = None
    cave_c_used = 0
    if cinema_matrix:
        assert et is not None
        matrix_raw_u16 = extract_eterna_flog2c_matrix(et)
        stub = CAVE_C_START
        hit = stub + 4 * 4
        loop = stub + 7 * 4
        tbl = stub + 12 * 4
        stub_end = tbl + 5 * 4
        assert stub_end <= CAVE_C_END
        assert all(b == 0 for b in gfx.read(stub, stub_end - stub)), f"CAVE_C @ {stub:#x} not zero!"

        stub_insns = [
            (stub + 0x00, enc_cmp_w_imm(21, FLOG2C_MATRIX_IDX), f"cmp w21, #{FLOG2C_MATRIX_IDX:#x}"),
            (stub + 0x04, enc_bcond(stub + 0x04, hit, 0), f"b.eq #{hit:#x}"),
            (stub + 0x08, enc_sub_w_imm(21, 21, 1), "sub w21, w21, #1"),
            (stub + 0x0C, enc_b(stub + 0x0C, CMTX_HOOK_RESUME), f"b #{CMTX_HOOK_RESUME:#x}"),
            (hit + 0x00, enc_adr(hit + 0x00, 0, tbl), f"adr x0, #{tbl:#x}"),
            (hit + 0x04, enc_add_x_imm(1, 31, 0x38), "add x1, sp, #0x38"),
            (hit + 0x08, enc_movz_w(2, 9), "mov w2, #9"),
            (loop + 0x00, enc_ldrh_w_post(3, 0, 2), "ldrh w3, [x0], #2"),
            (loop + 0x04, enc_str_x_post(3, 1, 8), "str x3, [x1], #8"),
            (loop + 0x08, enc_subs_w_imm(2, 2, 1), "subs w2, w2, #1"),
            (loop + 0x0C, enc_bcond(loop + 0x0C, loop, 1), f"b.ne #{loop:#x}"),
            (loop + 0x10, enc_b(loop + 0x10, CMTX_POST_LOAD), f"b #{CMTX_POST_LOAD:#x}"),
        ]
        for idx, (pc, word, want) in enumerate(stub_insns):
            got_asm = disasm_one(pc, word)
            assert got_asm == want, f"cmtx_stub[{idx}] @ {pc:#x}: got '{got_asm}', want '{want}'"
            add_sec5_u32(pc, 0, word, f"flog2c.cmtx_stub[{idx}]: {got_asm}")
        code_spans.append(("cmtx_stub", stub, tbl))

        mtx_blob = struct.pack("<9HH", *matrix_raw_u16, 0)
        for w_idx in range(5):
            (val,) = struct.unpack_from("<I", mtx_blob, w_idx * 4)
            add_sec5_u32(tbl + w_idx * 4, 0, val, f"flog2c.cmtx_tbl[{w_idx}]")
        cave_c_used = stub_end - stub

        add_sec5_insn(
            CMTX_HOOK_ADDR,
            "sub w21, w21, #1",
            enc_b(CMTX_HOOK_ADDR, stub),
            f"b #{stub:#x}",
            "flog2c.cmtx_hook",
        )
        code_spans.append(("cmtx_hook", CMTX_HOOK_ADDR, CMTX_HOOK_ADDR + 4))

    for name, start_va, end_va in code_spans:
        raw_code = b"".join(struct.pack("<I", sec5_map[a][1]) for a in range(start_va, end_va, 4))
        errs = validate_cave_instructions(start_va, raw_code, require_no_fp=True)
        assert not errs, f"{name} FP/alignment check failed: {errs}"

    meta = {
        "sharpness_mode": sharpness,
        "sharpness_curve": list(sharpness_curve) if sharpness_curve is not None else None,
        "cinema_matrix": bool(cinema_matrix),
        "matrix_raw_u16": list(matrix_raw_u16) if matrix_raw_u16 is not None else None,
        "sec5_writes": len(sec5_map),
        "cave_c_used_bytes": cave_c_used,
    }
    return sec5_map, meta


def build_flog2c_cinema(
    gfx: FirmwareImage,
    *,
    version: str = "2.51",
    sharpness: str = "eterna",
    cinema_matrix: bool = False,
    et: Optional[FirmwareImage] = None,
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize standalone Section 4 RAM patch words for `flog2c-cinema`."""
    layout = video_layout(gfx, version)
    sec5_map, sec5_meta = build_flog2c_cinema_sec5_patches(
        gfx,
        sharpness=sharpness,
        cinema_matrix=cinema_matrix,
        et=et,
    )
    sec5_pairs = [(addr, new_val, desc) for addr, (_old, new_val, desc) in sorted(sec5_map.items())]

    sec4_map: Dict[int, Tuple[int, int, str]] = {}

    def add_sec4(addr: int, expected_old: int, new_val: int, desc: str) -> None:
        assert addr % 4 == 0 and SEC4_INIT_LO <= addr < SEC4_INIT_HI, hex(addr)
        assert addr not in sec4_map, f"dup sec4 {addr:#x}: {desc}"
        got = gfx.unpack("<I", addr)[0]
        assert got == expected_old, f"[{layout.tag}] {desc} @ {addr:#x}: got {got:#x}, want {expected_old:#x}"
        sec4_map[addr] = (got, new_val, desc)

    tramp_addr = TRAMPOLINE_ADDR
    tramp_words = build_compact_trampoline_words(
        tramp_addr, layout.sec5_loader_target, tramp_addr + 15 * 4, guard_loader=True
    )
    pc = tramp_addr
    for word, want_asm in tramp_words:
        got_asm = disasm_one(pc, word)
        assert got_asm == want_asm, f"[{layout.tag}] sec5_tramp @ {pc:#x}: got '{got_asm}', want '{want_asm}'"
        add_sec4(pc, 0, word, f"flog2c.sec5_tramp@{pc:#x}")
        pc += 4
    tramp_end = pc
    assert tramp_end == tramp_addr + 15 * 4

    hook = layout.sec5_hook_addr
    old_hook = gfx.unpack("<I", hook)[0]
    assert disasm_one(hook, old_hook) == f"bl #{layout.sec5_loader_target:#x}"
    new_hook = enc_bl(hook, tramp_addr)
    assert disasm_one(hook, new_hook) == f"bl #{tramp_addr:#x}"
    add_sec4(hook, old_hook, new_hook, "flog2c.sec5_hook")

    table_start = pc
    for addr, val, desc in sec5_pairs:
        add_sec4(pc, 0, addr, f"flog2c.tbl.addr({desc})")
        add_sec4(pc + 4, 0, val, f"flog2c.tbl.val({desc})")
        pc += 8
    terminator = pc
    table_end = pc + 8
    assert table_end <= CAVE_END, f"flog2c-cinema RX cave overflow: {table_end:#x} > {CAVE_END:#x}"
    assert gfx.unpack("<2I", terminator) == (0, 0)

    raw_tramp = b"".join(struct.pack("<I", sec4_map[a][1]) for a in range(tramp_addr, tramp_end, 4))
    errs = validate_cave_instructions(tramp_addr, raw_tramp, require_no_fp=True)
    assert not errs, f"flog2c sec5_tramp FP/alignment check failed: {errs}"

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
