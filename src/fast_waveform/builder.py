"""Clean-room builder for GFX100 II All-Scopes 30 fps Boost (30 ms / up to 30 fps; v2.50 & v2.51).

Clamps the stock refresh interval from `200 ms` (~5 fps) down to `30 ms` (up to 30 fps at
30/60 Hz input events, 24 fps at 24 Hz input events) for ALL four active scope modes —
white Waveform (`mode=1`), White Parade (`mode=2`), RGB Parade (`mode=3`), and Vectorscope
(`mode=4`) — by installing a single Section 5 branch at their unique convergence point
`0x034DC9B0` after verifying a 32-byte version-specific instruction fingerprint at boot.

Preserves 100% of stock calculation parameters, all 4 layouts/sizes/positions, native Fujifilm
menu controls, busy-flag non-reentrancy protection, resource-failure retry, timer wraparound
handling, and OFF (`mode=0`) / invalid-mode bypass, while re-encoding `adrp x0, #0x5b25000`
relative to the Section 4 cave PC.

Standalone Slot 2 module: hooks the Section 5 boot call (`0x015D71FC` on v2.50 /
`0x015D7204` on v2.51) and places its 176-byte cave at `[0x016F5F00, 0x016F5FB0)`.
"""

from __future__ import annotations

import io
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from elftools.elf.elffile import ELFFile

from ..aarch64 import (
    CAVE_END,
    HAZARD_RANGES,
    SEC4_RX_HI,
    SEC4_RX_LO,
    disasm_block,
    enc_adrp,
    enc_b,
    enc_bl,
    find_range_overlaps,
    validate_cave_instructions,
)
from ..firmware_dat import FirmwareImage

HERE = Path(__file__).resolve().parent
WAVE_ASM = HERE / "wave.S"

DEFAULT_WAVE_MS = 30
SUPPORTED_WAVE_MS = (30, 60)

# Section 4 cave placement (176 bytes inside the all-zero RX tail [0x016F5F00, 0x016F6000))
CAVE_ADDR = CAVE_END - 0x100  # 0x016F5F00

# Section 5 all-scopes convergence anchor (identical VA in v2.50 & v2.51)
WAVE_FINGERPRINT_START = 0x034DC9A0           # 32-byte version-specific fingerprint [0x034DC9A0..0x034DC9C0)
WAVE_SITE_ADDR = 0x034DC9B0                   # Unique convergence point (stock `adrp x0, #0x5b25000`)
WAVE_CONTINUE_ADDR = WAVE_SITE_ADDR + 4       # 0x034DC9B4 (`ldr w2, [x0, #0x71c]`)
LAST_TICK_PAGE_ADDR = 0x05B25000              # Page restored by cave-relocated ADRP

# ELF relocation types for AArch64 ADRP / B / BL
R_AARCH64_ADR_PREL_PG_HI21 = 275
R_AARCH64_JUMP26 = 282
R_AARCH64_CALL26 = 283


@dataclass(frozen=True)
class FastWaveformLayout:
    version: str
    boot_call_addr: int
    load_section5_addr: int
    config_reader16_addr: int
    mmu_rx_check_addr: int


LAYOUTS: Dict[str, FastWaveformLayout] = {
    "2.50": FastWaveformLayout(
        version="2.50",
        boot_call_addr=0x015D71FC,
        load_section5_addr=0x0158F288,
        config_reader16_addr=0x0158E510,
        mmu_rx_check_addr=0x015D8224,
    ),
    "2.51": FastWaveformLayout(
        version="2.51",
        boot_call_addr=0x015D7204,
        load_section5_addr=0x0158F290,
        config_reader16_addr=0x0158E518,
        mmu_rx_check_addr=0x015D822C,
    ),
}


def _require(ok: bool, detail: object) -> None:
    if not ok:
        raise ValueError(str(detail))


