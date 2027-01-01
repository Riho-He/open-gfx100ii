"""GFX100 II v2.50 & v2.51 live-view (LCD & EVF) Section-6 hook specification and trampolines.

Implements Mechanism B: reuses GFX100 II's dormant native Section-6 (`stream_02`)
crop-frame rendering pipeline (`0x06012DB0`, `0x06012E08`, `0x063C02E8` EVF,
`0x063C0880` LCD) to draw 4 disjoint semi-transparent outside-frame darkening
strips followed by the camera's own luma-adaptive double-bordered crop frame.

All 4 hook sites, all called Section-6 display/OSD helpers, and both EVF/LCD
widget template tables are 100% byte-identical (`delta = 0`) between GFX100 II
v2.50 and v2.51. Live-view image scaling and AF/PDAF/face-eye coordinate mapping
remain untouched (1:1 sensor-registered, zero AF-box misalignment).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Tuple

from src.aarch64 import (
    disasm_block,
    disasm_one,
    enc_add_x_imm,
    enc_b,
    enc_bl,
    enc_cbz_w,
    enc_ldp_x_off,
    enc_ldp_x_post,
    enc_mov_w,
    enc_mov_x,
    enc_movz_w,
    enc_ret,
    enc_stp_x_off,
    enc_stp_x_pre,
    validate_cave_instructions,
)
from src.firmware_dat import FirmwareImage

# ---------------------------------------------------------------------------
# Section-6 (`stream_02`) Live-View Hook Sites (delta = 0 across v2.50 & v2.51)
# ---------------------------------------------------------------------------

VA_LV_IS_CROP_ACTIVE = 0x06012DB0
VA_LV_CALC_CROP_RECT = 0x06012E08
VA_LV_DRAW_CROP_EVF = 0x063C0348
VA_LV_DRAW_CROP_LCD = 0x063C08E0

STOCK_WORD_LV_IS_ACTIVE = 0xA9BF7BFD  # stp x29, x30, [sp, #-0x10]!
STOCK_WORD_LV_CALC_RECT = 0xA9B97BFD  # stp x29, x30, [sp, #-0x70]!
STOCK_WORD_LV_DRAW_MOV_W6 = 0x52800B46  # mov w6, #0x5a

# Verified stock Section-6 widget container bases & helper VAs (delta = 0 in v2.50 & v2.51)
VA_EVF_CROP_CONTAINER = 0x0686DE88
VA_LCD_CROP_CONTAINER = 0x0686E438

LV_CALLED_FW_FUNCS: Dict[str, int] = {
    "fw_lv_disp_w": 0x063EE2D8,
    "fw_lv_disp_h": 0x063EE320,
    "fw_lv_get_act_x": 0x05FFF4A4,
    "fw_lv_get_act_y": 0x05FFF60C,
    "fw_lv_get_act_w": 0x05FFF804,
    "fw_lv_get_act_h": 0x05FFF968,
    "fw_lv_evf_adjust": 0x0600EC9C,
    "fw_lv_scale_x": 0x06005590,
    "fw_lv_scale_y": 0x060055DC,
    "fw_lv_draw_widget": 0x05FBA400,
}

# 9 stock aspect-override return addresses in `stream_02` that must NEVER see
# `is_crop_frame_active() == 1` for RF crop (prevents double-crop / aspect reset).
LV_ASPECT_OVERRIDE_LRS: Tuple[int, ...] = (
    0x05FE7A78,
    0x05FFF5C4,
    0x05FFF758,
    0x05FFF92C,
    0x05FFFA90,
    0x05FFFBE8,
    0x05FFFD70,
    0x05FFFF4C,
    0x060000C0,
)


@dataclass(frozen=True)
class LiveViewHookSite:
    hook_id: str
    name: str
    va: int
    orig_word: int
    orig_disasm: str
    fp32_hex: str
    tramp_name: str
    c_symbol: str


LV_HOOK_SITES: Tuple[LiveViewHookSite, ...] = (
    LiveViewHookSite(
        hook_id="LV1",
        name="is_crop_frame_active",
        va=VA_LV_IS_CROP_ACTIVE,
        orig_word=STOCK_WORD_LV_IS_ACTIVE,
        orig_disasm="stp x29, x30, [sp, #-0x10]!",
        fp32_hex="fd7bbfa9fd0300917dcdff97c0000034002ffed0001446f900f848b91f000071",
        tramp_name="rf_lv_is_active_tramp",
        c_symbol="rf_lv_is_active_c",
    ),
    LiveViewHookSite(
        hook_id="LV2",
        name="calc_crop_rect",
        va=VA_LV_CALC_CROP_RECT,
        orig_word=STOCK_WORD_LV_CALC_RECT,
        orig_disasm="stp x29, x30, [sp, #-0x70]!",
        fp32_hex="fd7bb9a9fd030091f35301a9f55b02a9f76303a9f96b04a9fb7305a9f70300aa",
        tramp_name="rf_lv_calc_rect_tramp",
        c_symbol="rf_lv_calc_crop_entry_c",
    ),
    LiveViewHookSite(
        hook_id="LV3",
        name="draw_crop_evf",
        va=VA_LV_DRAW_CROP_EVF,
        orig_word=STOCK_WORD_LV_DRAW_MOV_W6,
        orig_disasm="mov w6, #0x5a",
        fp32_hex="460b8052e503062ae403062ae303062ae203062a8105805260a201918accf097",
        tramp_name="rf_lv_draw_mask_evf_tramp",
        c_symbol="rf_lv_draw_mask_c",
    ),
    LiveViewHookSite(
        hook_id="LV4",
        name="draw_crop_lcd",
        va=VA_LV_DRAW_CROP_LCD,
        orig_word=STOCK_WORD_LV_DRAW_MOV_W6,
        orig_disasm="mov w6, #0x5a",
        fp32_hex="460b8052e503062ae403062ae303062ae203062a8105805260a2019124cbf097",
        tramp_name="rf_lv_draw_mask_lcd_tramp",
        c_symbol="rf_lv_draw_mask_c",
    ),
)

LV_SEC6_SITES: Tuple[int, ...] = tuple(site.va for site in LV_HOOK_SITES)


def verify_liveview_sites(gfx: FirmwareImage) -> None:
    """Fail-closed verification of all 4 Section-6 LV hook sites and templates."""
    ver = gfx.spec.version
    for site in LV_HOOK_SITES:
        got_fp = gfx.read(site.va, 32)
        (got_word,) = struct.unpack_from("<I", got_fp, 0)
        if got_word != site.orig_word:
            raise ValueError(
                f"v{ver} {site.hook_id} ({site.name}) @ {site.va:#x}: "
                f"got word {got_word:#010x} ({disasm_one(site.va, got_word)}), "
                f"expected {site.orig_word:#010x} ({site.orig_disasm})"
            )
        if got_fp.hex() != site.fp32_hex:
            raise ValueError(
                f"v{ver} {site.hook_id} ({site.name}) @ {site.va:#x}: "
                f"32-byte fingerprint mismatch (got {got_fp.hex()}, expected {site.fp32_hex})"
            )

    # Verify the 9 aspect-override caller BL sites still target VA_LV_IS_CROP_ACTIVE
    for lr in LV_ASPECT_OVERRIDE_LRS:
        bl_pc = lr - 4
        (bl_word,) = gfx.unpack("<I", bl_pc)
        want_bl = enc_bl(bl_pc, VA_LV_IS_CROP_ACTIVE)
        if bl_word != want_bl:
            raise ValueError(
                f"v{ver} aspect-override BL @ {bl_pc:#x}: "
                f"got {bl_word:#010x}, expected {want_bl:#010x} (bl {VA_LV_IS_CROP_ACTIVE:#x})"
            )

    # Verify stock EVF/LCD widget templates (+0x68 RGBA rect type=0x0b, alpha=0x64)
    for label, base in (("EVF", VA_EVF_CROP_CONTAINER), ("LCD", VA_LCD_CROP_CONTAINER)):
        tmpl = gfx.read(base + 0x68, 0x68)
        (wtype,) = struct.unpack_from("<I", tmpl, 0x18)
        alpha = tmpl[0x4C]
        if wtype != 0x0B or alpha != 0x64:
            raise ValueError(
                f"v{ver} unexpected {label} crop widget template @ {base + 0x68:#x}: "
                f"type={wtype:#x}, alpha={alpha:#x}"
            )


def _emit_lv1_tramp(va: int, rf_lv_is_active_c: int) -> bytes:
    """LV1 (`0x06012DB0`): pass caller LR (`x30`) to `rf_lv_is_active_c`; fallback to stock."""
    fallback_pc = va + 0x1C
    insns = [
        STOCK_WORD_LV_IS_ACTIVE,                  # +0x00: stp x29, x30, [sp, #-0x10]!
        enc_add_x_imm(29, 31, 0),                 # +0x04: mov x29, sp
        enc_mov_x(0, 30),                         # +0x08: mov x0, x30 (caller_lr)
        enc_bl(va + 0x0C, rf_lv_is_active_c),     # +0x0C: bl rf_lv_is_active_c
        enc_cbz_w(0, va + 0x10, fallback_pc),     # +0x10: cbz w0, .Lstock
        enc_ldp_x_post(29, 30, 31, 0x10),         # +0x14: ldp x29, x30, [sp], #0x10
        enc_ret(),                                # +0x18: ret (returns w0 = 1)
        enc_b(fallback_pc, VA_LV_IS_CROP_ACTIVE + 4),  # +0x1C: b 0x06012DB4
    ]
    return struct.pack(f"<{len(insns)}I", *insns)


def _emit_lv2_tramp(va: int, rf_lv_calc_crop_entry_c: int) -> bytes:
    """LV2 (`0x06012E08`): call `rf_lv_calc_crop_entry_c`; on 0 restore x0..x7 and run stock."""
    fallback_pc = va + 0x28
    insns = [
        enc_stp_x_pre(29, 30, 31, -0x50),         # +0x00: stp x29, x30, [sp, #-0x50]!
        enc_add_x_imm(29, 31, 0),                 # +0x04: mov x29, sp
        enc_stp_x_off(0, 1, 31, 0x10),            # +0x08: stp x0, x1, [sp, #0x10]
        enc_stp_x_off(2, 3, 31, 0x20),            # +0x0C: stp x2, x3, [sp, #0x20]
        enc_stp_x_off(4, 5, 31, 0x30),            # +0x10: stp x4, x5, [sp, #0x30]
        enc_stp_x_off(6, 7, 31, 0x40),            # +0x14: stp x6, x7, [sp, #0x40]
        enc_bl(va + 0x18, rf_lv_calc_crop_entry_c),  # +0x18: bl rf_lv_calc_crop_entry_c
        enc_cbz_w(0, va + 0x1C, fallback_pc),     # +0x1C: cbz w0, .Lstock
        enc_ldp_x_post(29, 30, 31, 0x50),         # +0x20: ldp x29, x30, [sp], #0x50
        enc_ret(),                                # +0x24: ret (returns w0 = 1)
        enc_ldp_x_off(0, 1, 31, 0x10),            # +0x28: ldp x0, x1, [sp, #0x10]
        enc_ldp_x_off(2, 3, 31, 0x20),            # +0x2C: ldp x2, x3, [sp, #0x20]
        enc_ldp_x_off(4, 5, 31, 0x30),            # +0x30: ldp x4, x5, [sp, #0x30]
        enc_ldp_x_off(6, 7, 31, 0x40),            # +0x34: ldp x6, x7, [sp, #0x40]
        enc_ldp_x_post(29, 30, 31, 0x50),         # +0x38: ldp x29, x30, [sp], #0x50
        STOCK_WORD_LV_CALC_RECT,                  # +0x3C: stp x29, x30, [sp, #-0x70]!
        enc_b(va + 0x40, VA_LV_CALC_CROP_RECT + 4),  # +0x40: b 0x06012E0C
    ]
    return struct.pack(f"<{len(insns)}I", *insns)


def _emit_lv_mask_tramp(va: int, site_va: int, rf_lv_draw_mask_c: int) -> bytes:
    """LV3/LV4 (`0x063C0348`/`0x063C08E0`): draw 4 mask strips preserving x19..x28, resume stock."""
    insns = [
        enc_stp_x_pre(29, 30, 31, -0x10),         # +0x00: stp x29, x30, [sp, #-0x10]!
        enc_add_x_imm(29, 31, 0),                 # +0x04: mov x29, sp
        enc_mov_x(0, 19),                         # +0x08: mov x0, x19 (container_base)
        enc_mov_w(1, 21),                         # +0x0C: mov w1, w21 (dx)
        enc_mov_w(2, 20),                         # +0x10: mov w2, w20 (dy)
        enc_bl(va + 0x14, rf_lv_draw_mask_c),     # +0x14: bl rf_lv_draw_mask_c
        enc_ldp_x_post(29, 30, 31, 0x10),         # +0x18: ldp x29, x30, [sp], #0x10
        enc_movz_w(6, 0x5A),                      # +0x1C: mov w6, #0x5a (displaced)
        enc_b(va + 0x20, site_va + 4),            # +0x20: b <site_va + 4>
    ]
    return struct.pack(f"<{len(insns)}I", *insns)


def emit_liveview_trampolines(base_va: int, c_syms: Mapping[str, int]) -> Dict[str, Any]:
    """Emit all 4 zero-clobber Section-6 live-view ASM trampolines starting at `base_va`.

    Returns `{base_va, size, blob, trampolines, sec6_patches}`.
    """
    if base_va % 4 != 0:
        raise ValueError(f"Live-view trampoline base_va {base_va:#x} must be 4-byte aligned")

    required = ("rf_lv_is_active_c", "rf_lv_calc_crop_entry_c", "rf_lv_draw_mask_c")
    missing = [name for name in required if name not in c_syms]
    if missing:
        raise ValueError(f"Missing live-view C symbols for trampolines: {missing}")

    buf = bytearray()
    tramp_vas: Dict[str, int] = {}

    def _append(name: str, chunk: bytes) -> int:
        va = base_va + len(buf)
        tramp_vas[name] = va
        buf.extend(chunk)
        return va

    lv1_va = _append("rf_lv_is_active_tramp", _emit_lv1_tramp(base_va + len(buf), c_syms["rf_lv_is_active_c"]))
    lv2_va = _append(
        "rf_lv_calc_rect_tramp", _emit_lv2_tramp(base_va + len(buf), c_syms["rf_lv_calc_crop_entry_c"])
    )
    lv3_va = _append(
        "rf_lv_draw_mask_evf_tramp",
        _emit_lv_mask_tramp(base_va + len(buf), VA_LV_DRAW_CROP_EVF, c_syms["rf_lv_draw_mask_c"]),
    )
    lv4_va = _append(
        "rf_lv_draw_mask_lcd_tramp",
        _emit_lv_mask_tramp(base_va + len(buf), VA_LV_DRAW_CROP_LCD, c_syms["rf_lv_draw_mask_c"]),
    )

    blob = bytes(buf)
    errors = validate_cave_instructions(base_va, blob, require_no_fp=True)
    if errors:
        raise RuntimeError(f"Live-view trampoline audit failed: {errors}")
    # Round-trip decode every instruction with Capstone
    disasm_block(base_va, blob)

    tramp_by_site = {
        VA_LV_IS_CROP_ACTIVE: lv1_va,
        VA_LV_CALC_CROP_RECT: lv2_va,
        VA_LV_DRAW_CROP_EVF: lv3_va,
        VA_LV_DRAW_CROP_LCD: lv4_va,
    }
    sec6_patches: List[Tuple[int, int, int]] = [
        (site.va, site.orig_word, enc_b(site.va, tramp_by_site[site.va]))
        for site in LV_HOOK_SITES
    ]

    return {
        "base_va": base_va,
        "size": len(blob),
        "blob": blob,
        "trampolines": tramp_vas,
        "sec6_patches": sec6_patches,
    }


def build_liveview_sec6_patches(
    gfx: FirmwareImage,
    base_va: int,
    c_syms: Mapping[str, int],
) -> Dict[str, Any]:
    """Verify all 4 Section-6 sites on `gfx` and emit live-view trampolines + patches."""
    verify_liveview_sites(gfx)
    return emit_liveview_trampolines(base_va, c_syms)
