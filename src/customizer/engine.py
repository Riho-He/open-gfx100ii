"""Clean-room GFX100 II Modular Slot 2 RAM-Only Customizer Engine (v2.50 & v2.51).

Composes ANY non-empty subset of the 6 live modules (63 subsets x 2 firmware versions = 126 builds)
directly from user-supplied official Fujifilm `.DAT` firmware updaters with 0 B address conflict:
  1. `og-24p`         : Full-sensor 4:3 Open Gate 3840x2880 (23.98P / 24.00P / 25.00P / 29.97P)
  2. `oversampled-4k` : 8K 1x1 -> 4K (23.98..29.97P) hardware RZL2 oversampling
  3. `shutter-180`    : Reload-safe 180-deg shutter angle auto-follow (with 1/60 dial fix)
  4. `fast-waveform`  : 30 ms (up to 30 fps) all-scopes refresh (Waveform, White/RGB Parade, Vectorscope)
  5. `hdmi-4x3`       : Open Gate HDMI 4:3 centered monitoring (FHD & UHD pillarbox)
  6. `raw-a`          : RAW-A v1.0 uncompressed 12-bit Bayer RAW internal recording (OG + 4K)

Also tracks 3 reserved future what-if slots (`af-v7-serial`, `af-v7-triple`, `lut-3d`) in the
real-time Section-4 / Section-5 / SAFE_LOW_BSS byte-budget simulator (strictly blocked from build).
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..aarch64 import CAVE_END, enc_b, enc_bl, validate_cave_instructions
from ..bundle_r3 import (
    FW_CAVE_ADDR,
    OG_TRAMPOLINE_IC_SITE,
    OS4K_APPLY_RET_SITE,
    OS4K_CAVE_BASE,
    build_r3_video_quartet,
)
from ..fast_waveform.builder import (
    LAST_TICK_PAGE_ADDR,
    WAVE_FINGERPRINT_START,
    WAVE_SITE_ADDR,
    build_fast_waveform_tail,
)
from ..firmware_dat import FirmwareImage
from ..hdmi_monitor.builder import HDMI_LEAF_BASE, HDMI_SITE, assemble_hdmi_leaf
from ..opengate_24p import OG_SEC5_TERMINATOR, OG_SEC6_TERMINATOR, build_opengate_24p
from ..oversampled_4k import build_oversampled_4k
from ..raw_a.builder import (
    BSS_BASE,
    CAVE_BASE,
    LEAF_HELPER_BASE,
    LEAF_HELPER_END,
    LEAF_META_BASE,
    LEAF_META_END,
    RA10_BSS_INIT_BYTES,
    RA10_VERSION,
    RA5A_MAGIC,
    build_raw_a_leaf,
    compile_raw_a_recorder,
)
from ..shutter_180.builder import STATE_VA as SHUTTER_STATE_VA
from ..shutter_180.builder import build_shutter_180
from ..video_layout import video_layout

INSN_RET = 0xD65F03C0
INSN_IC_IALLUIS = 0xD508711F
FW_LEAF_RET_SITE = FW_CAVE_ADDR + 0x5C  # 0x016F5F5C
MIN_TRAMP_VA = 0x016F5400
MIN_TRAMP_IC_SITE = 0x016F5414

# Hard E3-verified byte budgets inside pure Slot 2 ffboot.bin
BUDGET_SEC4_RX_CAP = 3224       # 0x016F5368..0x016F6000
BUDGET_SEC4_DATA_CAP = 3112     # 0x01CABC70 (912) + 0x01D02CE0 (800) + 0x01DF5A80 (1,400)
BUDGET_SEC4_TOTAL_CAP = BUDGET_SEC4_RX_CAP + BUDGET_SEC4_DATA_CAP  # 6,336 B
BUDGET_SAFE_LOW_BSS_CAP = 2368  # 0x02D12680..0x02D12FC0 (leaves 64 B canary ..0x02D13000)

BUDGET_SEC5_CAVES: Dict[str, Dict[str, Any]] = {
    "V12C": {"label": "Page-0 RX Cave (RAW-A + HDMI)", "range": "0x02D13060..0x02D14000", "cap": 4000},
    "CAVE_A": {"label": "CAVE_A (AF 预留)", "range": "0x0355D330..0x0355E000", "cap": 3280},
    "CAVE_C": {"label": "CAVE_C (AF 预留)", "range": "0x0355CC70..0x0355D000", "cap": 912},
}

FEATURE_ALIASES: Dict[str, str] = {
    "og-24p": "og-24p",
    "opengate-24p": "og-24p",
    "oversampled-4k": "oversampled-4k",
    "os4k": "oversampled-4k",
    "shutter-180": "shutter-180",
    "fast-waveform": "fast-waveform",
    "hdmi-4x3": "hdmi-4x3",
    "hdmi": "hdmi-4x3",
    "raw-a": "raw-a",
    "raw-a-v1.0": "raw-a",
    "af-v7-serial": "af-v7-serial",
    "af-v7-triple": "af-v7-triple",
    "lut-3d": "lut-3d",
}

MODULE_CATALOG: Tuple[Dict[str, Any], ...] = (
    {
        "id": "og-24p",
        "name": "Open Gate 4:3",
        "category": "video",
        "buildable": True,
        "evidence": "四帧率 v2.50 实机通过（v2.51 双版本离线验真）",
        "summary": "满幅 4:3 3840×2880（23.98P / 24P / 25P / 29.97P，借用 35mm 4.8K 3:2，ProRes / H.265 + 防抖 + F-Log2 / PDAF / 机内回放）",
        "sec4_rx_bytes": 2184,  # 136 B pre-cave + [0x016F5400, 0x016F5C00), including terminators
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "needs_eterna": True,
        "color": "#D89B3C",
    },
    {
        "id": "oversampled-4k",
        "name": "8K 超采 4K",
        "category": "video",
        "buildable": True,
        "evidence": "实机已验 (v2.50 / v2.51)",
        "summary": "7680×4320 1×1 → 硬件 2× 超采 4K（23.98–29.97P，借用 Premista 5.4K，H.265 / ProRes）",
        "sec4_rx_bytes": 312,  # chained leaf, including table terminator and alignment
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "needs_eterna": False,
        "color": "#5B9BD5",
    },
    {
        "id": "shutter-180",
        "name": "180° 快门跟随",
        "category": "video",
        "buildable": True,
        "evidence": "实机已验 (v2.50 / v2.51)",
        "summary": "视频 S/M 档切帧率自动跟 180° 快门（含 1/60 手动调速修复，进出菜单不弹回）",
        "sec4_rx_bytes": 16,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "needs_eterna": False,
        "color": "#74B49B",
    },
    {
        "id": "fast-waveform",
        "name": "30 帧全示波器提速",
        "category": "video",
        "buildable": True,
        "evidence": "波形实机已验 · Parade/矢量仪 E2 已验 (v2.50 / v2.51)",
        "summary": "同时加速白色波形图、白色 Parade、RGB Parade 与矢量示波器（200 ms → 30 ms，最高 30 帧；OFF 保持原厂旁路）",
        "sec4_rx_bytes": 160,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "needs_eterna": False,
        "color": "#A78BFA",
    },
    {
        "id": "hdmi-4x3",
        "name": "Open Gate HDMI 4:3 居中监看",
        "category": "video",
        "buildable": True,
        "evidence": "已就绪 (v2.50 / v2.51)",
        "summary": "Open Gate 23.98/24/25/29.97P 外接普通 HDMI 监看保持 4:3 等比例居中、左右等宽黑边（FHD/UHD）",
        "sec4_rx_bytes": 328,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "needs_eterna": False,
        "color": "#34D399",
    },
    {
        "id": "raw-a",
        "name": "RAW-A v1.0 无压缩内录",
        "category": "raw",
        "buildable": True,
        "evidence": "已测通过 · 日常可用",
        "summary": "机内 12-bit 无压缩 Bayer RAW12（Open Gate 23.98/24/25P + 4K 23.98–29.97P；Open Gate 29.97P 自动保护跳过以防丢帧，仅录 .MOV；纯拍 ProRes 请勿勾选）",
        "sec4_rx_bytes": 460,     # 368 B LZSS helper + 92 B boot_meta
        "sec4_data_bytes": 2988,  # lzss_2bit_opt across 3 Section-4 tails (4 B aligned)
        "sec5_caves": {"V12C": 3560},
        "bss_bytes": 1920,
        "compact_bss_bytes": 960,
        "needs_eterna": False,
        "color": "#E06D53",
    },
    # --- Reserved Future What-If Slots (Simulation Only; Blocked from Build) ---
    {
        "id": "af-v7-serial",
        "name": "自动对焦增强 · 极简核心",
        "category": "reserved",
        "buildable": False,
        "evidence": "研究中 · 预留插槽",
        "summary": "人物保持与抗干扰追焦研究方向（44 B 状态，未来可装入 SAFE_LOW_BSS 余量）",
        "sec4_rx_bytes": 180,
        "sec4_data_bytes": 950,
        "sec5_caves": {"CAVE_A": 1228},
        "bss_bytes": 44,
        "needs_eterna": False,
        "color": "#4BA3C3",
    },
    {
        "id": "af-v7-triple",
        "name": "自动对焦增强 · 三缓冲核心",
        "category": "reserved",
        "buildable": False,
        "evidence": "研究中 · 预留插槽",
        "summary": "无锁三缓冲架构研究方向（1,068 B 状态，未来与 RAW 并包需探索更大空间或二级引导）",
        "sec4_rx_bytes": 200,
        "sec4_data_bytes": 1250,
        "sec5_caves": {"CAVE_A": 712, "CAVE_C": 912},
        "bss_bytes": 1068,
        "needs_eterna": False,
        "color": "#38BDF8",
    },
    {
        "id": "lut-3d",
        "name": "硬件 3D LUT",
        "category": "reserved",
        "buildable": False,
        "evidence": "研究中 · 预留插槽",
        "summary": "17³ 硬件 3D LUT 研究方向，待补齐 Slot 2 预加载与独占缓冲路径",
        "sec4_rx_bytes": 64,
        "sec4_data_bytes": 256,
        "sec5_caves": {"V12C": 256},
        "bss_bytes": 0,
        "needs_eterna": False,
        "color": "#C084FC",
    },
)

MODULE_BY_ID: Dict[str, Dict[str, Any]] = {m["id"]: m for m in MODULE_CATALOG}
LIVE_MODULE_IDS: Tuple[str, ...] = tuple(m["id"] for m in MODULE_CATALOG if m["buildable"])
RESERVED_MODULE_IDS: Tuple[str, ...] = tuple(m["id"] for m in MODULE_CATALOG if not m["buildable"])

PRESETS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "full",
        "name": "六合一全能套装（推荐）",
        "features": ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a"],
    },
    {
        "id": "r3",
        "name": "经典 R3 四合一（不含 RAW）",
        "features": ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform"],
    },
    {
        "id": "r3-hdmi",
        "name": "日常纯 ProRes 五合一（R3 + HDMI 4:3，不含 RAW）",
        "features": ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3"],
    },
    {
        "id": "og-raw",
        "name": "Open Gate + 快门 + HDMI + RAW",
        "features": ["og-24p", "shutter-180", "hdmi-4x3", "raw-a"],
    },
    {
        "id": "4k-raw",
        "name": "轻量 4K RAW + 180° 快门（免 ETERNA）",
        "features": ["shutter-180", "raw-a"],
    },
)


def normalize_features(features: Sequence[str]) -> List[str]:
    """Canonicalize aliases, deduplicate, and return in catalog order."""
    seen: List[str] = []
    for raw in features:
        key = raw.strip().lower()
        if not key:
            continue
        if key not in FEATURE_ALIASES:
            raise ValueError(f"Unknown feature '{raw}'. Valid: {', '.join(MODULE_BY_ID)}")
        canon = FEATURE_ALIASES[key]
        if canon not in seen:
            seen.append(canon)
    order = {m["id"]: i for i, m in enumerate(MODULE_CATALOG)}
    return sorted(seen, key=lambda x: order[x])


def compute_budget(features: Sequence[str], *, compact_raw_bss: bool = False) -> Dict[str, Any]:
    """Compute exact Section-4, Section-5, and SAFE_LOW_BSS byte budgets for any module subset."""
    canon = normalize_features(features)
    sel_set = set(canon)
    live_sel = [f for f in canon if MODULE_BY_ID[f]["buildable"]]
    reserved_sel = [f for f in canon if not MODULE_BY_ID[f]["buildable"]]

    sec4_rx = 0
    sec4_data = 0
    bss = 0
    sec5_used: Dict[str, int] = {k: 0 for k in BUDGET_SEC5_CAVES}
    breakdown: List[Dict[str, Any]] = []

    has_og = "og-24p" in sel_set
    has_os4k = "oversampled-4k" in sel_set
    has_hdmi = "hdmi-4x3" in sel_set
    has_raw = "raw-a" in sel_set
    has_any_sec5 = bool(sel_set - {"shutter-180"})

    # Minimal 48 B Section-5 wrapper when neither og-24p nor oversampled-4k owns 0x016F5400
    if has_any_sec5 and not has_og and not has_os4k:
        sec4_rx += 48
        breakdown.append(
            {
                "id": "_boot_tramp",
                "name": "最小 Section-5 引导跳板",
                "sec4_rx": 48,
                "sec4_data": 0,
                "bss": 0,
                "color": "#64748B",
            }
        )

    for fid in canon:
        m = MODULE_BY_ID[fid]
        rx_b = m["sec4_rx_bytes"]
        dat_b = m["sec4_data_bytes"]
        s5 = dict(m["sec5_caves"])
        if fid == "oversampled-4k" and not has_og:
            rx_b = 356  # standalone oversampled-4k
        elif fid == "hdmi-4x3" and has_raw:
            # Co-packed inside RAW-A's LZSS stream: +28 B table/hook delta, +116 B LZSS, +168 B V12C
            rx_b = 28
            dat_b = 116
            s5 = {"V12C": 168}
        bss_b = m.get("compact_bss_bytes", m["bss_bytes"]) if (compact_raw_bss and fid == "raw-a") else m["bss_bytes"]

        sec4_rx += rx_b
        sec4_data += dat_b
        bss += bss_b
        for ck, cv in s5.items():
            sec5_used[ck] = sec5_used.get(ck, 0) + cv
        breakdown.append(
            {
                "id": fid,
                "name": m["name"],
                "buildable": m["buildable"],
                "sec4_rx": rx_b,
                "sec4_data": dat_b,
                "bss": bss_b,
                "sec5_caves": s5,
                "color": m["color"],
            }
        )

    sec4_total = sec4_rx + sec4_data
    spill_to_rx = max(0, sec4_data - BUDGET_SEC4_DATA_CAP)
    sec4_rx_over = sec4_rx > BUDGET_SEC4_RX_CAP
    sec4_over = sec4_rx_over or (sec4_total > BUDGET_SEC4_TOTAL_CAP)
    bss_over = bss > BUDGET_SAFE_LOW_BSS_CAP
    sec5_over = {k: sec5_used[k] > BUDGET_SEC5_CAVES[k]["cap"] for k in BUDGET_SEC5_CAVES}
    fits_ffboot = (not sec4_over) and (not bss_over) and (not any(sec5_over.values()))

    notes: List[str] = []
    if not canon:
        notes.append("请至少勾选 1 个模块。")
    if has_hdmi and not has_og:
        notes.append("提示：Open Gate HDMI 4:3 居中监看仅在 Open Gate 23.98/24/25/29.97P 档位下生效，建议同时勾选 Open Gate 4:3。")
    if reserved_sel:
        notes.append(f"包含未来研究预留插槽（{', '.join(reserved_sel)}）：仅做空间预算推演，无法直接打包。")
    if spill_to_rx > 0 and not sec4_over:
        notes.append(f"只读压缩数据自动借用 Section-4 空闲 RX 尾部 {spill_to_rx} B，仍在单文件总限额内。")
    if sec4_over:
        over_b = max(sec4_rx - BUDGET_SEC4_RX_CAP, sec4_total - BUDGET_SEC4_TOTAL_CAP)
        notes.append(f"Section-4 暂存池超出 {over_b} B：需取消部分模块，或等待未来二级引导方案。")
    if bss_over:
        notes.append(
            f"SAFE_LOW_BSS 超出 {bss - BUDGET_SAFE_LOW_BSS_CAP} B"
            + ("（启用紧凑日志选项后仍不足）。" if compact_raw_bss else "（可试算紧凑 RAW 日志或取消冲突模块）。")
        )
    for k, is_ov in sec5_over.items():
        if is_ov:
            notes.append(f"Section-5 {BUDGET_SEC5_CAVES[k]['label']} 超出 {sec5_used[k] - BUDGET_SEC5_CAVES[k]['cap']} B。")

    needs_eterna = any(MODULE_BY_ID[f]["needs_eterna"] for f in live_sel)

    return {
        "selected": canon,
        "live_selected": live_sel,
        "reserved_selected": reserved_sel,
        "compact_raw_bss": compact_raw_bss,
        "needs_eterna": needs_eterna,
        "fits_ffboot": fits_ffboot,
        "can_build_now": bool(live_sel) and (not reserved_sel) and fits_ffboot,
        "sec4_rx": {"used": sec4_rx, "cap": BUDGET_SEC4_RX_CAP, "free": BUDGET_SEC4_RX_CAP - sec4_rx},
        "sec4_data": {
            "used": sec4_data,
            "cap": BUDGET_SEC4_DATA_CAP,
            "free": BUDGET_SEC4_DATA_CAP - sec4_data,
            "spill_to_rx": spill_to_rx,
        },
        "sec4_total": {"used": sec4_total, "cap": BUDGET_SEC4_TOTAL_CAP, "free": BUDGET_SEC4_TOTAL_CAP - sec4_total},
        "bss": {"used": bss, "cap": BUDGET_SAFE_LOW_BSS_CAP, "free": BUDGET_SAFE_LOW_BSS_CAP - bss, "canary": 64},
        "sec5_caves": {
            k: {
                "label": BUDGET_SEC5_CAVES[k]["label"],
                "range": BUDGET_SEC5_CAVES[k]["range"],
                "used": sec5_used[k],
                "cap": BUDGET_SEC5_CAVES[k]["cap"],
                "free": BUDGET_SEC5_CAVES[k]["cap"] - sec5_used[k],
            }
            for k in BUDGET_SEC5_CAVES
        },
        "breakdown": breakdown,
        "notes": notes,
    }


def _build_minimal_sec5_trampoline(gfx: FirmwareImage, version: str) -> Dict[int, Tuple[int, int]]:
    """Build minimal 48-byte Section-5 boot wrapper at `0x016F5400` when neither og-24p nor os4k is selected."""
    layout = video_layout(gfx, version)
    if gfx.read(MIN_TRAMP_VA, 48) != bytes(48):
        raise ValueError(f"Minimal trampoline range {MIN_TRAMP_VA:#x}+48 non-zero in v{version}")
    boot_old = enc_bl(layout.sec5_hook_addr, layout.sec5_loader_target)
    if gfx.unpack("<I", layout.sec5_hook_addr)[0] != boot_old:
        raise ValueError(f"Unexpected Section-5 boot call @ {layout.sec5_hook_addr:#x}")

    insns = [
        0xA9BE7BFD,                                             # stp x29, x30, [sp, #-0x20]!
        0xF9000BF3,                                             # str x19, [sp, #0x10]
        enc_bl(MIN_TRAMP_VA + 0x08, layout.sec5_loader_target), # bl load_section5
        0x2A0003F3,                                             # mov w19, w0
        0x35000080,                                             # cbnz w0, +0x10
        INSN_IC_IALLUIS,                                        # slot +0x14 (rewritten to bl leaf[0])
        0xD5033B9F,                                             # dsb ish
        0xD5033FDF,                                             # isb
        0x2A1303E0,                                             # mov w0, w19
        0xF9400BF3,                                             # ldr x19, [sp, #0x10]
        0xA8C27BFD,                                             # ldp x29, x30, [sp], #0x20
        INSN_RET,                                               # ret
    ]
    blob = struct.pack(f"<{len(insns)}I", *insns)
    errs = validate_cave_instructions(MIN_TRAMP_VA, blob, require_no_fp=True)
    if errs:
        raise ValueError(f"Minimal trampoline audit failed: {errs}")
    out: Dict[int, Tuple[int, int]] = {
        layout.sec5_hook_addr: (boot_old, enc_bl(layout.sec5_hook_addr, MIN_TRAMP_VA))
    }
    for i, w in enumerate(insns):
        out[MIN_TRAMP_VA + i * 4] = (0, w)
    return out


def _scan_free_rx_gaps(gfx: FirmwareImage, merged: Dict[int, Tuple[int, int]]) -> List[Tuple[int, int]]:
    """Find verified all-zero 4-byte-aligned unused gaps inside Section-4 RX cave (excluding RAW-A reserved zones)."""
    gaps: List[Tuple[int, int]] = []
    cur: Optional[int] = None
    for a in range(0x016F5368, CAVE_END, 4):
        reserved = (LEAF_HELPER_BASE <= a < LEAF_HELPER_END) or (LEAF_META_BASE <= a < LEAF_META_END)
        free = (not reserved) and (a not in merged) and (gfx.unpack("<I", a)[0] == 0)
        if free and cur is None:
            cur = a
        elif not free and cur is not None:
            if a - cur >= 8:
                gaps.append((cur, a))
            cur = None
    if cur is not None and CAVE_END - cur >= 8:
        gaps.append((cur, CAVE_END))
    # Prefer larger contiguous gaps first to minimize chunk count
    gaps.sort(key=lambda r: -(r[1] - r[0]))
    return gaps


def compose_custom_manifest(
    gfx: FirmwareImage,
    et: Optional[FirmwareImage],
    version: str,
    features: Sequence[str],
    *,
    cached_raw: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compose a verified zero-conflict Section-4 `.ram_patches.json` manifest for ANY of the 63 live subsets."""
    budget = compute_budget(features)
    if not budget["can_build_now"]:
        raise ValueError(f"Selection cannot be built: {budget['notes']}")

    sel = set(budget["live_selected"])
    layout = video_layout(gfx, version)
    merged: Dict[int, Tuple[int, int]] = {}
    expected_sec5_writes: Dict[int, int] = {}
    fw_check_base: Optional[int] = None
    fw_check_words: Optional[List[int]] = None
    hdmi_check_base: Optional[int] = None
    hdmi_check_words: Optional[List[int]] = None
    raw_leaf_info: Optional[Dict[str, Any]] = None

    def add_words(src_map: Dict[int, Tuple[int, int]], label: str) -> None:
        for a, pair in src_map.items():
            if a in merged:
                raise ValueError(f"Section-4 address collision at {a:#x} while adding {label}")
            if gfx.unpack("<I", a)[0] != pair[0]:
                raise ValueError(f"Stock mismatch at {a:#x} ({label})")
            merged[a] = pair

    def to_map(words_list: List[dict]) -> Dict[int, Tuple[int, int]]:
        return {int(w["address"]): (int(w["old"]), int(w["new"])) for w in words_list}

    # 1. Pure Section-4 layer: shutter-180 (189 words, strictly orthogonal)
    if "shutter-180" in sel:
        sh_words, _ = build_shutter_180(gfx, version=version)
        add_words(to_map(sh_words), "shutter-180")

    has_og = "og-24p" in sel
    has_os4k = "oversampled-4k" in sel
    has_fw = "fast-waveform" in sel
    has_hdmi = "hdmi-4x3" in sel
    has_raw = "raw-a" in sel
    has_any_sec5 = has_og or has_os4k or has_fw or has_hdmi or has_raw

    if not has_any_sec5:
        out_words = [{"address": a, "old": merged[a][0], "new": merged[a][1]} for a in sorted(merged)]
        return {
            "version": version,
            "features": list(budget["live_selected"]),
            "budget": budget,
            "boot_site": None,
            "original_target": None,
            "words": out_words,
            "merged_words": merged,
            "expected_sec5_writes": expected_sec5_writes,
            "fw_check_base": None,
            "fw_check_words": None,
            "hdmi_check_base": None,
            "hdmi_check_words": None,
            "raw_leaf": None,
            "leaf_chain": [],
        }

    leaf_chain: List[Dict[str, Any]] = []
    base_chain_slot: int

    # 2. Section-5 trampoline base at 0x016F5400
    if has_og:
        if et is None:
            raise ValueError("`og-24p` requires official GFX ETERNA 55 `.DAT` firmware.")
        og_words, og_sec5, _ = build_opengate_24p(gfx, et, version=version)
        add_words(to_map(og_words), "og-24p")
        for addr, val, _desc in og_sec5:
            expected_sec5_writes[addr] = val
        base_chain_slot = OG_TRAMPOLINE_IC_SITE  # 0x016F5434

        if has_os4k:
            # Reuse verified R3 chained oversampled-4k layout verbatim
            r3_words, r3_sec5, _ = build_r3_video_quartet(gfx, et, version=version, wave_ms=30)
            r3_map = to_map(r3_words)
            os4k_extra: Dict[int, Tuple[int, int]] = {}
            for a, pair in r3_map.items():
                if (OS4K_CAVE_BASE <= a < 0x016F5D38) or a == layout.asp_hook_addr or (a >= 0x01700000 and a not in merged):
                    os4k_extra[a] = pair
            os4k_extra[OS4K_APPLY_RET_SITE] = (0, INSN_RET)
            add_words(os4k_extra, "oversampled-4k(chained)")
            # Apply R3's 2 AF-box chain branches in og-24p pre-cave
            merged[0x016F5394] = r3_map[0x016F5394]
            merged[0x016F53C4] = r3_map[0x016F53C4]
            for addr, val, _desc in r3_sec5:
                if addr != WAVE_SITE_ADDR:
                    expected_sec5_writes[addr] = val
            leaf_chain.append({"name": "oversampled-4k", "entry": OS4K_CAVE_BASE, "exit_ret": OS4K_APPLY_RET_SITE})

    elif has_os4k:
        os4k_words, os4k_sec5, _ = build_oversampled_4k(gfx, version=version)
        add_words(to_map(os4k_words), "oversampled-4k(standalone)")
        for addr, val, _desc in os4k_sec5:
            expected_sec5_writes[addr] = val
        base_chain_slot = OG_TRAMPOLINE_IC_SITE  # 0x016F5434
    else:
        add_words(_build_minimal_sec5_trampoline(gfx, version), "minimal_sec5_trampoline")
        base_chain_slot = MIN_TRAMP_IC_SITE  # 0x016F5414

    # 3. Optional standalone HDMI 4:3 leaf (when HDMI is selected WITHOUT RAW-A)
    if has_hdmi and not has_raw:
        hdmi_blob, hdmi_branch, hdmi_next_va, _select_va = assemble_hdmi_leaf(
            gfx, cave_addr=HDMI_LEAF_BASE, next_target=None
        )
        hdmi_words: Dict[int, Tuple[int, int]] = {}
        for i, (w,) in enumerate(struct.iter_unpack("<I", hdmi_blob)):
            if w != 0:
                hdmi_words[HDMI_LEAF_BASE + i * 4] = (0, w)
        add_words(hdmi_words, "hdmi-4x3")
        expected_sec5_writes[HDMI_SITE] = hdmi_branch
        hdmi_check_base = HDMI_SITE
        hdmi_check_words = list(struct.unpack("<8I", gfx.read(HDMI_SITE, 32)))
        leaf_chain.append({"name": "hdmi-4x3", "entry": HDMI_LEAF_BASE, "exit_ret": hdmi_next_va})

    # 4. Optional Fast Waveform leaf (0x016F5F00..0x016F5FA0)
    if has_fw:
        fw_words_list, fw_meta = build_fast_waveform_tail(gfx, version=version, wave_ms=30)
        fw_map = to_map(fw_words_list)
        if fw_map.get(FW_LEAF_RET_SITE) != (0, INSN_RET):
            raise RuntimeError(f"Unexpected fast-waveform return slot @ {FW_LEAF_RET_SITE:#x}")
        add_words(fw_map, "fast-waveform")
        expected_sec5_writes[WAVE_SITE_ADDR] = int(fw_meta["sec5_branch_word"], 16)
        fw_check_base = WAVE_FINGERPRINT_START
        fw_check_words = list(struct.unpack("<8I", gfx.read(fw_check_base, 32)))
        leaf_chain.append({"name": "fast-waveform", "entry": FW_CAVE_ADDR, "exit_ret": FW_LEAF_RET_SITE})

    # 5. Optional RAW-A v1.0 leaf (co-packs HDMI 4:3 runtime inside LZSS when both are selected!)
    if has_raw:
        raw_leaf_info = build_raw_a_leaf(
            gfx,
            version=version,
            with_hdmi=has_hdmi,
            cached_compiled=cached_raw,
        )
        add_words(raw_leaf_info["words"], "raw-a+hdmi" if has_hdmi else "raw-a")
        leaf_chain.append({"name": "raw-a+hdmi" if has_hdmi else "raw-a", "entry": raw_leaf_info["entry"], "exit_ret": None})

    # Null headers are stock zero words, absent from the patch manifest.
    # Reject an otherwise "free" allocation over a table terminator.
    if has_og:
        terminators = [OG_SEC5_TERMINATOR, OG_SEC6_TERMINATOR]
        if has_os4k:
            terminators.append(0x016F5C84)
        for address in terminators:
            if address in merged or address + 4 in merged:
                raise ValueError(f"Section-4 terminator collision at {address:#x}")

    # 6. Wire deterministic boot leaf chain: base_chain_slot -> leaf[0] -> leaf[1] -> ...
    if leaf_chain:
        if merged.get(base_chain_slot) != (0, INSN_IC_IALLUIS):
            raise RuntimeError(f"Expected ic ialluis at chain slot {base_chain_slot:#x}")
        merged[base_chain_slot] = (0, enc_bl(base_chain_slot, leaf_chain[0]["entry"]))
        for i in range(len(leaf_chain) - 1):
            cur_ret = leaf_chain[i]["exit_ret"]
            nxt_entry = leaf_chain[i + 1]["entry"]
            if cur_ret is None or merged.get(cur_ret) != (0, INSN_RET):
                raise RuntimeError(f"Expected ret at leaf exit {cur_ret}")
            merged[cur_ret] = (0, enc_b(cur_ret, nxt_entry))

    # Guard against any Section-5 hook or cave/BSS collision
    if raw_leaf_info is not None:
        cave_end_used = CAVE_BASE + raw_leaf_info["cave_cap"]
        for dst in expected_sec5_writes:
            if dst in raw_leaf_info["old_hooks"]:
                raise ValueError(f"Section-5 hook collision @ {dst:#x}")
            if CAVE_BASE <= dst < cave_end_used or BSS_BASE <= dst < BSS_BASE + RA10_BSS_INIT_BYTES:
                raise ValueError(f"Section-5 cave/BSS collision @ {dst:#x}")

    out_words = [{"address": a, "old": merged[a][0], "new": merged[a][1]} for a in sorted(merged)]
    manifest_bytes = (json.dumps({"words": out_words}, indent=2) + "\n").encode("utf-8")
    return {
        "version": version,
        "fw_ver_num": 250 if version == "2.50" else 251,
        "features": list(budget["live_selected"]),
        "budget": budget,
        "boot_site": layout.sec5_hook_addr,
        "original_target": layout.sec5_loader_target,
        "words": out_words,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "merged_words": merged,
        "expected_sec5_writes": expected_sec5_writes,
        "fw_check_base": fw_check_base,
        "fw_check_words": fw_check_words,
        "hdmi_check_base": hdmi_check_base,
        "hdmi_check_words": hdmi_check_words,
        "raw_leaf": raw_leaf_info,
        "leaf_chain": [x["name"] for x in leaf_chain],
    }


