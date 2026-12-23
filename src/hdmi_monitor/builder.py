"""Clean-room Open Gate HDMI 4:3 centered monitoring builder (GFX100 II v2.50 / v2.51).

Two assembly modes:
  1. `assemble_hdmi_leaf(gfx, cave_addr, next_target)` — verbatim 328 B Section-4 leaf installer
     with full 32-byte MOVDC fingerprint verification at `0x034CC930` (used whenever `raw-a` is
     not co-installed, matching the verified R3 HDMI test01 layout bit-for-bit).
  2. `assemble_hdmi_sec5_runtime(gfx, runtime_va)` — ultra-compact 168 B Section-5 runtime
     payload (`select_window` + non-zero `windows` prefix; trailing 20 zero bytes live in the
     verified all-zero Section-5 tail) for zero-conflict 6-in-1 LZSS packing alongside `raw-a`.
"""

from __future__ import annotations

import io
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from elftools.elf.elffile import ELFFile

from ..aarch64 import disasm_block, enc_adrp, enc_b, validate_cave_instructions
from ..firmware_dat import FirmwareImage

HERE = Path(__file__).resolve().parent
MONITOR_S = HERE / "monitor.S"


def _assemble_aarch64(src_path: Optional[Path] = None, src_text: Optional[str] = None) -> bytes:
    """Assemble AArch64 gas source to an ELF object via temp file (Windows/Linux/macOS safe)."""
    clang_bin = shutil.which("clang")
    if clang_bin is None:
        raise RuntimeError(
            "`clang` is required on PATH to assemble `src/hdmi_monitor/monitor.S` "
            "(macOS: `xcode-select --install`, Linux: `sudo apt install clang`, "
            "Windows: `winget install LLVM.LLVM`)."
        )
    with tempfile.TemporaryDirectory(prefix="ogfx_hdmi_") as td:
        td_path = Path(td)
        asm_path = src_path
        if asm_path is None:
            assert src_text is not None
            asm_path = td_path / "hdmi.S"
            asm_path.write_text(src_text, encoding="utf-8")
        obj_path = td_path / "hdmi.o"
        proc = subprocess.run(
            [
                clang_bin,
                "--target=aarch64-none-elf",
                "-x",
                "assembler",
                "-c",
                str(asm_path),
                "-o",
                str(obj_path),
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"clang assemble failed:\n{proc.stderr}")
        return obj_path.read_bytes()

HDMI_SITE = 0x034CC930
HDMI_STOCK_WORD = 0x2A1303F3  # `mov w19, w19`
HDMI_LEAF_BASE = 0x016F5D38
HDMI_LEAF_CAP = 0x016F5F00 - HDMI_LEAF_BASE  # 456 B
INSN_RET = 0xD65F03C0
MOVIE_PAGE_VA = 0x0297C000


def assemble_hdmi_leaf(
    gfx: FirmwareImage,
    *,
    cave_addr: int = HDMI_LEAF_BASE,
    next_target: Optional[int] = None,
) -> Tuple[bytes, int, int, int]:
    """Assemble the 328 B Section-4 HDMI 4:3 leaf installer + selector.

    Returns `(blob, branch_word, next_insn_va, select_va)`.
    If `next_target` is None, the `next:` instruction is emitted as `ret` (can later be rewritten
    by the modular composer to branch to the next leaf).
    """
    obj = _assemble_aarch64(src_path=MONITOR_S)
    elf = ELFFile(io.BytesIO(obj))
    symbols = elf.get_section_by_name(".symtab")
    loc = {s.name: s["st_value"] for s in symbols.iter_symbols() if s["st_shndx"] != "SHN_UNDEF"}
    blob = bytearray(elf.get_section_by_name(".text").data())

    if loc["install"] != 0 or len(blob) > HDMI_LEAF_CAP:
        raise ValueError(f"HDMI leaf layout/size error: len={len(blob)} cap={HDMI_LEAF_CAP}")
    if gfx.read(cave_addr, len(blob)) != bytes(len(blob)):
        raise ValueError(f"HDMI cave {cave_addr:#x}+{len(blob)} is non-zero in stock firmware")

    next_insn_va = cave_addr + loc["next"]
    for rel in elf.get_section_by_name(".rela.text").iter_relocations():
        off = rel["r_offset"]
        name = symbols.get_symbol(rel["r_info_sym"]).name
        if rel["r_info_type"] != 282 or rel["r_addend"] != 0:
            raise ValueError(f"Unexpected relocation in monitor.S: {rel}")
        if name == "next_target":
            word = enc_b(cave_addr + off, next_target) if next_target is not None else INSN_RET
            struct.pack_into("<I", blob, off, word)
        elif name == "resume":
            struct.pack_into("<I", blob, off, enc_b(cave_addr + off, HDMI_SITE + 4))
        else:
            raise ValueError(f"Unknown relocation symbol in monitor.S: {name}")

    if struct.unpack_from("<I", blob, loc["site"])[0] != HDMI_SITE:
        raise ValueError("monitor.S site mismatch")
    if gfx.unpack("<I", HDMI_SITE)[0] != HDMI_STOCK_WORD:
        raise ValueError(f"Unexpected MOVDC instruction @ {HDMI_SITE:#x}")

    select_va = cave_addr + loc["select_window"]
    branch = enc_b(HDMI_SITE, select_va)
    struct.pack_into("<I", blob, loc["branch"], branch)
    blob[loc["expected"] : loc["expected"] + 32] = gfx.read(HDMI_SITE, 32)

    code = bytes(blob[: loc["code_end"]])
    disasm_block(cave_addr, code)
    errs = validate_cave_instructions(cave_addr, code, require_no_fp=True)
    if errs:
        raise ValueError(f"HDMI leaf instruction audit failed: {errs}")
    return bytes(blob), branch, next_insn_va, select_va


def assemble_hdmi_sec5_runtime(
    gfx: FirmwareImage,
    runtime_va: int,
) -> Tuple[bytes, int, int]:
    """Assemble the compact 168 B Section-5 runtime (`select_window` + non-zero `windows` prefix).

    Used when co-packed with `raw-a` via LZSS into the contiguous Section-5 page `[0x02D13060, 0x02D14000)`.
    Uses `adrp x0, #0x297c000` (identical to stock video stubs, eliminating the 4 B `movie_page` literal),
    and trims the 20 trailing zero bytes of `windows[1]` (which the boot decompressor explicitly zeroes).

    Returns `(runtime_bytes_168, old_word, new_branch_word)`.
    """
    if gfx.unpack("<I", HDMI_SITE)[0] != HDMI_STOCK_WORD:
        raise ValueError(f"Unexpected MOVDC instruction @ {HDMI_SITE:#x}")

    src = """
.text
select_window:
    ldr w0, [sp, #0x6c]
    cmp w0, #2
    b.ne original
    adrp x0, movie_page_sym
    ldr w2, [x0, #0x28]
    cmp w2, #0x2d
    b.ne original
    ldr w2, [x0, #0x13c]
    cmp w2, #15
    b.ne original
    ldr w2, [x0, #0x144]
    cmp w2, #1
    b.ne original
    ldr w2, [x0, #0x690]
    sub w2, w2, #1
    cmp w2, #3
    b.hi original
    ldr w2, [x0, #0x6e4]
    cbnz w2, original
    ldr w0, [sp, #0x90]
    cmp w0, #7
    b.hi original
    ldr w0, [sp, #0x8c]
    cmp w0, #1
    b.hi original
    adr x1, windows
    mov w19, w0
original:
    mov w19, w19
    b resume
code_end:
windows:
    .word 240, 0, 1440, 1080, 0, 0, 0, 0, 0
    .word 480, 0, 2880, 2160
"""
    obj = _assemble_aarch64(src_text=src)
    elf = ELFFile(io.BytesIO(obj))
    symbols = elf.get_section_by_name(".symtab")
    loc = {s.name: s["st_value"] for s in symbols.iter_symbols() if s["st_shndx"] != "SHN_UNDEF"}
    blob = bytearray(elf.get_section_by_name(".text").data())
    if loc["select_window"] != 0 or len(blob) != 168:
        raise ValueError(f"Unexpected compact HDMI runtime size: {len(blob)} (expected 168)")

    for rel in elf.get_section_by_name(".rela.text").iter_relocations():
        off = rel["r_offset"]
        name = symbols.get_symbol(rel["r_info_sym"]).name
        rtype = rel["r_info_type"]
        if name == "movie_page_sym" and rtype == 275:
            struct.pack_into("<I", blob, off, enc_adrp(runtime_va + off, 0, MOVIE_PAGE_VA))
        elif name == "resume" and rtype == 282:
            struct.pack_into("<I", blob, off, enc_b(runtime_va + off, HDMI_SITE + 4))
        else:
            raise ValueError(f"Unexpected compact HDMI reloc: {name} type={rtype}")

    code = bytes(blob[: loc["code_end"]])
    disasm_block(runtime_va, code)
    errs = validate_cave_instructions(runtime_va, code, require_no_fp=True)
    if errs:
        raise ValueError(f"Compact HDMI runtime instruction audit failed: {errs}")
    branch = enc_b(HDMI_SITE, runtime_va)
    return bytes(blob), HDMI_STOCK_WORD, branch


def build_hdmi_standalone_words(
    gfx: FirmwareImage,
    version: str = "2.50",
) -> Tuple[List[dict], dict]:
    """Build a minimal standalone Section-4 manifest for HDMI 4:3 (uses a 48 B Section-5 trampoline)."""
    from ..video_layout import video_layout

    layout = video_layout(gfx, version)
    blob, branch, _next_va, select_va = assemble_hdmi_leaf(gfx, cave_addr=HDMI_LEAF_BASE, next_target=None)

    # Minimal 48-byte Section-5 trampoline at 0x016F5400..0x016F5430
    tramp_va = 0x016F5400
    if gfx.read(tramp_va, 48) != bytes(48):
        raise ValueError(f"Minimal trampoline range {tramp_va:#x}+48 non-zero in v{version}")
    from ..aarch64 import enc_bl

    boot_old = enc_bl(layout.sec5_hook_addr, layout.sec5_loader_target)
    if gfx.unpack("<I", layout.sec5_hook_addr)[0] != boot_old:
        raise ValueError(f"Unexpected Section-5 loader call @ {layout.sec5_hook_addr:#x}")

    tramp_insns = [
        0xA9BE7BFD,                                         # stp x29, x30, [sp, #-0x20]!
        0xF9000BF3,                                         # str x19, [sp, #0x10]
        enc_bl(tramp_va + 0x08, layout.sec5_loader_target), # bl load_section5
        0x2A0003F3,                                         # mov w19, w0
        0x35000080,                                         # cbnz w0, #done
        enc_bl(tramp_va + 0x14, HDMI_LEAF_BASE),            # bl hdmi_install
        0xD5033B9F,                                         # dsb ish
        0xD5033FDF,                                         # isb
        0x2A1303E0,                                         # mov w0, w19
        0xF9400BF3,                                         # ldr x19, [sp, #0x10]
        0xA8C27BFD,                                         # ldp x29, x30, [sp], #0x20
        INSN_RET,                                           # ret
    ]
    tramp_blob = struct.pack(f"<{len(tramp_insns)}I", *tramp_insns)
    errs = validate_cave_instructions(tramp_va, tramp_blob, require_no_fp=True)
    if errs:
        raise ValueError(f"Minimal trampoline audit failed: {errs}")

    by_addr: Dict[int, Tuple[int, int]] = {
        layout.sec5_hook_addr: (boot_old, enc_bl(layout.sec5_hook_addr, tramp_va)),
    }
    for i, w in enumerate(tramp_insns):
        by_addr[tramp_va + i * 4] = (0, w)
    for i, (w,) in enumerate(struct.iter_unpack("<I", blob)):
        if w != 0:
            by_addr[HDMI_LEAF_BASE + i * 4] = (0, w)

    words = [{"address": a, "old": by_addr[a][0], "new": by_addr[a][1]} for a in sorted(by_addr)]
    meta = {
        "version": version,
        "site": hex(HDMI_SITE),
        "branch": hex(branch),
        "select_va": hex(select_va),
        "bytes": len(blob),
        "words": len(words),
    }
    return words, meta
