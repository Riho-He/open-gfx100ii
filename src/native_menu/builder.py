"""Clean-room GFX100 II Native Menu & In-Camera Switch RAM-Only Builder (Plan B, v2.50 & v2.51).

Uses the verified 1.31 MiB all-zero RWX RAM cavity `[0x00DB1000, 0x00F00000)` inside Slot 2
`ffboot.bin` (loaded via `fujimod` `RamPatches::payloads` with `replaces` zero-hash verification,
keeping the exact 2-file `ffboot.bin` + `marble_init.bin` Slot 2 layout and 31,416,320 B size):

  1. In-camera `MOVIE SETTING` native menu switches (strictly RAM-only; ZERO NVRAM/EEPROM writes):
     - `INTERNAL RAW (RAW-A)` (`ON` / `OFF`, toggles RAW-A `st->stopped` directly in `SAFE_LOW_BSS`).
     - `180 DEG SHUTTER` (`ON` / `OFF`, dynamically gates `shutter-180` auto-follow).
  2. Independent native `4:3 OPEN GATE` (`3840 x 2880`) inside `MOVIE FORMAT: GF -> MOVIE MODE`:
     - Preserves stock 35mm CCD selection and both 4776 x 3184 playback rows.
     - Forwards the standard GF 4K 16:9 value to the stock settings service.
     - Enables `23.98P / 24P / 25P / 29.97P` and disables `50P / 59.94P` in `4:3 OPEN GATE`.
  3. Language-independent UTF-16LE message injection in Section 6 (`0x063F4AE4`, `0x063F4D5C`,
     `0x063F4DB4`) using verified unreferenced stock `MSG_ID`s so all 35 camera languages work
     and survive runtime language reloads of `[0x00F00000, 0x00F60000)`.
"""

from __future__ import annotations

import hashlib
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..aarch64 import (
    TRAMPOLINE_ADDR,
    decode_b_target,
    decode_bl_target,
    disasm_one,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldr_w_uimm,
    enc_ldrb_w_reg,
    enc_movz_w,
    enc_ret,
    enc_ubfx_w,
    validate_cave_instructions,
)
from ..firmware_dat import FirmwareImage
from ..flog2c_cinema import (
    SHARP_FLOG_BRANCH,
    SHARP_FLOG_DISPATCH,
    SHARP_FLOG_JOIN,
    SHARP_HALF_SITES,
)
from ..hdmi_monitor.builder import HDMI_SITE, HDMI_STOCK_WORD
from ..raw_a.builder import BSS_BASE as RAW_BSS_BASE
from ..raw_a.builder import HOOK_SITES, RA5A_MAGIC
from ..raw_a.compiler import compile_and_link_c
from ..video_layout import video_layout
from ..rf_crop import (
    CUSTOM_ITEM_RF_CROP,
    CUSTOM_NODE_ID_RF_CROP,
    CUSTOM_SETP_RF_CROP,
    RF_CUSTOM_MSG_IDS,
    RF_STATE_VA,
    STOCK_KIND_SHOOTING_TAB,
    STOCK_MSG_SHOOTING_TAB_HDR,
    VA_SHOOTING_TAB_NODE,
    build_rf_crop_assets,
)
from .ffvg_icons import (
    build_og_4x3_hud_icon,
    build_og_4x3_qmenu_icon,
    build_og_4x3_rec_icon,
    build_og_4x3_short_icon,
    build_og_4x3_wide_icon,
    build_og_sublcd_bitmap,
)

# ---------------------------------------------------------------------------
# Verified Post-Section1 RWX RAM Cavity Layout (identical v2.50 & v2.51)
# ---------------------------------------------------------------------------

CAVITY_BASE = 0x00DB1000
CAVITY_END = 0x00F00000  # 1,372,160 B (strictly below 0x00F00000..0x00F60000 language bank hazard)

STATE_VA = CAVITY_BASE             # 0x00DB1000 (256 B RW RAM state, never written to NVRAM)
MSG_POOL_VA = CAVITY_BASE + 0x0100 # 0x00DB1100 (custom UTF-16LE string records + descriptors)
MENU_DATA_VA = CAVITY_BASE + 0x1000 # 0x00DB2000 (MenuNode + cloned/extended children/visuals + hook tables)
CODE_CAVE_VA = CAVITY_BASE + 0x4000 # 0x00DB5000 (compiled C + naked AArch64 hooks & installers)
CODE_CAVE_CAP = 0x3000              # 12 KiB
STUB_CAVE_VA = CODE_CAVE_VA + CODE_CAVE_CAP  # 0x00DB8000 (zero-clobber table/branch selector stubs)
STUB_CAVE_CAP = 0x2000              # 8 KiB
SHADOW_TBL_VA = STUB_CAVE_VA + STUB_CAVE_CAP # 0x00DBA000 (shadow copies of Open Gate tables)

NATIVE_MENU_MAGIC = 0x4E4D454E  # "NMEN"
NATIVE_MENU_VERSION = 1

FLAG_HAS_RAW_A = 1 << 0
FLAG_HAS_OG_4X3 = 1 << 1
FLAG_HAS_SH180 = 1 << 2
FLAG_HAS_HDMI = 1 << 3
FLAG_HAS_OS4K = 1 << 4
FLAG_HAS_FLOG2_SHARP = 1 << 5
FLAG_HAS_RF_CROP = 1 << 6

# Offsets inside NativeMenuState @ STATE_VA (0x00DB1000)
OFF_MAGIC = 0x00
OFF_VERSION = 0x04
OFF_FLAGS = 0x08
OFF_RAW_A_EN = 0x0C
OFF_OG_4X3_ACT = 0x10
OFF_SH180_EN = 0x14
OFF_SEC5_INST = 0x18
OFF_SEC6_INST = 0x1C
OFF_COMMIT_CNT = 0x20
OFF_LAST_SETP = 0x24
OFF_LAST_VAL = 0x28
OFF_FLOG2_SHARP = 0x2C

# Custom menu IDs strictly outside all stock GFX100 II enum domains
STOCK_KIND_MOVIE_TAB = 0x08A  # matches VA_MOVIE_TAB_NODE->kind (native half-screen right slide-over drawer)
# The native pointer directory at 0x01D77310 contains all 1670 IDs, including
# leaves absent from a parent-only traversal. The drawers are reached by
# direct child pointers. Their local tags are not indices into that directory.
CUSTOM_NODE_ID_RAW_A = 0x0686
CUSTOM_NODE_ID_SH180 = 0x0687
CUSTOM_NODE_ID_FLOG2_SHARP = 0x0689
CUSTOM_ITEM_RAW_A = 0x26D  # stock max MENUCOM_ITEM = 0x26C
CUSTOM_ITEM_SH180 = 0x26E
CUSTOM_ITEM_FLOG2_SHARP = 0x270
CUSTOM_SETP_RAW_A = 0xDE0  # stock max SETP = 0xDD2
CUSTOM_SETP_SH180 = 0xDE1
CUSTOM_SETP_FLOG2_SHARP = 0xDE3
CUSTOM_PIXEL_OG43 = 0x16   # stock MOVIE_PIXEL = 0x00..0x15

# Verified unreferenced stock MSG_IDs (all s3_10B=(0,0,30,36,48), 0 MenuVisual & 0 s2 MOVZ refs, v2.50 & v2.51)
MSG_RAW_A_TITLE = 0x031D
MSG_RAW_A_HELP = 0x1335
MSG_OG_OPT = 0x0CC7
MSG_OG_RES = 0x13B0
MSG_OG_SHORT = 0x0A83
MSG_SH180_TITLE = 0x0A84
MSG_SH180_HELP = 0x0A87

# Verified unreferenced SR-AUTO MSG_IDs in 0x0Dxx (blank s3_10B, 0 MenuVisual, 0 s6 MOVZ/widget refs, v2.50 & v2.51)
MSG_FLOG2_SHARP_TITLE = 0x0D2B
MSG_FLOG2_SHARP_HELP = 0x0D2F
MSG_FLOG2_SHARP_ETRN_SHORT = 0x0D30
MSG_FLOG2_SHARP_ETRN_OPT = 0x0D32
MSG_FLOG2_SHARP_HALF_SHORT = 0x0D33
MSG_FLOG2_SHARP_HALF_OPT = 0x0D34
MSG_FLOG2_SHARP_ZERO_SHORT = 0x0D35
MSG_FLOG2_SHARP_ZERO_OPT = 0x0D37

# Verified unreferenced stock FFVG icon IDs (0 literal + 0 MOVZ/MOVK refs across v2.50 & v2.51, inside 0xFF000000..0xFF0011C1)
ICON_OG_QMENU = 0xFF000B5F     # 80x48  Q-menu MOVIE MODE tile (vis[4]): [OG] filmstrip + 4:3
ICON_OG_WIDE = 0xFF000DB7      # 150x42 MOVIE_PIXEL summary icon (vis[1]): stacked [OG / 4:3] filmstrip
ICON_OG_HUD_OL = 0xFF000DB8    # 72x36  Live View HUD _OL badge (fallback 0xFF00020C when og_4x3_active==0)
ICON_OG_HUD_PLAIN = 0xFF000DB9 # 72x36  Live View Rear Info badge (fallback 0xFF00092B when og_4x3_active==0)
ICON_OG_REC_OL = 0xFF000DBA    # 28x36  Card-1/2 sub-label badge (fallback 0xFF00045D when og_4x3_active==0)
ICON_OG_SHORT = 0xFF00118E     # 66x32  MOVIE_PIXEL menu icon (vis[2]):    [OG] filmstrip + 4:3

# Stock 35mm 4.8K 3:2 FFVG icon IDs (used as dynamic fallback when og_4x3_active == 0)
STOCK_ICON_48K_OL = 0xFF00020C
STOCK_ICON_48K_PLAIN = 0xFF00092B
STOCK_ICON_REC_48K_OL = 0xFF00045D

# Stock localized ON / OFF & tab / Q-menu header MSG_IDs (identical across all 35 languages)
STOCK_MSG_MOVIE_TAB_HDR = 0x034A
STOCK_MSG_MOVIE_MODE_HDR = 0x0924
STOCK_MSG_QMENU_MOVIE_MODE_HDR = 0x0C99
STOCK_MSG_ON_SHORT = 0x140B
STOCK_MSG_OFF_SHORT = 0x140C
STOCK_MSG_ON_OPT = 0x140E
STOCK_MSG_OFF_OPT = 0x140F

# Stock firmware symbols (ALL verified delta=0 between v2.50 and v2.51 unless noted)
VA_SET_SETTING = 0x011F35DC
VA_GET_SETTING = 0x011F3604
VA_CACHED_MENU_INFO_CMP1 = 0x011F45C4
VA_CACHED_MENU_INFO_CMP2 = 0x011F462C
VA_CACHED_MENU_INFO_CMP3 = 0x011F4690
VA_RULE_ENGINE = 0x011FDBD4
VA_VALUE_MAPPER = 0x013CFB60
VA_VALUE_MAPPER_ERR = 0x021C8E08
VA_WRITE_MOVIE_SIZE = 0x013D4BDC
VA_WRITE_MOVIE_ASPECT = 0x013D5004
VA_WRITE_MOVIE_ASPECT2 = 0x013D509C
VA_PIXEL_FROM_SIZE_ASP = 0x014121C8
VA_OG_RULE_1418EC0_FMT = 0x01418FE4    # delta=0 across v2.50 & v2.51
VA_SUBLCD_BMP_LDR = 0x0150E238         # delta=0 across v2.50 & v2.51 (Top Sub-LCD blitter glyph ptr load)
VA_OG_MOVIE_CTX_FMT_V250 = 0x015E9704  # +8 in v2.51
VA_OG_SENSOR_FMT_V250 = 0x015ED35C     # +8 in v2.51
VA_LIVE_MOVIE_FPS = 0x0297C690
VA_LIVE_HS_MOVIE = 0x02A16180
VA_LIVE_MOVIE_FMT = 0x0297C710

VA_MOVIE_TAB_NODE = 0x018FE2D8
VA_QMENU_MOVIE_MODE_NODE = 0x01929BC8
VA_MOVIE_PIXEL_NODE = 0x0197ADA0

VA_MENU_COMMIT = 0x03015C54
VA_MENU_GET = 0x0302152C
VA_MENU_GATE = 0x03028744
VA_OG_RECMV_SAC_FMT = 0x03210134       # delta=0 across v2.50 & v2.51 (Section 5)

VA_IS_MODE15_CMP = 0x06010448          # delta=0 across v2.50 & v2.51 (is_movie_mode_active case 0x15)
VA_MSG_NUM_LINES = 0x063F4AE4
VA_MSG_MAX_WIDTH = 0x063F4D5C
VA_MSG_GET_ENTRY = 0x063F4DB4
VA_ICON_GET_WIDTH = 0x063F4F80
VA_ICON_GET_HEIGHT = 0x063F4FD0
VA_ICON_GET_TYPE = 0x063F5020
VA_ICON_GET_DATA = 0x063F5070

SUBLCD_GLYPH_48K = 0x16DE              # 60x24 1bpp filmstrip glyph in Section-4 table 0x01A62700

VA_SH180_B_SELECT = 0x016EBCBC
VA_SH180_SELECT = 0x016F53F0
VA_SH180_SUBMIT = 0x016F53FC
VA_SH180_SNAPSHOT = 0x01419DCC
VA_RAW_CLOSE = next(site for _, site, _, name in HOOK_SITES if name == "ra10_hook_recmvf_close")

# Open Gate Section-4 & Section-5 tables for independent 4:3 Open Gate vs stock 35mm 4.8K 3:2
OG_SEC4_TABLES: Tuple[Tuple[str, int, int, Tuple[Tuple[int, bool], ...]], ...] = (
    # (name, stock_base, size_bytes, ((site_v250, shifts_by_8_in_v251), ...))
    ("ui_fps_rule", 0x01709CF0, 472, ((0x011FCA54, False),)),
    ("dim_width", 0x01C7A220, 1368, ((0x015E8010, True),)),
    ("dim_height", 0x01C7A778, 1368, ((0x015E80E4, True),)),
    (
        "geometry",
        0x01B32450,
        1280,
        (
            (0x0157C804, True),
            (0x0157CD24, True),
            (0x0157CD7C, True),
            (0x0157CDB4, True),
            (0x0157CE24, True),
            (0x0157CE90, True),
        ),
    ),
    (
        "movie_fmt",
        0x01C6DB30,
        29640,
        (
            (0x015E5ED4, True),
            (0x015E5EE4, True),
            (0x015E60F4, True),
            (0x015E6130, True),
        ),
    ),
    (
        "codec",
        0x01C7E638,
        18880,
        (
            (0x015F3E3C, True),
            (0x015F56A4, True),
            (0x015F5814, True),
            (0x015F58D8, True),
        ),
    ),
)

VA_MOVIE_CCD_PAIRS = 0x03869608
MOVIE_CCD_PAIRS_SIZE = 2008  # 251 pairs * 8 B
MOVIE_CCD_PAIRS_SITES: Tuple[int, ...] = (
    0x0340B338,
    0x0340B390,
    0x0340CB88,
    0x0340CC48,
    0x0340CC98,
    0x0340CE60,
    0x0341088C,
    0x03410BDC,
    0x03410C30,
)

# Section-5 Open Gate runtime hook sites (delta=0 across v2.50 & v2.51)
VA_OG_AFBOX1_SEC5 = 0x0313F1A0
VA_OG_FOV_SEC5 = 0x03302C24
VA_OG_CCD_PAIR_SEC5 = 0x0340A4A8

# Extend only the two playback lookups' unknown-size cases. Both tables, the
# 35mm aspect selector and all existing successful lookups remain stock.
PLAYBACK_MISSES = (
    (0x068F6D5C, 0x52800280, "nm_playback_info_miss"),
    (0x069048CC, 0x12800000, "nm_playback_id_miss"),
)

# Section-4 `get_cached_menu_info` stock verification words (delta=0; accept up to 0xDE3 = F-LOG2 SHARPNESS)
CACHED_MENU_INFO_CMPS: Tuple[Tuple[int, int, int], ...] = (
    (VA_CACHED_MENU_INFO_CMP1, 0x7137485F, 0x71378C5F),  # cmp w2, #0xdd2 -> cmp w2, #0xde3
    (VA_CACHED_MENU_INFO_CMP2, 0x7137483F, 0x71378C3F),  # cmp w1, #0xdd2 -> cmp w1, #0xde3
    (VA_CACHED_MENU_INFO_CMP3, 0x7137483F, 0x71378C3F),  # cmp w1, #0xdd2 -> cmp w1, #0xde3
)

# When `rf_crop=True`, extend the cached-info ceiling by 1 to accept CUSTOM_SETP_RF_CROP (0xDE4)
CACHED_MENU_INFO_CMPS_RF_CROP: Tuple[Tuple[int, int, int], ...] = (
    (VA_CACHED_MENU_INFO_CMP1, 0x7137485F, 0x7137905F),  # cmp w2, #0xdd2 -> cmp w2, #0xde4
    (VA_CACHED_MENU_INFO_CMP2, 0x7137483F, 0x7137903F),  # cmp w1, #0xdd2 -> cmp w1, #0xde4
    (VA_CACHED_MENU_INFO_CMP3, 0x7137483F, 0x7137903F),  # cmp w1, #0xdd2 -> cmp w1, #0xde4
)