def assemble_wave_s(
    version: str = "2.50",
    expected_fingerprint: bytes | None = None,
    wave_ms: int = DEFAULT_WAVE_MS,
    tail_install: bool = False,
) -> Tuple[bytes, int, int]:
    """Assemble `wave.S` via clang, patch relocations, and verify zero FP/SIMD usage.

    Returns `(cave_bytes, sec5_branch_word, wave_limit_va)`.
    """
    if version not in LAYOUTS:
        raise ValueError(f"Unsupported firmware version for fast-waveform: {version}")
    if wave_ms not in SUPPORTED_WAVE_MS:
        raise ValueError(f"Unsupported Waveform interval: {wave_ms} ms (supported: {SUPPORTED_WAVE_MS})")

    layout = LAYOUTS[version]
    clang_bin = shutil.which("clang")
    if clang_bin is None:
        raise RuntimeError(
            "`clang` is required on PATH to assemble `src/fast_waveform/wave.S` "
            "(macOS: `xcode-select --install`, Linux: `sudo apt install clang`, "
            "Windows: `winget install LLVM.LLVM`)."
        )

    defsyms = [f"-Wa,--defsym,WAVE_MS={wave_ms}"]
    if tail_install:
        defsyms.append("-Wa,--defsym,TAIL_INSTALL=1")

    with tempfile.TemporaryDirectory(prefix="ogfx_wave_") as td:
        obj_path = Path(td) / "wave.o"
        proc = subprocess.run(
            [
                clang_bin,
                "--target=aarch64-none-elf",
                *defsyms,
                "-x",
                "assembler",
                "-c",
                str(WAVE_ASM),
                "-o",
                str(obj_path),
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"clang assemble failed for wave.S:\n{proc.stderr}")
        obj_bytes = obj_path.read_bytes()
    elf = ELFFile(io.BytesIO(obj_bytes))
    symtab = elf.get_section_by_name(".symtab")
    syms = {s.name: int(s["st_value"]) for s in symtab.iter_symbols() if s["st_shndx"] != "SHN_UNDEF"}
    code = bytearray(elf.get_section_by_name(".text").data())

    _require(syms.get("install") == 0, "install label must start at offset 0")
    _require(SEC4_RX_LO <= CAVE_ADDR and CAVE_ADDR + len(code) <= CAVE_END, "fast-waveform cave out of bounds")
    _require(syms["expected"] + 32 == len(code), "unexpected fingerprint table size")
    _require(struct.unpack_from("<I", code, syms["site_base"])[0] == WAVE_FINGERPRINT_START, "site_base mismatch")

    targets = {
        "wave_continue": (R_AARCH64_JUMP26, enc_b, WAVE_CONTINUE_ADDR),
        "last_tick_page": (
            R_AARCH64_ADR_PREL_PG_HI21,
            lambda pc, page: enc_adrp(pc, 0, page),
            LAST_TICK_PAGE_ADDR,
        ),
    }
    if not tail_install:
        targets["load_section5"] = (R_AARCH64_CALL26, enc_bl, layout.load_section5_addr)

    rela = elf.get_section_by_name(".rela.text")
    _require(rela is not None, "missing .rela.text relocations in wave.S")
    for rel in rela.iter_relocations():
        sym_name = symtab.get_symbol(rel["r_info_sym"]).name
        _require(sym_name in targets, f"unexpected relocation symbol: {sym_name}")
        want_type, encoder, target_va = targets.pop(sym_name)
        off = int(rel["r_offset"])
        _require(
            rel["r_info_type"] == want_type and rel["r_addend"] == 0 and off < syms["code_end"],
            f"unexpected relocation for {sym_name} @ +{off:#x}",
        )
        if want_type == R_AARCH64_ADR_PREL_PG_HI21:
            orig_word = struct.unpack_from("<I", code, off)[0]
            _require((orig_word & 0x9F00001F) == 0x90000000, f"ADRP target register is not x0 @ +{off:#x}")
        struct.pack_into("<I", code, off, encoder(CAVE_ADDR + off, target_va))
    _require(not targets, f"unresolved external targets: {sorted(targets)}")

    limit_va = CAVE_ADDR + syms["wave_limit"]
    branch_word = enc_b(WAVE_SITE_ADDR, limit_va)
    struct.pack_into("<I", code, syms["new_branch"], branch_word)

    if expected_fingerprint is not None:
        _require(len(expected_fingerprint) == 32, "fingerprint must be 32 bytes")
        code[syms["expected"] :] = expected_fingerprint

    body = bytes(code[: syms["code_end"]])
    errors = validate_cave_instructions(CAVE_ADDR, body, require_no_fp=True)
    _require(not errors, errors)

    # Disassembly sanity check on the hot clamp path (`wave_limit`)
    limit_ops = disasm_block(limit_va, bytes(code[syms["wave_limit"] : syms["code_end"]]))
    hex_ms = f"#{wave_ms:#x}" if wave_ms >= 10 else f"#{wave_ms}"
    _require(
        limit_ops[limit_va] == f"cmp w1, {hex_ms}"
        and limit_ops[limit_va + 4].startswith("b.ls ")
        and limit_ops[limit_va + 8] == f"mov w1, {hex_ms}"
        and limit_ops[limit_va + 12] == f"adrp x0, #{LAST_TICK_PAGE_ADDR:#x}"
        and limit_ops[limit_va + 16] == f"b #{WAVE_CONTINUE_ADDR:#x}",
        f"unexpected wave_limit disassembly: {limit_ops}",
    )
    return bytes(code), branch_word, limit_va


def _verify_stock_anchors(gfx: FirmwareImage, layout: FastWaveformLayout) -> Tuple[bytes, int]:
    """Verify stock Section 5 scope fingerprint, Section 4 boot call, and RX MMU mapping."""
    original = gfx.read(WAVE_FINGERPRINT_START, 32)
    want_words = (
        0x540002C1,
        0x529079C0,
        enc_bl(WAVE_FINGERPRINT_START + 8, layout.config_reader16_addr),
        0x12003C01,
        0xB0013240,
        0xB9471C02,
        0x4B020282,
        0x6B01005F,
    )
    _require(struct.unpack("<8I", original) == want_words, "stock Waveform instruction fingerprint mismatch")
    _require(gfx.unpack("<I", WAVE_FINGERPRINT_START + 32)[0] == 0x540001C2, "stock Waveform branch exit mismatch")

    old_hook = enc_bl(layout.boot_call_addr, layout.load_section5_addr)
    _require(gfx.unpack("<I", layout.boot_call_addr)[0] == old_hook, "Section 5 boot call mismatch")
    _require(gfx.unpack("<I", layout.boot_call_addr + 4)[0] == 0x2A0003F8, "Section 5 boot return mismatch")
    ops = list(disasm_block(layout.mmu_rx_check_addr, gfx.read(layout.mmu_rx_check_addr, 24)).values())
    _require(
        ops[:5] == ["mov w2, #7", "adrp x1, #0x16f6000", "add x1, x1, #0", "adrp x0, #0x11c1000", "add x0, x0, #0"]
        and ops[5].startswith("bl "),
        f"Section 4 RX MMU check failed: {ops}",
    )
    return original, old_hook


def build_fast_waveform(
    gfx: FirmwareImage,
    version: str = "2.50",
    wave_ms: int = DEFAULT_WAVE_MS,
) -> Tuple[List[dict], dict]:
    """Build and verify the 45-word standalone Fast Waveform Section 4 patch manifest."""
    if version not in LAYOUTS:
        raise ValueError(f"Unsupported firmware version for fast-waveform: {version}")
    layout = LAYOUTS[version]
    original, old_hook = _verify_stock_anchors(gfx, layout)

    # Assemble standalone cave, confirm all-zero destination & zero hazard overlap
    code, branch_word, limit_va = assemble_wave_s(
        version=version, expected_fingerprint=original, wave_ms=wave_ms, tail_install=False
    )
    _require(gfx.read(CAVE_ADDR, len(code)) == bytes(len(code)), f"Section 4 cave @ {CAVE_ADDR:#x} is not zero")
    spans = [
        (layout.boot_call_addr, layout.boot_call_addr + 4),
        (CAVE_ADDR, CAVE_ADDR + len(code)),
        (WAVE_SITE_ADDR, WAVE_SITE_ADDR + 4),
    ]
    overlaps = find_range_overlaps(spans, HAZARD_RANGES)
    _require(not overlaps, f"fast-waveform overlaps hazard range: {overlaps}")

    # Emit ordered Section 4 patch words (identical format & byte order to verified v0.2 manifests)
    words: List[dict] = [
        {
            "address": layout.boot_call_addr,
            "old": old_hook,
            "new": enc_bl(layout.boot_call_addr, CAVE_ADDR),
        }
    ]
    for idx, (word,) in enumerate(struct.iter_unpack("<I", code)):
        if word:
            addr = CAVE_ADDR + 4 * idx
            _require(SEC4_RX_LO <= addr < SEC4_RX_HI, f"patch word outside RX range: {addr:#x}")
            words.append({"address": addr, "old": 0, "new": word})

    meta = {
        "version": version,
        "wave_ms": wave_ms,
        "all_scopes": True,
        "nominal_max_fps": 30 if wave_ms == 30 else 15,
        "words": len(words),
        "boot_hook_va": hex(layout.boot_call_addr),
        "cave_start": hex(CAVE_ADDR),
        "cave_end": hex(CAVE_ADDR + len(code)),
        "wave_limit_va": hex(limit_va),
        "sec5_site_va": hex(WAVE_SITE_ADDR),
        "sec5_branch_word": hex(branch_word),
        "adrp_target_page": hex(LAST_TICK_PAGE_ADDR),
        "standalone": True,
    }
    return words, meta


def build_fast_waveform_tail(
    gfx: FirmwareImage,
    version: str = "2.50",
    wave_ms: int = DEFAULT_WAVE_MS,
) -> Tuple[List[dict], dict]:
    """Build and verify the 40-word tail-chained Fast Waveform cave block for unified R3 bundling.

    Does NOT emit the Section 5 boot hook (`0x015D71FC`); instead, R3's trampoline tail-branches
    directly to `CAVE_ADDR` (`0x016F5F00`) with `load_section5`'s return status preserved in `w19`.
    """
    if version not in LAYOUTS:
        raise ValueError(f"Unsupported firmware version for fast-waveform: {version}")
    layout = LAYOUTS[version]
    original, _old_hook = _verify_stock_anchors(gfx, layout)

    code, branch_word, limit_va = assemble_wave_s(
        version=version, expected_fingerprint=original, wave_ms=wave_ms, tail_install=True
    )
    _require(gfx.read(CAVE_ADDR, len(code)) == bytes(len(code)), f"Section 4 cave @ {CAVE_ADDR:#x} is not zero")
    spans = [
        (CAVE_ADDR, CAVE_ADDR + len(code)),
        (WAVE_SITE_ADDR, WAVE_SITE_ADDR + 4),
    ]
    overlaps = find_range_overlaps(spans, HAZARD_RANGES)
    _require(not overlaps, f"fast-waveform tail overlaps hazard range: {overlaps}")

    words: List[dict] = []
    for idx, (word,) in enumerate(struct.iter_unpack("<I", code)):
        if word:
            addr = CAVE_ADDR + 4 * idx
            _require(SEC4_RX_LO <= addr < SEC4_RX_HI, f"patch word outside RX range: {addr:#x}")
            words.append({"address": addr, "old": 0, "new": word})

    meta = {
        "version": version,
        "wave_ms": wave_ms,
        "all_scopes": True,
        "nominal_max_fps": 30 if wave_ms == 30 else 15,
        "words": len(words),
        "cave_start": hex(CAVE_ADDR),
        "cave_end": hex(CAVE_ADDR + len(code)),
        "wave_limit_va": hex(limit_va),
        "sec5_site_va": hex(WAVE_SITE_ADDR),
        "sec5_branch_word": hex(branch_word),
        "adrp_target_page": hex(LAST_TICK_PAGE_ADDR),
        "standalone": False,
    }
    return words, meta
