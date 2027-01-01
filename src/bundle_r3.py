"""Clean-room R3 Video Quartet merger & byte-exact Slot 2 SD card packaging auditor.

Combines four video modules into a single zero-conflict RAM-only manifest
for GFX100 II v2.50 and v2.51:
  1. `opengate-24p`   (3840x2880 4:3 Open Gate @ 23.98P / 24.00P / 25.00P / 29.97P, 0.000 ppm dual-HTS, PDAF, playback)
  2. `oversampled-4k` (7680x4320 1x1 -> 3840x2160 2.000x hardware RZL2 oversampling @ 23.98..29.97P)
  3. `shutter-180`    (reload-safe 180-degree shutter speed auto-follow in Movie S/M manual mode)
  4. `fast-waveform`  (30 ms white waveform refresh)

Coexistence architecture inside Section 4 RX cave `[0x016F5368, 0x016F6000)` (3,224 B total):
  - `[0x016F5368 .. 0x016F53F0)`: `opengate-24p` pre-cave (2 chain links to `oversampled-4k` AF stubs)
  - `[0x016F53F0 .. 0x016F5400)`: `shutter-180` tail (100% verbatim; volatile state at `0x01DF5FFC`)
  - `[0x016F5400 .. 0x016F5C00)`: `opengate-24p` trampoline + sec5/sec6 tables + CCD 348 GF, OB, ISP and DPC + PDAF/FOV/CCD-router (1 chain link at `0x016F5434`)
  - `[0x016F5C00 .. 0x016F5D38)`: `oversampled-4k` leaf apply helper + 11 sec5 pairs + 4 stubs (312 B)
  - `[0x016F5F00 .. 0x016F5FA0)`: waveform installer (160 B, 552 B free across both gaps)
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import oversampled_4k as os4k
from .aarch64 import (
    CAVE_END,
    SEC4_INIT_HI,
    SEC4_INIT_LO,
    disasm_one,
    enc_adr,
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
from .fast_waveform.builder import (
    CAVE_ADDR as FW_CAVE_ADDR,
    DEFAULT_WAVE_MS as FW_DEFAULT_MS,
    WAVE_SITE_ADDR as FW_WAVE_SITE_ADDR,
    build_fast_waveform_tail,
)
from .firmware_dat import FirmwareImage, sha256_file
from .opengate_24p import build_opengate_24p
from .video_layout import video_layout
from .shutter_180.builder import STATE_VA as SHUTTER_STATE_VA
from .shutter_180.builder import build_shutter_180

OS4K_CAVE_BASE = 0x016F5C00
OS4K_APPLY_RET_SITE = OS4K_CAVE_BASE + 0x28  # `ret` at end of `os4k_apply`
OG_TRAMPOLINE_IC_SITE = 0x016F5434
OG_AF5_BNE_SITE = 0x016F5394
OG_AF4_BNE_SITE = 0x016F53C4


def _assemble_video_base(
    gfx: FirmwareImage,
    et: FirmwareImage,
    version: str = "2.50",
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Prepare Open Gate, oversampling and shutter words for the waveform chain."""
    layout = video_layout(gfx, version)
    og_words, og_sec5, _og_meta = build_opengate_24p(gfx, et, version=version)
    os4k_words, _os4k_sec5, _os4k_meta = os4k.build_oversampled_4k(gfx, version=version)
    sh_words, _sh_meta = build_shutter_180(gfx, version=version)

    word_map: Dict[int, Tuple[int, int, str]] = {}

    # 1. Start with opengate-24p
    for w in og_words:
        a, o, n = int(w["address"]), int(w["old"]), int(w["new"])
        assert gfx.unpack("<I", a)[0] == o, f"og-24p stock mismatch @ {a:#x}"
        word_map[a] = (o, n, "og-24p")

    # 2. Merge shutter-180 100% verbatim (189 words, strictly disjoint)
    for w in sh_words:
        a, o, n = int(w["address"]), int(w["old"]), int(w["new"])
        assert a not in word_map, f"shutter-180 overlaps og-24p @ {a:#x}"
        assert gfx.unpack("<I", a)[0] == o, f"shutter-180 stock mismatch @ {a:#x}"
        word_map[a] = (o, n, "shutter-180")

    # 3. Merge oversampled-4k exclusive Section 4 data tables (32 words)
    os4k_data_count = 0
    for w in os4k_words:
        a, o, n = int(w["address"]), int(w["old"]), int(w["new"])
        if a >= 0x01700000:
            assert a not in word_map, f"os4k data overlaps @ {a:#x}"
            assert gfx.unpack("<I", a)[0] == o, f"os4k data stock mismatch @ {a:#x}"
            word_map[a] = (o, n, "os4k.data")
            os4k_data_count += 1
    assert os4k_data_count == 32, os4k_data_count

    # 4. Emit oversampled-4k leaf apply helper + 11 sec5 pairs + 4 stubs into [0x016F5C00, 0x016F6000)
    def add_cave_word(addr: int, val: int, desc: str) -> None:
        assert addr % 4 == 0 and OS4K_CAVE_BASE <= addr < CAVE_END, hex(addr)
        assert addr not in word_map, f"cave overlap @ {addr:#x}: {desc}"
        assert gfx.unpack("<I", addr)[0] == 0, f"non-zero cave @ {addr:#x}"
        word_map[addr] = (0, val, desc)

    def emit_cave_insns(start: int, pairs: List[Tuple[int, str]], label: str) -> int:
        pc = start
        for w, want in pairs:
            got = disasm_one(pc, w)
            assert got == want, f"{label} @ {pc:#x}: got '{got}', want '{want}'"
            add_cave_word(pc, w, f"{label}@{pc:#x}")
            pc += 4
        return pc

    s_apply = OS4K_CAVE_BASE
    s_tbl = s_apply + 11 * 4
    loop_pc = s_apply + 0x04
    done_pc = s_apply + 0x20
    pc = emit_cave_insns(s_apply, [
        (enc_adr(s_apply + 0x00, 0, s_tbl), f"adr x0, #{s_tbl:#x}"),
        (0x28C10801, "ldp w1, w2, [x0], #8"),
        (0x340000C1, f"cbz w1, #{done_pc:#x}"),
        (0xB9000022, "str w2, [x1]"),
        (0xD50B7A21, "dc cvac, x1"),
        (0xD5033B9F, "dsb ish"),
        (0xD50B7521, "ic ivau, x1"),
        (enc_b(s_apply + 0x1C, loop_pc), f"b #{loop_pc:#x}"),
        (0xD5033B9F, "dsb ish"),
        (0xD508711F, "ic ialluis"),
        (0xD65F03C0, "ret"),
    ], "os4k_apply")
    assert pc == s_tbl

    os4k_sec5_count = 11
    tbl_end = s_tbl + os4k_sec5_count * 8 + 8
    pc = (tbl_end + 15) & ~15

    s_asp = pc
    s_asp_orig = s_asp + 8 * 4
    pc = emit_cave_insns(s_asp, [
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
    ], "os4k_asp")
    asp_hook = layout.asp_hook_addr
    assert asp_hook not in word_map
    asp_old = gfx.unpack("<I", asp_hook)[0]
    assert disasm_one(asp_hook, asp_old) == "mov w1, #9"
    word_map[asp_hook] = (asp_old, enc_b(asp_hook, s_asp), "os4k.asp_hook")

    s_geom = pc
    s_geom_spi12 = s_geom + 3 * 4
    pc = emit_cave_insns(s_geom, [
        (enc_cmp_w_imm(19, 0x24), "cmp w19, #0x24"),
        (enc_bcond(s_geom + 0x04, s_geom_spi12, 9), f"b.ls #{s_geom_spi12:#x}"),
        (enc_b(s_geom + 0x08, os4k.GEOM_PICK_NEXT), f"b #{os4k.GEOM_PICK_NEXT:#x}"),
        (enc_movz_w(20, 3), "mov w20, #3"),
        (enc_cmp_w_imm(23, 6), "cmp w23, #6"),
        (enc_movz_w(2, 13), "mov w2, #0xd"),
        (enc_csel_w(20, 2, 20, 0), "csel w20, w2, w20, eq"),
        (enc_b(s_geom + 0x1C, os4k.GEOM_PICK_RET), f"b #{os4k.GEOM_PICK_RET:#x}"),
    ], "os4k_geom")

    s_af5 = pc
    s_af5_done = s_af5 + 10 * 4
    pc = emit_cave_insns(s_af5, [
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
        (enc_b(s_af5 + 0x2C, os4k.AF_BOX_SEC5_HOOK + 4), f"b #{os4k.AF_BOX_SEC5_HOOK + 4:#x}"),
    ], "os4k_af5")

    s_af4 = pc
    s_af4_done = s_af4 + 10 * 4
    pc = emit_cave_insns(s_af4, [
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
    ], "os4k_af4")

    cave_end_used = pc
    assert cave_end_used <= CAVE_END

    os4k_sec5_pairs: List[Tuple[int, int, str]] = [
        (os4k.GEOM_PICK_SPI12_HOOK, enc_b(os4k.GEOM_PICK_SPI12_HOOK, s_geom), "geom_pick_spi12"),
        (os4k.FOV_PREMISTA_DIS, enc_movz_w(20, 0x11), "fov_premista_dis_15167"),
        (os4k.FOV_PREMISTA_STD, enc_movz_w(0, 8), "fov_premista_std_15167"),
        (os4k.MOVIE_CCD_PAIRS + 17 * 8 + 0, 304, "pair17[0]_2398"),
        (os4k.MOVIE_CCD_PAIRS + 17 * 8 + 4, 304, "pair17[1]_2398"),
        (os4k.MOVIE_CCD_PAIRS + 18 * 8 + 0, 303, "pair18[0]_2400"),
        (os4k.MOVIE_CCD_PAIRS + 18 * 8 + 4, 303, "pair18[1]_2400"),
        (os4k.MOVIE_CCD_PAIRS + 19 * 8 + 0, 302, "pair19[0]_2500"),
        (os4k.MOVIE_CCD_PAIRS + 19 * 8 + 4, 302, "pair19[1]_2500"),
        (os4k.MOVIE_CCD_PAIRS + 20 * 8 + 0, 301, "pair20[0]_2997"),
        (os4k.MOVIE_CCD_PAIRS + 20 * 8 + 4, 301, "pair20[1]_2997"),
    ]
    assert len(os4k_sec5_pairs) == os4k_sec5_count

    og_sec5_addrs = {addr for addr, _, _ in og_sec5}
    assert FW_WAVE_SITE_ADDR not in og_sec5_addrs, f"sec5 overlap @ {FW_WAVE_SITE_ADDR:#x}"
    for addr, _val, desc in os4k_sec5_pairs:
        assert addr not in og_sec5_addrs, f"sec5 overlap with og-24p @ {addr:#x} ({desc})"

    assert disasm_one(os4k.GEOM_PICK_SPI12_HOOK, gfx.unpack("<I", os4k.GEOM_PICK_SPI12_HOOK)[0]) == "mov w20, #3"
    assert disasm_one(os4k.FOV_PREMISTA_DIS, gfx.unpack("<I", os4k.FOV_PREMISTA_DIS)[0]) == "mov w20, #0xc"
    assert disasm_one(os4k.FOV_PREMISTA_STD, gfx.unpack("<I", os4k.FOV_PREMISTA_STD)[0]) == "mov w0, #3"
    assert gfx.unpack("<8I", os4k.MOVIE_CCD_PAIRS + 17 * 8) == (352, 352, 351, 351, 350, 350, 349, 349)

    cur = s_tbl
    for addr, val, desc in os4k_sec5_pairs:
        add_cave_word(cur, addr, f"os4k_tbl.addr({desc})")
        add_cave_word(cur + 4, val, f"os4k_tbl.val({desc})")
        cur += 8
    assert cur + 8 == tbl_end and gfx.unpack("<2I", cur) == (0, 0)

    # 5. Replace exactly three chain links in og-24p.
    old_ic_o, old_ic_n, _ = word_map[OG_TRAMPOLINE_IC_SITE]
    assert old_ic_o == 0 and disasm_one(OG_TRAMPOLINE_IC_SITE, old_ic_n) == "ic ialluis"
    word_map[OG_TRAMPOLINE_IC_SITE] = (0, enc_bl(OG_TRAMPOLINE_IC_SITE, s_apply), "chain.trampoline_to_os4k")

    old_af5_o, old_af5_n, _ = word_map[OG_AF5_BNE_SITE]
    assert old_af5_o == 0 and disasm_one(OG_AF5_BNE_SITE, old_af5_n) == "b.ne #0x16f53b8"
    word_map[OG_AF5_BNE_SITE] = (0, enc_bcond(OG_AF5_BNE_SITE, s_af5, 1), "chain.af5_to_os4k")

    old_af4_o, old_af4_n, _ = word_map[OG_AF4_BNE_SITE]
    assert old_af4_o == 0 and disasm_one(OG_AF4_BNE_SITE, old_af4_n) == "b.ne #0x16f53e8"
    word_map[OG_AF4_BNE_SITE] = (0, enc_bcond(OG_AF4_BNE_SITE, s_af4, 1), "chain.af4_to_os4k")

    # 6. Zero FP/SIMD verification on all new cave spans
    for name, lo, hi in (
        ("os4k_apply", s_apply, s_tbl),
        ("os4k_stubs", (tbl_end + 15) & ~15, cave_end_used),
    ):
        raw = b"".join(struct.pack("<I", word_map[a][1]) for a in range(lo, hi, 4))
        errs = validate_cave_instructions(lo, raw, require_no_fp=True)
        assert not errs, f"{name} FP/alignment error: {errs}"

    # 7. Non-regression guards
    og_ref = {int(w["address"]): int(w["new"]) for w in og_words}
    changed_og = {a for a, n in og_ref.items() if word_map[a][1] != n}
    assert changed_og == {OG_TRAMPOLINE_IC_SITE, OG_AF5_BNE_SITE, OG_AF4_BNE_SITE}
    for w in sh_words:
        a, n = int(w["address"]), int(w["new"])
        assert word_map[a][1] == n, f"shutter-180 altered @ {a:#x}"
    assert SHUTTER_STATE_VA not in word_map

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n, _) in sorted(word_map.items())]
    for w in all_words:
        assert w["address"] % 4 == 0 and SEC4_INIT_LO <= w["address"] < SEC4_INIT_HI
        if w["old"] == w["new"]:
            assert w["address"] in og_ref, f"Unexpected no-op word @ {w['address']:#x}"

    meta = {
        "version": version,
        "total_words": len(all_words),
        "og_words": len(og_words),
        "shutter_words": len(sh_words),
        "os4k_sec4_data": os4k_data_count,
        "os4k_sec5_writes": len(os4k_sec5_pairs),
        "os4k_cave_start": hex(OS4K_CAVE_BASE),
        "os4k_cave_end": hex(cave_end_used),
        "os4k_cave_free_bytes": CAVE_END - cave_end_used,
    }
    return all_words, os4k_sec5_pairs, meta