# 12 Section-6 guarded widget icon_id patches (delta=0 across v2.50 & v2.51; Playback 0x064A7E60.. untouched!)
OG_SEC6_WIDGET_ICON_PATCHES: Tuple[Tuple[int, int, int], ...] = (
    # Live View HUD 72x36 _OL badges (0xFF00020C -> 0xFF000DB8)
    (0x067C90C8, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C9 (0x063548E0 EVF/scaled)
    (0x067C9130, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C9 (0x063548E0 EVF/scaled)
    (0x067CB900, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C10 (0x06357550 LCD)
    (0x067CB968, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C10 (0x06357550 LCD)
    (0x066492B0, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C8 (0x061DA014 alt LV HUD)
    (0x06649318, STOCK_ICON_48K_OL, ICON_OG_HUD_OL),        # C8 (0x061DA014 alt LV HUD)
    # Live View Rear Info 72x36 plain badges (0xFF00092B -> 0xFF000DB9)
    (0x064FD500, STOCK_ICON_48K_PLAIN, ICON_OG_HUD_PLAIN),  # C4 (0x060AD1BC rear info)
    (0x064FD568, STOCK_ICON_48K_PLAIN, ICON_OG_HUD_PLAIN),  # C4 (0x060AD1BC rear info)
    # Card-1/2 28x36 sub-labels (0xFF00045D -> 0xFF000DBA)
    (0x066EF9A8, STOCK_ICON_REC_48K_OL, ICON_OG_REC_OL),    # Card-A (0x06277F0C)
    (0x066EFEF0, STOCK_ICON_REC_48K_OL, ICON_OG_REC_OL),    # Card-B (0x062786B8)
    (0x066F0438, STOCK_ICON_REC_48K_OL, ICON_OG_REC_OL),    # Card-C (0x06278D94)
    (0x066F0980, STOCK_ICON_REC_48K_OL, ICON_OG_REC_OL),    # Card-D (0x062797F0)
)

# Open Gate sensor/ISP/SAC-RAW/direct-rule/Sub-LCD/HUD & F-Log2 sharpness stock words
STOCK_WORD_SENSOR_FMT = 0x71000C1F       # cmp w0, #3
STOCK_WORD_RECMV_SAC_FMT = 0xB9400401    # ldr w1, [x0, #4]
STOCK_WORD_MOVIE_CTX_FMT = 0xB946EA60    # ldr w0, [x19, #0x6e8]
STOCK_WORD_RULE_1418EC0_FMT = 0xB905EFE0 # str w0, [sp, #0x5ec]
STOCK_WORD_SUBLCD_BMP_LDR = 0xF940046A   # ldr x10, [x3, #8]
STOCK_WORD_IS_MODE15_CMP = 0xF100341F    # cmp x0, #0xd
STOCK_WORD_SHARP_FLOG_BRANCH = 0xB940F660  # ldr w0, [x19, #0xf4]
STOCK_WORD_SHARP_HALF = 0x12001C17         # and w23, w0, #0xff

# Displaced first instructions verified against stock firmware before patching
STOCK_WORDS_S4: Dict[int, int] = {
    VA_RULE_ENGINE: 0xD10D03FF,         # sub sp, sp, #0x340
    VA_VALUE_MAPPER: 0x7137481F,        # cmp w0, #0xdd2
    VA_WRITE_MOVIE_SIZE: 0xA9BE7BFD,    # stp x29, x30, [sp, #-0x20]!
    VA_WRITE_MOVIE_ASPECT: 0xA9BE7BFD,  # stp x29, x30, [sp, #-0x20]!
    VA_WRITE_MOVIE_ASPECT2: 0xA9BE7BFD, # stp x29, x30, [sp, #-0x20]!
    VA_PIXEL_FROM_SIZE_ASP: 0x2A0003E4, # mov w4, w0
    VA_SUBLCD_BMP_LDR: STOCK_WORD_SUBLCD_BMP_LDR,
}
STOCK_WORDS_S5: Dict[int, int] = {
    VA_MENU_GATE: 0xD11243FF,           # sub sp, sp, #0x490
    VA_MENU_GET: 0xA9B07BFD,            # stp x29, x30, [sp, #-0x100]!
    VA_MENU_COMMIT: 0xA9B77BFD,         # stp x29, x30, [sp, #-0x90]!
}
STOCK_WORDS_S6: Dict[int, int] = {
    VA_IS_MODE15_CMP: STOCK_WORD_IS_MODE15_CMP,  # cmp x0, #0xd
    VA_MSG_NUM_LINES: 0xAA0003E1,       # mov x1, x0
    VA_MSG_MAX_WIDTH: 0xAA0003E1,       # mov x1, x0
    VA_MSG_GET_ENTRY: 0xD2828D21,       # mov x1, #0x1469
    VA_ICON_GET_WIDTH: 0x929FFFE1,      # mov x1, #-0x10000
    VA_ICON_GET_HEIGHT: 0x929FFFE1,     # mov x1, #-0x10000
    VA_ICON_GET_TYPE: 0x929FFFE1,       # mov x1, #-0x10000
    VA_ICON_GET_DATA: 0x929FFFE1,       # mov x1, #-0x10000
}


def _align(val: int, align: int = 8) -> int:
    return (val + align - 1) & ~(align - 1)


def _enc_add_x_imm12(rd: int, rn: int, imm12: int) -> int:
    if not (0 <= rd <= 30 and 0 <= rn <= 30 and 0 <= imm12 <= 0xFFF):
        raise ValueError(f"Invalid ADD imm12: rd={rd}, rn={rn}, imm12={imm12:#x}")
    return 0x91000000 | (imm12 << 10) | (rn << 5) | rd


def _enc_cbz_w(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 != 0 or not (-(1 << 20) <= delta < (1 << 20)):
        raise ValueError(f"CBZ out of range: {pc:#x} -> {target:#x}")
    return 0x34000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def _enc_cbnz_w(rt: int, pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 != 0 or not (-(1 << 20) <= delta < (1 << 20)):
        raise ValueError(f"CBNZ out of range: {pc:#x} -> {target:#x}")
    return 0x35000000 | (((delta >> 2) & 0x7FFFF) << 5) | rt


def _decode_adrp_add_pair(gfx: FirmwareImage, site: int, expected_addr: int) -> int:
    """Verify `site` is `adrp xD, #page; add xD, xD, #lo12` targeting `expected_addr`, returning `rd`."""
    w0, w1 = gfx.unpack("<2I", site)
    if (w0 & 0x9F000000) != 0x90000000:
        raise ValueError(f"Expected ADRP at {site:#x}, got {w0:#010x}")
    rd = w0 & 0x1F
    immlo = (w0 >> 29) & 3
    immhi = (w0 >> 5) & 0x7FFFF
    imm = (immhi << 2) | immlo
    if imm & (1 << 20):
        imm -= 1 << 21
    page = (site & ~0xFFF) + (imm << 12)
    if (w1 & 0xFFC003FF) != (0x91000000 | (rd << 5) | rd):
        raise ValueError(f"Expected ADD x{rd}, x{rd}, #imm12 at {site + 4:#x}, got {w1:#010x}")
    lo12 = (w1 >> 10) & 0xFFF
    if page + lo12 != expected_addr:
        raise ValueError(
            f"ADRP+ADD at {site:#x} resolves to {page + lo12:#x}, expected {expected_addr:#x}"
        )
    return rd


def _emit_table_selector_stub(
    stub_va: int,
    rd: int,
    site: int,
    stock_base: int,
    shadow_base: int,
) -> bytes:
    """Emit a 9-insn (36 B) zero-clobber selector stub: clobbers ONLY `x<rd>`, zero NZCV/LR/SP touch."""
    insns = [
        enc_adrp(stub_va + 0x00, rd, STATE_VA & ~0xFFF),
        enc_ldr_w_uimm(rd, rd, OFF_OG_4X3_ACT),
        _enc_cbz_w(rd, stub_va + 0x08, stub_va + 0x18),
        enc_adrp(stub_va + 0x0C, rd, shadow_base & ~0xFFF),
        _enc_add_x_imm12(rd, rd, shadow_base & 0xFFF),
        enc_b(stub_va + 0x14, site + 8),
        enc_adrp(stub_va + 0x18, rd, stock_base & ~0xFFF),
        _enc_add_x_imm12(rd, rd, stock_base & 0xFFF),
        enc_b(stub_va + 0x20, site + 8),
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"Selector stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_og_branch_guard_stub(
    stub_va: int,
    scratch_reg: int,
    og_target: int,
    fallback_insns: Sequence[int],
    fallback_target: int,
) -> bytes:
    """Emit a zero-flag-clobber guard: if `og_4x3_active != 0` branch to `og_target`, else run fallback."""
    insns: List[int] = [
        enc_adrp(stub_va + 0x00, scratch_reg, STATE_VA & ~0xFFF),
        enc_ldr_w_uimm(scratch_reg, scratch_reg, OFF_OG_4X3_ACT),
        _enc_cbz_w(scratch_reg, stub_va + 0x08, stub_va + 0x10),
        enc_b(stub_va + 0x0C, og_target),
    ]
    pc = stub_va + 0x10
    for w in fallback_insns:
        insns.append(w)
        pc += 4
    insns.append(enc_b(pc, fallback_target))
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"OG guard stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_sh180_gate_stub(stub_va: int) -> bytes:
    """Emit 4-insn `shutter-180` toggle guard at `0x016EBCBC` (`x20` dead at both targets)."""
    insns = [
        enc_adrp(stub_va + 0x00, 20, STATE_VA & ~0xFFF),
        enc_ldr_w_uimm(20, 20, OFF_SH180_EN),
        _enc_cbz_w(20, stub_va + 0x08, stub_va + 0x10),
        enc_b(stub_va + 0x0C, VA_SH180_SELECT),
        enc_b(stub_va + 0x10, VA_SH180_SUBMIT),
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"Shutter-180 gate stub failed audit: {errs}")
    return blob


def _emit_sublcd_bmp_stub(stub_va: int, bmp_va: int) -> bytes:
    """Emit 40 B zero-clobber Sub-LCD blitter stub @ `0x0150E238` (clobbers only dead `x6` & output `x10`)."""
    insns = [
        STOCK_WORD_SUBLCD_BMP_LDR,                       # ldr x10, [x3, #8] (displaced)
        enc_movz_w(6, SUBLCD_GLYPH_48K),                 # mov w6, #0x16de
        0x6B06001F,                                      # cmp w0, w6
        enc_bcond(stub_va + 0x0C, stub_va + 0x24, 1),    # b.ne 1f
        enc_adrp(stub_va + 0x10, 6, STATE_VA & ~0xFFF),  # adrp x6, STATE_VA
        enc_ldr_w_uimm(6, 6, OFF_OG_4X3_ACT),            # ldr w6, [x6, #OFF_OG_4X3_ACT]
        _enc_cbz_w(6, stub_va + 0x18, stub_va + 0x24),   # cbz w6, 1f
        enc_adrp(stub_va + 0x1C, 10, bmp_va & ~0xFFF),   # adrp x10, bmp_va
        _enc_add_x_imm12(10, 10, bmp_va & 0xFFF),        # add x10, x10, :lo12:bmp_va
        enc_b(stub_va + 0x24, VA_SUBLCD_BMP_LDR + 4),    # 1f: b 0x0150E23C
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"sublcd_bmp stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_sensor_fmt_stub(stub_va: int, site: int) -> bytes:
    """Emit 36 B `sensor_fmt` stub (`0x015ED35C`/+8): map GF(1)->35mm(3) when `og_4x3_active != 0`."""
    insns = [
        enc_cmp_w_imm(0, 1),                            # cmp w0, #1
        enc_bcond(stub_va + 0x04, stub_va + 0x1C, 1),   # b.ne 1f
        enc_adrp(stub_va + 0x08, 1, STATE_VA & ~0xFFF), # adrp x1, STATE_VA
        enc_ldr_w_uimm(1, 1, OFF_OG_4X3_ACT),           # ldr w1, [x1, #OFF_OG_4X3_ACT]
        _enc_cbz_w(1, stub_va + 0x10, stub_va + 0x1C),  # cbz w1, 1f
        enc_movz_w(0, 3),                               # mov w0, #3 (35mm -> CCD 348)
        enc_ret(),                                      # ret
        STOCK_WORD_SENSOR_FMT,                          # 1f: cmp w0, #3 (displaced)
        enc_b(stub_va + 0x20, site + 4),                # b <site + 4>
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"sensor_fmt stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_recmv_sac_fmt_stub(stub_va: int) -> bytes:
    """Emit 32 B unconditional `recmv_sac_fmt` stub (`0x03210134`): `(fmt==1 && sz==0xF) -> fmt=3`."""
    # Unconditional (NOT gated on og_4x3_active) so OG 4:3 -> GF 4K exit transition detects
    # old=(fmt=1,sz=15)->CCD 353 vs new=(fmt=1,sz=8)->CCD 307 and reallocates cleanly.
    insns = [
        STOCK_WORD_RECMV_SAC_FMT,                         # ldr w1, [x0, #4] (displaced)
        enc_cmp_w_imm(1, 1),                              # cmp w1, #1
        enc_bcond(stub_va + 0x08, stub_va + 0x1C, 1),     # b.ne 1f
        enc_ldr_w_uimm(8, 0, 8),                          # ldr w8, [x0, #8]
        enc_cmp_w_imm(8, 0xF),                            # cmp w8, #0xf
        enc_bcond(stub_va + 0x14, stub_va + 0x1C, 1),     # b.ne 1f
        enc_movz_w(1, 3),                                 # mov w1, #3 (35mm -> CCD 353)
        enc_b(stub_va + 0x1C, VA_OG_RECMV_SAC_FMT + 4),   # 1f: b 0x03210138
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"recmv_sac_fmt stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_movie_ctx_fmt_stub(stub_va: int, site: int) -> bytes:
    """Emit 32 B `movie_ctx_fmt` stub (`0x015E9704`/+8): write `3` to `movie_ctx+0x3FC0` when OG active."""
    insns = [
        STOCK_WORD_MOVIE_CTX_FMT,                       # ldr w0, [x19, #0x6e8] (displaced)
        enc_cmp_w_imm(0, 1),                            # cmp w0, #1
        enc_bcond(stub_va + 0x08, stub_va + 0x1C, 1),   # b.ne 1f
        enc_adrp(stub_va + 0x0C, 1, STATE_VA & ~0xFFF), # adrp x1, STATE_VA
        enc_ldr_w_uimm(1, 1, OFF_OG_4X3_ACT),           # ldr w1, [x1, #OFF_OG_4X3_ACT]
        _enc_cbz_w(1, stub_va + 0x14, stub_va + 0x1C),  # cbz w1, 1f
        enc_movz_w(0, 3),                               # mov w0, #3
        enc_b(stub_va + 0x1C, site + 4),                # 1f: b <site + 4>
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"movie_ctx_fmt stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_rule_1418ec0_fmt_stub(stub_va: int) -> bytes:
    """Emit 40 B `rule_1418ec0_fmt` stub (`0x01418FE4`): spoof `snap_in[0x28C]=2` for `(0, 0xD)` when OG active."""
    insns = [
        _enc_cbnz_w(0, stub_va + 0x00, stub_va + 0x20),   # cbnz w0, 1f
        enc_ldr_w_uimm(1, 31, 0x40C),                     # ldr w1, [sp, #0x40c] (snap_in[0xAC])
        enc_cmp_w_imm(1, 0xD),                            # cmp w1, #0xd
        enc_bcond(stub_va + 0x0C, stub_va + 0x20, 1),     # b.ne 1f
        enc_adrp(stub_va + 0x10, 1, STATE_VA & ~0xFFF),   # adrp x1, STATE_VA
        enc_ldr_w_uimm(1, 1, OFF_OG_4X3_ACT),             # ldr w1, [x1, #OFF_OG_4X3_ACT]
        _enc_cbz_w(1, stub_va + 0x18, stub_va + 0x20),    # cbz w1, 1f
        enc_movz_w(0, 2),                                 # mov w0, #2 (35mm in local snap only)
        STOCK_WORD_RULE_1418EC0_FMT,                      # 1f: str w0, [sp, #0x5ec] (displaced)
        enc_b(stub_va + 0x24, VA_OG_RULE_1418EC0_FMT + 4),# b 0x01418FE8
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"rule_1418ec0_fmt stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_flog2_sharp_branch_stub(stub_va: int, curve_va: int) -> bytes:
    """Emit 68 B live F-Log2/F-Log2 C base sharpness dispatcher @ `0x032CFE64`.

    Modes in `STATE_VA + OFF_FLOG2_SHARP`:
      0 (OFF)    : replay stock `ldr w0, [x19, #0xf4]` -> `0x032CFE68`
      1 (ETERNA) : clamp `w21 <= 15`, load `curve_va[w21]` into `w23` -> `0x032CFDC8`
      2 (HALF)   : replay stock lookup -> halved by `_emit_flog2_sharp_half_stub`
      3 (ZERO)   : `mov w23, #0` -> `0x032CFDC8`
    Clobbers ONLY dead caller-saved `x0, x1`, NZCV, and output `w23`. Zero stack/FP.
    """
    insns = [
        enc_adrp(stub_va + 0x00, 1, STATE_VA & ~0xFFF),       # adrp x1, STATE_VA
        enc_ldr_w_uimm(1, 1, OFF_FLOG2_SHARP),                # ldr w1, [x1, #0x2c]
        enc_cmp_w_imm(1, 1),                                  # cmp w1, #1 (ETERNA)
        enc_bcond(stub_va + 0x0C, stub_va + 0x28, 0),         # b.eq .eterna
        enc_cmp_w_imm(1, 3),                                  # cmp w1, #3 (ZERO)
        enc_bcond(stub_va + 0x14, stub_va + 0x20, 0),         # b.eq .zero
        STOCK_WORD_SHARP_FLOG_BRANCH,                         # ldr w0, [x19, #0xf4]
        enc_b(stub_va + 0x1C, SHARP_FLOG_BRANCH + 4),         # b 0x032CFE68
        # .zero (+0x20):
        enc_movz_w(23, 0),                                    # mov w23, #0
        enc_b(stub_va + 0x24, SHARP_FLOG_JOIN),               # b 0x032CFDC8
        # .eterna (+0x28):
        enc_cmp_w_imm(21, 15),                                # cmp w21, #0xf
        enc_movz_w(0, 15),                                    # mov w0, #0xf
        enc_csel_w(0, 21, 0, 9),                              # csel w0, w21, w0, ls
        enc_adrp(stub_va + 0x34, 1, curve_va & ~0xFFF),       # adrp x1, curve_va
        _enc_add_x_imm12(1, 1, curve_va & 0xFFF),             # add x1, x1, :lo12:curve_va
        enc_ldrb_w_reg(23, 1, 0),                             # ldrb w23, [x1, x0]
        enc_b(stub_va + 0x40, SHARP_FLOG_JOIN),               # b 0x032CFDC8
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"flog2_sharp_branch stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_flog2_sharp_half_stub(stub_va: int) -> bytes:
    """Emit 28 B shared exit stub for `SHARP_HALF_SITES` (`0x032CFE88/A0/B8`).

    All 3 sites execute immediately after `bl 0x158e25c` (result in `w0`; `x1` & NZCV dead)
    and are followed directly by `b 0x032CFDC8` (`SHARP_FLOG_JOIN`).
    Applies `ubfx w23, w0, #1, #7` when `flog2_sharp == 2`, else stock `and w23, w0, #0xff`.
    """
    insns = [
        enc_adrp(stub_va + 0x00, 1, STATE_VA & ~0xFFF),       # adrp x1, STATE_VA
        enc_ldr_w_uimm(1, 1, OFF_FLOG2_SHARP),                # ldr w1, [x1, #0x2c]
        STOCK_WORD_SHARP_HALF,                                # and w23, w0, #0xff
        enc_cmp_w_imm(1, 2),                                  # cmp w1, #2 (HALF)
        enc_bcond(stub_va + 0x10, stub_va + 0x18, 1),         # b.ne +0x18
        enc_ubfx_w(23, 0, 1, 7),                              # ubfx w23, w0, #1, #7
        enc_b(stub_va + 0x18, SHARP_FLOG_JOIN),               # b 0x032CFDC8
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(stub_va, blob, require_no_fp=True)
    if errs:
        raise RuntimeError(f"flog2_sharp_half stub @ {stub_va:#x} failed audit: {errs}")
    return blob


def _emit_msg_hook_asm(
    func_name: str,
    custom_msgs: Sequence[Tuple[int, int, Sequence[str]]],
    kind: str,
    stock_insn: str,
    cont_sym: str,
    *,
    has_rf_crop: bool = False,
) -> str:
    """Generate a zero-stack, zero-RAM-read inline-asm Section-6 message getter hook."""
    lines: List[str] = []
    if not custom_msgs and not has_rf_crop:
        lines.append(f'"{stock_insn}\\n"')
        lines.append(f'"b {cont_sym}\\n"')
    else:
        hi_set = {mid >> 8 for mid, _, _ in custom_msgs}
        if has_rf_crop:
            hi_set.update(mid >> 8 for mid in RF_CUSTOM_MSG_IDS)
        hi_bytes = sorted(hi_set)
        max_hi = hi_bytes[-1]
        if max_hi >= 32:
            raise ValueError(f"Custom MSG_ID high byte {max_hi:#x} exceeds 32-bit bitmask range")
        mask = 0
        for hb in hi_bytes:
            mask |= 1 << hb
        # High-byte bitmap fast reject: rejects all icons (>=0xFF000000) in 3 insns and
        # ~80% of stock string IDs in 7 insns with zero stack, zero RAM reads, zero clobber of x0.
        lines.append('"lsr x8, x0, #8\\n"')
        lines.append(f'"cmp x8, #{max_hi:#x}\\n"')
        lines.append('"b.hi 9f\\n"')
        if mask <= 0xFFFF:
            lines.append(f'"mov w9, #{mask:#x}\\n"')
        else:
            lines.append(f'"mov w9, #{mask & 0xFFFF:#x}\\n"')
            lines.append(f'"movk w9, #{mask >> 16:#x}, lsl #16\\n"')
        lines.append('"lsr w9, w9, w8\\n"')
        lines.append('"tbz w9, #0, 9f\\n"')

        # Numeric label 9 is reserved for the stock fallback.
        if len({m[0] for m in custom_msgs}) != len(custom_msgs):
            raise ValueError("Duplicate native message ID")
        if has_rf_crop and set(RF_CUSTOM_MSG_IDS).intersection(m[0] for m in custom_msgs):
            raise ValueError("RF Crop message ID collides with custom_msgs")
        val_to_lbl: Dict[int, int] = {}
        hit_blocks: List[Tuple[int, str]] = []
        next_lbl = 10 if len(custom_msgs) > 7 else 1
        # Only F-Log2 sharpness (and RF Crop) use 0x0Dxx. A normal English or
        # localized menu miss should not pay for extra exact comparisons in 0x0Dxx.
        hi_0d = 0x0D
        split = next((i for i, (mid, _, _) in enumerate(custom_msgs) if mid >> 8 == hi_0d), None)
        if split is not None:
            if any(mid >> 8 != hi_0d for mid, _, _ in custom_msgs[split:]):
                raise ValueError("0x0Dxx custom IDs must occupy the final message group")
            if split > 0:
                lines.extend([f'"cmp x8, #{hi_0d}\\n"', '"b.eq 8f\\n"'])
        rf_lo_ids = [mid for mid in RF_CUSTOM_MSG_IDS if (mid >> 8) != hi_0d] if has_rf_crop else []
        rf_hi_ids = [mid for mid in RF_CUSTOM_MSG_IDS if (mid >> 8) == hi_0d] if has_rf_crop else []
        for idx, (mid, maxw, text_lines) in enumerate(custom_msgs):
            if split is not None and split > 0 and idx == split:
                for rf_mid in rf_lo_ids:
                    lines.append(f'"cmp x0, #{rf_mid:#x}\\n"')
                    lines.append('"b.eq 99f\\n"')
                lines.extend(['"b 9f\\n"', '"8:\\n"'])
            if kind in ("num_lines", "max_width"):
                val = len(text_lines) if kind == "num_lines" else maxw
                if val not in val_to_lbl:
                    val_to_lbl[val] = next_lbl
                    hit_blocks.append((next_lbl, f'"mov w0, #{val}\\n"\n        "ret\\n"'))
                    next_lbl += 1
                lbl = val_to_lbl[val]
            elif kind == "get_entry":
                entry_va = MSG_POOL_VA + idx * 32 + 0x10
                if (entry_va & ~0xFFF) != (MSG_POOL_VA & ~0xFFF):
                    raise ValueError(f"MSG_POOL entry {entry_va:#x} crosses 4 KiB page boundary")
                lbl = next_lbl
                next_lbl += 1
                hit_blocks.append(
                    (
                        lbl,
                        '"adrp x0, nm_msg_pool_va\\n"\n'
                        f'        "add x0, x0, #{entry_va & 0xFFF:#x}\\n"\n'
                        '        "ret\\n"',
                    )
                )
            else:
                raise ValueError(f"Unknown message hook kind: {kind}")

            if mid <= 0xFFF:
                lines.append(f'"cmp x0, #{mid:#x}\\n"')
            else:
                lines.append(f'"mov w9, #{mid:#x}\\n"')
                lines.append('"cmp x0, x9\\n"')
            lines.append(f'"b.eq {lbl}f\\n"')

        if has_rf_crop:
            assert next_lbl < 98
            if split is None or split == 0:
                for rf_mid in rf_lo_ids:
                    lines.append(f'"cmp x0, #{rf_mid:#x}\\n"')
                    lines.append('"b.eq 99f\\n"')
            for rf_mid in rf_hi_ids:
                lines.append(f'"cmp x0, #{rf_mid:#x}\\n"')
                lines.append('"b.eq 99f\\n"')

        lines.append('"9:\\n"')
        lines.append(f'"{stock_insn}\\n"')
        lines.append(f'"b {cont_sym}\\n"')

        for lbl, block in hit_blocks:
            lines.append(f'"{lbl}:\\n"')
            lines.append(block)

        if has_rf_crop:
            if kind == "num_lines":
                extract_insn = '"ldrsb w0, [x0, #2]\\n"\n        '
            elif kind == "max_width":
                extract_insn = '"ldrsh w0, [x0, #0]\\n"\n        '
            elif kind == "get_entry":
                extract_insn = ""
            else:
                raise ValueError(f"Unknown message hook kind: {kind}")
            lines.append('"99:\\n"')
            lines.append(
                '"stp x29, x30, [sp, #-0x20]!\\n"\n'
                '        "str x0, [sp, #0x10]\\n"\n'
                '        "bl rf_menu_msg_lookup_c\\n"\n'
                '        "cbz x0, 98f\\n"\n'
                f'        {extract_insn}'
                '"ldp x29, x30, [sp], #0x20\\n"\n'
                '        "ret\\n"\n'
                '        "98:\\n"\n'
                '        "ldr x0, [sp, #0x10]\\n"\n'
                '        "ldp x29, x30, [sp], #0x20\\n"\n'
                '        "b 9b\\n"'
            )

    body = "\n        ".join(lines)
    return (
        "__attribute__((naked))\n"
        f"void {func_name}(void) {{\n"
        "    __asm__ volatile(\n"
        f"        {body}\n"
        "    );\n"
        "}\n"
    )


def _build_msg_pool(messages: Sequence[Tuple[int, int, Sequence[str]]]) -> bytes:
    """Serialize custom UTF-16LE messages in exact 0x00F00000 2-level format at `MSG_POOL_VA`.

    Each `CustomMsgRecord` is 32 B (`[msg_id, nlines, maxw, 0, meta, 0, line_desc_va]`),
    terminated by `msg_id == 0`. `get_msg_entry` returns `rec_va + 0x10`, matching stock
    16-byte `{ u32 meta, u32 pad, u64 line_desc_va }` layout verbatim.
    """
    n = len(messages)
    rec_table_size = (n + 1) * 32
    desc_cursor = MSG_POOL_VA + rec_table_size
    desc_blocks: List[Tuple[int, List[Tuple[int, str]]]] = []

    # First reserve space for all line descriptor arrays (16 B per line + 16 B NULL terminator)
    str_cursor = desc_cursor
    for _mid, _maxw, lines in messages:
        str_cursor += (len(lines) + 1) * 16
    str_cursor = _align(str_cursor, 4)

    buf = bytearray()
    recs_out = bytearray()
    descs_out = bytearray()
    strs_out = bytearray()

    cur_desc_va = desc_cursor
    cur_str_va = str_cursor
    for mid, maxw, lines in messages:
        if not (1 <= mid < 0x1469):
            raise ValueError(f"Custom MSG_ID {mid:#x} must lie inside 1..0x1468")
        nlines = len(lines)
        if not (1 <= nlines <= 4):
            raise ValueError(f"Unsupported line count {nlines} for MSG_ID {mid:#x}")
        meta = ((nlines & 0xFF) << 16) | (maxw & 0xFFFF)
        recs_out.extend(struct.pack("<IIIIIIQ", mid, nlines, maxw, 0, meta, 0, cur_desc_va))
        for line in lines:
            if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in line):
                raise ValueError(f"Custom UI text must be pure printable ASCII for 35-lang safety: {line!r}")
            enc = (line + "\x00").encode("utf-16le")
            descs_out.extend(struct.pack("<QHHI", cur_str_va, 100, 100, 0))
            strs_out.extend(enc)
            cur_str_va += len(enc)
            if cur_str_va & 3:
                pad = 4 - (cur_str_va & 3)
                strs_out.extend(bytes(pad))
                cur_str_va += pad
            cur_desc_va += 16
        descs_out.extend(bytes(16))  # NULL-terminated line descriptor array
        cur_desc_va += 16

    recs_out.extend(bytes(32))  # sentinel record (msg_id == 0)
    assert len(recs_out) == rec_table_size
    assert MSG_POOL_VA + len(recs_out) + len(descs_out) <= str_cursor
    buf.extend(recs_out)
    buf.extend(descs_out)
    if MSG_POOL_VA + len(buf) < str_cursor:
        buf.extend(bytes(str_cursor - (MSG_POOL_VA + len(buf))))
    buf.extend(strs_out)
    if len(buf) > (MENU_DATA_VA - MSG_POOL_VA):
        raise RuntimeError(f"Custom string pool overflow: {len(buf)} B")
    return bytes(buf)


def _make_visual_entry(
    header: int,
    short_val: int,
    opt_label: int,
    help_id: int,
    v4: int = 0,
) -> bytes:
    """Build a 96-byte (`0x60` B) stock `MenuVisual` entry."""
    return struct.pack("<12Q", header, short_val, opt_label, help_id, v4, 0, 0, 0, 0, 0, 0, 0)


def _make_visual_sentinel() -> bytes:
    return b"\xFF" * 0x60


def _make_menu_node(
    kind: int,
    style: int,
    setp: int,
    ipp: int,
    parent_va: int,
    children_va: int,
    visuals_va: int,
    node_id: int,
) -> bytes:
    """Build a 56-byte (`0x38` B) stock `MenuNode` struct."""
    return struct.pack(
        "<IIIIQQQQII",
        kind,
        style,
        setp,
        ipp,
        0,
        parent_va,
        children_va,
        visuals_va,
        node_id,
        0,
    )


def _clone_menu_arrays(gfx: FirmwareImage, node_va: int) -> Tuple[List[Tuple[int, int]], List[bytes]]:
    """Read stock `children[]` and `visuals[]` from a `MenuNode` inside official `gfx`."""
    ch_va, vis_va = gfx.unpack("<2Q", node_va + 0x20)
    children: List[Tuple[int, int]] = []
    visuals: List[bytes] = []
    for i in range(600):
        iid, pad, cptr = gfx.unpack("<IIQ", ch_va + i * 16)
        if iid == 0x7FFFFFFE:
            break
        if pad != 0:
            raise ValueError(f"Unexpected MenuChild pad @ {ch_va + i * 16:#x}: {pad}")
        children.append((iid, cptr))
        visuals.append(gfx.read(vis_va + i * 0x60, 0x60))
    if not children:
        raise ValueError(f"Empty MenuNode children at {node_va:#x}")
    return children, visuals


def _make_native_menu_c(
    *,
    custom_msgs: Sequence[Tuple[int, int, Sequence[str]]],
    sec5_tbl_va: int,
    sec6_tbl_va: int,
    sec5_chain_first_leaf: Optional[int],
    has_raw_a: bool,
    has_og_4x3: bool,
    has_sh180: bool,
    has_flog2_sharp: bool = False,
    has_rf_crop: bool = False,
    rf_stills_tbl_va: int = 0,
    rf_lv_tbl_va: int = 0,
    rf_row17_va: int = 0,
    rf_stills_count: int = 0,
    rf_lv_count: int = 0,
) -> str:
    """Generate freestanding pure-integer AArch64 C + zero-stack naked inline-asm fast-path hooks."""
    chain_call = (
        "bl sec5_chain_first_leaf\\n"
        if sec5_chain_first_leaf is not None
        else ""
    )
    save_pre_clamp = ""
    save_dispatch = ""
    zero_dispatch = ""
    if has_og_4x3 and has_sh180:
        # nm_commit_c returns the UI value in w0 and the pre-clamp FPS in
        # the high word (zero for all unrelated commits). Reuse follow.S's
        # dispatcher-local slot, directly after saved x25, never a global.
        save_pre_clamp = r'"lsr x9, x0, #32\n"'
        save_dispatch = r'"str w9, [sp, #0x48]\n"'
        zero_dispatch = r'"str wzr, [sp, #0x48]\n"'

    # ---- 1. Zero-stack `nm_hook_value_mapper` (0x013CFB60) with val > 1 rejection ----
    vm_lines: List[str] = []
    if has_flog2_sharp:
        vm_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_FLOG2_SHARP:#x}\\n"',
                '"b.ne 3f\\n"',
                '"cmp w1, #3\\n"',
                '"cset w8, hi\\n"',
                '"adrp x9, nm_value_mapper_err_va\\n"',
                '"str w8, [x9, :lo12:nm_value_mapper_err_va]\\n"',
                '"csel w0, w1, wzr, ls\\n"',
                '"ret\\n"',
                '"3:\\n"',
            ]
        )
    if has_rf_crop:
        vm_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_RF_CROP:#x}\\n"',
                '"b.ne 5f\\n"',
                '"cmp w1, #3\\n"',
                '"cset w8, hi\\n"',
                '"adrp x9, nm_value_mapper_err_va\\n"',
                '"str w8, [x9, :lo12:nm_value_mapper_err_va]\\n"',
                '"csel w0, w1, wzr, ls\\n"',
                '"ret\\n"',
                '"5:\\n"',
            ]
        )
    if has_raw_a and has_sh180:
        vm_lines.append('"and w8, w0, #0xfffffffe\\n"')
        vm_lines.append(f'"cmp w8, #{CUSTOM_SETP_RAW_A:#x}\\n"')
        vm_lines.append('"b.eq 2f\\n"')
    elif has_raw_a:
        vm_lines.append(f'"cmp w0, #{CUSTOM_SETP_RAW_A:#x}\\n"')
        vm_lines.append('"b.eq 2f\\n"')
    elif has_sh180:
        vm_lines.append(f'"cmp w0, #{CUSTOM_SETP_SH180:#x}\\n"')
        vm_lines.append('"b.eq 2f\\n"')
    vm_lines.append('"cmp w0, #0xdd2\\n"')
    vm_lines.append('"b fw_value_mapper_cont\\n"')
    if has_raw_a or has_sh180:
        vm_lines.extend(
            [
                '"2:\\n"',
                '"cmp w1, #1\\n"',
                '"cset w8, hi\\n"',
                '"adrp x9, nm_value_mapper_err_va\\n"',
                '"str w8, [x9, :lo12:nm_value_mapper_err_va]\\n"',
                '"csel w0, w1, wzr, ls\\n"',
                '"ret\\n"',
            ]
        )
    val_mapper_asm = "\n        ".join(vm_lines)

    # ---- 3. Zero-stack `nm_hook_gate` (0x03028744) ----
    has_tab_items = has_raw_a or has_sh180 or has_flog2_sharp
    gate_lines: List[str] = []
    if has_flog2_sharp:
        gate_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_FLOG2_SHARP:#x}\\n"',
                '"b.ne 3f\\n"',
                '"cmp w1, #3\\n"',
                '"mov w8, #3\\n"',
                '"csel w0, wzr, w8, ls\\n"',
                '"ret\\n"',
                '"3:\\n"',
            ]
        )
    if has_rf_crop:
        gate_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_RF_CROP:#x}\\n"',
                '"b.eq rf_menu_gate_c\\n"',
            ]
        )
    if has_tab_items:
        gate_lines.append('"cmp w0, #0x0a\\n"')
        gate_lines.append('"b.ne 1f\\n"')
        if has_raw_a:
            gate_lines.append(f'"cmp w1, #{CUSTOM_ITEM_RAW_A:#x}\\n"')
            gate_lines.append('"b.eq 8f\\n"')
        if has_sh180:
            gate_lines.append(f'"cmp w1, #{CUSTOM_ITEM_SH180:#x}\\n"')
            gate_lines.append('"b.eq 8f\\n"')
        if has_flog2_sharp:
            gate_lines.append(f'"cmp w1, #{CUSTOM_ITEM_FLOG2_SHARP:#x}\\n"')
            gate_lines.append('"b.eq 8f\\n"')
        if has_rf_crop:
            gate_lines.extend([f'"cmp w1, #{CUSTOM_ITEM_RF_CROP:#x}\\n"', '"b.eq rf_menu_gate_c\\n"'])
        gate_lines.append('"b 9f\\n"')
        gate_lines.append('"1:\\n"')
        if has_raw_a and has_sh180:
            gate_lines.append('"and w8, w0, #0xfffffffe\\n"')
            gate_lines.append(f'"cmp w8, #{CUSTOM_SETP_RAW_A:#x}\\n"')
            gate_lines.append('"b.eq 7f\\n"')
        elif has_raw_a:
            gate_lines.append(f'"cmp w0, #{CUSTOM_SETP_RAW_A:#x}\\n"')
            gate_lines.append('"b.eq 7f\\n"')
        elif has_sh180:
            gate_lines.append(f'"cmp w0, #{CUSTOM_SETP_SH180:#x}\\n"')
            gate_lines.append('"b.eq 7f\\n"')
    if has_og_4x3:
        gate_lines.extend(
            [
                '"cmp w0, #0x688\\n"',
                '"b.ne 2f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"',
                '"cbz w8, 9f\\n"',
                '"mov w0, #2\\n"',
                '"ret\\n"',
                '"2:\\n"',
                '"cmp w0, #0x66c\\n"',
                '"b.ne 9f\\n"',
                f'"cmp w1, #{CUSTOM_PIXEL_OG43:#x}\\n"',
                '"b.eq 6f\\n"',
                '"sub w8, w1, #0x0d\\n"',
                '"cmp w8, #1\\n"',
                '"b.ls 6f\\n"',
            ]
        )
    gate_lines.extend(
        [
            '"9:\\n"',
            '"sub sp, sp, #0x490\\n"',
            '"b fw_menu_gate_cont\\n"',
        ]
    )
    if has_tab_items:
        gate_lines.extend(
            [
                '"8:\\n"',
                '"mov w0, #0\\n"',
                '"ret\\n"',
            ]
        )
    if has_raw_a or has_sh180:
        gate_lines.extend(
            [
                '"7:\\n"',
                '"cmp w1, #1\\n"',
                '"mov w8, #3\\n"',
                '"csel w0, wzr, w8, ls\\n"',
                '"ret\\n"',
            ]
        )
    if has_og_4x3:
        gate_lines.extend(
            [
                '"6:\\n"',
                '"stp x29, x30, [sp, #-0x20]!\\n"',
                '"stp x0, x1, [sp, #0x10]\\n"',
                '"bl nm_gate_c\\n"',
                '"tbnz w0, #31, 5f\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
                '"ret\\n"',
                '"5:\\n"',
                '"ldp x0, x1, [sp, #0x10]\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
                '"sub sp, sp, #0x490\\n"',
                '"b fw_menu_gate_cont\\n"',
            ]
        )
    gate_asm = "\n        ".join(gate_lines)

    # ---- 4. Zero-stack `nm_hook_get` (0x0302152C) ----
    get_lines: List[str] = []
    if has_flog2_sharp:
        get_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_FLOG2_SHARP:#x}\\n"',
                '"b.ne 3f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"add x8, x8, #{OFF_FLOG2_SHARP:#x}\\n"',
                '"ldar w0, [x8]\\n"',
                '"cmp w0, #3\\n"',
                '"csel w0, w0, wzr, ls\\n"',
                '"ret\\n"',
                '"3:\\n"',
            ]
        )
    if has_rf_crop:
        get_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_RF_CROP:#x}\\n"',
                '"b.eq rf_menu_get_c\\n"',
            ]
        )
    if has_raw_a:
        get_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_RAW_A:#x}\\n"',
                '"b.ne 1f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"ldr w0, [x8, #{OFF_RAW_A_EN:#x}]\\n"',
                '"ret\\n"',
                '"1:\\n"',
            ]
        )
    if has_sh180:
        get_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_SH180:#x}\\n"',
                '"b.ne 2f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"ldr w0, [x8, #{OFF_SH180_EN:#x}]\\n"',
                '"ret\\n"',
                '"2:\\n"',
            ]
        )
    if has_og_4x3:
        get_lines.extend(
            [
                '"cmp w0, #0x66c\\n"',
                '"b.ne 9f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"',
                '"cbz w8, 9f\\n"',
                '"stp x29, x30, [sp, #-0x20]!\\n"',
                '"str x0, [sp, #0x10]\\n"',
                '"bl nm_get_c\\n"',
                '"tbnz x0, #63, 5f\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
                '"ret\\n"',
                '"5:\\n"',
                '"ldr x0, [sp, #0x10]\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
            ]
        )
    get_lines.extend(
        [
            '"9:\\n"',
            '"stp x29, x30, [sp, #-0x100]!\\n"',
            '"b fw_menu_get_cont\\n"',
        ]
    )
    get_asm = "\n        ".join(get_lines)

    # ---- 5. Zero-stack `nm_hook_commit` (0x03015C54) ----
    has_any_commit = has_raw_a or has_sh180 or has_og_4x3
    commit_lines: List[str] = []
    if has_flog2_sharp:
        commit_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_FLOG2_SHARP:#x}\\n"',
                '"b.ne 5f\\n"',
                '"cmp w1, #3\\n"',
                '"b.hi 6f\\n"',
                '"adrp x8, nm_state_va\\n"',
                f'"add x9, x8, #{OFF_FLOG2_SHARP:#x}\\n"',
                '"stlr w1, [x9]\\n"',
                f'"ldr w9, [x8, #{OFF_COMMIT_CNT:#x}]\\n"',
                '"add w9, w9, #1\\n"',
                f'"str w9, [x8, #{OFF_COMMIT_CNT:#x}]\\n"',
                f'"str w0, [x8, #{OFF_LAST_SETP:#x}]\\n"',
                f'"str w1, [x8, #{OFF_LAST_VAL:#x}]\\n"',
                '"6:\\n"',
                '"mov x0, #-1\\n"',
                '"ret\\n"',
                '"5:\\n"',
            ]
        )
    if has_rf_crop:
        commit_lines.extend(
            [
                f'"cmp w0, #{CUSTOM_SETP_RF_CROP:#x}\\n"',
                '"b.ne 7f\\n"',
                '"stp x29, x30, [sp, #-0x10]!\\n"',
                '"bl rf_menu_commit_c\\n"',
                '"sxtw x0, w0\\n"',
                '"ldp x29, x30, [sp], #0x10\\n"',
                '"ret\\n"',
                '"7:\\n"',
            ]
        )
    if has_any_commit:
        if has_raw_a and has_sh180:
            commit_lines.append('"and w8, w0, #0xfffffffe\\n"')
            commit_lines.append(f'"cmp w8, #{CUSTOM_SETP_RAW_A:#x}\\n"')
            commit_lines.append('"b.eq 2f\\n"')
        elif has_raw_a:
            commit_lines.append(f'"cmp w0, #{CUSTOM_SETP_RAW_A:#x}\\n"')
            commit_lines.append('"b.eq 2f\\n"')
        elif has_sh180:
            commit_lines.append(f'"cmp w0, #{CUSTOM_SETP_SH180:#x}\\n"')
            commit_lines.append('"b.eq 2f\\n"')
        if has_og_4x3:
            commit_lines.extend(
                [
                    '"cmp w0, #0x66c\\n"',
                    '"b.eq 2f\\n"',
                    '"cmp w0, #0x688\\n"',
                    '"b.eq 2f\\n"',
                    '"cmp w0, #0x8d4\\n"',
                    '"b.eq 2f\\n"',
                ]
            )
    commit_lines.append('"stp x29, x30, [sp, #-0x90]!\\n"')
    if zero_dispatch:
        commit_lines.append(zero_dispatch)
    commit_lines.append('"b fw_menu_commit_cont\\n"')
    if has_any_commit:
        commit_lines.extend(
            [
                '"2:\\n"',
                '"stp x29, x30, [sp, #-0x20]!\\n"',
                '"stp x0, x1, [sp, #0x10]\\n"',
                '"bl nm_commit_c\\n"',
                '"tbnz x0, #63, 1f\\n"',
            ]
        )
        if save_pre_clamp:
            commit_lines.append(save_pre_clamp)
        commit_lines.extend(
            [
                '"mov w1, w0\\n"',
                '"ldr x0, [sp, #0x10]\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
                '"stp x29, x30, [sp, #-0x90]!\\n"',
            ]
        )
        if save_dispatch:
            commit_lines.append(save_dispatch)
        commit_lines.extend(
            [
                '"b fw_menu_commit_cont\\n"',
                '"1:\\n"',
                '"ldp x29, x30, [sp], #0x20\\n"',
                '"ret\\n"',
            ]
        )
    commit_asm = "\n        ".join(commit_lines)

    # ---- 6. Optional OG-only Section-4/5/6 helpers & zero-stack hooks ----
    og_c_section = ""
    if has_og_4x3:
        d_wide = ICON_OG_WIDE - ICON_OG_QMENU
        d_hud_ol = ICON_OG_HUD_OL - ICON_OG_QMENU
        d_hud_plain = ICON_OG_HUD_PLAIN - ICON_OG_QMENU
        d_rec_ol = ICON_OG_REC_OL - ICON_OG_QMENU
        d_short = ICON_OG_SHORT - ICON_OG_QMENU
        assert 0 < d_wide < d_hud_ol < d_hud_plain < d_rec_ol < d_short <= 0xFFF
        assert (d_hud_ol, d_hud_plain, d_rec_ol) == (d_wide + 1, d_wide + 2, d_wide + 3)
        og_c_section = f"""
static inline uint32_t nm_live_fmt_is_gf(void) {{
    uintptr_t p = (uintptr_t){VA_LIVE_MOVIE_FMT}ULL;
    __asm__("" : "+r"(p));
    /* Live movie_format: 0=cold boot, 1=GF; 2=Premista, 3=35mm, 4=Anamorphic */
    return (*(const volatile uint32_t *)p <= 1U) ? 1U : 0U;
}}

/* The live enum used by follow.S is 1 for HS OFF. It is distinct from
   ordinary 50/59.94P and from the persisted setting's inverted values. */
static inline uint32_t nm_hs_movie_off(void) {{
    uintptr_t p = (uintptr_t){VA_LIVE_HS_MOVIE}ULL;
    __asm__("" : "+r"(p));
    return *(const volatile uint32_t *)p == 1U;
}}

__attribute__((naked))
static uint64_t nm_stock_rule_engine_call(
    uint32_t *snap_in __attribute__((unused)),
    uint32_t *snap_out __attribute__((unused)),
    void *scratch __attribute__((unused)),
    void *cb __attribute__((unused))) {{
    __asm__ volatile(
        "sub sp, sp, #0x340\\n"
        "b fw_rule_engine_cont\\n"
    );
}}

uint64_t nm_rule_engine_c(uint32_t *snap_in, uint32_t *snap_out, void *scratch, void *cb) {{
    /* Fast path already verified og_4x3_active != 0, snap_in != NULL,
       snap_in[0xAC] == 0x0D, and snap_in[0x28C] == 0 (GF). Spoof 35mm (2)
       for the stock RULE_ENGINE pass, then restore GF (0) in both snapshots. */
    snap_in[0x28C / 4] = 2U;
    uint64_t ret = nm_stock_rule_engine_call(snap_in, snap_out, scratch, cb);
    snap_in[0x28C / 4] = 0U;
    if (snap_out != (uint32_t *)0) {{
        snap_out[0x28C / 4] = 0U;
    }}
    return ret;
}}

__attribute__((naked))
void nm_hook_rule_engine(void) {{
    __asm__ volatile(
        "adrp x8, nm_state_va\\n"
        "ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbz w8, 1f\\n"
        "cbz x0, 1f\\n"
        "ldr w8, [x0, #0xac]\\n"
        "cmp w8, #0x0d\\n"
        "b.ne 1f\\n"
        "ldr w8, [x0, #0x28c]\\n"
        "cbnz w8, 1f\\n"
        "b nm_rule_engine_c\\n"
        "1:\\n"
        "sub sp, sp, #0x340\\n"
        "b fw_rule_engine_cont\\n"
    );
}}

__attribute__((naked))
void nm_hook_write_movie_size(void) {{
    __asm__ volatile(
        "adrp x8, nm_state_va\\n"
        "ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbz w8, 1f\\n"
        "adrp x8, nm_live_movie_fmt_va\\n"
        "ldr w8, [x8, :lo12:nm_live_movie_fmt_va]\\n"
        "cmp w8, #1\\n"
        "b.hi 1f\\n"
        "mov w0, #15\\n"
        "1:\\n"
        "stp x29, x30, [sp, #-0x20]!\\n"
        "b fw_write_movie_size_cont\\n"
    );
}}

__attribute__((naked))
void nm_hook_write_movie_aspect(void) {{
    __asm__ volatile(
        "adrp x8, nm_state_va\\n"
        "ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbz w8, 1f\\n"
        "adrp x8, nm_live_movie_fmt_va\\n"
        "ldr w8, [x8, :lo12:nm_live_movie_fmt_va]\\n"
        "cmp w8, #1\\n"
        "b.hi 1f\\n"
        "mov w0, #1\\n"
        "1:\\n"
        "stp x29, x30, [sp, #-0x20]!\\n"
        "b fw_write_movie_aspect_cont\\n"
    );
}}

__attribute__((naked))
void nm_hook_write_movie_aspect2(void) {{
    __asm__ volatile(
        "adrp x8, nm_state_va\\n"
        "ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbz w8, 1f\\n"
        "adrp x8, nm_live_movie_fmt_va\\n"
        "ldr w8, [x8, :lo12:nm_live_movie_fmt_va]\\n"
        "cmp w8, #1\\n"
        "b.hi 1f\\n"
        "mov w0, #1\\n"
        "1:\\n"
        "stp x29, x30, [sp, #-0x20]!\\n"
        "b fw_write_movie_aspect2_cont\\n"
    );
}}

__attribute__((naked))
void nm_hook_pixel_from_size_asp(void) {{
    __asm__ volatile(
        "adrp x8, nm_state_va\\n"
        "ldr w8, [x8, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbz w8, 1f\\n"
        "adrp x8, nm_live_movie_fmt_va\\n"
        "ldr w8, [x8, :lo12:nm_live_movie_fmt_va]\\n"
        "cmp w8, #1\\n"
        "b.hi 1f\\n"
        "cmp w0, #15\\n"
        "b.eq 2f\\n"
        "cmp w1, #2\\n"
        "b.ne 1f\\n"
        "sub w8, w0, #7\\n"
        "cmp w8, #1\\n"
        "b.hi 1f\\n"
        "2:\\n"
        "mov w0, #0x0d\\n"
        "ret\\n"
        "1:\\n"
        "mov w4, w0\\n"
        "b fw_pixel_from_size_asp_cont\\n"
    );
}}

int32_t nm_gate_c(uint32_t setp_id __attribute__((unused)), uint32_t val) {{
    /* Fast path dispatches here ONLY for setp_id == 0x66C && val in {{0x16, 0x0D, 0x0E}}. */
    if (val == {CUSTOM_PIXEL_OG43}U) {{
        if (fw_get_setting(0x8D4U, 0U) != 0U) return 3;
        return nm_hs_movie_off() ? 0 : 2;
    }}
    if (fw_get_setting(0x8D4U, 0U) == 0U) {{
        /* Keep stock 35mm/Premista 4.8K 3:2 rows hidden under GF */
        return 3;
    }}
    return -1;
}}

int64_t nm_get_c(uint32_t setp_id __attribute__((unused))) {{
    /* Fast path dispatches here ONLY for setp_id == 0x66C && og_4x3_active != 0. */
    if (fw_get_setting(0x8D4U, 0U) == 0U) {{
        return (int64_t){CUSTOM_PIXEL_OG43}ULL;
    }}
    return -1LL;
}}

__attribute__((naked))
void nm_hook_is_mode15(void) {{
    __asm__ volatile(
        "cmp x0, #0x0d\\n"
        "b.eq 1f\\n"
        "cmp x0, #{CUSTOM_PIXEL_OG43:#x}\\n"
        "1:\\n"
        "b fw_is_mode15_cont\\n"
    );
}}

__attribute__((naked))
void nm_hook_icon_width(void) {{
    __asm__ volatile(
        "mov w8, #{ICON_OG_QMENU & 0xFFFF:#x}\\n"
        "movk w8, #{(ICON_OG_QMENU >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "subs x8, x0, x8\\n"
        "b.eq 5f\\n"
        "cmp x8, #{d_short:#x}\\n"
        "b.hi 9f\\n"
        "b.eq 2f\\n"
        "cmp x8, #{d_wide:#x}\\n"
        "b.eq 1f\\n"
        "cmp x8, #{d_hud_ol:#x}\\n"
        "b.eq 3f\\n"
        "cmp x8, #{d_hud_plain:#x}\\n"
        "b.eq 3f\\n"
        "cmp x8, #{d_rec_ol:#x}\\n"
        "b.eq 4f\\n"
        "9:\\n"
        "movn x1, #0xffff\\n"
        "b fw_icon_width_cont\\n"
        "1:\\n"
        "mov w0, #150\\n"
        "ret\\n"
        "2:\\n"
        "mov w0, #66\\n"
        "ret\\n"
        "3:\\n"
        "mov w0, #72\\n"
        "ret\\n"
        "4:\\n"
        "mov w0, #28\\n"
        "ret\\n"
        "5:\\n"
        "mov w0, #80\\n"
        "ret\\n"
    );
}}

__attribute__((naked))
void nm_hook_icon_height(void) {{
    __asm__ volatile(
        "mov w8, #{ICON_OG_QMENU & 0xFFFF:#x}\\n"
        "movk w8, #{(ICON_OG_QMENU >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "subs x8, x0, x8\\n"
        "b.eq 4f\\n"
        "cmp x8, #{d_short:#x}\\n"
        "b.hi 9f\\n"
        "b.eq 2f\\n"
        "cmp x8, #{d_wide:#x}\\n"
        "b.eq 1f\\n"
        "sub x8, x8, #{d_hud_ol:#x}\\n"
        "cmp x8, #2\\n"
        "b.ls 3f\\n"
        "9:\\n"
        "movn x1, #0xffff\\n"
        "b fw_icon_height_cont\\n"
        "1:\\n"
        "mov w0, #42\\n"
        "ret\\n"
        "2:\\n"
        "mov w0, #32\\n"
        "ret\\n"
        "3:\\n"
        "mov w0, #36\\n"
        "ret\\n"
        "4:\\n"
        "mov w0, #48\\n"
        "ret\\n"
    );
}}

__attribute__((naked))
void nm_hook_icon_type(void) {{
    __asm__ volatile(
        "mov w8, #{ICON_OG_QMENU & 0xFFFF:#x}\\n"
        "movk w8, #{(ICON_OG_QMENU >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "subs x8, x0, x8\\n"
        "b.eq 1f\\n"
        "cmp x8, #{d_short:#x}\\n"
        "b.hi 9f\\n"
        "b.eq 1f\\n"
        "sub x8, x8, #{d_wide:#x}\\n"
        "cmp x8, #3\\n"
        "b.ls 1f\\n"
        "9:\\n"
        "movn x1, #0xffff\\n"
        "b fw_icon_type_cont\\n"
        "1:\\n"
        "mov w0, #1\\n"
        "ret\\n"
    );
}}

__attribute__((naked))
void nm_hook_icon_data(void) {{
    __asm__ volatile(
        "mov w8, #{ICON_OG_QMENU & 0xFFFF:#x}\\n"
        "movk w8, #{(ICON_OG_QMENU >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "subs x8, x0, x8\\n"
        "b.eq 6f\\n"
        "cmp x8, #{d_short:#x}\\n"
        "b.hi 9f\\n"
        "b.eq 2f\\n"
        "cmp x8, #{d_wide:#x}\\n"
        "b.eq 1f\\n"
        "cmp x8, #{d_hud_ol:#x}\\n"
        "b.eq 3f\\n"
        "cmp x8, #{d_hud_plain:#x}\\n"
        "b.eq 4f\\n"
        "cmp x8, #{d_rec_ol:#x}\\n"
        "b.eq 5f\\n"
        "9:\\n"
        "movn x1, #0xffff\\n"
        "b fw_icon_data_cont\\n"
        "1:\\n"
        "adrp x0, nm_icon_wide_va\\n"
        "add x0, x0, :lo12:nm_icon_wide_va\\n"
        "ret\\n"
        "2:\\n"
        "adrp x0, nm_icon_short_va\\n"
        "add x0, x0, :lo12:nm_icon_short_va\\n"
        "ret\\n"
        "3:\\n"
        "adrp x9, nm_state_va\\n"
        "ldr w9, [x9, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbnz w9, 7f\\n"
        "mov w0, #{STOCK_ICON_48K_OL & 0xFFFF:#x}\\n"
        "movk w0, #{(STOCK_ICON_48K_OL >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "b 9b\\n"
        "4:\\n"
        "adrp x9, nm_state_va\\n"
        "ldr w9, [x9, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbnz w9, 7f\\n"
        "mov w0, #{STOCK_ICON_48K_PLAIN & 0xFFFF:#x}\\n"
        "movk w0, #{(STOCK_ICON_48K_PLAIN >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "b 9b\\n"
        "5:\\n"
        "adrp x9, nm_state_va\\n"
        "ldr w9, [x9, #{OFF_OG_4X3_ACT:#x}]\\n"
        "cbnz w9, 8f\\n"
        "mov w0, #{STOCK_ICON_REC_48K_OL & 0xFFFF:#x}\\n"
        "movk w0, #{(STOCK_ICON_REC_48K_OL >> 16) & 0xFFFF:#x}, lsl #16\\n"
        "b 9b\\n"
        "6:\\n"
        "adrp x0, nm_icon_qmenu_va\\n"
        "add x0, x0, :lo12:nm_icon_qmenu_va\\n"
        "ret\\n"
        "7:\\n"
        "adrp x0, nm_icon_hud_va\\n"
        "add x0, x0, :lo12:nm_icon_hud_va\\n"
        "ret\\n"
        "8:\\n"
        "adrp x0, nm_icon_rec_va\\n"
        "add x0, x0, :lo12:nm_icon_rec_va\\n"
        "ret\\n"
    );
}}
"""

    commit_c_section = ""
    if has_any_commit:
        commit_og_body = ""
        if has_og_4x3:
            commit_og_body = f"""
    /* A queued action may have been accepted before the menu refreshed.
       Leave the active mode and stock settings intact on a stale commit. */
    if (setp_id == 0x688U && s->og_4x3_active) return -1LL;
    if (setp_id == 0x66CU) {{
        if (ui_val == {CUSTOM_PIXEL_OG43}U) {{
            if (!nm_live_fmt_is_gf() || !nm_hs_movie_off()) return -1LL;
            uintptr_t fps_va = (uintptr_t){VA_LIVE_MOVIE_FPS}ULL;
            __asm__("" : "+r"(fps_va));
            uint32_t old_fps = *(const volatile uint32_t *)fps_va;
            if (old_fps > 6U) return -1LL;
            s->og_4x3_active = 1U;
            s->commit_count++;
            s->last_setp = setp_id;
            s->last_val = ui_val;
            /* Non-reentrant FPS clamp: if live FPS is 50P (5) or 59.94P (6), set GF NVRAM FPS
               to 24.00P (1) so stock MENU_COMMIT(0x66C, 0) applies everything in a single pass. */
            if (old_fps > 4U) {{
                fw_set_setting(0x67BU, 1U, 0U);
                fw_set_setting(0x67FU, 1U, 0U);
                if ({int(has_sh180)}) return (int64_t)old_fps << 32;
            }}
            /* The stock dispatcher receives GF 4K 16:9 (ui_val=0). */
            return 0LL;
        }} else {{
            s->og_4x3_active = 0U;
            return (int64_t)(uint64_t)ui_val;
        }}
    }}
    if (setp_id == 0x8D4U && ui_val != 0U) {{
        /* Leaving GF format (e.g. -> 35mm / Premista / Anamorphic): disarm 4:3 Open Gate */
        s->og_4x3_active = 0U;
    }}"""
        commit_c_section = f"""
int64_t nm_commit_c(uint32_t setp_id, uint32_t ui_val) {{
    volatile NativeMenuState *s = nm_state();
    if ({1 if has_raw_a else 0} && setp_id == {CUSTOM_SETP_RAW_A}U) {{
        uint32_t en = (ui_val != 0U) ? 1U : 0U;
        __atomic_store_n(&s->raw_a_enabled, en, __ATOMIC_RELEASE);
        s->commit_count++;
        s->last_setp = setp_id;
        s->last_val = en;
        nm_sync_raw_a_stopped(en);
        return -1LL; /* Handled in pure RAM: ZERO NVRAM calls */
    }}
    if ({1 if has_sh180 else 0} && setp_id == {CUSTOM_SETP_SH180}U) {{
        uint32_t en = (ui_val != 0U) ? 1U : 0U;
        s->sh180_enabled = en;
        s->commit_count++;
        s->last_setp = setp_id;
        s->last_val = en;
        return -1LL; /* Handled in pure RAM: ZERO NVRAM calls */
    }}{commit_og_body}
    return (int64_t)(uint64_t)ui_val;
}}
"""

    rf_helpers_c = ""
    if has_rf_crop:
        rf_loader_fail_asm = (
            '__attribute__((naked)) void nm_rf_loader_failed(void) {\n'
            '    __asm__ volatile("bl nm_rf_invalidate_sec5\\n b nm_loader_exit\\n");\n'
            '}\n'
        )
        rf_helpers_c = f"""
extern int32_t   rf_menu_gate_c(uint32_t setp, uint32_t val);
extern int32_t   rf_menu_get_c(uint32_t setp);
extern int32_t   rf_menu_commit_c(uint32_t setp, uint32_t val);
extern uintptr_t rf_menu_msg_lookup_c(uint32_t msg_id);
extern void      rf_try_publish_row17(uint32_t set_bit);

static unsigned nm_rf_check_group(uintptr_t addr, unsigned count, unsigned allow_old) {{
    const GuardedPatch3 *t = (const GuardedPatch3 *)addr;
    for (unsigned i = 0; i < count; ++i, ++t) {{
        uint32_t value = *(volatile uint32_t *)(uintptr_t)t->site;
        if (value != t->new_word && (!allow_old || value != t->old_word)) return 0U;
    }}
    return 1U;
}}

static void nm_rf_invalidate(uint32_t clear_bits) {{
    volatile uint32_t *st = (volatile uint32_t *)(uintptr_t){RF_STATE_VA}ULL;
    __atomic_store_n(&st[0], 0U, __ATOMIC_RELEASE);
    __atomic_and_fetch(&st[2], ~(clear_bits | 0x10U), __ATOMIC_ACQ_REL);
    volatile uint32_t *item = (volatile uint32_t *)(uintptr_t){rf_row17_va}ULL;
    volatile uint64_t *child = (volatile uint64_t *)(uintptr_t){rf_row17_va + 8}ULL;
    __atomic_store_n(item, 0x7FFFFFFEU, __ATOMIC_RELEASE);
    __asm__ volatile("dsb sy" ::: "memory");
    *child = 0ULL;
    __asm__ volatile("dsb sy" ::: "memory");
}}

__attribute__((used)) void nm_rf_invalidate_sec5(void) {{
    nm_rf_invalidate(0x05U);
}}

{rf_loader_fail_asm}

static void nm_install_rf_sec5(uintptr_t base_tbl) {{
    if (!nm_rf_check_group(base_tbl, 3U, 0U)) return;
    rf_try_publish_row17(1U); /* RF_INSTALLED_MENU_SEC5 */
    if (!nm_rf_check_group({rf_stills_tbl_va}ULL, {rf_stills_count}U, 1U)) return;
    nm_apply_guarded_table({rf_stills_tbl_va}ULL);
    if (nm_rf_check_group({rf_stills_tbl_va}ULL, {rf_stills_count}U, 0U)) {{
        rf_try_publish_row17(4U); /* RF_INSTALLED_STILLS */
    }}
}}

static void nm_install_rf_sec6(uintptr_t base_tbl) {{
    if (!nm_rf_check_group(base_tbl, 3U, 0U)) return;
    rf_try_publish_row17(2U); /* RF_INSTALLED_SEC6_MSG */
    if (!nm_rf_check_group({rf_lv_tbl_va}ULL, {rf_lv_count}U, 1U)) return;
    nm_apply_guarded_table({rf_lv_tbl_va}ULL);
    if (nm_rf_check_group({rf_lv_tbl_va}ULL, {rf_lv_count}U, 0U)) {{
        rf_try_publish_row17(8U); /* RF_INSTALLED_LIVEVIEW */
    }}
}}
"""

    msg_hooks_c = (
        _emit_msg_hook_asm(
            "nm_hook_msg_num_lines", custom_msgs, "num_lines", "mov x1, x0", "fw_msg_num_lines_cont", has_rf_crop=has_rf_crop
        )
        + "\n"
        + _emit_msg_hook_asm(
            "nm_hook_msg_max_width", custom_msgs, "max_width", "mov x1, x0", "fw_msg_max_width_cont", has_rf_crop=has_rf_crop
        )
        + "\n"
        + _emit_msg_hook_asm(
            "nm_hook_msg_get_entry", custom_msgs, "get_entry", "mov x1, #0x1469", "fw_msg_get_entry_cont", has_rf_crop=has_rf_crop
        )
    )

    return f"""
#include <stdint.h>

typedef struct {{
    uint32_t magic;
    uint32_t version;
    uint32_t flags;
    uint32_t raw_a_enabled;
    uint32_t og_4x3_active;
    uint32_t sh180_enabled;
    uint32_t sec5_installed;
    uint32_t sec6_installed;
    uint32_t commit_count;
    uint32_t last_setp;
    uint32_t last_val;
    uint32_t flog2_sharp;
}} NativeMenuState;

typedef struct {{
    uint32_t site;
    uint32_t old_word;
    uint32_t new_word;
}} GuardedPatch3;

extern uint32_t fw_get_setting(uint32_t setp_id, uint32_t flag);
extern uint32_t fw_set_setting(uint32_t setp_id, uint32_t val, uint32_t flag);
extern uint32_t fw_load_section6(void);

static inline volatile NativeMenuState *nm_state(void) {{
    uintptr_t p = (uintptr_t){STATE_VA}ULL;
    __asm__("" : "+r"(p));
    return (volatile NativeMenuState *)p;
}}

static void nm_apply_guarded_table(uint64_t tbl_va) {{
    uintptr_t p = (uintptr_t)tbl_va;
    __asm__("" : "+r"(p));
    const GuardedPatch3 *t = (const GuardedPatch3 *)p;
    while (t->site != 0U) {{
        volatile uint32_t *dst = (volatile uint32_t *)(uintptr_t)t->site;
        if (*dst == t->old_word) {{
            *dst = t->new_word;
            __asm__ volatile("dc cvac, %0" :: "r"(dst) : "memory");
        }}
        t++;
    }}
    __asm__ volatile("dsb ish\\n ic ialluis\\n dsb ish\\n isb" ::: "memory");
}}

static void nm_sync_raw_a_stopped(uint32_t enabled) {{
    uintptr_t bss = (uintptr_t){RAW_BSS_BASE}ULL;
    __asm__("" : "+r"(bss));
    volatile uint32_t *st = (volatile uint32_t *)bss;
    if (st[0] != {RA5A_MAGIC}U) {{
        return;
    }}
    if (enabled != 0U) {{
        st[5] = 0U; /* sd_failures = 0 */
        __atomic_store_n(&st[6], 0U, __ATOMIC_RELEASE); /* stopped = 0 (ON) */
    }} else {{
        /* Only flip stopped when idle (stream_state == 0) so active clip close is never disrupted */
        if (__atomic_load_n(&st[8], __ATOMIC_ACQUIRE) == 0U) {{
            __atomic_store_n(&st[6], 1U, __ATOMIC_RELEASE); /* stopped = 1 (OFF) */
        }}
    }}
}}

{rf_helpers_c}

/* ---- Guarded Section-5 & Section-6 Boot Installers ---- */

void nm_install_sec5_c(void) {{
    volatile NativeMenuState *s = nm_state();
    {"nm_rf_invalidate(0x05U);" if has_rf_crop else ""}
    nm_apply_guarded_table({sec5_tbl_va}ULL);
    {f"nm_install_rf_sec5({sec5_tbl_va}ULL);" if has_rf_crop else ""}
    if ({1 if has_raw_a else 0}) {{
        nm_sync_raw_a_stopped(s->raw_a_enabled);
    }}
    s->sec5_installed = 1U;
}}

__attribute__((naked))
void nm_sec5_chain_entry(void) {{
    __asm__ volatile(
        "cbnz w19, 1f\\n"
        "stp x29, x30, [sp, #-0x10]!\\n"
        "{chain_call}"
        "bl nm_install_sec5_c\\n"
        "ldp x29, x30, [sp], #0x10\\n"
        "1:\\n"
        "ret\\n"
    );
}}

uint32_t nm_sec6_tramp_c(void) {{
    {"nm_rf_invalidate(0x0AU);" if has_rf_crop else ""}
    uint32_t rc = fw_load_section6();
    if (rc == 0U) {{
        nm_apply_guarded_table({sec6_tbl_va}ULL);
        nm_state()->sec6_installed = 1U;
        {f"nm_install_rf_sec6({sec6_tbl_va}ULL);" if has_rf_crop else ""}
    }}
    return rc;
}}

{og_c_section}
{commit_c_section}

/* ---- Zero-Stack Naked Inline-Asm Entry Wrappers ---- */

__attribute__((naked))
void nm_hook_value_mapper(void) {{
    __asm__ volatile(
        {val_mapper_asm}
    );
}}

__attribute__((naked))
void nm_hook_gate(void) {{
    __asm__ volatile(
        {gate_asm}
    );
}}

__attribute__((naked))
void nm_hook_get(void) {{
    __asm__ volatile(
        {get_asm}
    );
}}

__attribute__((naked))
void nm_hook_commit(void) {{
    __asm__ volatile(
        {commit_asm}
    );
}}

{msg_hooks_c}
"""


