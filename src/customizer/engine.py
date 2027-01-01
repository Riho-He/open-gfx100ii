"""Clean-room GFX100 II Modular Slot 2 RAM-Only Customizer Engine (v2.50 & v2.51).

Composes verified subsets of the 9 live modules directly from user-supplied official Fujifilm
`.DAT` firmware updaters with 0 B address conflict:
  1. `og-24p`         : Full-sensor 4:3 Open Gate 3840x2880 (23.98P / 24.00P / 25.00P / 29.97P)
  2. `oversampled-4k` : 8K 1x1 -> 4K (23.98..29.97P) hardware RZL2 oversampling
  3. `shutter-180`    : Reload-safe 180-deg shutter angle auto-follow (with 1/60 dial fix)
  4. `fast-waveform`  : 30 ms (up to 30 fps) all-scopes refresh (Waveform, White/RGB Parade, Vectorscope)
  5. `hdmi-4x3`       : Open Gate HDMI 4:3 centered monitoring (FHD & UHD pillarbox)
  6. `raw-a`          : RAW-A v1.0 uncompressed 12-bit Bayer RAW internal recording (OG + 4K)
  7. `native-menu`    : Plan B native menu & RAM-only switches (RAW-A, 180° Shutter, F-Log2 Sharpness, GF 4:3 OG)
  8. `rf-crop`        : GFX100RF 4-mode digital stills crop (OFF / 1.3x / 1.8x / 2.3x, 58% LiveView mask)
  9. `ui-turbo`       : Global UI responsiveness boost (64 ms animations, 12 ms key/lever scan, RTOS & EVF/touch)

Also tracks 2 reserved future AF what-if slots (`af-v7-serial`, `af-v7-triple`) in the
real-time Section-4 / Section-5 / SAFE_LOW_BSS byte-budget simulator (strictly blocked from build).
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..aarch64 import (
    CAVE_END, TRAMPOLINE_ADDR, decode_b_target, enc_b, enc_bl, enc_ldr_w_uimm, validate_cave_instructions,
)
from ..bundle_r3 import (
    FW_CAVE_ADDR,
    OG_AF4_BNE_SITE,
    OG_AF5_BNE_SITE,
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
from ..flog2c_cinema import extract_eterna_flog2_sharpness
from ..hdmi_monitor.builder import HDMI_LEAF_BASE, HDMI_SITE, assemble_hdmi_leaf
from ..native_menu.builder import (
    CAVITY_BASE as NM_CAVITY_BASE,
    CAVITY_END as NM_CAVITY_END,
    OFF_SEC5_INST as NM_OFF_SEC5_INST,
    OFF_SEC6_INST as NM_OFF_SEC6_INST,
    STATE_VA as NM_STATE_VA,
    VA_RAW_CLOSE,
    VA_SH180_B_SELECT,
    VA_SH180_SNAPSHOT,
    build_native_menu_payload,
)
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
from ..ui_turbo import (
    UI_TURBO_BASE,
    UI_TURBO_LIMIT,
    build_ui_turbo,
)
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
    "native-menu": "native-menu",
    "plan-b": "native-menu",
    "menu-ui": "native-menu",
    "rf-crop": "rf-crop",
    "digital-crop": "rf-crop",
    "ui-turbo": "ui-turbo",
    "turbo": "ui-turbo",
    "af-v7-serial": "af-v7-serial",
    "af-v7-triple": "af-v7-triple",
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
    {
        "id": "native-menu",
        "name": "原生菜单与机内开关（方案 B）",
        "category": "ui",
        "buildable": True,
        "evidence": "v2.50 实机通过（v2.51 双版本离线验真）",
        "summary": "机内纯内存开关：INTERNAL RAW (RAW-A)、180 DEG SHUTTER、F-LOG2 SHARPNESS；GF 新增独立 4:3 Open Gate（3840×2880）并完整保留原厂 35mm 4.8K 3:2。",
        "sec4_rx_bytes": 0,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "cavity_bytes": 75000,
        "needs_eterna": False,
        "color": "#2DD4BF",
    },
    {
        "id": "rf-crop",
        "name": "GFX100RF 静态数码裁切",
        "category": "stills",
        "buildable": True,
        "evidence": "v2.50 实机通过（v2.51 双版本离线验真）",
        "summary": "拍摄设置新增「数码裁切」（关闭 / 1.3x / 1.8x / 2.3x），底部单行动态显示 7 画幅精确像素，LCD/EVF 58% 暗遮罩与裁切框，纯内存冷启动默认关闭（需搭配方案 B）。",
        "sec4_rx_bytes": 0,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "cavity_bytes": 24576,
        "needs_eterna": False,
        "color": "#F472B6",
    },
    {
        "id": "ui-turbo",
        "name": "全局 UI 响应提速 (UI Turbo)",
        "category": "ui",
        "buildable": True,
        "evidence": "v2.50 实机通过（v2.51 双版本离线验真）",
        "summary": "64 ms 极速滑动 + OK/淡出瞬切、12 ms 按键与 8 向摇杆扫描（sub-MCU 24 ms 分频保护）、200/60 ms 连发、RTOS 调度与 EVF/触控延迟收紧（双 VSYNC 零撕裂日常版，可独立构建或自由组合）。",
        "sec4_rx_bytes": 0,
        "sec4_data_bytes": 0,
        "sec5_caves": {},
        "bss_bytes": 0,
        "cavity_bytes": 20924,
        "needs_eterna": False,
        "color": "#FBBF24",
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
)

MODULE_BY_ID: Dict[str, Dict[str, Any]] = {m["id"]: m for m in MODULE_CATALOG}
LIVE_MODULE_IDS: Tuple[str, ...] = tuple(m["id"] for m in MODULE_CATALOG if m["buildable"])
FULL_6IN1_IDS: Tuple[str, ...] = ("og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a")
PLAN_B_IDS: Tuple[str, ...] = (*FULL_6IN1_IDS, "native-menu")
ALL_9IN1_IDS: Tuple[str, ...] = (*PLAN_B_IDS, "rf-crop", "ui-turbo")
RESERVED_MODULE_IDS: Tuple[str, ...] = tuple(m["id"] for m in MODULE_CATALOG if not m["buildable"])

PRESETS: Tuple[Dict[str, Any], ...] = (
    {
        "id": "all-9in1",
        "name": "九合一全能日常套装（方案 B + 数码裁切 + UI 提速，实机已验推荐）",
        "features": list(ALL_9IN1_IDS),
    },
    {
        "id": "plan-b",
        "name": "方案 B 七合一（原生菜单 + 机内 RAW-A / 快门 / 锐度开关 + 独立 4:3 OG）",
        "features": list(PLAN_B_IDS),
    },
    {
        "id": "full",
        "name": "经典六合一（不改原厂菜单，纯槽位映射）",
        "features": list(FULL_6IN1_IDS),
    },
    {
        "id": "r3-hdmi-turbo",
        "name": "日常纯 ProRes 六合一（R3 + HDMI 4:3 + UI 提速，不含 RAW）",
        "features": ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "ui-turbo"],
    },
    {
        "id": "r3",
        "name": "经典 R3 四合一（不含 RAW）",
        "features": ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform"],
    },
    {
        "id": "ui-turbo",
        "name": "仅全局 UI 响应提速（免 ETERNA 固件）",
        "features": ["ui-turbo"],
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
    has_nm = "native-menu" in sel_set
    has_rf = "rf-crop" in sel_set
    has_ui = "ui-turbo" in sel_set
    has_any_sec5 = bool(sel_set - {"shutter-180", "ui-turbo"})
    rf_dep_ok = (not has_rf) or set(PLAN_B_IDS).issubset(sel_set)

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
    if has_nm and not (has_raw or has_og or "shutter-180" in sel_set):
        notes.append("提示：原生菜单框架需搭配 RAW-A、Open Gate 4:3 或 180° 快门模块使用，单独构建仅安装空菜单钩子。")
    if not rf_dep_ok:
        notes.append("数码裁切（rf-crop）需搭配完整方案 B 原生菜单预设（请勾选方案 B 全部 7 项或点击左侧「九合一全能日常套装」）。")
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
    cavity_used = sum(MODULE_BY_ID[f].get("cavity_bytes", 0) for f in live_sel)
    cavity_cap = NM_CAVITY_END - NM_CAVITY_BASE

    return {
        "selected": canon,
        "live_selected": live_sel,
        "reserved_selected": reserved_sel,
        "compact_raw_bss": compact_raw_bss,
        "needs_eterna": needs_eterna,
        "fits_ffboot": fits_ffboot,
        "can_build_now": bool(live_sel) and (not reserved_sel) and fits_ffboot and rf_dep_ok,
        "cavity": {
            "used": cavity_used,
            "cap": cavity_cap,
            "free": cavity_cap - cavity_used,
            "ui_turbo_bytes": MODULE_BY_ID["ui-turbo"]["cavity_bytes"] if has_ui else 0,
            "plan_b_bytes": (MODULE_BY_ID["native-menu"]["cavity_bytes"] if has_nm else 0)
            + (MODULE_BY_ID["rf-crop"]["cavity_bytes"] if has_rf else 0),
        },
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


def _decode_bcond_target(pc: int, word: int) -> int:
    if (word & 0xFF000010) != 0x54000000:
        raise ValueError(f"Expected B.cond at {pc:#x}, got {word:#010x}")
    imm19 = (word >> 5) & 0x7FFFF
    if imm19 & (1 << 18):
        imm19 -= 1 << 19
    return pc + (imm19 << 2)


def _parse_va(value: Any) -> int:
    return int(value, 16) if isinstance(value, str) else int(value)


def compose_custom_manifest(
    gfx: FirmwareImage,
    et: Optional[FirmwareImage],
    version: str,
    features: Sequence[str],
    *,
    cached_raw: Optional[Dict[str, Any]] = None,
    raw_a_default_on: bool = True,
    sh180_default_on: bool = True,
    flog2_sharp: Optional[bool] = None,
    flog2_sharp_default: int = 1,
    rf_crop: bool = False,
    ui_turbo_mode: str = "fast",
    ui_turbo_single_vsync: bool = False,
) -> Dict[str, Any]:
    """Compose a verified zero-conflict Section-4 (+ optional payload) manifest for ANY live subset."""
    budget = compute_budget(features)
    if not budget["can_build_now"]:
        raise ValueError(f"Selection cannot be built: {budget['notes']}")

    sel = set(budget["live_selected"])
    use_rf_crop = bool(rf_crop) or ("rf-crop" in sel)
    has_ui_turbo = "ui-turbo" in sel
    if use_rf_crop and not set(PLAN_B_IDS).issubset(sel):
        raise ValueError("RF digital crop requires the complete Plan B preset")
    layout = video_layout(gfx, version)
    merged: Dict[int, Tuple[int, int]] = {}
    expected_sec5_writes: Dict[int, int] = {}
    fw_check_base: Optional[int] = None
    fw_check_words: Optional[List[int]] = None
    hdmi_check_base: Optional[int] = None
    hdmi_check_words: Optional[List[int]] = None
    hdmi_standalone_select_va: Optional[int] = None
    raw_leaf_info: Optional[Dict[str, Any]] = None
    og_rodata_overrides: Dict[int, int] = {}
    os4k_rodata_overrides: Dict[int, int] = {}
    og_targets: Dict[str, int] = {}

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
    has_sh180 = "shutter-180" in sel
    if has_sh180:
        sh_words, _ = build_shutter_180(gfx, version=version)
        add_words(to_map(sh_words), "shutter-180")

    has_og = "og-24p" in sel
    has_os4k = "oversampled-4k" in sel
    has_fw = "fast-waveform" in sel
    has_hdmi = "hdmi-4x3" in sel
    has_raw = "raw-a" in sel
    has_nm = "native-menu" in sel
    has_any_sec5 = has_og or has_os4k or has_fw or has_hdmi or has_raw or has_nm

    leaf_chain: List[Dict[str, Any]] = []
    native_menu_info: Optional[Dict[str, Any]] = None
    ui_turbo_info: Optional[Dict[str, Any]] = None
    payload_blobs: List[Dict[str, Any]] = []

    if not has_any_sec5 and not has_ui_turbo:
        out_words = [{"address": a, "old": merged[a][0], "new": merged[a][1]} for a in sorted(merged)]
        return {
            "version": version,
            "fw_ver_num": 250 if version == "2.50" else 251,
            "features": list(budget["live_selected"]),
            "budget": budget,
            "boot_site": None,
            "original_target": None,
            "sec6_boot_site": None,
            "sec6_original_target": None,
            "words": out_words,
            "payload_blobs": [],
            "native_menu": None,
            "rf_crop": None,
            "ui_turbo": None,
            "sec5_writes": 0,
            "sec6_writes": 0,
            "merged_words": merged,
            "expected_sec5_writes": expected_sec5_writes,
            "fw_check_base": None,
            "fw_check_words": None,
            "hdmi_check_base": None,
            "hdmi_check_words": None,
            "raw_leaf": None,
            "leaf_chain": [],
        }

    base_chain_slot: int = 0

    # 2. Section-5 trampoline base at 0x016F5400
    if has_og:
        if et is None:
            raise ValueError("`og-24p` requires official GFX ETERNA 55 `.DAT` firmware.")
        og_words, og_sec5, _ = build_opengate_24p(gfx, et, version=version)
        og_map = to_map(og_words)
        if has_nm:
            # Move og-24p's Section-4 .rodata mutations into native-menu's dynamic shadow tables so
            # stock 35mm 4.8K 3:2 stays 100% untouched whenever GF 4:3 Open Gate is not active!
            for a, (_o, n) in list(og_map.items()):
                if a >= 0x01700000:
                    og_rodata_overrides[a] = n
                    del og_map[a]
        add_words(og_map, "og-24p")
        for addr, val, _desc in og_sec5:
            expected_sec5_writes[addr] = val
        base_chain_slot = OG_TRAMPOLINE_IC_SITE  # 0x016F5434

        if has_nm:
            og_targets["og_asp"] = decode_b_target(layout.og_asp_hook, merged[layout.og_asp_hook][1])
            og_targets["af_box_sec4"] = decode_b_target(layout.af_box_sec4_hook, merged[layout.af_box_sec4_hook][1])
            og_targets["afbox1_sec5"] = decode_b_target(0x0313F1A0, expected_sec5_writes[0x0313F1A0])
            og_targets["og_fov"] = decode_b_target(0x03302C24, expected_sec5_writes[0x03302C24])
            og_targets["og_ccd_pair"] = decode_b_target(0x0340A4A8, expected_sec5_writes[0x0340A4A8])

        if has_os4k:
            # Reuse verified R3 chained oversampled-4k layout verbatim
            r3_words, r3_sec5, _ = build_r3_video_quartet(gfx, et, version=version, wave_ms=30)
            r3_map = to_map(r3_words)
            os4k_extra: Dict[int, Tuple[int, int]] = {}
            for a, pair in r3_map.items():
                if (
                    (OS4K_CAVE_BASE <= a < 0x016F5D38)
                    or a == layout.asp_hook_addr
                    or (a >= 0x01700000 and a not in merged and a not in og_rodata_overrides)
                ):
                    os4k_extra[a] = pair
                    if a >= 0x01700000:
                        os4k_rodata_overrides[a] = pair[1]
            os4k_extra[OS4K_APPLY_RET_SITE] = (0, INSN_RET)
            add_words(os4k_extra, "oversampled-4k(chained)")
            # Apply R3's 2 AF-box chain branches in og-24p pre-cave
            merged[OG_AF5_BNE_SITE] = r3_map[OG_AF5_BNE_SITE]
            merged[OG_AF4_BNE_SITE] = r3_map[OG_AF4_BNE_SITE]
            if has_nm:
                og_targets["os4k_af5"] = _decode_bcond_target(OG_AF5_BNE_SITE, merged[OG_AF5_BNE_SITE][1])
                og_targets["os4k_af4"] = _decode_bcond_target(OG_AF4_BNE_SITE, merged[OG_AF4_BNE_SITE][1])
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
    elif has_any_sec5:
        add_words(_build_minimal_sec5_trampoline(gfx, version), "minimal_sec5_trampoline")
        base_chain_slot = MIN_TRAMP_IC_SITE  # 0x016F5414

    # 3. Optional standalone HDMI 4:3 leaf (when HDMI is selected WITHOUT RAW-A)
    if has_hdmi and not has_raw:
        hdmi_blob, hdmi_branch, hdmi_next_va, hdmi_standalone_select_va = assemble_hdmi_leaf(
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

    # 7. Optional Plan B Native Menu & In-Camera Switches (`[0x00DB1000, 0x00F00000)` RWX cavity)
    if has_nm:
        first_leaf_va = leaf_chain[0]["entry"] if leaf_chain else None
        hdmi_tgt = (
            raw_leaf_info["hdmi_runtime_va"]
            if (has_hdmi and has_raw and raw_leaf_info is not None)
            else hdmi_standalone_select_va
        )
        if flog2_sharp is None:
            want_flog2_sharp = (
                set(PLAN_B_IDS).issubset(sel)
                and et is not None
                and et.spec.version == "1.20"
            )
        else:
            want_flog2_sharp = bool(flog2_sharp)
        flog2_sharp_curve = None
        if want_flog2_sharp:
            if et is None:
                raise ValueError("F-Log2 sharpness switch requires official ETERNA 55 v1.20 `.DAT`.")
            flog2_sharp_curve = extract_eterna_flog2_sharpness(et)
        native_menu_info = build_native_menu_payload(
            gfx,
            version,
            has_raw_a=has_raw,
            has_og_4x3=has_og,
            has_sh180=has_sh180,
            has_hdmi=has_hdmi,
            has_os4k=has_os4k,
            sec5_chain_first_leaf=first_leaf_va,
            og_rodata_overrides=og_rodata_overrides if has_og else None,
            os4k_rodata_overrides=os4k_rodata_overrides if has_os4k else None,
            og_targets=og_targets if has_og else None,
            hdmi_target_va=hdmi_tgt,
            raw_close_bl=raw_leaf_info["new_hooks"][VA_RAW_CLOSE] if raw_leaf_info else None,
            raw_a_default_on=raw_a_default_on,
            sh180_default_on=sh180_default_on,
            flog2_sharp_curve=flog2_sharp_curve,
            flog2_sharp_default=flog2_sharp_default,
            rf_crop=use_rf_crop,
        )
        add_words(native_menu_info["sec4_words"], "native-menu")

        if has_og or has_os4k:
            status_pc = TRAMPOLINE_ADDR + 0x10
            if (merged.get(status_pc) != (0, 0x2A0003F3)
                    or merged.get(TRAMPOLINE_ADDR + 0x40) != (0, 0x2A1303E0)):
                raise ValueError("Unexpected Section-5 loader status save or epilogue")
            merged[status_pc] = (0, enc_b(status_pc, native_menu_info["guard_stubs"]["loader_status"]))

        # Redirect Section-4 dynamic branch guards (og_asp, af_box_sec4, shutter-180)
        if has_og:
            merged[layout.og_asp_hook] = (
                merged[layout.og_asp_hook][0],
                enc_b(layout.og_asp_hook, native_menu_info["guard_stubs"]["og_asp_guard"]),
            )
            merged[layout.af_box_sec4_hook] = (
                merged[layout.af_box_sec4_hook][0],
                enc_b(layout.af_box_sec4_hook, native_menu_info["guard_stubs"]["af_box_sec4_guard"]),
            )
        if has_sh180:
            merged[VA_SH180_B_SELECT] = (
                merged[VA_SH180_B_SELECT][0],
                enc_b(VA_SH180_B_SELECT, native_menu_info["guard_stubs"]["sh180_gate"]),
            )

            if has_og:
                old, snapshot = merged[VA_SH180_SNAPSHOT]
                if snapshot != enc_ldr_w_uimm(22, 19, 0x690):
                    raise ValueError("Unexpected shutter-180 snapshot instruction")
                merged[VA_SH180_SNAPSHOT] = (
                    old, enc_b(VA_SH180_SNAPSHOT, native_menu_info["guard_stubs"]["shutter_snapshot"])
                )

        # Install strings, icons and file-size playback fallbacks together.
        merged[native_menu_info["sec6_hook_addr"]] = native_menu_info["sec6_hook_pair"]

        # Route base_chain_slot through `nm_sec5_chain_entry` (runs existing leaves first, then nm_install_sec5_c)
        merged[base_chain_slot] = (0, enc_bl(base_chain_slot, native_menu_info["sec5_entry"]))
        leaf_chain.append({"name": "native-menu", "entry": native_menu_info["sec5_entry"], "exit_ret": None})

        # Guard against duplicate or colliding Section-5 / Section-6 sites inside native-menu & RF crop
        nm_s5_sites = [site for site, _ow, _nw in native_menu_info["sec5_patches"]]
        if len(nm_s5_sites) != len(set(nm_s5_sites)):
            raise ValueError("Duplicate Section-5 patch site inside native-menu")
        nm_s6_sites = [site for site, _ow, _nw in native_menu_info["sec6_patches"]]
        if len(nm_s6_sites) != len(set(nm_s6_sites)):
            raise ValueError("Duplicate Section-6 patch site inside native-menu")

        if use_rf_crop:
            rf_meta = native_menu_info["meta"].get("rf_crop")
            if not isinstance(rf_meta, dict):
                raise ValueError("RF digital crop metadata missing from native-menu payload")
            rf_s4_sites = {_parse_va(a) for a in rf_meta.get("sec4_sites", ())}
            rf_s5_sites = {_parse_va(a) for a in rf_meta.get("sec5_sites", ())}
            rf_s6_sites = {_parse_va(a) for a in rf_meta.get("sec6_sites", ())}
            if not rf_s5_sites or not rf_s6_sites:
                raise ValueError("RF digital crop must declare non-empty Section-5 and Section-6 patch sites")
            if not rf_s4_sites.issubset(native_menu_info["sec4_words"].keys()):
                raise ValueError("RF digital crop Section-4 sites missing from native-menu sec4_words")
            if not rf_s5_sites.issubset(set(nm_s5_sites)):
                raise ValueError("RF digital crop Section-5 sites missing from native-menu sec5_patches")
            if not rf_s6_sites.issubset(set(nm_s6_sites)):
                raise ValueError("RF digital crop Section-6 sites missing from native-menu sec6_patches")
            s5_conflict = rf_s5_sites.intersection(expected_sec5_writes.keys())
            if s5_conflict:
                raise ValueError(
                    f"RF digital crop overlaps Section-5 feature writes: {[hex(a) for a in sorted(s5_conflict)]}"
                )
            if raw_leaf_info is not None:
                raw_conflict = rf_s5_sites.intersection(raw_leaf_info["old_hooks"].keys())
                if raw_conflict:
                    raise ValueError(
                        f"RF digital crop overlaps RAW-A/HDMI hooks: {[hex(a) for a in sorted(raw_conflict)]}"
                    )

        # Update expected Section-5 final state (native-menu runs last!)
        for site, _ow, nw in native_menu_info["sec5_patches"]:
            expected_sec5_writes[site] = nw

        tag = "v" + version.replace(".", "")
        digest12 = native_menu_info["payload_sha256"][:12]
        if use_rf_crop:
            payload_filename = f"plan_b_rf_crop_{digest12}_{tag}.bin"
        else:
            payload_filename = f"native_menu_{tag}.bin"
        payload_blobs.append(
            {
                "address": native_menu_info["cavity_base"],
                "filename": payload_filename,
                "bytes": native_menu_info["payload_bytes"],
                "sha256": native_menu_info["payload_sha256"],
                "replaces": native_menu_info["replaces_sha256"],
            }
        )

    # 8. Optional Global UI Responsiveness Boost (`ui-turbo`, `[0x00EF8000, 0x00F00000)`)
    if has_ui_turbo:
        ui_turbo_info = build_ui_turbo(
            gfx,
            mode=ui_turbo_mode,
            single=ui_turbo_single_vsync,
        )
        # Strict 0-byte collision guard across Section 4, 5, 6 and payload cavity bounds
        occupied_s5 = set(expected_sec5_writes.keys())
        if raw_leaf_info is not None:
            occupied_s5.update(raw_leaf_info["old_hooks"].keys())
        occupied_s6 = (
            {site for site, _ow, _nw in native_menu_info["sec6_patches"]}
            if native_menu_info is not None
            else set()
        )
        s5_hit = occupied_s5.intersection(ui_turbo_info["sec5_edits"].keys())
        if s5_hit:
            raise ValueError(f"UI Turbo Section-5 collision: {[hex(a) for a in sorted(s5_hit)]}")
        s6_hit = occupied_s6.intersection(ui_turbo_info["sec6_edits"].keys())
        if s6_hit:
            raise ValueError(f"UI Turbo Section-6 collision: {[hex(a) for a in sorted(s6_hit)]}")
        for blob in payload_blobs:
            if blob["address"] + len(blob["bytes"]) > UI_TURBO_BASE:
                raise ValueError(
                    f"Payload {blob['filename']} crosses UI Turbo region {UI_TURBO_BASE:#x}"
                )
        add_words(ui_turbo_info["sec4_words"], "ui-turbo")
        tag = "v" + version.replace(".", "")
        vsync_tag = "60fps" if ui_turbo_single_vsync else "safe"
        payload_blobs.append(
            {
                "address": ui_turbo_info["payload_address"],
                "filename": f"ui_turbo_{ui_turbo_mode}_{vsync_tag}_{tag}.bin",
                "bytes": ui_turbo_info["payload_bytes"],
                "sha256": ui_turbo_info["payload_sha256"],
                "replaces": ui_turbo_info["replaces_sha256"],
            }
        )
        leaf_chain.append({"name": "ui-turbo", "entry": ui_turbo_info["installers"][5], "exit_ret": None})

    # Guard against any Section-5 hook or cave/BSS collision
    if raw_leaf_info is not None:
        cave_end_used = CAVE_BASE + raw_leaf_info["cave_cap"]
        for dst in expected_sec5_writes:
            if dst in raw_leaf_info["old_hooks"]:
                if not (has_nm and (dst == VA_RAW_CLOSE or (has_og and has_hdmi and dst == HDMI_SITE))):
                    raise ValueError(f"Section-5 hook collision @ {dst:#x}")
            if CAVE_BASE <= dst < cave_end_used or BSS_BASE <= dst < BSS_BASE + RA10_BSS_INIT_BYTES:
                raise ValueError(f"Section-5 cave/BSS collision @ {dst:#x}")

    out_words = [{"address": a, "old": merged[a][0], "new": merged[a][1]} for a in sorted(merged)]
    manifest_doc: Dict[str, Any] = {"words": out_words}
    if payload_blobs:
        manifest_doc["payloads"] = [
            {
                "address": p["address"],
                "file": p["filename"],
                "sha256": p["sha256"],
                "replaces": p["replaces"],
            }
            for p in payload_blobs
        ]
    manifest_bytes = (json.dumps(manifest_doc, indent=2) + "\n").encode("utf-8")
    sec5_total_writes = len(expected_sec5_writes) + (
        len(ui_turbo_info["sec5_edits"]) if ui_turbo_info is not None else 0
    )
    sec6_total_writes = (
        len(native_menu_info["sec6_patches"]) if native_menu_info is not None else 0
    ) + (len(ui_turbo_info["sec6_edits"]) if ui_turbo_info is not None else 0)
    return {
        "version": version,
        "fw_ver_num": 250 if version == "2.50" else 251,
        "features": list(budget["live_selected"]),
        "budget": budget,
        "boot_site": layout.sec5_hook_addr if has_any_sec5 else None,
        "original_target": layout.sec5_loader_target if has_any_sec5 else None,
        "sec6_boot_site": layout.sec6_hook_addr if has_nm else None,
        "sec6_original_target": layout.sec6_loader_target if has_nm else None,
        "words": out_words,
        "payload_blobs": payload_blobs,
        "native_menu": native_menu_info,
        "rf_crop": native_menu_info["meta"].get("rf_crop") if (native_menu_info and use_rf_crop) else None,
        "ui_turbo": ui_turbo_info,
        "sec5_writes": sec5_total_writes,
        "sec6_writes": sec6_total_writes,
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
    """Emulate the exact composed Section-5/Section-6 boot chain in Unicorn (optional when `unicorn` is installed)."""
    import unicorn as uc
    from unicorn import arm64_const as reg

    ui_info: Optional[Dict[str, Any]] = composed.get("ui_turbo")
    if composed["boot_site"] is None and ui_info is None:
        return {"ok": True, "mode": "pure_sec4_only", "features": composed["features"]}

    boot_site: int = (
        composed["boot_site"] if composed["boot_site"] is not None else ui_info["loaders"][5][0]
    )
    orig_target: int = (
        composed["original_target"] if composed["original_target"] is not None else ui_info["loaders"][5][1]
    )
    merged: Dict[int, Tuple[int, int]] = composed["merged_words"]
    exp_s5: Dict[int, int] = composed["expected_sec5_writes"]
    fw_base: Optional[int] = composed["fw_check_base"]
    fw_words: Optional[List[int]] = composed["fw_check_words"]
    hdmi_base: Optional[int] = composed["hdmi_check_base"]
    hdmi_words: Optional[List[int]] = composed["hdmi_check_words"]
    raw_leaf: Optional[Dict[str, Any]] = composed["raw_leaf"]
    nm_info: Optional[Dict[str, Any]] = composed.get("native_menu")
    rf_meta: Optional[Dict[str, Any]] = (
        nm_info["meta"].get("rf_crop") if nm_info is not None else None
    )
    rf_state_va = _parse_va(rf_meta["state_va"]) if rf_meta is not None else 0
    rf_slots_va = _parse_va(rf_meta["shot_slots_va"]) if rf_meta is not None else 0
    rf_slots_bytes = int(rf_meta.get("shot_slots_bytes", 4096)) if rf_meta is not None else 0
    rf_node_va = _parse_va(rf_meta["node_va"]) if rf_meta is not None else 0
    rf_row17_va = _parse_va(rf_meta["row17_va"]) if rf_meta is not None else 0
    rf_item_id = _parse_va(rf_meta.get("item_id", 0x271)) if rf_meta is not None else 0
    rf_s5_sites = sorted(_parse_va(a) for a in rf_meta["sec5_sites"]) if rf_meta is not None else []
    rf_s6_sites = sorted(_parse_va(a) for a in rf_meta["sec6_sites"]) if rf_meta is not None else []
    rf_s5_set = set(rf_s5_sites)
    rf_s6_set = set(rf_s6_sites)
    nm_s5_old = {s: ow for s, ow, _nw in nm_info["sec5_patches"]} if nm_info is not None else {}
    sec6_boot_site: Optional[int] = (
        composed.get("sec6_boot_site")
        if composed.get("sec6_boot_site") is not None
        else (ui_info["loaders"][6][0] if ui_info is not None else None)
    )
    sec6_orig_target: Optional[int] = (
        composed.get("sec6_original_target")
        if composed.get("sec6_original_target") is not None
        else (ui_info["loaders"][6][1] if ui_info is not None else None)
    )
    fw_ver_num: int = composed["fw_ver_num"]

    def run_case(
        mode: str,
        *,
        decompress_rc: int = 0,
        dirty_cave: bool = False,
        bad_hook_site: Optional[int] = None,
        rf_bad_sec5_site: Optional[int] = None,
        rf_bad_sec6_site: Optional[int] = None,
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
        if nm_info is not None:
            ensure(NM_CAVITY_BASE, nm_info["payload_size"] + 0x1000)
            mu.mem_write(NM_CAVITY_BASE, nm_info["payload_bytes"])
            for site, ow, _nw in nm_info["sec5_patches"]:
                ensure(site, 0x100)
                if raw_leaf is None or site not in raw_leaf["old_hooks"]:
                    val_s5 = ow ^ 1 if site == rf_bad_sec5_site else ow
                    mu.mem_write(site, struct.pack("<I", val_s5))
            if sec6_boot_site is not None and sec6_orig_target is not None:
                ensure(sec6_boot_site, 0x100)
                ensure(sec6_orig_target, 0x100)
                for site, ow, _nw in nm_info["sec6_patches"]:
                    ensure(site, 0x100)
                    val_s6 = ow ^ 1 if site == rf_bad_sec6_site else ow
                    mu.mem_write(site, struct.pack("<I", val_s6))

        if ui_info is not None:
            ensure(UI_TURBO_BASE, UI_TURBO_LIMIT - UI_TURBO_BASE)
            mu.mem_write(UI_TURBO_BASE, ui_info["payload_bytes"])
            ensure(boot_site, 0x100)
            if composed["boot_site"] is None:
                mu.mem_write(boot_site, struct.pack("<I", enc_bl(boot_site, orig_target)))
            for site, (ow, _nw) in ui_info["sec5_edits"].items():
                ensure(site, 0x100)
                mu.mem_write(site, struct.pack("<I", ow))
            if sec6_boot_site is not None and sec6_orig_target is not None:
                ensure(sec6_boot_site, 0x100)
                ensure(sec6_orig_target, 0x100)
                if sec6_boot_site not in merged:
                    mu.mem_write(sec6_boot_site, struct.pack("<I", enc_bl(sec6_boot_site, sec6_orig_target)))
                if "og-24p" in composed["features"] and nm_info is None:
                    ensure(0x068F6000, 0x2000)
                    ensure(0x069F6000, 0x2000)
                for site, (ow, _nw) in ui_info["sec6_edits"].items():
                    ensure(site, 0x100)
                    mu.mem_write(site, struct.pack("<I", ow))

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
        sec5_end = boot_site + (8 if ui_info is not None else 4)
        mu.reg_write(reg.UC_ARM64_REG_SP, sp_init)
        mu.reg_write(reg.UC_ARM64_REG_X19, 0x19191919)
        mu.reg_write(reg.UC_ARM64_REG_X29, 0x29292929)
        mu.reg_write(reg.UC_ARM64_REG_X30, sec5_end)

        mu.emu_start(boot_site, sec5_end, count=500000)

        w0 = mu.reg_read(reg.UC_ARM64_REG_X0) & 0xFFFFFFFF
        assert w0 == (decompress_rc & 0xFFFFFFFF), f"{mode}: rc mismatch {w0:#x}"
        if ui_info is not None:
            assert (mu.reg_read(reg.UC_ARM64_REG_X24) & 0xFFFFFFFF) == (decompress_rc & 0xFFFFFFFF), (
                f"{mode}: ui-turbo sec5 w24 mismatch"
            )
        assert mu.reg_read(reg.UC_ARM64_REG_SP) == sp_init, f"{mode}: SP clobbered"
        assert mu.reg_read(reg.UC_ARM64_REG_X19) == 0x19191919, f"{mode}: X19 clobbered"
        assert mu.reg_read(reg.UC_ARM64_REG_X29) == 0x29292929, f"{mode}: X29 clobbered"
        assert struct.unpack("<I", bytes(mu.mem_read(SHUTTER_STATE_VA, 4)))[0] == sentinel, f"{mode}: shutter state clobbered"

        if decompress_rc != 0:
            # All guarded leaf installers (fast-waveform, hdmi-4x3, raw-a, native-menu, ui-turbo) MUST skip on decompress_rc != 0
            if ui_info is not None:
                for site, (ow, _nw) in ui_info["sec5_edits"].items():
                    got_u5 = struct.unpack("<I", bytes(mu.mem_read(site, 4)))[0]
                    assert got_u5 == ow, f"{mode}: ui-turbo sec5 @ {site:#x} wrote on decompress fail"
                if sec6_boot_site is not None and sec6_orig_target is not None:
                    mu.mem_write(sec6_orig_target, struct.pack("<I", INSN_RET))
                    mu.hook_add(uc.UC_HOOK_CODE, on_stock, begin=sec6_orig_target, end=sec6_orig_target + 3)
                    mu.reg_write(reg.UC_ARM64_REG_SP, sp_init)
                    mu.reg_write(reg.UC_ARM64_REG_X30, sec6_boot_site + 8)
                    mu.emu_start(sec6_boot_site, sec6_boot_site + 8, count=200000)
                    for site, (ow, _nw) in ui_info["sec6_edits"].items():
                        got_u6 = struct.unpack("<I", bytes(mu.mem_read(site, 4)))[0]
                        assert got_u6 == ow, f"{mode}: ui-turbo sec6 @ {site:#x} wrote on decompress fail"
            if nm_info is not None:
                assert not sec5_writes, f"{mode}: Section-5 writes on loader failure: {len(sec5_writes)}"
                assert struct.unpack("<I", bytes(mu.mem_read(NM_STATE_VA + NM_OFF_SEC5_INST, 4)))[0] == 0, (
                    f"{mode}: native-menu installed sec5 on decompress fail"
                )
                if rf_meta is not None:
                    rf_hdr = struct.unpack("<4I", bytes(mu.mem_read(rf_state_va, 16)))
                    assert rf_hdr == (0, 0, 0, 0), f"{mode}: rf_crop state non-zero on decompress fail: {rf_hdr}"
                    row17 = struct.unpack("<IIQ", bytes(mu.mem_read(rf_row17_va, 16)))
                    assert row17 == (0x7FFFFFFE, 0, 0), f"{mode}: rf_crop row17 mutated on decompress fail: {row17}"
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

        nm_s5_map = {s: nw for s, _ow, nw in nm_info["sec5_patches"]} if nm_info is not None else {}
        sec6_end = (sec6_boot_site + (8 if ui_info is not None else 4)) if sec6_boot_site is not None else None
        if sec6_boot_site is not None and sec6_orig_target is not None:
            mu.mem_write(sec6_orig_target, struct.pack("<II", 0x52800000, INSN_RET))  # mov w0, #0; ret
            mu.reg_write(reg.UC_ARM64_REG_SP, sp_init)
            mu.reg_write(reg.UC_ARM64_REG_X30, sec6_end)
            mu.emu_start(sec6_boot_site, sec6_end, count=300000)
            assert (mu.reg_read(reg.UC_ARM64_REG_X0) & 0xFFFFFFFF) == 0, f"{mode}: sec6 rc mismatch"
            if ui_info is not None:
                assert (mu.reg_read(reg.UC_ARM64_REG_X24) & 0xFFFFFFFF) == 0, f"{mode}: ui-turbo sec6 w24 mismatch"

        if ui_info is not None:
            for site, (_ow, nw) in ui_info["sec5_edits"].items():
                got_u5 = struct.unpack("<I", bytes(mu.mem_read(site, 4)))[0]
                assert got_u5 == nw, f"{mode}: ui-turbo sec5 @ {site:#x} got {got_u5:#x} want {nw:#x}"
            for site, (_ow, nw) in ui_info["sec6_edits"].items():
                got_u6 = struct.unpack("<I", bytes(mu.mem_read(site, 4)))[0]
                assert got_u6 == nw, f"{mode}: ui-turbo sec6 @ {site:#x} got {got_u6:#x} want {nw:#x}"

        if nm_info is not None:
            assert struct.unpack("<I", bytes(mu.mem_read(NM_STATE_VA + NM_OFF_SEC5_INST, 4)))[0] == 1, (
                f"{mode}: native-menu sec5_installed != 1"
            )
            if sec6_boot_site is not None and sec6_orig_target is not None:
                assert struct.unpack("<I", bytes(mu.mem_read(NM_STATE_VA + NM_OFF_SEC6_INST, 4)))[0] == 1, (
                    f"{mode}: native-menu sec6_installed != 1"
                )
                for site, ow, nw in nm_info["sec6_patches"]:
                    got6 = struct.unpack("<I", bytes(mu.mem_read(site, 4)))[0]
                    if rf_bad_sec6_site is not None and site in rf_s6_set:
                        want6 = ow ^ int(site == rf_bad_sec6_site)
                        assert got6 == want6, f"{mode}: rf sec6 @ {site:#x} partial write {got6:#x} != {want6:#x}"
                    else:
                        assert got6 == nw, f"{mode}: sec6 @ {site:#x} got {got6:#x} want {nw:#x}"
            if rf_meta is not None:
                sel_idx, commit_seq, inst_mask, app_cnt, slots_va, row17_ptr = struct.unpack(
                    "<4I2Q", bytes(mu.mem_read(rf_state_va, 32))
                )
                assert (sel_idx, commit_seq, app_cnt) == (0, 0, 0), (
                    f"{mode}: rf_crop cold-boot state mismatch {(sel_idx, commit_seq, app_cnt)}"
                )
                assert slots_va == rf_slots_va and (slots_va % 4096) == 0, (
                    f"{mode}: rf_crop shot_slots_va mismatch {slots_va:#x} vs {rf_slots_va:#x}"
                )
                assert row17_ptr == rf_row17_va, (
                    f"{mode}: rf_crop publish_row17_va mismatch {row17_ptr:#x} vs {rf_row17_va:#x}"
                )
                assert bytes(mu.mem_read(rf_slots_va, rf_slots_bytes)) == bytes(rf_slots_bytes), (
                    f"{mode}: rf_crop shot_slots non-zero at cold boot"
                )
                row17 = struct.unpack("<IIQ", bytes(mu.mem_read(rf_row17_va, 16)))
                if rf_bad_sec5_site is not None:
                    assert (inst_mask & 0x04) == 0 and (inst_mask & 0x10) == 0, (
                        f"{mode}: rf_crop published/installed sec5 on bad hook: mask={inst_mask:#x}"
                    )
                    assert row17 == (0x7FFFFFFE, 0, 0), f"{mode}: rf_crop row17 visible on bad sec5 hook: {row17}"
                elif rf_bad_sec6_site is not None:
                    assert (inst_mask & 0x08) == 0 and (inst_mask & 0x10) == 0, (
                        f"{mode}: rf_crop published/installed sec6 on bad hook: mask={inst_mask:#x}"
                    )
                    assert row17 == (0x7FFFFFFE, 0, 0), f"{mode}: rf_crop row17 visible on bad sec6 hook: {row17}"
                else:
                    assert (inst_mask & 0x1F) == 0x1F, f"{mode}: rf_crop installed_mask={inst_mask:#x}, want 0x1f"
                    assert row17 == (rf_item_id, 0, rf_node_va), (
                        f"{mode}: rf_crop row17={row17}, want {(rf_item_id, 0, rf_node_va)}"
                    )

        for a, want in exp_s5.items():
            if raw_leaf is not None and (dirty_cave or bad_hook_site is not None) and a in raw_leaf["old_hooks"]:
                # Verified against the untouched (or deliberately mismatched) word below.
                continue
            got = struct.unpack("<I", bytes(mu.mem_read(a, 4)))[0]
            if rf_bad_sec5_site is not None and a in rf_s5_set:
                want_orig = nm_s5_old[a] ^ int(a == rf_bad_sec5_site)
                assert got == want_orig, f"{mode}: rf sec5 @ {a:#x} partial write {got:#x} != {want_orig:#x}"
                continue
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
                    want_nw = nm_s5_map.get(pc, nw)
                    got = struct.unpack("<I", bytes(mu.mem_read(pc, 4)))[0]
                    assert got == want_nw, f"{mode}: RAW/HDMI hook {pc:#x} mismatch"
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
    if rf_meta is not None:
        cases.append(run_case(f"rf_bad_sec5_{rf_s5_sites[0]:#x}", rf_bad_sec5_site=rf_s5_sites[0]))
        cases.append(run_case(f"rf_bad_sec6_{rf_s6_sites[0]:#x}", rf_bad_sec6_site=rf_s6_sites[0]))
    return {"ok": True, "cases": len(cases), "leaf_chain": composed["leaf_chain"]}