def build_r3_video_quartet(
    gfx: FirmwareImage,
    et: FirmwareImage,
    version: str = "2.50",
    wave_ms: int = FW_DEFAULT_MS,
) -> Tuple[List[dict], List[Tuple[int, int, str]], dict]:
    """Synthesize the merged R3 4-in-1 Video Quartet manifest.

    Chains `os4k_apply`'s final `ret` (`0x016F5C28`) via a single tail-branch `b #0x16f5f00` into
    `fast-waveform`'s 40-word tail installer at `[0x016F5F00, 0x016F5FA0)`. Keeps all other words of
    the base unchanged, preserves `w19` (`load_section5` return status) and the 32-byte Section 5
    Waveform fingerprint guard, and leaves 552 B of Section 4 cave RAM free.
    """
    base_words, os4k_sec5_pairs, base_meta = _assemble_video_base(gfx, et, version=version)
    fw_words, fw_meta = build_fast_waveform_tail(gfx, version=version, wave_ms=wave_ms)

    word_map: Dict[int, Tuple[int, int]] = {
        int(w["address"]): (int(w["old"]), int(w["new"])) for w in base_words
    }

    # Verify zero Section 5 overlap between the base (`og-24p` + `os4k`) and `fast-waveform`
    sec5_addrs = {addr for addr, _val, _desc in os4k_sec5_pairs}
    assert FW_WAVE_SITE_ADDR not in sec5_addrs, f"sec5 overlap @ {FW_WAVE_SITE_ADDR:#x}"

    # Verify the single surgical tail-branch chain at `os4k_apply` epilogue (`0x016F5C28`)
    ret_old, ret_new = word_map[OS4K_APPLY_RET_SITE]
    assert ret_old == 0 and disasm_one(OS4K_APPLY_RET_SITE, ret_new) == "ret"
    tail_branch = enc_b(OS4K_APPLY_RET_SITE, FW_CAVE_ADDR)
    assert disasm_one(OS4K_APPLY_RET_SITE, tail_branch) == f"b #{FW_CAVE_ADDR:#x}"
    word_map[OS4K_APPLY_RET_SITE] = (0, tail_branch)

    # Append 40-word tail-chained Fast Waveform block into `[0x016F5F00, 0x016F5FA0)` (strictly disjoint)
    for w in fw_words:
        a, o, n = int(w["address"]), int(w["old"]), int(w["new"])
        assert a not in word_map, f"fast-waveform overlaps video base @ {a:#x}"
        assert o == 0 and gfx.unpack("<I", a)[0] == 0, f"non-zero cave @ {a:#x}"
        word_map[a] = (o, n)

    # Only the return site may change.
    base_ref = {int(w["address"]): int(w["new"]) for w in base_words}
    changed_base = {a for a, n in base_ref.items() if word_map[a][1] != n}
    assert changed_base == {OS4K_APPLY_RET_SITE}, f"unexpected base mutation: {[hex(a) for a in changed_base]}"
    assert SHUTTER_STATE_VA not in word_map

    all_words = [{"address": a, "old": o, "new": n} for a, (o, n) in sorted(word_map.items())]
    for w in all_words:
        assert w["address"] % 4 == 0 and SEC4_INIT_LO <= w["address"] < SEC4_INIT_HI

    base_cave_end = int(base_meta["os4k_cave_end"], 16)
    fw_cave_end = int(fw_meta["cave_end"], 16)
    assert base_cave_end <= FW_CAVE_ADDR and fw_cave_end <= CAVE_END

    sec5_all = [
        *os4k_sec5_pairs,
        (FW_WAVE_SITE_ADDR, int(fw_meta["sec5_branch_word"], 16), f"fast_waveform_{wave_ms}ms"),
    ]
    meta = {
        "version": version,
        "total_words": len(all_words),
        "base_words": len(base_words),
        "base_chained_words": 1,
        "fast_waveform_words": len(fw_words),
        "wave_ms": wave_ms,
        "nominal_max_fps": fw_meta["nominal_max_fps"],
        "wave_limit_va": fw_meta["wave_limit_va"],
        "fw_cave_start": fw_meta["cave_start"],
        "fw_cave_end": fw_meta["cave_end"],
        "cave_free_bytes": (FW_CAVE_ADDR - base_cave_end) + (CAVE_END - fw_cave_end),
    }
    return all_words, sec5_all, meta