# Each extension is linked only if its owning modules are present.
_RAW_CLOSE_C = r"""
extern uint32_t ra10_hook_recmvf_close(const void *);
uint32_t nm_raw_close(const void *ctx) {
    uint32_t rc = ra10_hook_recmvf_close(ctx);
    /* The recorder drains, finalizes metadata and publishes idle before OFF.
       Close must never clear an SD failure stop. Only explicit ON does that. */
    if (!__atomic_load_n(&nm_state()->raw_a_enabled, __ATOMIC_ACQUIRE))
        nm_sync_raw_a_stopped(0U);
    return rc;
}
"""

_SHUTTER_SNAPSHOT_C = r"""
/* follow.S saved the refresh caller's LR in x21. Only the pixel commit
   returning to 0x0301B648 may use our snapshot. All other callers and
   non-clamping commits keep the original live FPS. w0 is reloaded next. */
__attribute__((naked))
void nm_shutter_snapshot(void) {
    __asm__ volatile(
        "ldr w22, [x19, #0x690]\n"
        "mov w0, #0xb648\n"
        "movk w0, #0x301, lsl #16\n"
        "cmp x21, x0\n"
        "b.ne 1f\n"
        "ldr w0, [sp, #0xb8]\n"  /* 0x50 + 0x20 + 0x48 */
        "cbz w0, 1f\n"
        "mov w22, w0\n"
        "1: b fw_shutter_snapshot_cont\n"
    );
}
"""