def verify_custom_in_unicorn(composed: Dict[str, Any]) -> Dict[str, Any]:
    """Emulate the exact composed Section-5 boot chain in Unicorn (optional when `unicorn` is installed)."""
    import unicorn as uc
    from unicorn import arm64_const as reg

    if composed["boot_site"] is None:
        return {"ok": True, "mode": "pure_sec4_only", "features": composed["features"]}

    boot_site: int = composed["boot_site"]
    orig_target: int = composed["original_target"]
    merged: Dict[int, Tuple[int, int]] = composed["merged_words"]
    exp_s5: Dict[int, int] = composed["expected_sec5_writes"]
    fw_base: Optional[int] = composed["fw_check_base"]
    fw_words: Optional[List[int]] = composed["fw_check_words"]
    hdmi_base: Optional[int] = composed["hdmi_check_base"]
    hdmi_words: Optional[List[int]] = composed["hdmi_check_words"]
    raw_leaf: Optional[Dict[str, Any]] = composed["raw_leaf"]
    fw_ver_num: int = composed["fw_ver_num"]

    def run_case(
        mode: str,
        *,
        decompress_rc: int = 0,
        dirty_cave: bool = False,
        bad_hook_site: Optional[int] = None,
    ) -> Dict[str, Any]:
        mu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        mapped: set[int] = set()

        def ensure(addr: int, size: int) -> None:
            p0 = addr & ~0xFFF
            p1 = (addr + size + 0xFFF) & ~0xFFF
            for p in range(p0, p1, 0x1000):
                if p not in mapped:
                    mu.mem_map(p, 0x1000)
                    mapped.add(p)

        ensure(boot_site, 0x2000)
        ensure(orig_target, 0x2000)
        ensure(0x016F5000, 0x2000)
        ensure(0x01CAB000, 0x2000)
        ensure(0x01D02000, 0x2000)
        ensure(0x01DF5000, 0x2000)
        ensure(BSS_BASE, 0x2000)
        ensure(CAVE_BASE, 0x2000)
        ensure(0x07000000, 0x10000)

        for a in exp_s5:
            ensure(a, 0x200)
        if fw_base is not None:
            ensure(fw_base, 0x100)
        if hdmi_base is not None:
            ensure(hdmi_base, 0x100)
        if raw_leaf is not None:
            for a in raw_leaf["old_hooks"]:
                ensure(a, 0x100)
            for src, nw in raw_leaf["chunk_table"]:
                ensure(src, nw * 4 + 0x100)

        for a, (_o, n) in merged.items():
            ensure(a, 16)
            mu.mem_write(a, struct.pack("<I", n))

        # Sentinel in shutter-180 state word (must survive untouched)
        sentinel = 0x5A180E55
        mu.mem_write(SHUTTER_STATE_VA, struct.pack("<I", sentinel))

        # Populate Section-5 stock anchors
        if fw_base is not None and fw_words is not None:
            mu.mem_write(fw_base, struct.pack(f"<{len(fw_words)}I", *fw_words))
        if hdmi_base is not None and hdmi_words is not None:
            mu.mem_write(hdmi_base, struct.pack(f"<{len(hdmi_words)}I", *hdmi_words))
        if raw_leaf is not None:
            for pc, ow in raw_leaf["old_hooks"].items():
                mu.mem_write(pc, struct.pack("<I", ow ^ 1 if pc == bad_hook_site else ow))
            if dirty_cave:
                mu.mem_write(CAVE_BASE + 0x120, struct.pack("<I", 0xDEADBEEF))

        mu.mem_write(orig_target, struct.pack("<I", INSN_RET))

        def on_stock(uc_inst: uc.Uc, _addr: int, _sz: int, _ud: Any) -> None:
            uc_inst.reg_write(reg.UC_ARM64_REG_X0, decompress_rc & 0xFFFFFFFF)

        mu.hook_add(uc.UC_HOOK_CODE, on_stock, begin=orig_target, end=orig_target + 3)

        sec5_writes: Dict[int, int] = {}

        def on_write(_uc: uc.Uc, _access: int, addr: int, size: int, val: int, _ud: Any) -> None:
            if addr in exp_s5 or (raw_leaf is not None and addr in raw_leaf["old_hooks"]):
                if size == 4:
                    sec5_writes[addr] = val & 0xFFFFFFFF

        mu.hook_add(uc.UC_HOOK_MEM_WRITE, on_write)

        sp_init = 0x07008000
        mu.reg_write(reg.UC_ARM64_REG_SP, sp_init)
        mu.reg_write(reg.UC_ARM64_REG_X19, 0x19191919)
        mu.reg_write(reg.UC_ARM64_REG_X29, 0x29292929)
        mu.reg_write(reg.UC_ARM64_REG_X30, boot_site + 4)

        mu.emu_start(boot_site, boot_site + 4, count=300000)

        w0 = mu.reg_read(reg.UC_ARM64_REG_X0) & 0xFFFFFFFF
        assert w0 == (decompress_rc & 0xFFFFFFFF), f"{mode}: rc mismatch {w0:#x}"
        assert mu.reg_read(reg.UC_ARM64_REG_SP) == sp_init, f"{mode}: SP clobbered"
        assert mu.reg_read(reg.UC_ARM64_REG_X19) == 0x19191919, f"{mode}: X19 clobbered"
        assert mu.reg_read(reg.UC_ARM64_REG_X29) == 0x29292929, f"{mode}: X29 clobbered"
        assert struct.unpack("<I", bytes(mu.mem_read(SHUTTER_STATE_VA, 4)))[0] == sentinel, f"{mode}: shutter state clobbered"

        if decompress_rc != 0:
            # All guarded leaf installers (fast-waveform, hdmi-4x3, raw-a) MUST skip on decompress_rc != 0
            if fw_base is not None and fw_words is not None:
                assert list(struct.unpack("<8I", bytes(mu.mem_read(fw_base, 32)))) == fw_words, (
                    f"{mode}: fast-waveform wrote on decompress fail"
                )
            if hdmi_base is not None and hdmi_words is not None:
                assert struct.unpack("<I", bytes(mu.mem_read(hdmi_base, 4)))[0] == hdmi_words[0], (
                    f"{mode}: hdmi-4x3 wrote on decompress fail"
                )
            if raw_leaf is not None:
                for pc, ow in raw_leaf["old_hooks"].items():
                    assert struct.unpack("<I", bytes(mu.mem_read(pc, 4)))[0] == ow, (
                        f"{mode}: raw-a/hdmi hook {pc:#x} modified on decompress fail"
                    )
                assert bytes(mu.mem_read(CAVE_BASE, raw_leaf["cave_cap"])) == bytes(raw_leaf["cave_cap"]), (
                    f"{mode}: cave modified on decompress fail"
                )
                assert bytes(mu.mem_read(BSS_BASE, RA10_BSS_INIT_BYTES)) == bytes(RA10_BSS_INIT_BYTES), (
                    f"{mode}: BSS modified on decompress fail"
                )
            return {"mode": mode, "ok": True}

        for a, want in exp_s5.items():
            got = struct.unpack("<I", bytes(mu.mem_read(a, 4)))[0]
            assert got == want, f"{mode}: sec5 @ {a:#x} got {got:#x} want {want:#x}"

        if fw_base is not None and WAVE_SITE_ADDR in exp_s5:
            for raw_ms in (0, 1, 29, 30, 31, 200, 0xFFFF):
                mu.reg_write(reg.UC_ARM64_REG_X0, 0xDEADBEEF12345678)
                mu.reg_write(reg.UC_ARM64_REG_X1, raw_ms)
                mu.emu_start(WAVE_SITE_ADDR, WAVE_SITE_ADDR + 4, count=16)
                assert mu.reg_read(reg.UC_ARM64_REG_PC) == WAVE_SITE_ADDR + 4, f"{mode}: wave return PC mismatch"
                assert mu.reg_read(reg.UC_ARM64_REG_X0) == LAST_TICK_PAGE_ADDR, f"{mode}: wave ADRP x0 mismatch"
                assert mu.reg_read(reg.UC_ARM64_REG_X1) == min(raw_ms, 30), f"{mode}: wave clamp mismatch"

        if raw_leaf is not None:
            if dirty_cave or bad_hook_site is not None:
                for pc, ow in raw_leaf["old_hooks"].items():
                    want = ow ^ 1 if pc == bad_hook_site else ow
                    got = struct.unpack("<I", bytes(mu.mem_read(pc, 4)))[0]
                    assert got == want, f"{mode}: hook {pc:#x} modified during reject"
            else:
                blob = raw_leaf["blob"]
                got_blob = bytes(mu.mem_read(CAVE_BASE, len(blob)))
                assert got_blob == blob, f"{mode}: decompressed Section-5 blob mismatch"
                if raw_leaf["with_hdmi"]:
                    tail_zeros = bytes(mu.mem_read(CAVE_BASE + len(blob), 20))
                    assert tail_zeros == bytes(20), f"{mode}: HDMI windows[1] trailing 20 zero bytes corrupted"
                for pc, nw in raw_leaf["new_hooks"].items():
                    got = struct.unpack("<I", bytes(mu.mem_read(pc, 4)))[0]
                    assert got == nw, f"{mode}: RAW/HDMI hook {pc:#x} mismatch"
                hdr = struct.unpack("<3I", bytes(mu.mem_read(BSS_BASE, 12)))
                assert hdr == (RA5A_MAGIC, RA10_VERSION, fw_ver_num), f"{mode}: BSS header {hdr}"
        return {"mode": mode, "ok": True}

    cases = [
        run_case("install"),
        run_case("decompressor_fail", decompress_rc=0xFFFFFFFF),
    ]
    if raw_leaf is not None:
        cases.append(run_case("occupied_cave", dirty_cave=True))
        for pc in raw_leaf["old_hooks"]:
            cases.append(run_case(f"bad_hook_{pc:#x}", bad_hook_site=pc))
    return {"ok": True, "cases": len(cases), "leaf_chain": composed["leaf_chain"]}
