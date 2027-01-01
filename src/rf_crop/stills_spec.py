"""GFX100 II v2.50 / v2.51 Stills Processing & Compression Chain Hook Spec.

Defines all 8 Section-5 (`stream_01.bin`) stills hook sites (H1a, H1b, H2a, H2b,
H3a, H3b, H3c, H4), verifies every stock 32-bit instruction word against the
target firmware image at build time, and emits verified zero-clobber AArch64
ASM trampolines (zero FP/NEON instructions).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Dict, List, Mapping, Tuple

from ..aarch64 import (
    disasm_block,
    enc_add_x_imm,
    enc_add_x_imm_lsl12,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cbz_x,
    enc_cmp_w_imm,
    enc_ldp_x_off,
    enc_ldp_x_post,
    enc_ldr_x_uimm,
    enc_mov_w,
    enc_mov_x,
    enc_ret,
    enc_stp_x_off,
    enc_stp_x_pre,
    enc_str_x_uimm,
    validate_cave_instructions,
)

# Stock firmware target VAs (verified across both v2.50 & v2.51)
STOCK_CTX_SNAPSHOT_VA: Dict[str, int] = {
    "2.50": 0x015DC7D0,
    "2.51": 0x015DC7D8,
}
STOCK_FRAMEID_ALLOC_VA = 0x031CA5F8
STOCK_FRAMEID_FREE_VA = 0x031CA0E4
STOCK_FRAMEID_FREE_RESUME_VA = 0x031CA0E8
STOCK_CENTERING_VA = 0x0317A77C
STOCK_REC_SIZE_SITE_VA = 0x031DFA24
STOCK_REC_SIZE_STOCK_RESUME_VA = 0x031DFA28
STOCK_REC_SIZE_APPLIED_RESUME_VA = 0x031DFA64

# Reference VAs for offline verification & documentation
REF_SIZE_GEN_VA: Dict[str, int] = {"2.50": 0x015E6184, "2.51": 0x015E618C}
REF_BUFFER_INIT_VA = 0x0318370C
REF_NORMALIZE_VA = 0x0317A88C
REF_WRITEBACK_VA = 0x031EA060
REF_JPEG_READ_W_VA = 0x03177858
REF_JPEG_DESC_VA = 0x031778B0

# Exact displaced instruction words (identical across v2.50 & v2.51)
WORD_FRAMEID_FREE_PROLOGUE = 0xA9BE7BFD  # stp x29, x30, [sp, #-0x20]!
WORD_REC_SIZE_DISPLACED = 0x91401002     # add x2, x0, #4, lsl #12
WORD_LSR_X0_X0_32 = 0xD360FC00           # lsr x0, x0, #32  (ubfm x0, x0, #32, #63)


@dataclass(frozen=True)
class StillsHookSpec:
    """One Section-5 stills hook patch site."""

    hook_id: str
    site: int
    old_word: int
    branch_kind: str  # "BL" or "B"
    tramp_name: str
    description: str


def _make_hooks_for_version(fw_version: str) -> Tuple[StillsHookSpec, ...]:
    if fw_version == "2.50":
        w_h1a = 0x979099DE  # bl #0x015dc7d0
        w_h1b = 0x97909960  # bl #0x015dc7d0
    elif fw_version == "2.51":
        w_h1a = 0x979099E0  # bl #0x015dc7d8
        w_h1b = 0x97909962  # bl #0x015dc7d8
    else:
        raise ValueError(f"Unsupported firmware version for stills RF crop: {fw_version!r}")

    return (
        StillsHookSpec(
            "H1a",
            0x031B6058,
            w_h1a,
            "BL",
            "rf_capture_snapshot_tramp",
            "Live capture-start #1 (0x031b6014 -> bl ctx_snapshot)",
        ),
        StillsHookSpec(
            "H1b",
            0x031B6250,
            w_h1b,
            "BL",
            "rf_capture_snapshot_tramp",
            "Live capture-start #2 (0x031b61b0 -> bl ctx_snapshot)",
        ),
        StillsHookSpec(
            "H2a",
            0x031B5F60,
            0x940051A6,
            "BL",
            "rf_alloc_fid_tramp",
            "FrameId alloc wrapper (0x031b5f4c -> bl 0x031ca5f8)",
        ),
        StillsHookSpec(
            "H2b",
            0x031CA0E4,
            WORD_FRAMEID_FREE_PROLOGUE,
            "B",
            "rf_free_fid_tramp",
            "FrameId free/cancel entry (0x031ca0e4, all 12 release/cancel callers)",
        ),
        StillsHookSpec(
            "H3a",
            0x03184944,
            0x97FFD78E,
            "BL",
            "rf_center_x20_tramp",
            "ConvertToYC inline centering (0x031847fc -> bl 0x0317a77c, ctx=x20)",
        ),
        StillsHookSpec(
            "H3b",
            0x03184AA8,
            0x97FFD735,
            "BL",
            "rf_center_x20_tramp",
            "PostYC inline centering (0x0318494c -> bl 0x0317a77c, ctx=x20)",
        ),
        StillsHookSpec(
            "H3c",
            0x03182BEC,
            0x97FFDEE4,
            "BL",
            "rf_center_x19_tramp",
            "RSZ_SW recbfResizeToRecordSizeYC centering (0x0318295c -> bl 0x0317a77c, ctx=x19)",
        ),
        StillsHookSpec(
            "H4",
            STOCK_REC_SIZE_SITE_VA,
            WORD_REC_SIZE_DISPLACED,
            "B",
            "rf_rec_size_tramp",
            "recbf record-size & EXIF match (0x031df98c main JPEG branch)",
        ),
    )


STILLS_HOOKS_BY_VERSION: Dict[str, Tuple[StillsHookSpec, ...]] = {
    "2.50": _make_hooks_for_version("2.50"),
    "2.51": _make_hooks_for_version("2.51"),
}

STILLS_SITES: Tuple[int, ...] = tuple(h.site for h in STILLS_HOOKS_BY_VERSION["2.50"])

# Extra surrounding stock fingerprints (identical in v2.50 & v2.51) checked at build time
STILLS_EXTRA_FINGERPRINTS: Tuple[Tuple[int, int, str], ...] = (
    (0x031C9B9C, 0x7107F81F, "FrameId->ctx cmp w0, #0x1fe"),
    (0x031CA83C, 0xB4000360, "ctx->FrameId cbz x0, #0x31ca8a8"),
    (0x0317A77C, 0xA9BD7BFD, "stock centering prologue"),
    (0x0317A88C, 0xA9BC7BFD, "normalize 11648x8736 prologue"),
    (0x0318370C, 0x7100001F, "buffer init 11664x8752"),
    (0x031EA060, 0xF9400261, "resize writeback ldr x1, [x19]"),
    (0x03177858, 0xB9402661, "JPEG compress width read"),
    (0x031778B0, 0xD00091A1, "JPEG compress descriptor adrp"),
    (0x031DFA64, 0xB9402EC1, "rec_size flags check ldr w1, [x22, #0x2c]"),
)


def _read_fw_u32(gfx, va: int) -> int:
    if hasattr(gfx, "unpack"):
        return int(gfx.unpack("<I", va)[0])
    if hasattr(gfx, "read_u32"):
        return int(gfx.read_u32(va))
    if hasattr(gfx, "u32"):
        return int(gfx.u32(va))
    return int(struct.unpack("<I", gfx.read(va, 4))[0])


def verify_stills_sites(gfx, fw_version: str) -> Tuple[StillsHookSpec, ...]:
    """Verify all 8 stills hook words and key surrounding fingerprints against `gfx`."""
    if fw_version not in STILLS_HOOKS_BY_VERSION:
        raise ValueError(f"Unsupported fw_version {fw_version!r}")
    hooks = STILLS_HOOKS_BY_VERSION[fw_version]
    for h in hooks:
        got = _read_fw_u32(gfx, h.site)
        if got != h.old_word:
            raise ValueError(
                f"Stills hook {h.hook_id} mismatch at {h.site:#010x} (v{fw_version}): "
                f"expected {h.old_word:#010x}, got {got:#010x}"
            )
    for va, expected, desc in STILLS_EXTRA_FINGERPRINTS:
        got = _read_fw_u32(gfx, va)
        if got != expected:
            raise ValueError(
                f"Stills fingerprint mismatch at {va:#010x} ({desc}, v{fw_version}): "
                f"expected {expected:#010x}, got {got:#010x}"
            )
    return hooks


def emit_stills_trampolines(
    base_va: int,
    fw_version: str,
    sym_addrs: Mapping[str, int],
) -> Tuple[bytes, Dict[str, int], List[Tuple[int, int, int]]]:
    """Emit all 6 zero-clobber stills ASM trampolines at `base_va`.

    Parameters
    ----------
    base_va:
        4-byte-aligned VA inside POST_SEC1_RWX_CAVITY (within +/-128 MiB of Sec4/Sec5).
    fw_version:
        "2.50" or "2.51".
    sym_addrs:
        Mapping containing linked VAs for:
        - ``rf_lock_shot``
        - ``rf_clear_shot_slot``
        - ``rf_center_hook``
        - ``rf_rec_size_check``

    Returns
    -------
    (tramp_bytes, tramp_vas, patches)
        ``patches`` is a list of 8 ``(site_va, old_word, new_word)`` tuples for
        atomic ``GuardedPatch3`` installation.
    """
    if base_va % 4 != 0:
        raise ValueError(f"base_va {base_va:#x} must be 4-byte aligned")
    if fw_version not in STOCK_CTX_SNAPSHOT_VA:
        raise ValueError(f"Unsupported fw_version {fw_version!r}")

    required = ("rf_lock_shot", "rf_clear_shot_slot", "rf_center_hook", "rf_rec_size_check")
    missing = [k for k in required if k not in sym_addrs]
    if missing:
        raise KeyError(f"Missing stills C symbol VAs: {missing}")

    snap_va = STOCK_CTX_SNAPSHOT_VA[fw_version]
    va_lock = int(sym_addrs["rf_lock_shot"])
    va_clear = int(sym_addrs["rf_clear_shot_slot"])
    va_center = int(sym_addrs["rf_center_hook"])
    va_rec_chk = int(sym_addrs["rf_rec_size_check"])

    words: List[int] = []
    tramp_vas: Dict[str, int] = {}

    def pc() -> int:
        return base_va + len(words) * 4

    def emit(w: int) -> None:
        words.append(w & 0xFFFFFFFF)

    # ------------------------------------------------------------------
    # T1: rf_capture_snapshot_tramp (H1a 0x031b6058, H1b 0x031b6250)
    # Replaces `bl stock_ctx_snapshot(x0=ctx)`. Preserves all callee-saved regs.
    # ------------------------------------------------------------------
    tramp_vas["rf_capture_snapshot_tramp"] = pc()
    emit(enc_stp_x_pre(29, 30, 31, -0x20))   # stp x29, x30, [sp, #-0x20]!
    emit(enc_add_x_imm(29, 31, 0))           # mov x29, sp
    emit(enc_str_x_uimm(19, 31, 0x10))       # str x19, [sp, #0x10]
    emit(enc_mov_x(19, 0))                   # mov x19, x0 (ctx)
    emit(enc_bl(pc(), snap_va))              # bl stock_ctx_snapshot(ctx)
    emit(enc_mov_x(0, 19))                   # mov x0, x19
    emit(enc_bl(pc(), va_lock))              # bl rf_lock_shot(ctx)
    emit(enc_ldr_x_uimm(19, 31, 0x10))       # ldr x19, [sp, #0x10]
    emit(enc_ldp_x_post(29, 30, 31, 0x20))   # ldp x29, x30, [sp], #0x20
    emit(enc_ret())                          # ret

    # ------------------------------------------------------------------
    # T2: rf_alloc_fid_tramp (H2a 0x031b5f60)
    # Replaces `bl 0x031ca5f8`. Clears slot for fresh fid, returns w0 = fid.
    # ------------------------------------------------------------------
    tramp_vas["rf_alloc_fid_tramp"] = pc()
    emit(enc_stp_x_pre(29, 30, 31, -0x20))   # stp x29, x30, [sp, #-0x20]!
    emit(enc_add_x_imm(29, 31, 0))           # mov x29, sp
    emit(enc_str_x_uimm(19, 31, 0x10))       # str x19, [sp, #0x10]
    emit(enc_bl(pc(), STOCK_FRAMEID_ALLOC_VA))
    emit(enc_mov_w(19, 0))                   # mov w19, w0 (fid)
    emit(enc_bl(pc(), va_clear))             # bl rf_clear_shot_slot(fid)
    emit(enc_mov_w(0, 19))                   # mov w0, w19
    emit(enc_ldr_x_uimm(19, 31, 0x10))       # ldr x19, [sp, #0x10]
    emit(enc_ldp_x_post(29, 30, 31, 0x20))   # ldp x29, x30, [sp], #0x20
    emit(enc_ret())                          # ret

    # ------------------------------------------------------------------
    # T3: rf_free_fid_tramp (H2b 0x031ca0e4 via B)
    # Clears slot for w0 = fid, restores exact w0/x19/x29/x30/sp, runs
    # displaced `stp x29, x30, [sp, #-0x20]!`, resumes at 0x031ca0e8.
    # ------------------------------------------------------------------
    tramp_vas["rf_free_fid_tramp"] = pc()
    emit(enc_stp_x_pre(29, 30, 31, -0x20))   # stp x29, x30, [sp, #-0x20]!
    emit(enc_add_x_imm(29, 31, 0))           # mov x29, sp
    emit(enc_str_x_uimm(19, 31, 0x10))       # str x19, [sp, #0x10]
    emit(enc_mov_w(19, 0))                   # mov w19, w0 (fid)
    emit(enc_bl(pc(), va_clear))             # bl rf_clear_shot_slot(fid)
    emit(enc_mov_w(0, 19))                   # mov w0, w19
    emit(enc_ldr_x_uimm(19, 31, 0x10))       # ldr x19, [sp, #0x10]
    emit(enc_ldp_x_post(29, 30, 31, 0x20))   # ldp x29, x30, [sp], #0x20
    emit(WORD_FRAMEID_FREE_PROLOGUE)         # displaced stp x29, x30, [sp, #-0x20]!
    emit(enc_b(pc(), STOCK_FRAMEID_FREE_RESUME_VA))

    # ------------------------------------------------------------------
    # T4 & T5: rf_center_x20_tramp (H3a/H3b) & rf_center_x19_tramp (H3c)
    # Replaces `bl 0x0317a77c(w0=size, w1=aspect, x2=buf)`.
    # Calls rf_center_hook(size, aspect, buf, ctx). Strictly iff w0 == 1
    # skips stock 0x0317a77c; otherwise restores (w0,w1,x2) and calls stock.
    # ------------------------------------------------------------------
    tramp_vas["rf_center_x20_tramp"] = pc()
    emit(enc_mov_x(3, 20))                   # mov x3, x20 (ctx)
    common_va = pc() + 8                     # skip b + mov x3, x19
    emit(enc_b(pc(), common_va))             # b rf_center_common

    tramp_vas["rf_center_x19_tramp"] = pc()
    emit(enc_mov_x(3, 19))                   # mov x3, x19 (ctx)

    assert pc() == common_va
    emit(enc_stp_x_pre(29, 30, 31, -0x30))   # stp x29, x30, [sp, #-0x30]!
    emit(enc_add_x_imm(29, 31, 0))           # mov x29, sp
    emit(enc_stp_x_off(19, 20, 31, 0x10))    # stp x19, x20, [sp, #0x10]
    emit(enc_str_x_uimm(21, 31, 0x20))       # str x21, [sp, #0x20]
    emit(enc_mov_w(19, 0))                   # mov w19, w0 (size)
    emit(enc_mov_w(20, 1))                   # mov w20, w1 (aspect)
    emit(enc_mov_x(21, 2))                   # mov x21, x2 (buf)
    emit(enc_bl(pc(), va_center))            # bl rf_center_hook(size, aspect, buf, ctx)
    emit(enc_cmp_w_imm(0, 1))                # cmp w0, #1  (STRICT RF_APPLIED check)
    skip_idx = len(words)
    emit(0)                                  # placeholder: b.eq .Lskip_stock
    emit(enc_mov_w(0, 19))                   # mov w0, w19
    emit(enc_mov_w(1, 20))                   # mov w1, w20
    emit(enc_mov_x(2, 21))                   # mov x2, x21
    emit(enc_bl(pc(), STOCK_CENTERING_VA))   # bl 0x0317a77c (stock centering)
    skip_va = pc()
    words[skip_idx] = enc_bcond(base_va + skip_idx * 4, skip_va, 0)  # cond 0 = EQ
    emit(enc_ldr_x_uimm(21, 31, 0x20))       # ldr x21, [sp, #0x20]
    emit(enc_ldp_x_off(19, 20, 31, 0x10))    # ldp x19, x20, [sp, #0x10]
    emit(enc_ldp_x_post(29, 30, 31, 0x30))   # ldp x29, x30, [sp], #0x30
    emit(enc_ret())                          # ret

    # ------------------------------------------------------------------
    # T6: rf_rec_size_tramp (H4 0x031dfa24 via B)
    # Inside 0x031df98c (kind==0, flag==0, mode!=0x2c):
    # Live regs: x0=ctx=[x23], x19=0, x21, x22=buf, x23=owner, x29, x30.
    # If rf_rec_size_check(ctx) != 0: w20=low32 (out_w<<1), w0=high32 (out_h)
    # -> b 0x031dfa64. Else reload x0=[x23], run displaced add x2,x0,#4,lsl#12
    # -> b 0x031dfa28 (100% stock path).
    # ------------------------------------------------------------------
    tramp_vas["rf_rec_size_tramp"] = pc()
    emit(enc_stp_x_pre(29, 30, 31, -0x10))   # stp x29, x30, [sp, #-0x10]!
    emit(enc_bl(pc(), va_rec_chk))           # x0 = rf_rec_size_check(ctx)
    emit(enc_ldp_x_post(29, 30, 31, 0x10))   # ldp x29, x30, [sp], #0x10
    cbz_idx = len(words)
    emit(0)                                  # placeholder: cbz x0, .Lstock_rec_size
    emit(enc_mov_w(20, 0))                   # mov w20, w0  (expected width_x2)
    emit(WORD_LSR_X0_X0_32)                  # lsr x0, x0, #32 (expected height)
    emit(enc_b(pc(), STOCK_REC_SIZE_APPLIED_RESUME_VA))
    stock_rec_va = pc()
    words[cbz_idx] = enc_cbz_x(0, base_va + cbz_idx * 4, stock_rec_va)
    emit(enc_ldr_x_uimm(0, 23, 0))           # ldr x0, [x23]
    emit(enc_add_x_imm_lsl12(2, 0, 4))       # add x2, x0, #4, lsl #12 (0x91401002)
    emit(enc_b(pc(), STOCK_REC_SIZE_STOCK_RESUME_VA))

    tramp_bytes = struct.pack(f"<{len(words)}I", *words)

    # Mandatory instruction-level validation (decoding + zero FP/SIMD)
    errs = validate_cave_instructions(base_va, tramp_bytes, require_no_fp=True)
    if errs:
        raise ValueError("Invalid stills trampoline instructions: " + "; ".join(errs))
    disasm_block(base_va, tramp_bytes)

    # Build the 8 GuardedPatch3 tuples (site, old_word, new_word)
    hooks = STILLS_HOOKS_BY_VERSION[fw_version]
    patches: List[Tuple[int, int, int]] = []
    for h in hooks:
        target = tramp_vas[h.tramp_name]
        if h.branch_kind == "BL":
            new_word = enc_bl(h.site, target)
        elif h.branch_kind == "B":
            new_word = enc_b(h.site, target)
        else:
            raise ValueError(f"Unexpected branch_kind {h.branch_kind!r}")
        patches.append((h.site, h.old_word, new_word))

    return tramp_bytes, tramp_vas, patches