_PLAYBACK_C = r"""
/* Both lookups sign-extend file width and height before scanning. On an
   exact OG miss reproduce the Classic OG fields, independent of live mode.
   Otherwise replay the displaced instruction and resume the stock miss. */
__attribute__((naked))
void nm_playback_info_miss(void) {
    __asm__ volatile(
        "cmp w3, #3840\n"
        "b.ne 1f\n"
        "cmp w4, #2880\n"
        "b.ne 1f\n"
        "mov w0, #12\n"
        "str w0, [x19, #0x398]\n"
        "mov w0, #0\n"
        "b fw_playback_store_aspect\n"
        "1: mov w0, #20\n"
        "b fw_playback_info_unknown\n"
    );
}

__attribute__((naked))
void nm_playback_id_miss(void) {
    __asm__ volatile(
        "cmp w0, #3840\n"
        "b.ne 1f\n"
        "cmp w1, #2880\n"
        "b.ne 1f\n"
        "mov w0, #18\n"
        "ret\n"
        "1: mov w0, #-1\n"
        "ret\n"
    );
}
"""


def build_native_menu_payload(
    gfx: FirmwareImage,
    version: str,
    *,
    has_raw_a: bool,
    has_og_4x3: bool,
    has_sh180: bool,
    has_hdmi: bool,
    has_os4k: bool,
    sec5_chain_first_leaf: Optional[int] = None,
    og_rodata_overrides: Optional[Dict[int, int]] = None,
    os4k_rodata_overrides: Optional[Dict[int, int]] = None,
    og_targets: Optional[Dict[str, int]] = None,
    hdmi_target_va: Optional[int] = None,
    raw_close_bl: Optional[int] = None,
    raw_a_default_on: bool = True,
    sh180_default_on: bool = True,
    flog2_sharp_curve: Optional[Sequence[int]] = None,
    flog2_sharp_default: int = 1,
    rf_crop: bool = False,
) -> Dict[str, Any]:
    """Synthesize the `[0x00DB1000, ...)` RAM-only payload blob + Section-4 hook words.

    All stock menu tables, Open Gate `.rodata` tables, and `MOVIE_CCD_PAIRS` are cloned
    dynamically from the user's local official `GXUP0006.DAT` (zero copyrighted bytes in source).
    """
    layout = video_layout(gfx, version)
    shift = 8 if version == "2.51" else 0
    has_flog2_sharp = flog2_sharp_curve is not None
    if has_flog2_sharp:
        curve_tuple = tuple(int(v) for v in flog2_sharp_curve)
        if len(curve_tuple) != 16 or any(not (0 <= v <= 255) for v in curve_tuple):
            raise ValueError(f"Expected 16-entry u8 F-Log2 sharpness curve, got {flog2_sharp_curve!r}")
        if not (0 <= flog2_sharp_default <= 3):
            raise ValueError(f"Invalid flog2_sharp_default {flog2_sharp_default} (expected 0..3)")
    else:
        curve_tuple = None

    # Verify stock cavity `[CAVITY_BASE, CAVITY_END)` is completely untouched in Section 4/boot plan
    og_only_s4 = (
        VA_RULE_ENGINE,
        VA_WRITE_MOVIE_SIZE,
        VA_WRITE_MOVIE_ASPECT,
        VA_WRITE_MOVIE_ASPECT2,
        VA_PIXEL_FROM_SIZE_ASP,
        VA_SUBLCD_BMP_LDR,
    )
    for addr, want in STOCK_WORDS_S4.items():
        if addr in og_only_s4 and not has_og_4x3:
            continue
        got = gfx.unpack("<I", addr)[0]
        if got != want:
            raise ValueError(f"v{version} stock mismatch @ {addr:#x}: got {got:#010x}, want {want:#010x}")
    for addr, want in STOCK_WORDS_S5.items():
        got = gfx.unpack("<I", addr)[0]
        if got != want:
            raise ValueError(f"v{version} Section-5 stock mismatch @ {addr:#x}: got {got:#010x}, want {want:#010x}")
    for addr, want in STOCK_WORDS_S6.items():
        got = gfx.unpack("<I", addr)[0]
        if got != want:
            raise ValueError(f"v{version} Section-6 stock mismatch @ {addr:#x}: got {got:#010x}, want {want:#010x}")

    if rf_crop and not (has_raw_a and has_sh180 and has_og_4x3):
        raise ValueError("RF digital crop requires Plan B native menu")
    has_tab_rows = has_raw_a or has_sh180 or has_flog2_sharp
    if has_tab_rows:
        if gfx.unpack("<Q", 0x01D77310 + CUSTOM_NODE_ID_RAW_A * 8)[0]:
            raise ValueError("Custom drawer tag overlaps the stock directory")
        assert len({CUSTOM_NODE_ID_RAW_A, CUSTOM_NODE_ID_SH180, CUSTOM_NODE_ID_FLOG2_SHARP}) == 3
    # 1. Build NativeMenuState @ STATE_VA (0x00DB1000)
    flags = (
        (FLAG_HAS_RAW_A if has_raw_a else 0)
        | (FLAG_HAS_OG_4X3 if has_og_4x3 else 0)
        | (FLAG_HAS_SH180 if has_sh180 else 0)
        | (FLAG_HAS_HDMI if has_hdmi else 0)
        | (FLAG_HAS_OS4K if has_os4k else 0)
        | (FLAG_HAS_FLOG2_SHARP if has_flog2_sharp else 0)
        | (FLAG_HAS_RF_CROP if rf_crop else 0)
    )
    state_blob = struct.pack(
        "<12I",
        NATIVE_MENU_MAGIC,
        NATIVE_MENU_VERSION,
        flags,
        1 if (has_raw_a and raw_a_default_on) else 0,
        0,  # og_4x3_active always starts OFF (stock boot)
        1 if (has_sh180 and sh180_default_on) else 0,
        0,  # sec5_installed
        0,  # sec6_installed
        0,  # commit_count
        0,  # last_setp
        0,  # last_val
        flog2_sharp_default if has_flog2_sharp else 0,  # flog2_sharp (0=OFF, 1=ETERNA, 2=HALF, 3=ZERO)
    )

    # 2. Build custom UTF-16LE message pool @ MSG_POOL_VA (0x00DB1100)
    custom_msgs: List[Tuple[int, int, Sequence[str]]] = []
    if has_raw_a:
        custom_msgs.append((MSG_RAW_A_TITLE, 400, ("INTERNAL RAW (RAW-A)",)))
        custom_msgs.append((MSG_RAW_A_HELP, 580, ("12-bit Internal RAW to CFexpress",)))
    if has_og_4x3:
        custom_msgs.append((MSG_OG_OPT, 340, ("4:3 OPEN GATE",)))
        custom_msgs.append((MSG_OG_RES, 580, ("3840 x 2880",)))
        custom_msgs.append((MSG_OG_SHORT, 120, ("4:3 OG",)))
    if has_sh180:
        custom_msgs.append((MSG_SH180_TITLE, 400, ("180 DEG SHUTTER",)))
        custom_msgs.append((MSG_SH180_HELP, 580, ("Auto 180-deg shutter in Movie S/M",)))
    if has_flog2_sharp:
        custom_msgs.extend(
            [
                (MSG_FLOG2_SHARP_TITLE, 400, ("F-LOG2 SHARPNESS",)),
                (MSG_FLOG2_SHARP_HELP, 580, ("F-Log2 / F-Log2 C base sharpness",)),
                (MSG_FLOG2_SHARP_ETRN_SHORT, 120, ("ETRN",)),
                (MSG_FLOG2_SHARP_ETRN_OPT, 340, ("ETERNA",)),
                (MSG_FLOG2_SHARP_HALF_SHORT, 120, ("HALF",)),
                (MSG_FLOG2_SHARP_HALF_OPT, 340, ("HALF",)),
                (MSG_FLOG2_SHARP_ZERO_SHORT, 120, ("ZERO",)),
                (MSG_FLOG2_SHARP_ZERO_OPT, 340, ("ZERO",)),
            ]
        )
    msg_pool_blob = _build_msg_pool(custom_msgs)

    # 3. Allocate MenuNode, cloned/extended MenuChild[] & MenuVisual[] @ MENU_DATA_VA (0x00DB2000)
    menu_buf = bytearray()

    def alloc_menu(data: bytes, align: int = 8) -> int:
        pad = _align(len(menu_buf), align) - len(menu_buf)
        if pad:
            menu_buf.extend(bytes(pad))
        va = MENU_DATA_VA + len(menu_buf)
        menu_buf.extend(data)
        return va

    # Submenu MenuNodes for RAW-A and 180-deg Shutter (native half-screen right slide-over drawers,
    # matching stock REC FRAME INDICATOR / FLICKERLESS S.S.: kind=0x08A, style=0, ipp=8, unique node_id)
    on_off_children = struct.pack("<IIQIIQIIQ", 1, 0, 0, 0, 0, 0, 0x7FFFFFFE, 0, 0)
    on_off_ch_va = alloc_menu(on_off_children, 8)

    node_raw_a_va = 0
    if has_raw_a:
        vis_raw_a = (
            _make_visual_entry(MSG_RAW_A_TITLE, STOCK_MSG_ON_SHORT, STOCK_MSG_ON_OPT, MSG_RAW_A_HELP)
            + _make_visual_entry(MSG_RAW_A_TITLE, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT, MSG_RAW_A_HELP)
            + _make_visual_sentinel()
        )
        vis_raw_a_va = alloc_menu(vis_raw_a, 8)
        node_raw_a_va = alloc_menu(
            _make_menu_node(
                kind=STOCK_KIND_MOVIE_TAB,
                style=0,
                setp=CUSTOM_SETP_RAW_A,
                ipp=8,
                parent_va=VA_MOVIE_TAB_NODE,
                children_va=on_off_ch_va,
                visuals_va=vis_raw_a_va,
                node_id=CUSTOM_NODE_ID_RAW_A,
            ),
            8,
        )

    node_sh180_va = 0
    if has_sh180:
        vis_sh180 = (
            _make_visual_entry(MSG_SH180_TITLE, STOCK_MSG_ON_SHORT, STOCK_MSG_ON_OPT, MSG_SH180_HELP)
            + _make_visual_entry(MSG_SH180_TITLE, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT, MSG_SH180_HELP)
            + _make_visual_sentinel()
        )
        vis_sh180_va = alloc_menu(vis_sh180, 8)
        node_sh180_va = alloc_menu(
            _make_menu_node(
                kind=STOCK_KIND_MOVIE_TAB,
                style=0,
                setp=CUSTOM_SETP_SH180,
                ipp=8,
                parent_va=VA_MOVIE_TAB_NODE,
                children_va=on_off_ch_va,
                visuals_va=vis_sh180_va,
                node_id=CUSTOM_NODE_ID_SH180,
            ),
            8,
        )

    node_flog2_sharp_va = 0
    if has_flog2_sharp:
        flog2_ch = b"".join(struct.pack("<IIQ", k, 0, 0) for k in (0, 1, 2, 3, 0x7FFFFFFE))
        flog2_ch_va = alloc_menu(flog2_ch, 8)
        flog2_vis = (
            _make_visual_entry(MSG_FLOG2_SHARP_TITLE, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT, MSG_FLOG2_SHARP_HELP)
            + _make_visual_entry(MSG_FLOG2_SHARP_TITLE, MSG_FLOG2_SHARP_ETRN_SHORT, MSG_FLOG2_SHARP_ETRN_OPT, MSG_FLOG2_SHARP_HELP)
            + _make_visual_entry(MSG_FLOG2_SHARP_TITLE, MSG_FLOG2_SHARP_HALF_SHORT, MSG_FLOG2_SHARP_HALF_OPT, MSG_FLOG2_SHARP_HELP)
            + _make_visual_entry(MSG_FLOG2_SHARP_TITLE, MSG_FLOG2_SHARP_ZERO_SHORT, MSG_FLOG2_SHARP_ZERO_OPT, MSG_FLOG2_SHARP_HELP)
            + _make_visual_sentinel()
        )
        flog2_vis_va = alloc_menu(flog2_vis, 8)
        node_flog2_sharp_va = alloc_menu(
            _make_menu_node(
                kind=STOCK_KIND_MOVIE_TAB,
                style=0,
                setp=CUSTOM_SETP_FLOG2_SHARP,
                ipp=8,
                parent_va=VA_MOVIE_TAB_NODE,
                children_va=flog2_ch_va,
                visuals_va=flog2_vis_va,
                node_id=CUSTOM_NODE_ID_FLOG2_SHARP,
            ),
            8,
        )

    sec4_words: Dict[int, Tuple[int, int]] = {}

    def patch_s4_u64(addr: int, new_val: int) -> None:
        old_lo, old_hi = gfx.unpack("<2I", addr)
        new_lo, new_hi = new_val & 0xFFFFFFFF, (new_val >> 32) & 0xFFFFFFFF
        sec4_words[addr] = (old_lo, new_lo)
        sec4_words[addr + 4] = (old_hi, new_hi)

    # Extend MOVIE_TAB_MOVIE (0x08a) if any custom switch is active
    tab_ch_va = 0
    tab_vis_va = 0
    tab_total_rows = 24
    if has_tab_rows:
        stock_ch, stock_vis = _clone_menu_arrays(gfx, VA_MOVIE_TAB_NODE)
        if len(stock_ch) != 24:
            raise ValueError(f"Expected 24 stock rows in MOVIE_TAB_MOVIE, got {len(stock_ch)}")
        ext_ch = list(stock_ch)
        ext_vis = list(stock_vis)
        if has_raw_a:
            ext_ch.append((CUSTOM_ITEM_RAW_A, node_raw_a_va))
            ext_vis.append(_make_visual_entry(STOCK_MSG_MOVIE_TAB_HDR, MSG_RAW_A_TITLE, 0, 0))
        if has_sh180:
            ext_ch.append((CUSTOM_ITEM_SH180, node_sh180_va))
            ext_vis.append(_make_visual_entry(STOCK_MSG_MOVIE_TAB_HDR, MSG_SH180_TITLE, 0, 0))
        if has_flog2_sharp:
            ext_ch.append((CUSTOM_ITEM_FLOG2_SHARP, node_flog2_sharp_va))
            ext_vis.append(_make_visual_entry(STOCK_MSG_MOVIE_TAB_HDR, MSG_FLOG2_SHARP_TITLE, 0, 0))
        tab_total_rows = len(ext_ch)
        ch_bytes = b"".join(struct.pack("<IIQ", iid, 0, cptr) for iid, cptr in ext_ch) + struct.pack(
            "<IIQ", 0x7FFFFFFE, 0, 0
        )
        vis_bytes = b"".join(ext_vis) + _make_visual_sentinel()
        tab_ch_va = alloc_menu(ch_bytes, 8)
        tab_vis_va = alloc_menu(vis_bytes, 8)
        patch_s4_u64(VA_MOVIE_TAB_NODE + 0x20, tab_ch_va)
        patch_s4_u64(VA_MOVIE_TAB_NODE + 0x28, tab_vis_va)

    # Extend MOVIE_PIXEL (0x0197ADA0) and Q-menu MOVIE MODE (0x01929BC8) with independent GF 4:3 OPEN GATE row (val=0x16)
    # Stock MenuVisual order:
    #   - MOVIE_PIXEL: (header, vis[1]=150x42 summary FFVG, vis[2]=66x32 menu FFVG, vis[3]=resolution text)
    #   - Q-menu:      (0x0C99, 0, vis[2]=short label, 0, vis[4]=80x48 Q-menu tile FFVG)
    pix_ch_va = 0
    pix_vis_va = 0
    pix_total_rows = 13
    qmenu_ch_va = 0
    qmenu_vis_va = 0
    qmenu_total_rows = 13
    if has_og_4x3:
        stock_pch, stock_pvis = _clone_menu_arrays(gfx, VA_MOVIE_PIXEL_NODE)
        if len(stock_pch) != 13:
            raise ValueError(f"Expected 13 stock rows in MOVIE_PIXEL, got {len(stock_pch)}")
        ext_pch = list(stock_pch) + [(CUSTOM_PIXEL_OG43, 0)]
        ext_pvis = list(stock_pvis) + [
            _make_visual_entry(STOCK_MSG_MOVIE_MODE_HDR, ICON_OG_WIDE, ICON_OG_SHORT, MSG_OG_RES)
        ]
        pix_total_rows = len(ext_pch)
        pch_bytes = b"".join(struct.pack("<IIQ", iid, 0, cptr) for iid, cptr in ext_pch) + struct.pack(
            "<IIQ", 0x7FFFFFFE, 0, 0
        )
        pvis_bytes = b"".join(ext_pvis) + _make_visual_sentinel()
        pix_ch_va = alloc_menu(pch_bytes, 8)
        pix_vis_va = alloc_menu(pvis_bytes, 8)
        patch_s4_u64(VA_MOVIE_PIXEL_NODE + 0x20, pix_ch_va)
        patch_s4_u64(VA_MOVIE_PIXEL_NODE + 0x28, pix_vis_va)

        stock_qch, stock_qvis = _clone_menu_arrays(gfx, VA_QMENU_MOVIE_MODE_NODE)
        if len(stock_qch) != 13:
            raise ValueError(f"Expected 13 stock rows in Q-menu MOVIE MODE, got {len(stock_qch)}")
        ext_qch = list(stock_qch) + [(CUSTOM_PIXEL_OG43, 0)]
        ext_qvis = list(stock_qvis) + [
            _make_visual_entry(STOCK_MSG_QMENU_MOVIE_MODE_HDR, 0, MSG_OG_SHORT, 0, ICON_OG_QMENU)
        ]
        qmenu_total_rows = len(ext_qch)
        qch_bytes = b"".join(struct.pack("<IIQ", iid, 0, cptr) for iid, cptr in ext_qch) + struct.pack(
            "<IIQ", 0x7FFFFFFE, 0, 0
        )
        qvis_bytes = b"".join(ext_qvis) + _make_visual_sentinel()
        qmenu_ch_va = alloc_menu(qch_bytes, 8)
        qmenu_vis_va = alloc_menu(qvis_bytes, 8)
        patch_s4_u64(VA_QMENU_MOVIE_MODE_NODE + 0x20, qmenu_ch_va)
        patch_s4_u64(VA_QMENU_MOVIE_MODE_NODE + 0x28, qmenu_vis_va)

    # 4. Build Shadow Copies of Open Gate Tables @ SHADOW_TBL_VA (0x00DBA000) & Zero-Clobber Stubs @ STUB_CAVE_VA
    shadow_buf = bytearray()
    stub_buf = bytearray()
    sec5_patches: List[Tuple[int, int, int]] = []
    selector_stubs_info: Dict[str, List[Dict[str, int]]] = {"sec4": [], "sec5": []}
    guard_stubs_info: Dict[str, int] = {}

    def peek_shadow(align: int = 16) -> int:
        return SHADOW_TBL_VA + _align(len(shadow_buf), align)

    def alloc_shadow(data: bytes, align: int = 16) -> int:
        pad = _align(len(shadow_buf), align) - len(shadow_buf)
        if pad:
            shadow_buf.extend(bytes(pad))
        va = SHADOW_TBL_VA + len(shadow_buf)
        shadow_buf.extend(data)
        return va

    def alloc_stub(blob: bytes) -> int:
        va = STUB_CAVE_VA + len(stub_buf)
        if len(stub_buf) + len(blob) > STUB_CAVE_CAP:
            raise RuntimeError(f"Stub cave overflow: {len(stub_buf) + len(blob)} > {STUB_CAVE_CAP}")
        stub_buf.extend(blob)
        return va

    if has_og_4x3 or has_os4k:
        # Both legacy loaders save w0 in w19, then start writing the base
        # table before the leaf-level checks. Reject here, before that loop.
        addr = STUB_CAVE_VA + len(stub_buf)
        guard = struct.pack(
            "<4I", 0x2A0003F3,  # mov w19, w0 (displaced)
            _enc_cbz_w(19, addr + 4, addr + 12),
            enc_b(addr + 8, TRAMPOLINE_ADDR + 0x40),  # restore status and frame
            enc_b(addr + 12, TRAMPOLINE_ADDR + 0x14),  # normal table setup
        )
        errors = validate_cave_instructions(addr, guard, require_no_fp=True)
        if errors:
            raise ValueError(f"Section-5 loader guard audit failed: {errors}")
        guard_stubs_info["loader_status"] = alloc_stub(guard)
        if rf_crop:
            # The failed Section-5 load exits before the native installer.
            # Invalidate a previously published row even on that early exit.
            loader_error_pc = addr + 8

    if has_tab_rows:
        cached_cmps = CACHED_MENU_INFO_CMPS_RF_CROP if rf_crop else CACHED_MENU_INFO_CMPS
        for cmp_addr, old_w, new_w in cached_cmps:
            got_w = gfx.unpack("<I", cmp_addr)[0]
            if got_w != old_w:
                raise ValueError(
                    f"v{version} unexpected get_cached_menu_info cmp @ {cmp_addr:#x}: "
                    f"got {got_w:#010x}, want {old_w:#010x}"
                )
            sec4_words[cmp_addr] = (old_w, new_w)

    if has_sh180:
        sh_gate_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_sh180_gate_stub(sh_gate_va))
        guard_stubs_info["sh180_gate"] = sh_gate_va

    flog2_sharp_curve_va = 0
    if has_flog2_sharp:
        assert curve_tuple is not None
        if disasm_one(SHARP_FLOG_DISPATCH, gfx.unpack("<I", SHARP_FLOG_DISPATCH)[0]) != f"b.eq #{SHARP_FLOG_BRANCH:#x}":
            raise ValueError(f"v{version} unexpected F-Log sharpness dispatch @ {SHARP_FLOG_DISPATCH:#x}")
        if gfx.unpack("<I", SHARP_FLOG_BRANCH)[0] != STOCK_WORD_SHARP_FLOG_BRANCH:
            raise ValueError(f"v{version} unexpected F-Log sharpness branch @ {SHARP_FLOG_BRANCH:#x}")
        for site in SHARP_HALF_SITES:
            if gfx.unpack("<I", site)[0] != STOCK_WORD_SHARP_HALF:
                raise ValueError(f"v{version} unexpected F-Log sharpness exit @ {site:#x}")
            if gfx.unpack("<I", site + 4)[0] != enc_b(site + 4, SHARP_FLOG_JOIN):
                raise ValueError(f"v{version} unexpected F-Log sharpness join @ {site + 4:#x}")
        flog2_sharp_curve_va = alloc_shadow(bytes(curve_tuple), 16)
        sharp_branch_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_flog2_sharp_branch_stub(sharp_branch_va, flog2_sharp_curve_va))
        sharp_half_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_flog2_sharp_half_stub(sharp_half_va))
        sec5_patches.append(
            (SHARP_FLOG_BRANCH, STOCK_WORD_SHARP_FLOG_BRANCH, enc_b(SHARP_FLOG_BRANCH, sharp_branch_va))
        )
        for site in SHARP_HALF_SITES:
            sec5_patches.append((site, STOCK_WORD_SHARP_HALF, enc_b(site, sharp_half_va)))
        guard_stubs_info["flog2_sharp_branch"] = sharp_branch_va
        guard_stubs_info["flog2_sharp_half"] = sharp_half_va

    icon_wide_va = 0
    icon_short_va = 0
    icon_hud_va = 0
    icon_rec_va = 0
    icon_qmenu_va = 0
    og_sublcd_bmp_va = 0
    if has_og_4x3:
        icon_wide_va = alloc_shadow(build_og_4x3_wide_icon(), 16)
        icon_short_va = alloc_shadow(build_og_4x3_short_icon(), 16)
        icon_hud_va = alloc_shadow(build_og_4x3_hud_icon(), 16)
        icon_rec_va = alloc_shadow(build_og_4x3_rec_icon(), 16)
        icon_qmenu_va = alloc_shadow(build_og_4x3_qmenu_icon(), 16)
        sublcd_bmp = build_og_sublcd_bitmap()
        if len(sublcd_bmp) != 192:
            raise ValueError(f"Expected 192 B Sub-LCD bitmap, got {len(sublcd_bmp)} B")
        og_sublcd_bmp_va = alloc_shadow(sublcd_bmp, 16)
        if og_rodata_overrides is None or og_targets is None:
            raise ValueError("`og_rodata_overrides` and `og_targets` are required when `has_og_4x3` is True")
        os4k_ovr = os4k_rodata_overrides or {}

        # Clone all 6 Section-4 tables, apply BOTH os4k (if any) AND og-24p edits to the shadow copy
        for tbl_name, stock_base, tbl_size, sites in OG_SEC4_TABLES:
            raw_tbl = bytearray(gfx.read(stock_base, tbl_size))
            for ovr in (os4k_ovr, og_rodata_overrides):
                for a, new_w in ovr.items():
                    if stock_base <= a < stock_base + tbl_size:
                        struct.pack_into("<I", raw_tbl, a - stock_base, new_w)
            shadow_va = alloc_shadow(bytes(raw_tbl), 16)
            for site_250, shifts in sites:
                site = site_250 + (shift if shifts else 0)
                rd = _decode_adrp_add_pair(gfx, site, stock_base)
                stub_va = STUB_CAVE_VA + len(stub_buf)
                alloc_stub(_emit_table_selector_stub(stub_va, rd, site, stock_base, shadow_va))
                old_w = gfx.unpack("<I", site)[0]
                sec4_words[site] = (old_w, enc_b(site, stub_va))
                selector_stubs_info["sec4"].append(
                    {"table": tbl_name, "site": site, "rd": rd, "stub_va": stub_va, "shadow_va": shadow_va}
                )

        # Clone Section-5 MOVIE_CCD_PAIRS (with pair54/55 -> CCD 348 in shadow, restoring 356/355 in stock!)
        ccd_tbl = bytearray(gfx.read(VA_MOVIE_CCD_PAIRS, MOVIE_CCD_PAIRS_SIZE))
        if struct.unpack_from("<4I", ccd_tbl, 54 * 8) != (356, 356, 355, 355):
            raise ValueError("Unexpected stock MOVIE_CCD_PAIRS[54..55]")
        if has_os4k:
            # Keep oversampled-4k Premista pairs 17..20 (304, 303, 302, 301) in shadow copy too!
            struct.pack_into("<8I", ccd_tbl, 17 * 8, 304, 304, 303, 303, 302, 302, 301, 301)
        struct.pack_into("<4I", ccd_tbl, 54 * 8, 348, 348, 348, 348)
        ccd_shadow_va = alloc_shadow(bytes(ccd_tbl), 16)

        # Restore stock pair54/55 (356, 356, 355, 355) in Section-5 RAM after og-24p's installer wrote 348!
        for idx, stock_ccd in enumerate((356, 356, 355, 355)):
            sec5_patches.append((VA_MOVIE_CCD_PAIRS + 54 * 8 + idx * 4, 348, stock_ccd))

        for site in MOVIE_CCD_PAIRS_SITES:
            rd = _decode_adrp_add_pair(gfx, site, VA_MOVIE_CCD_PAIRS)
            stub_va = STUB_CAVE_VA + len(stub_buf)
            alloc_stub(_emit_table_selector_stub(stub_va, rd, site, VA_MOVIE_CCD_PAIRS, ccd_shadow_va))
            old_w = gfx.unpack("<I", site)[0]
            sec5_patches.append((site, old_w, enc_b(site, stub_va)))
            selector_stubs_info["sec5"].append(
                {"table": "movie_ccd_pairs", "site": site, "rd": rd, "stub_va": stub_va, "shadow_va": ccd_shadow_va}
            )

        # Section-4 Open Gate runtime branch guards: og_asp_hook + af_box_sec4_hook
        # 1) og_asp_hook (0x015EA0C8/+8): displaced `mov w1, #2` (x1 is dead!)
        asp_site = layout.og_asp_hook
        asp_stock_w = gfx.unpack("<I", asp_site)[0]
        if disasm_one(asp_site, asp_stock_w) != "mov w1, #2":
            raise ValueError(f"Unexpected og_asp_hook @ {asp_site:#x}")
        asp_guard_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(
            _emit_og_branch_guard_stub(
                asp_guard_va, 1, og_targets["og_asp"], (asp_stock_w,), asp_site + 4
            )
        )
        guard_stubs_info["og_asp_guard"] = asp_guard_va

        # 2) af_box_sec4_hook (0x015E8164/+8): displaced `ubfiz x21, x21, #4, #0x20` (x2 is dead!)
        af4_site = layout.af_box_sec4_hook
        af4_stock_w = gfx.unpack("<I", af4_site)[0]
        if disasm_one(af4_site, af4_stock_w) != "ubfiz x21, x21, #4, #0x20":
            raise ValueError(f"Unexpected af_box_sec4_hook @ {af4_site:#x}")
        af4_guard_va = STUB_CAVE_VA + len(stub_buf)
        if has_os4k:
            # When og_4x3_active == 0, still run os4k's Premista AF box check!
            alloc_stub(
                _emit_og_branch_guard_stub(
                    af4_guard_va, 2, og_targets["af_box_sec4"], (), og_targets["os4k_af4"]
                )
            )
        else:
            alloc_stub(
                _emit_og_branch_guard_stub(
                    af4_guard_va, 2, og_targets["af_box_sec4"], (af4_stock_w,), af4_site + 4
                )
            )
        guard_stubs_info["af_box_sec4_guard"] = af4_guard_va

        # Section-5 Open Gate runtime branch guards (installed AFTER og-24p & hdmi-4x3!)
        # 3) afbox1_hook (0x0313F1A0): displaced `mov w21, w5` (x2 is dead!)
        af5_stock_w = gfx.unpack("<I", VA_OG_AFBOX1_SEC5)[0]
        if disasm_one(VA_OG_AFBOX1_SEC5, af5_stock_w) != "mov w21, w5":
            raise ValueError(f"Unexpected afbox1_sec5 @ {VA_OG_AFBOX1_SEC5:#x}")
        af5_guard_va = STUB_CAVE_VA + len(stub_buf)
        if has_os4k:
            alloc_stub(
                _emit_og_branch_guard_stub(
                    af5_guard_va, 2, og_targets["afbox1_sec5"], (), og_targets["os4k_af5"]
                )
            )
        else:
            alloc_stub(
                _emit_og_branch_guard_stub(
                    af5_guard_va, 2, og_targets["afbox1_sec5"], (af5_stock_w,), VA_OG_AFBOX1_SEC5 + 4
                )
            )
        sec5_patches.append(
            (VA_OG_AFBOX1_SEC5, enc_b(VA_OG_AFBOX1_SEC5, og_targets["afbox1_sec5"]), enc_b(VA_OG_AFBOX1_SEC5, af5_guard_va))
        )
        guard_stubs_info["afbox1_sec5_guard"] = af5_guard_va

        # 4) og_fov_3302c24 (0x03302C24): displaced `cmp w19, #0x13` (x0 is dead!)
        fov_stock_w = gfx.unpack("<I", VA_OG_FOV_SEC5)[0]
        if disasm_one(VA_OG_FOV_SEC5, fov_stock_w) != "cmp w19, #0x13":
            raise ValueError(f"Unexpected og_fov_sec5 @ {VA_OG_FOV_SEC5:#x}")
        fov_guard_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(
            _emit_og_branch_guard_stub(
                fov_guard_va, 0, og_targets["og_fov"], (fov_stock_w,), VA_OG_FOV_SEC5 + 4
            )
        )
        sec5_patches.append(
            (VA_OG_FOV_SEC5, enc_b(VA_OG_FOV_SEC5, og_targets["og_fov"]), enc_b(VA_OG_FOV_SEC5, fov_guard_va))
        )
        guard_stubs_info["og_fov_guard"] = fov_guard_va

        # 5) og_ccd_pair_340a4a8 (0x0340A4A8): displaced `ldr w3, [x2, #0xc]` (x1 is dead!)
        ccdp_stock_w = gfx.unpack("<I", VA_OG_CCD_PAIR_SEC5)[0]
        if disasm_one(VA_OG_CCD_PAIR_SEC5, ccdp_stock_w) != "ldr w3, [x2, #0xc]":
            raise ValueError(f"Unexpected og_ccd_pair @ {VA_OG_CCD_PAIR_SEC5:#x}")
        ccdp_guard_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(
            _emit_og_branch_guard_stub(
                ccdp_guard_va, 1, og_targets["og_ccd_pair"], (ccdp_stock_w,), VA_OG_CCD_PAIR_SEC5 + 4
            )
        )
        sec5_patches.append(
            (
                VA_OG_CCD_PAIR_SEC5,
                enc_b(VA_OG_CCD_PAIR_SEC5, og_targets["og_ccd_pair"]),
                enc_b(VA_OG_CCD_PAIR_SEC5, ccdp_guard_va),
            )
        )
        guard_stubs_info["og_ccd_pair_guard"] = ccdp_guard_va

        # 6) Optional HDMI 4:3 guard (only apply 4:3 HDMI pillarbox when og_4x3_active == 1!)
        if has_hdmi and hdmi_target_va is not None:
            if gfx.unpack("<I", HDMI_SITE)[0] != HDMI_STOCK_WORD:
                raise ValueError(f"Unexpected HDMI_SITE @ {HDMI_SITE:#x}")
            hdmi_guard_va = STUB_CAVE_VA + len(stub_buf)
            alloc_stub(
                _emit_og_branch_guard_stub(
                    hdmi_guard_va, 0, hdmi_target_va, (HDMI_STOCK_WORD,), HDMI_SITE + 4
                )
            )
            sec5_patches.append(
                (HDMI_SITE, enc_b(HDMI_SITE, hdmi_target_va), enc_b(HDMI_SITE, hdmi_guard_va))
            )
            guard_stubs_info["hdmi_guard"] = hdmi_guard_va

        for addr, old_w, _ in PLAYBACK_MISSES:
            if gfx.unpack("<I", addr)[0] != old_w:
                raise ValueError(f"Unexpected Section-6 playback word @ {addr:#x}")
        if gfx.unpack("<I", 0x068F6E70)[0] != 0xB9039E60:
            raise ValueError("Unexpected playback aspect store")

        # 7) Open Gate sensor/ISP/SAC-RAW/direct-rule pipeline fixes (all 4 in STUB_CAVE):
        #    7a) sensor_fmt (0x015ED35C / +8): GF(1) -> 35mm(3) so 0x034440CC selects CCD 348
        sensor_fmt_site = VA_OG_SENSOR_FMT_V250 + shift
        if gfx.unpack("<I", sensor_fmt_site)[0] != STOCK_WORD_SENSOR_FMT:
            raise ValueError(f"v{version} unexpected sensor_fmt @ {sensor_fmt_site:#x}")
        sensor_fmt_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_sensor_fmt_stub(sensor_fmt_va, sensor_fmt_site))
        sec4_words[sensor_fmt_site] = (STOCK_WORD_SENSOR_FMT, enc_b(sensor_fmt_site, sensor_fmt_va))
        guard_stubs_info["sensor_fmt"] = sensor_fmt_va

        #    7b) recmv_sac_fmt (0x03210134, Sec5): unconditional (fmt==1 && sz==0xF) -> fmt=3 (CCD 353)
        if gfx.unpack("<I", VA_OG_RECMV_SAC_FMT)[0] != STOCK_WORD_RECMV_SAC_FMT:
            raise ValueError(f"v{version} unexpected recmv_sac_fmt @ {VA_OG_RECMV_SAC_FMT:#x}")
        recmv_sac_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_recmv_sac_fmt_stub(recmv_sac_va))
        sec5_patches.append(
            (VA_OG_RECMV_SAC_FMT, STOCK_WORD_RECMV_SAC_FMT, enc_b(VA_OG_RECMV_SAC_FMT, recmv_sac_va))
        )
        guard_stubs_info["recmv_sac_fmt"] = recmv_sac_va

        #    7c) movie_ctx_fmt (0x015E9704 / +8): write 3 (35mm) to movie_ctx+0x3FC0 when OG active
        movie_ctx_site = VA_OG_MOVIE_CTX_FMT_V250 + shift
        if gfx.unpack("<I", movie_ctx_site)[0] != STOCK_WORD_MOVIE_CTX_FMT:
            raise ValueError(f"v{version} unexpected movie_ctx_fmt @ {movie_ctx_site:#x}")
        movie_ctx_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_movie_ctx_fmt_stub(movie_ctx_va, movie_ctx_site))
        sec4_words[movie_ctx_site] = (STOCK_WORD_MOVIE_CTX_FMT, enc_b(movie_ctx_site, movie_ctx_va))
        guard_stubs_info["movie_ctx_fmt"] = movie_ctx_va

        #    7d) rule_1418ec0_fmt (0x01418FE4): spoof snap_in[0x28C]=2 for (GF, 0xD) in direct rule path
        if gfx.unpack("<I", VA_OG_RULE_1418EC0_FMT)[0] != STOCK_WORD_RULE_1418EC0_FMT:
            raise ValueError(f"v{version} unexpected rule_1418ec0_fmt @ {VA_OG_RULE_1418EC0_FMT:#x}")
        rule_1418ec0_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_rule_1418ec0_fmt_stub(rule_1418ec0_va))
        sec4_words[VA_OG_RULE_1418EC0_FMT] = (
            STOCK_WORD_RULE_1418EC0_FMT,
            enc_b(VA_OG_RULE_1418EC0_FMT, rule_1418ec0_va),
        )
        guard_stubs_info["rule_1418ec0_fmt"] = rule_1418ec0_va

        # 8) Top Sub-LCD blitter hook (0x0150E238): swap glyph 0x16DE bitmap when og_4x3_active != 0
        sublcd_stub_va = STUB_CAVE_VA + len(stub_buf)
        alloc_stub(_emit_sublcd_bmp_stub(sublcd_stub_va, og_sublcd_bmp_va))
        sec4_words[VA_SUBLCD_BMP_LDR] = (
            STOCK_WORD_SUBLCD_BMP_LDR,
            enc_b(VA_SUBLCD_BMP_LDR, sublcd_stub_va),
        )
        guard_stubs_info["sublcd_bmp"] = sublcd_stub_va

        # 9) Verify all 12 Section-6 guarded widget icon_id stock words before patching
        for widget_va, old_icon_id, _new_icon_id in OG_SEC6_WIDGET_ICON_PATCHES:
            got_icon_id = gfx.unpack("<I", widget_va)[0]
            if got_icon_id != old_icon_id:
                raise ValueError(
                    f"v{version} unexpected Section-6 widget icon_id @ {widget_va:#x}: "
                    f"got {got_icon_id:#010x}, want {old_icon_id:#010x}"
                )

    # Reserve exact table addresses at end of MENU_DATA_VA BEFORE compiling C!
    sec5_tbl_count = 3 + len(sec5_patches) + int(has_raw_a)
    sec6_tbl_count = 3 + (
        1 + 4 + len(PLAYBACK_MISSES) + len(OG_SEC6_WIDGET_ICON_PATCHES) if has_og_4x3 else 0
    )
    sec5_tbl_va = alloc_menu(bytes((sec5_tbl_count + 1) * 12), 4)
    sec6_tbl_va = alloc_menu(bytes((sec6_tbl_count + 1) * 12), 4)
    if MENU_DATA_VA + len(menu_buf) > CODE_CAVE_VA:
        raise RuntimeError(f"Menu data overflow: {MENU_DATA_VA + len(menu_buf):#x} > {CODE_CAVE_VA:#x}")

    rf_assets: Optional[Dict[str, Any]] = None
    if rf_crop:
        rf_assets = build_rf_crop_assets(
            gfx,
            version,
            alloc_shadow=alloc_shadow,
            peek_shadow_va=peek_shadow,
            cavity_end=CAVITY_END,
        )
        for u64_addr, u64_val in rf_assets["sec4_u64_patches"].items():
            if u64_addr in sec4_words or (u64_addr + 4) in sec4_words:
                raise ValueError(f"RF Crop Section-4 write collides at {u64_addr:#x}")
            patch_s4_u64(u64_addr, u64_val)

    # 5. Compile pure-integer AArch64 C hooks + zero-stack naked wrappers at CODE_CAVE_VA (0x00DB5000)
    extern_syms: Dict[str, int] = {
        "nm_state_va": STATE_VA,
        "nm_value_mapper_err_va": VA_VALUE_MAPPER_ERR,
        "nm_msg_pool_va": MSG_POOL_VA,
        "nm_live_movie_fmt_va": VA_LIVE_MOVIE_FMT,
        "fw_get_setting": VA_GET_SETTING,
        "fw_set_setting": VA_SET_SETTING,
        "fw_load_section6": layout.sec6_loader_target,
        "fw_rule_engine_cont": VA_RULE_ENGINE + 4,
        "fw_value_mapper_cont": VA_VALUE_MAPPER + 4,
        "fw_write_movie_size_cont": VA_WRITE_MOVIE_SIZE + 4,
        "fw_write_movie_aspect_cont": VA_WRITE_MOVIE_ASPECT + 4,
        "fw_write_movie_aspect2_cont": VA_WRITE_MOVIE_ASPECT2 + 4,
        "fw_pixel_from_size_asp_cont": VA_PIXEL_FROM_SIZE_ASP + 4,
        "fw_menu_gate_cont": VA_MENU_GATE + 4,
        "fw_menu_get_cont": VA_MENU_GET + 4,
        "fw_menu_commit_cont": VA_MENU_COMMIT + 4,
        "fw_is_mode15_cont": VA_IS_MODE15_CMP + 4,
        "fw_msg_num_lines_cont": VA_MSG_NUM_LINES + 4,
        "fw_msg_max_width_cont": VA_MSG_MAX_WIDTH + 4,
        "fw_msg_get_entry_cont": VA_MSG_GET_ENTRY + 4,
        "fw_icon_width_cont": VA_ICON_GET_WIDTH + 4,
        "fw_icon_height_cont": VA_ICON_GET_HEIGHT + 4,
        "fw_icon_type_cont": VA_ICON_GET_TYPE + 4,
        "fw_icon_data_cont": VA_ICON_GET_DATA + 4,
    }
    if has_og_4x3:
        extern_syms["nm_icon_wide_va"] = icon_wide_va
        extern_syms["nm_icon_short_va"] = icon_short_va
        extern_syms["nm_icon_hud_va"] = icon_hud_va
        extern_syms["nm_icon_rec_va"] = icon_rec_va
        extern_syms["nm_icon_qmenu_va"] = icon_qmenu_va
    if sec5_chain_first_leaf is not None:
        extern_syms["sec5_chain_first_leaf"] = sec5_chain_first_leaf
    if rf_assets is not None:
        for rf_sym in (
            "rf_menu_gate_c",
            "rf_menu_get_c",
            "rf_menu_commit_c",
            "rf_menu_msg_lookup_c",
            "rf_try_publish_row17",
        ):
            extern_syms[rf_sym] = rf_assets["symbols"][rf_sym]

    c_src = _make_native_menu_c(
        custom_msgs=custom_msgs,
        sec5_tbl_va=sec5_tbl_va,
        sec6_tbl_va=sec6_tbl_va,
        sec5_chain_first_leaf=sec5_chain_first_leaf,
        has_raw_a=has_raw_a,
        has_og_4x3=has_og_4x3,
        has_sh180=has_sh180,
        has_flog2_sharp=has_flog2_sharp,
        has_rf_crop=rf_crop,
        rf_stills_tbl_va=rf_assets["stills_tbl_va"] if rf_assets is not None else 0,
        rf_lv_tbl_va=rf_assets["lv_tbl_va"] if rf_assets is not None else 0,
        rf_row17_va=rf_assets["row17_va"] if rf_assets is not None else 0,
        rf_stills_count=len(rf_assets["stills_sec5_patches"]) if rf_assets is not None else 0,
        rf_lv_count=len(rf_assets["lv_sec6_patches"]) if rf_assets is not None else 0,
    )
    if rf_crop:
        extern_syms["nm_loader_exit"] = TRAMPOLINE_ADDR + 0x40
    if has_raw_a:
        raw_close_va = decode_bl_target(VA_RAW_CLOSE, raw_close_bl or 0)
        if raw_close_va is None:
            raise ValueError("Missing RAW-A close branch")
        extern_syms["ra10_hook_recmvf_close"] = raw_close_va
        c_src += _RAW_CLOSE_C
    if has_og_4x3:
        extern_syms["fw_playback_info_unknown"] = PLAYBACK_MISSES[0][0] + 4
        extern_syms["fw_playback_store_aspect"] = 0x068F6E70
        c_src += _PLAYBACK_C
        if has_sh180:
            if gfx.unpack("<I", 0x0301B644)[0] != enc_bl(0x0301B644, 0x0141D814):
                raise ValueError("Unexpected pixel commit refresh call")
            extern_syms["fw_shutter_snapshot_cont"] = VA_SH180_SNAPSHOT + 4
            c_src += _SHUTTER_SNAPSHOT_C
    linked = compile_and_link_c(
        c_src,
        extern_syms=extern_syms,
        cave_va=CODE_CAVE_VA,
        cave_cap=CODE_CAVE_CAP,
    )
    syms: Dict[str, int] = linked["symbols"]
    if has_og_4x3 and has_sh180:
        guard_stubs_info["shutter_snapshot"] = syms["nm_shutter_snapshot"]

    # Fill Section-5 & Section-6 guarded patch tables inside `menu_buf`
    all_sec5_entries: List[Tuple[int, int, int]] = [
        (VA_MENU_GATE, STOCK_WORDS_S5[VA_MENU_GATE], enc_b(VA_MENU_GATE, syms["nm_hook_gate"])),
        (VA_MENU_GET, STOCK_WORDS_S5[VA_MENU_GET], enc_b(VA_MENU_GET, syms["nm_hook_get"])),
        (VA_MENU_COMMIT, STOCK_WORDS_S5[VA_MENU_COMMIT], enc_b(VA_MENU_COMMIT, syms["nm_hook_commit"])),
        *sec5_patches,
    ]
    if has_raw_a:
        # A failed RAW leaf leaves the vendor BL intact, so the guarded
        # installer will not dispatch into an uninstalled recorder.
        assert raw_close_bl is not None
        all_sec5_entries.append((VA_RAW_CLOSE, raw_close_bl, enc_bl(VA_RAW_CLOSE, syms["nm_raw_close"])))
    all_sec6_entries: List[Tuple[int, int, int]] = [
        (VA_MSG_NUM_LINES, STOCK_WORDS_S6[VA_MSG_NUM_LINES], enc_b(VA_MSG_NUM_LINES, syms["nm_hook_msg_num_lines"])),
        (VA_MSG_MAX_WIDTH, STOCK_WORDS_S6[VA_MSG_MAX_WIDTH], enc_b(VA_MSG_MAX_WIDTH, syms["nm_hook_msg_max_width"])),
        (VA_MSG_GET_ENTRY, STOCK_WORDS_S6[VA_MSG_GET_ENTRY], enc_b(VA_MSG_GET_ENTRY, syms["nm_hook_msg_get_entry"])),
    ]
    if has_og_4x3:
        all_sec6_entries.extend(
            [
                (VA_IS_MODE15_CMP, STOCK_WORDS_S6[VA_IS_MODE15_CMP], enc_b(VA_IS_MODE15_CMP, syms["nm_hook_is_mode15"])),
                (VA_ICON_GET_WIDTH, STOCK_WORDS_S6[VA_ICON_GET_WIDTH], enc_b(VA_ICON_GET_WIDTH, syms["nm_hook_icon_width"])),
                (VA_ICON_GET_HEIGHT, STOCK_WORDS_S6[VA_ICON_GET_HEIGHT], enc_b(VA_ICON_GET_HEIGHT, syms["nm_hook_icon_height"])),
                (VA_ICON_GET_TYPE, STOCK_WORDS_S6[VA_ICON_GET_TYPE], enc_b(VA_ICON_GET_TYPE, syms["nm_hook_icon_type"])),
                (VA_ICON_GET_DATA, STOCK_WORDS_S6[VA_ICON_GET_DATA], enc_b(VA_ICON_GET_DATA, syms["nm_hook_icon_data"])),
            ]
        )
        for site, old, symbol in PLAYBACK_MISSES:
            all_sec6_entries.append((site, old, enc_b(site, syms[symbol])))
        all_sec6_entries.extend(OG_SEC6_WIDGET_ICON_PATCHES)
    assert len(all_sec5_entries) == sec5_tbl_count
    assert len(all_sec6_entries) == sec6_tbl_count

    s5_off = sec5_tbl_va - MENU_DATA_VA
    for i, (site, ow, nw) in enumerate(all_sec5_entries):
        struct.pack_into("<3I", menu_buf, s5_off + i * 12, site, ow, nw)
    s6_off = sec6_tbl_va - MENU_DATA_VA
    for i, (site, ow, nw) in enumerate(all_sec6_entries):
        struct.pack_into("<3I", menu_buf, s6_off + i * 12, site, ow, nw)

    if rf_crop:
        struct.pack_into("<I", stub_buf, loader_error_pc - STUB_CAVE_VA,
                         enc_b(loader_error_pc, syms["nm_rf_loader_failed"]))

    if rf_assets is not None:
        rf_s5_sites = {site for site, _, _ in rf_assets["stills_sec5_patches"]}
        if rf_s5_sites.intersection(site for site, _, _ in all_sec5_entries):
            raise ValueError("RF Crop Section-5 stills hook collides with an existing hook")
        all_sec5_entries.extend(rf_assets["stills_sec5_patches"])

        rf_s6_sites = {site for site, _, _ in rf_assets["lv_sec6_patches"]}
        if rf_s6_sites.intersection(site for site, _, _ in all_sec6_entries):
            raise ValueError("RF Crop Section-6 live-view hook collides with an existing hook")
        all_sec6_entries.extend(rf_assets["lv_sec6_patches"])

    # 6. Wire Section-4 hooks (value_mapper, write_size/aspect/aspect2, pixel_from_size_asp, rule_engine)
    sec4_words[VA_VALUE_MAPPER] = (
        STOCK_WORDS_S4[VA_VALUE_MAPPER],
        enc_b(VA_VALUE_MAPPER, syms["nm_hook_value_mapper"]),
    )
    if has_og_4x3:
        sec4_words[VA_WRITE_MOVIE_SIZE] = (
            STOCK_WORDS_S4[VA_WRITE_MOVIE_SIZE],
            enc_b(VA_WRITE_MOVIE_SIZE, syms["nm_hook_write_movie_size"]),
        )
        sec4_words[VA_WRITE_MOVIE_ASPECT] = (
            STOCK_WORDS_S4[VA_WRITE_MOVIE_ASPECT],
            enc_b(VA_WRITE_MOVIE_ASPECT, syms["nm_hook_write_movie_aspect"]),
        )
        sec4_words[VA_WRITE_MOVIE_ASPECT2] = (
            STOCK_WORDS_S4[VA_WRITE_MOVIE_ASPECT2],
            enc_b(VA_WRITE_MOVIE_ASPECT2, syms["nm_hook_write_movie_aspect2"]),
        )
        sec4_words[VA_PIXEL_FROM_SIZE_ASP] = (
            STOCK_WORDS_S4[VA_PIXEL_FROM_SIZE_ASP],
            enc_b(VA_PIXEL_FROM_SIZE_ASP, syms["nm_hook_pixel_from_size_asp"]),
        )
        sec4_words[VA_RULE_ENGINE] = (
            STOCK_WORDS_S4[VA_RULE_ENGINE],
            enc_b(VA_RULE_ENGINE, syms["nm_hook_rule_engine"]),
        )

    sec6_old = enc_bl(layout.sec6_hook_addr, layout.sec6_loader_target)
    if gfx.unpack("<I", layout.sec6_hook_addr)[0] != sec6_old:
        raise ValueError(f"Unexpected Section-6 loader call @ {layout.sec6_hook_addr:#x}")
    sec6_hook_pair = (sec6_old, enc_bl(layout.sec6_hook_addr, syms["nm_sec6_tramp_c"]))

    # 7. Assemble contiguous `[CAVITY_BASE, payload_end)` binary payload (4-byte aligned)
    total_end_va = SHADOW_TBL_VA + len(shadow_buf) if shadow_buf else (STUB_CAVE_VA + len(stub_buf))
    total_end_va = _align(total_end_va, 16)
    if total_end_va > CAVITY_END:
        raise RuntimeError(f"Native menu payload overflow: {total_end_va:#x} > {CAVITY_END:#x}")
    payload_len = total_end_va - CAVITY_BASE
    payload = bytearray(payload_len)

    def place(va: int, blob: bytes) -> None:
        off = va - CAVITY_BASE
        if off < 0 or off + len(blob) > len(payload):
            raise RuntimeError(f"Placement out of bounds: {va:#x}+{len(blob)}")
        payload[off : off + len(blob)] = blob

    place(STATE_VA, state_blob)
    if rf_assets is not None:
        place(rf_assets["rf_state_va"], rf_assets["rf_state_blob"])
    place(MSG_POOL_VA, msg_pool_blob)
    place(MENU_DATA_VA, bytes(menu_buf))
    place(CODE_CAVE_VA, linked["bytes"])
    place(STUB_CAVE_VA, bytes(stub_buf))
    if shadow_buf:
        place(SHADOW_TBL_VA, bytes(shadow_buf))

    payload_bytes = bytes(payload)
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    replaces_sha256 = hashlib.sha256(bytes(len(payload_bytes))).hexdigest()

    return {
        "version": version,
        "cavity_base": CAVITY_BASE,
        "payload_bytes": payload_bytes,
        "payload_size": len(payload_bytes),
        "payload_sha256": payload_sha256,
        "replaces_sha256": replaces_sha256,
        "sec4_words": sec4_words,
        "sec6_hook_addr": layout.sec6_hook_addr,
        "sec6_hook_pair": sec6_hook_pair,
        "sec5_entry": syms["nm_sec5_chain_entry"],
        "sec5_install_only": syms["nm_install_sec5_c"],
        "sec6_entry": syms["nm_sec6_tramp_c"],
        "symbols": {**syms, **(rf_assets["symbols"] if rf_assets is not None else {})},
        "sec5_patches": all_sec5_entries,
        "sec6_patches": all_sec6_entries,
        "guard_stubs": guard_stubs_info,
        "selector_stubs": selector_stubs_info,
        "meta": {
            "cavity_base": hex(CAVITY_BASE),
            "cavity_end": hex(CAVITY_BASE + len(payload_bytes)),
            "cavity_used_bytes": len(payload_bytes),
            "cavity_cap_bytes": CAVITY_END - CAVITY_BASE,
            "code_bytes": linked["size"],
            "stub_bytes": len(stub_buf),
            "shadow_bytes": len(shadow_buf),
            "tab_total_rows": tab_total_rows,
            **({"rf_crop": rf_assets["meta"]} if rf_assets is not None else {}),
            "pixel_total_rows": pix_total_rows,
            "qmenu_total_rows": qmenu_total_rows,
            "node_raw_a_va": hex(node_raw_a_va) if node_raw_a_va else None,
            "node_sh180_va": hex(node_sh180_va) if node_sh180_va else None,
            "node_flog2_sharp_va": hex(node_flog2_sharp_va) if node_flog2_sharp_va else None,
            "flog2_sharp_curve_va": hex(flog2_sharp_curve_va) if flog2_sharp_curve_va else None,
            "flog2_sharp_default": flog2_sharp_default if has_flog2_sharp else None,
            "flog2_sharp_curve": list(curve_tuple) if curve_tuple is not None else None,
            "icon_wide_va": hex(icon_wide_va) if icon_wide_va else None,
            "icon_short_va": hex(icon_short_va) if icon_short_va else None,
            "icon_hud_va": hex(icon_hud_va) if icon_hud_va else None,
            "icon_rec_va": hex(icon_rec_va) if icon_rec_va else None,
            "icon_qmenu_va": hex(icon_qmenu_va) if icon_qmenu_va else None,
            "og_sublcd_bmp_va": hex(og_sublcd_bmp_va) if og_sublcd_bmp_va else None,
            "custom_msg_ids": [hex(m[0]) for m in custom_msgs],
            "custom_icon_ids": (
                [
                    hex(ICON_OG_WIDE),
                    hex(ICON_OG_SHORT),
                    hex(ICON_OG_HUD_OL),
                    hex(ICON_OG_HUD_PLAIN),
                    hex(ICON_OG_REC_OL),
                    hex(ICON_OG_QMENU),
                ]
                if has_og_4x3
                else []
            ),
            "sec5_patch_count": len(all_sec5_entries),
            "sec6_patch_count": len(all_sec6_entries),
        },
    }