def derive_slot2_recipe(base_recipe: Path, gfx: FirmwareImage, version: str) -> bytes:
    """Return a Slot 2 boot recipe JSON matching `version` (deriving v2.51 Section 4 hashes cleanly)."""
    video_layout(gfx, version)
    raw = base_recipe.read_bytes()
    if version == "2.50":
        return raw

    data = json.loads(raw.decode("utf-8"))
    stream00 = next(st for st in gfx.spec.streams if st.name == "stream_00")
    data["firmware_id"] = "gfx100ii-" + version.replace(".", "")
    data["source_sha256"] = gfx.spec.expected_sha256
    section4 = next(r["source"] for r in data["plan"]["regions"] if r["name"] == "section4")
    section4["sha256"] = stream00.expected_sha256
    prefix_size = int(section4["initialized_prefix"]["size"])
    if SEC4_INIT_LO + prefix_size != SEC4_INIT_HI:
        raise ValueError("Unexpected Section 4 initialized_prefix size in Slot 2 recipe")
    section4["initialized_prefix"]["sha256"] = hashlib.sha256(gfx.read(SEC4_INIT_LO, prefix_size)).hexdigest()
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _xp5_zero_runs(prefix: bytes) -> List[Tuple[int, int]]:
    """Mirror `fujimod` XP5 Request ABI 3 `zero_runs`: merged 64 KiB all-zero blocks after block 0."""
    zero_block = 0x10000
    max_runs = 16
    zero_chunk = b"\x00" * zero_block
    runs: List[Tuple[int, int]] = []
    limit = (len(prefix) // zero_block) * zero_block
    for start in range(zero_block, limit, zero_block):
        if prefix[start : start + zero_block] == zero_chunk:
            if runs and runs[-1][0] + runs[-1][1] == start:
                runs[-1] = (runs[-1][0], runs[-1][1] + zero_block)
            else:
                runs.append((start, zero_block))
    if len(runs) > max_runs:
        runs.sort(key=lambda r: r[1], reverse=True)
        runs = runs[:max_runs]
        runs.sort()
    return runs


def _pack_xp5_zero_runs(runs: List[Tuple[int, int]]) -> bytes:
    """Serialize up to 16 `(offset, length)` zero runs into the 264-byte ABI 3 table."""
    assert len(runs) <= 16
    buf = bytearray(8 + 16 * 16)
    struct.pack_into("<Q", buf, 0, len(runs))
    for i, (off, length) in enumerate(runs):
        struct.pack_into("<QQ", buf, 8 + i * 16, off, length)
    return bytes(buf)


def package_slot2_sd_card(
    packager: Path,
    recipe: Path,
    carrier_dat: Path,
    patch_json: Path,
    out_dir: Path,
    zip_name: str | None = None,
    recipe_bytes: Optional[bytes] = None,
) -> dict:
    """Invoke external `openfugaku-tools` (`fujimod-recovery`) SD packager and perform byte-exact `ffboot.bin` / `marble_init.bin` audit."""
    if not packager.is_file():
        raise FileNotFoundError(f"Packager binary not found: {packager}")
    if recipe_bytes is None and not recipe.is_file():
        raise FileNotFoundError(f"Boot recipe not found: {recipe}")
    if not carrier_dat.is_file():
        raise FileNotFoundError(f"Official .DAT not found: {carrier_dat}")
    if not patch_json.is_file():
        raise FileNotFoundError(f"Patch manifest not found: {patch_json}")

    manifest_obj = json.loads(patch_json.read_text(encoding="utf-8"))
    all_words = manifest_obj["words"]
    all_payloads = manifest_obj.get("payloads", [])
    checked_payloads = []
    if all_payloads:
        from .native_menu.builder import CAVITY_BASE, CAVITY_END

        if out_dir.exists() or (zip_name and (out_dir.parent / zip_name).exists()):
            raise FileExistsError("Menu build output exists. Choose a fresh --out-dir.")
        for spec in all_payloads:
            address = int(spec["address"])
            file = patch_json.parent / spec["file"]
            if file.name != spec["file"] or file.is_symlink() or not file.is_file():
                raise ValueError("Expected a local, regular menu payload next to its manifest")
            data = file.read_bytes()
            end = address + len(data)
            if not data or not CAVITY_BASE <= address < end <= CAVITY_END:
                raise ValueError("Menu payload outside the reserved Slot 2 region")
            if hashlib.sha256(data).hexdigest() != spec.get("sha256"):
                raise ValueError(f"Payload sha256 mismatch for {file.name}")
            if hashlib.sha256(bytes(len(data))).hexdigest() != spec.get("replaces"):
                raise ValueError("Menu payload must replace an all-zero region")
            if any(address < hi and lo < end for lo, hi, _ in checked_payloads):
                raise ValueError("Overlapping menu payloads")
            if any(address - 4 < int(w["address"]) < end for w in all_words):
                raise ValueError("Patch word overlaps menu payload")
            checked_payloads.append((address, end, data))
    out_dir.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".slot2-audit-", dir=out_dir.parent) as tmp:
        work = Path(tmp)
        effective_recipe = recipe
        if recipe_bytes is not None:
            effective_recipe = work / "slot2_recipe.json"
            effective_recipe.write_bytes(recipe_bytes)
        stock_dir = work / "stock"
        built_dir = work / "built"
        base_cmd = [str(packager), "sd-boot-v1-startup", str(effective_recipe), str(carrier_dat)]

        for inv in ([*base_cmd, str(stock_dir)], [*base_cmd, str(built_dir), "--ram-patches", str(patch_json)]):
            proc = subprocess.run(inv, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"Packager failed:\n{proc.stderr}\n{proc.stdout}")

        expected_names = {"ffboot.bin", "marble_init.bin"}
        assert {p.name for p in stock_dir.iterdir()} == expected_names
        assert {p.name for p in built_dir.iterdir()} == expected_names

        fb_stock = (stock_dir / "ffboot.bin").read_bytes()
        fb_built = (built_dir / "ffboot.bin").read_bytes()
        assert len(fb_stock) == len(fb_built)

        expected = bytearray(fb_stock)
        for p_lo, p_hi, data in checked_payloads:
            if fb_stock[p_lo:p_hi] != bytes(len(data)):
                raise ValueError(f"Stock boot region not clear at {p_lo:#x}")
            expected[p_lo:p_hi] = data
        for w in all_words:
            a, o, n = int(w["address"]), int(w["old"]), int(w["new"])
            got = struct.unpack_from("<I", expected, a)[0]
            assert got == o, f"ffboot stock mismatch @ {a:#x}: got {got:#x}, want {o:#x}"
            struct.pack_into("<I", expected, a, n)
        assert bytes(expected) == fb_built, "Unapproved byte delta detected in ffboot.bin!"

        mi_stock = (stock_dir / "marble_init.bin").read_bytes()
        mi_built = (built_dir / "marble_init.bin").read_bytes()
        assert len(mi_stock) == len(mi_built)
        mi_diffs = [i for i, (a, b) in enumerate(zip(mi_stock, mi_built, strict=True)) if a != b]
        assert mi_diffs, "marble_init.bin did not update ffboot.bin CRC32!"
        crc_stock = struct.pack("<I", zlib.crc32(fb_stock) & 0xFFFFFFFF)
        crc_built = struct.pack("<I", zlib.crc32(fb_built) & 0xFFFFFFFF)

        # Locate the XP5 SETUP_SD_REQUEST header (ABI 3 carries CRC32 + 16-entry 64 KiB zero-run table).
        req_needle = struct.pack("<QQ", 3, len(fb_stock)) + crc_stock
        req_off = mi_stock.find(req_needle)
        zero_run_offsets = []
        if req_off >= 0 and mi_stock.find(req_needle, req_off + 1) == -1:
            stock_runs = _xp5_zero_runs(fb_stock)
            built_runs = _xp5_zero_runs(fb_built)
            assert mi_stock[req_off + 48 : req_off + 312] == _pack_xp5_zero_runs(stock_runs), (
                f"marble_init.bin stock zero-run table mismatch @ {req_off + 48:#x}"
            )
            expected_mi = bytearray(mi_stock)
            expected_mi[req_off + 16 : req_off + 20] = crc_built
            expected_mi[req_off + 48 : req_off + 312] = _pack_xp5_zero_runs(built_runs)
            assert bytes(expected_mi) == mi_built, (
                f"Unapproved byte delta detected in marble_init.bin! diffs={mi_diffs}"
            )
            # Prove the bootloader will NOT zero-fill over any injected RAM payload.
            zero_run_offsets = [i for i in mi_diffs if i >= req_off + 48]
            for p_lo, p_hi, _ in checked_payloads:
                for r_off, r_len in built_runs:
                    assert p_hi <= r_off or p_lo >= r_off + r_len, (
                        f"marble_init zero-run [{r_off:#x}, {r_off + r_len:#x}) overlaps payload [{p_lo:#x}, {p_hi:#x})"
                    )
        else:
            assert not all_payloads, "Payload build requires XP5 Request ABI 3 zero-run verification"
            assert mi_diffs[-1] - mi_diffs[0] < 4, f"marble_init diff > 4 B: {mi_diffs}"
            assert any(
                mi_stock[i : i + 4] == crc_stock and mi_built[i : i + 4] == crc_built
                for i in range(max(0, mi_diffs[-1] - 3), mi_diffs[0] + 1)
            ), "marble_init.bin CRC32 does not match ffboot.bin!"

        if out_dir.exists() and not all_payloads:
            shutil.rmtree(out_dir)
        built_dir.rename(out_dir)

        zip_path: Path | None = None
        if zip_name:
            zip_path = out_dir.parent / zip_name
            with zipfile.ZipFile(zip_path, "x" if all_payloads else "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(out_dir.iterdir()):
                    zf.write(p, arcname=p.name)
            with zipfile.ZipFile(zip_path) as zf:
                assert set(zf.namelist()) == expected_names and zf.testzip() is None

    return {
        "out_dir": str(out_dir),
        "zip_path": str(zip_path) if zip_path else None,
        "manifest_sha256": sha256_file(patch_json),
        "unapproved_ffboot_bytes": 0,
        "marble_init_crc_offsets": [i for i in mi_diffs if i not in zero_run_offsets],
        "marble_init_zero_run_offsets": zero_run_offsets,
        "files": [
            {"file": p.name, "size": p.stat().st_size, "sha256": sha256_file(p)}
            for p in sorted(out_dir.iterdir())
        ],
    }
