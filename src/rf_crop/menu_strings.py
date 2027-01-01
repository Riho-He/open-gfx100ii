"""Bilingual UTF-16LE native menu strings & glyph audit for GFX100 II RF Digital Crop.

All output dimensions for `(mode in {0, 45, 63, 80}, aspect in 0..6)` are parsed
directly from `rf_crop.c` (never duplicated by hand) and serialized into a static
16-byte `rf_msg_entry` table placed in `SHADOW_TBL` (`< 0x00F00000`, completely
immune to runtime `[0x00F00000, 0x00F60000)` language bank reloads).

Build-time glyph auditing enforces against the official GFX100 II `.DAT` file:
  - Every EN string is strictly printable ASCII (`0x20..0x7E`), safe in all 7 `.FDL` fonts.
  - Every non-ASCII glyph in ZH-Hans strings exists in stock DAT bank #5 (`FONT_GB.FDL`).
  - Every non-ASCII glyph in ZH-Hant strings exists in stock DAT bank #9 (`FONT_BIG5.FDL`).
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Set, Tuple

from ..firmware_dat import FirmwareImage

# Canonical RF Crop MSG_IDs (verified blank s3_10B, 0 MenuVisual & 0 Sec6 refs in v2.50 & v2.51)
MSG_RF_CROP_HELP_80 = 0x0CB1
MSG_RF_CROP_DISABLE = 0x0CE1
MSG_RF_CROP_HELP_OFF = 0x0D07
MSG_RF_CROP_TITLE = 0x0D2C
MSG_RF_CROP_45 = 0x0D36
MSG_RF_CROP_63 = 0x0D38
MSG_RF_CROP_80 = 0x0D39
MSG_RF_CROP_HELP_45 = 0x0D3C
MSG_RF_CROP_HELP_63 = 0x0D3E
STOCK_MSG_OFF = 0x0DF5  # Stock localized "OFF" / "关闭" / "關閉" across all 35 languages

RF_CUSTOM_MSG_IDS: Tuple[int, ...] = (
    MSG_RF_CROP_HELP_80,
    MSG_RF_CROP_DISABLE,
    MSG_RF_CROP_HELP_OFF,
    MSG_RF_CROP_TITLE,
    MSG_RF_CROP_45,
    MSG_RF_CROP_63,
    MSG_RF_CROP_80,
    MSG_RF_CROP_HELP_45,
    MSG_RF_CROP_HELP_63,
)

# Fixed binary header size of `struct rf_msg_table` in `rf_menu_hooks.c`
#   3 opt labels + 3 titles + (3 langs * 4 modes * 7 aspects) helps + (3 langs * 7 reasons) disables
#   = (3 + 3 + 84 + 21) * 16 = 111 * 16 = 1,776 B (0x6F0)
RF_MSG_ENTRY_COUNT = 3 + 3 + (3 * 4 * 7) + (3 * 7)
RF_MSG_TABLE_HEADER_BYTES = RF_MSG_ENTRY_COUNT * 16

# GFX100 II `.DAT` bitwise-inverted (`^ 0xFF`) language bank layout (identical v2.50 & v2.51)
DAT_LANG_BANK_BASE = 0x2BA02BC
DAT_LANG_BANK_STRIDE = 0x60000
DAT_BANK_IDX_ZH_HANS = 5  # runtime lang_id == 5 -> FONT_GB.FDL
DAT_BANK_IDX_ZH_HANT = 9  # runtime lang_id == 6 -> FONT_BIG5.FDL
STOCK_LANG_BANK_VA = 0x00F00000
STOCK_MSG_COUNT = 0x1469

ASPECT_LABELS: Tuple[str, ...] = ("4:3", "3:2", "16:9", "1:1", "65:24", "5:4", "7:6")
RF_MODES: Tuple[int, ...] = (0, 45, 63, 80)
RF_CROP_FACTOR_LABELS: Mapping[int, str] = {45: "1.29x", 63: "1.81x", 80: "2.28x"}

# Width & line budgets matching Fujifilm stock Section-6 style=0 footer widgets:
#   bg_cde0 @ 0x0652CDE0: (x=0,  y=444, w=640, h=36) — single-line bottom strip
#   txt_d050 @ 0x0652D050: (x=11, y=450, w=620, h=24, line_step=30)
# Any 2-line footer overflows the 36 px bar and gets clipped vertically in half;
# therefore every style=0 footer entry (`help` & `disable`) MUST be strictly 1 line.
MAXW_TITLE = 400
MAXW_OPT = 180
MAXW_HELP = 580
MAX_FOOTER_LINES = 1
MAX_FOOTER_HALFWIDTH = 34


def _halfwidth_units(text: str) -> int:
    return sum(2 if ord(ch) > 0x7E else 1 for ch in text)


def load_rf_crop_dimensions(rf_crop_c_path: Path | None = None) -> List[List[Tuple[int, int]]]:
    """Parse exact `(width, height)` output dimensions for `aspect 0..6` x `mode {0,45,63,80}` from `rf_crop.c`."""
    src_path = rf_crop_c_path or Path(__file__).with_name("rf_crop.c")
    text = src_path.read_text(encoding="utf-8")
    m = re.search(
        r"static\s+const\s+struct\s+raster\s+sizes\s*\[\s*9\s*\]\s*\[\s*4\s*\]\s*=\s*\{(.*?)\};",
        text,
        flags=re.DOTALL,
    )
    if not m:
        raise RuntimeError(f"Unable to locate sizes[9][4] table in {src_path}")

    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.DOTALL)
    rows: List[List[Tuple[int, int]]] = []
    for row_match in re.finditer(r"\{([^{}]*(?:\{[^{}]*\}[^{}]*)+)\}", body):
        pairs = [
            (int(w), int(h))
            for w, h in re.findall(r"\{\s*(\d+)\s*,\s*(\d+)\s*\}", row_match.group(1))
        ]
        if len(pairs) != 4:
            raise RuntimeError(f"Expected 4 mode columns per row in {src_path}, got {pairs}")
        rows.append(pairs)

    if len(rows) != 9:
        raise RuntimeError(f"Expected 9 aspect rows in {src_path}, got {len(rows)}")

    # Sanity-check canonical 4:3 L dimensions from rf_crop.c
    expected_4_3 = [(11648, 8736), (9056, 6792), (6448, 4840), (5120, 3840)]
    if rows[0] != expected_4_3:
        raise RuntimeError(f"Unexpected 4:3 dimensions in {src_path}: {rows[0]} != {expected_4_3}")
    return rows[:7]


def _extract_dat_bank_charset(dat_path: Path, bank_idx: int, expected_probe: str) -> Set[str]:
    """Read all UTF-16LE characters present in a stock `.DAT` language bank (`^ 0xFF`)."""
    bank_off = DAT_LANG_BANK_BASE + bank_idx * DAT_LANG_BANK_STRIDE
    with dat_path.open("rb") as f:
        f.seek(bank_off)
        raw = f.read(DAT_LANG_BANK_STRIDE)
    if len(raw) != DAT_LANG_BANK_STRIDE:
        raise ValueError(f"Short read on DAT language bank {bank_idx} at {bank_off:#x} in {dat_path}")
    bank = bytes(b ^ 0xFF for b in raw)

    chars: Set[str] = set()
    found_probe = False
    for mid in range(STOCK_MSG_COUNT):
        meta, _pad, desc_ptr = struct.unpack_from("<IIQ", bank, mid * 16)
        nlines = (meta >> 16) & 0xFF
        if nlines == 0 or not (STOCK_LANG_BANK_VA <= desc_ptr < STOCK_LANG_BANK_VA + DAT_LANG_BANK_STRIDE):
            continue
        desc_off = desc_ptr - STOCK_LANG_BANK_VA
        for li in range(min(nlines, 8)):
            if desc_off + li * 16 + 8 > DAT_LANG_BANK_STRIDE:
                break
            (str_ptr,) = struct.unpack_from("<Q", bank, desc_off + li * 16)
            if not (STOCK_LANG_BANK_VA <= str_ptr < STOCK_LANG_BANK_VA + DAT_LANG_BANK_STRIDE):
                break
            sp = str_ptr - STOCK_LANG_BANK_VA
            end = sp
            while end + 2 <= DAT_LANG_BANK_STRIDE and bank[end : end + 2] != b"\x00\x00":
                end += 2
            s = bank[sp:end].decode("utf-16le", errors="ignore")
            if expected_probe in s:
                found_probe = True
            chars.update(s)

    if not found_probe:
        raise ValueError(
            f"Stock DAT bank {bank_idx} @ {bank_off:#x} in {dat_path.name} did not contain {expected_probe!r}"
        )
    return chars


def _audit_strings(
    en_lines: Sequence[str],
    zh_hans_lines: Sequence[str],
    zh_hant_lines: Sequence[str],
    dat_path: Path,
) -> Dict[str, Any]:
    """Enforce ASCII-only EN strings and 100% stock `.FDL` glyph presence for ZH-Hans & ZH-Hant."""
    for s in en_lines:
        bad = [ch for ch in s if ord(ch) < 0x20 or ord(ch) > 0x7E]
        if bad:
            raise ValueError(f"Non-ASCII character(s) {bad!r} in EN RF Crop string: {s!r}")

    zh_s_chars = _extract_dat_bank_charset(dat_path, DAT_BANK_IDX_ZH_HANS, "拍摄设置")
    zh_t_chars = _extract_dat_bank_charset(dat_path, DAT_BANK_IDX_ZH_HANT, "拍攝設定")

    used_zh_s: Set[str] = set()
    for s in zh_hans_lines:
        miss = sorted({ch for ch in s if ord(ch) > 0x7E and ch not in zh_s_chars})
        if miss:
            raise ValueError(
                f"ZH-Hans string uses glyph(s) {miss!r} absent from stock FONT_GB bank: {s!r}"
            )
        used_zh_s.update(ch for ch in s if ord(ch) > 0x7E)

    used_zh_t: Set[str] = set()
    for s in zh_hant_lines:
        miss = sorted({ch for ch in s if ord(ch) > 0x7E and ch not in zh_t_chars})
        if miss:
            raise ValueError(
                f"ZH-Hant string uses glyph(s) {miss!r} absent from stock FONT_BIG5 bank: {s!r}"
            )
        used_zh_t.update(ch for ch in s if ord(ch) > 0x7E)

    return {
        "en_lines_audited": len(en_lines),
        "zh_hans_unique_cjk": len(used_zh_s),
        "zh_hant_unique_cjk": len(used_zh_t),
        "zh_hans_bank_chars": len(zh_s_chars),
        "zh_hant_bank_chars": len(zh_t_chars),
    }


def build_rf_string_spec(dims: Sequence[Sequence[Tuple[int, int]]]) -> Dict[str, Any]:
    """Construct all EN / ZH-Hans / ZH-Hant RF Crop strings keyed by slot."""
    if len(dims) != 7 or any(len(r) != 4 for r in dims):
        raise ValueError("Expected 7x4 dimension table")

    titles: Tuple[Tuple[str, ...], ...] = (
        ("DIGITAL CROP",),
        ("数码裁切",),
        ("數碼裁切",),
    )

    # help_table[lang_slot][mode_idx 0..3][aspect 0..6] -> strictly 1-line tuple
    # Shows exact live output resolution & megapixels for the current aspect ratio
    # inside the 36 px single-line footer bar (zero boilerplate / zero 2nd-line overflow).
    help_table: List[List[List[Tuple[str, ...]]]] = [
        [[() for _ in range(7)] for _ in range(4)] for _ in range(3)
    ]
    for asp in range(7):
        asp_lbl = ASPECT_LABELS[asp]
        for mi in range(4):
            w, h = dims[asp][mi]
            mp = (w * h) / 1_000_000.0
            line = (f"{asp_lbl} {w}x{h} ({mp:.1f}MP)",)
            help_table[0][mi][asp] = line
            help_table[1][mi][asp] = line
            help_table[2][mi][asp] = line

    # disable_table[lang_slot][reason 0..6] -> strictly 1-line tuple
    # reason 0 = enabled parent-row description shown when highlighting SHOOTING SETTING row 17
    disable_table: Tuple[Tuple[Tuple[str], ...], ...] = (
        # lang_slot 0 = EN (pure ASCII)
        (
            ("1.3x / 1.8x / 2.3x digital crop",),
            ("Requires Still P/S/A/M mode",),
            ("Turn OFF 35mm Format Mode",),
            ("Set Image Size to L",),
            ("Requires JPEG or RAW+JPEG",),
            ("Unavailable in HEIF / TIFF",),
            ("Requires Single or CL/CH Drive",),
        ),
        # lang_slot 1 = ZH-Hans (FONT_GB.FDL verified)
        (
            ("1.3x / 1.8x / 2.3x 中心裁切",),
            ("仅限静态 P/S/A/M 拍摄模式",),
            ("请先关闭35mm格式模式",),
            ("请将图像尺寸设为 L",),
            ("请设为 JPEG 或 RAW+JPEG",),
            ("HEIF / TIFF 格式不可用",),
            ("仅限单张或 CL/CH 连拍",),
        ),
        # lang_slot 2 = ZH-Hant (FONT_BIG5.FDL verified)
        (
            ("1.3x / 1.8x / 2.3x 中心裁切",),
            ("僅限靜態 P/S/A/M 拍攝模式",),
            ("請先關閉35mm格式模式",),
            ("請將影像尺寸設為 L",),
            ("請設為 JPEG 或 RAW+JPEG",),
            ("HEIF / TIFF 格式不可用",),
            ("僅限單張或 CL/CH 連拍",),
        ),
    )

    return {
        "opt_labels": (("1.3x",), ("1.8x",), ("2.3x",)),
        "titles": titles,
        "help": help_table,
        "disable": disable_table,
    }


def _align4(n: int) -> int:
    return (n + 3) & ~3


def build_rf_msg_table_blob(
    gfx: FirmwareImage,
    base_va: int,
    *,
    rf_crop_c_path: Path | None = None,
) -> Dict[str, Any]:
    """Build, glyph-audit, and serialize the bilingual `rf_msg_table` blob placed at `base_va`.

    Layout at `base_va` (16-byte aligned, strictly `< 0x00F00000`):
      - `[0x000..0x6F0)`: 111 `struct rf_msg_entry` headers (`{ u32 meta, u32 pad, u64 line_desc_va }`)
      - `[0x6F0..)`: NULL-terminated 16 B line descriptor arrays (`{ u64 str_va, u16 100, u16 100, u32 0 }`)
      - deduplicated 4-byte-aligned UTF-16LE NUL-terminated string pool.
    """
    if base_va % 16 != 0:
        raise ValueError(f"RF message table base_va {base_va:#x} must be 16-byte aligned")

    dims = load_rf_crop_dimensions(rf_crop_c_path)
    spec = build_rf_string_spec(dims)

    # Collect per-language lines for strict build-time glyph audit
    en_all: List[str] = [s for tup in spec["opt_labels"] for s in tup]
    zh_s_all: List[str] = []
    zh_t_all: List[str] = []

    en_all.extend(spec["titles"][0])
    zh_s_all.extend(spec["titles"][1])
    zh_t_all.extend(spec["titles"][2])
    for lang_idx, bucket in ((0, en_all), (1, zh_s_all), (2, zh_t_all)):
        for mi in range(4):
            for asp in range(7):
                bucket.extend(spec["help"][lang_idx][mi][asp])
        for reason in range(7):
            bucket.extend(spec["disable"][lang_idx][reason])

    audit = _audit_strings(en_all, zh_s_all, zh_t_all, gfx.dat_path)

    # Flatten the 111 entries in exact `struct rf_msg_table` declaration order
    entries: List[Tuple[int, Sequence[str]]] = []
    for opt in spec["opt_labels"]:
        entries.append((MAXW_OPT, opt))
    for title in spec["titles"]:
        entries.append((MAXW_TITLE, title))
    for lang_idx in range(3):
        for mi in range(4):
            for asp in range(7):
                entries.append((MAXW_HELP, spec["help"][lang_idx][mi][asp]))
    for lang_idx in range(3):
        for reason in range(7):
            entries.append((MAXW_HELP, spec["disable"][lang_idx][reason]))

    assert len(entries) == RF_MSG_ENTRY_COUNT

    # Pass 1: deduplicate line descriptor tuples and UTF-16LE strings
    unique_descs: List[Tuple[str, ...]] = []
    desc_index: Dict[Tuple[str, ...], int] = {}
    unique_strs: List[str] = []
    str_index: Dict[str, int] = {}

    for maxw, lines in entries:
        key = tuple(lines)
        if not (1 <= len(key) <= 4):
            raise ValueError(f"Invalid line count for RF message: {key!r}")
        if maxw == MAXW_HELP:
            if len(key) > MAX_FOOTER_LINES:
                raise ValueError(
                    f"Style=0 footer bar (0x0652CDE0 h=36 / 0x0652D050 h=24) supports at most "
                    f"{MAX_FOOTER_LINES} line, got {len(key)}: {key!r}"
                )
            hw = _halfwidth_units(key[0])
            if hw > MAX_FOOTER_HALFWIDTH:
                raise ValueError(
                    f"Footer line exceeds safe single-line width ({hw} > {MAX_FOOTER_HALFWIDTH}): {key[0]!r}"
                )
        if key not in desc_index:
            desc_index[key] = len(unique_descs)
            unique_descs.append(key)
        for line in key:
            if line not in str_index:
                str_index[line] = len(unique_strs)
                unique_strs.append(line)

    # Compute exact offsets: [headers][descs][strings]
    desc_base_off = RF_MSG_TABLE_HEADER_BYTES
    desc_offsets: List[int] = []
    cur = desc_base_off
    for lines in unique_descs:
        desc_offsets.append(cur)
        cur += (len(lines) + 1) * 16  # lines + 16 B NULL terminator

    str_base_off = _align4(cur)
    str_offsets: List[int] = []
    cur = str_base_off
    encoded_strs: List[bytes] = []
    for s in unique_strs:
        enc = (s + "\x00").encode("utf-16le")
        str_offsets.append(cur)
        encoded_strs.append(enc)
        cur = _align4(cur + len(enc))

    total_bytes = (cur + 15) & ~15
    if base_va + total_bytes > 0x00F00000:
        raise RuntimeError(
            f"RF message table [{base_va:#x}, {base_va + total_bytes:#x}) crosses 0x00F00000 language bank!"
        )

    buf = bytearray(total_bytes)

    # Write 111 `struct rf_msg_entry` headers
    for idx, (maxw, lines) in enumerate(entries):
        nlines = len(lines)
        meta = ((nlines & 0xFF) << 16) | (maxw & 0xFFFF)
        desc_va = base_va + desc_offsets[desc_index[tuple(lines)]]
        struct.pack_into("<IIQ", buf, idx * 16, meta, 0, desc_va)

    # Write NULL-terminated line descriptor arrays
    for d_idx, lines in enumerate(unique_descs):
        off = desc_offsets[d_idx]
        for li, line in enumerate(lines):
            str_va = base_va + str_offsets[str_index[line]]
            struct.pack_into("<QHHI", buf, off + li * 16, str_va, 100, 100, 0)
        # Trailing 16 bytes remain zero (NULL terminator)

    # Write deduplicated UTF-16LE strings
    for s_idx, enc in enumerate(encoded_strs):
        off = str_offsets[s_idx]
        buf[off : off + len(enc)] = enc

    return {
        "base_va": base_va,
        "size": len(buf),
        "blob": bytes(buf),
        "entry_count": RF_MSG_ENTRY_COUNT,
        "unique_descs": len(unique_descs),
        "unique_strings": len(unique_strs),
        "msg_ids": [hex(m) for m in RF_CUSTOM_MSG_IDS],
        "dimensions_4_3": {
            str(mode): f"{dims[0][i][0]}x{dims[0][i][1]}" for i, mode in enumerate(RF_MODES)
        },
        "glyph_audit": audit,
    }
