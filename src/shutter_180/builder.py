"""Clean-room builder for GFX100 II reload-safe 180-degree shutter angle follow (v2.50 & v2.51).

Assembles `follow.S` with `clang -target aarch64-none-elf`, verifies every stock anchor,
MMU permission mapping, zero-filled cave gap, zero FP/SIMD usage, and volatile RAM tail word
(`0x01DF5FFC`) against the user's locally unpacked official `GXUP0006.DAT`.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple

from elftools.elf.elffile import ELFFile

from ..aarch64 import (
    HAZARD_RANGES,
    SEC4_INIT_HI,
    SEC4_RX_HI,
    SEC4_RX_LO,
    decode_b_target,
    disasm_block,
    enc_b,
    enc_bl,
    find_range_overlaps,
    validate_cave_instructions,
)
from ..firmware_dat import FirmwareImage

HERE = Path(__file__).resolve().parent
FOLLOW_ASM = HERE / "follow.S"

STATE_VA = 0x01DF5FFC  # naturally aligned 4-byte word at initialized RW tail of stream_00

# SHA-256 digests of the three stock instruction blocks repacked in-place by follow.S
REPACKED: Dict[int, Tuple[int, str]] = {
    0x0142283C: (0x160, "53d47916f71fddd610a05d01db6af925b364fa31afb3253488c82ad104d31a0e"),
    0x014229BC: (0x74, "e34ad36e0a701475b8567a367e43a147dc264eb98ff8cf087ead820cfdba09a3"),
    0x01422A58: (0x18, "298d1e62db7a62303ef4ef10da9f02d5a9fd3f7fd7258a0ea00d9b263715381f"),
}

CODE_RANGES: Dict[int, int] = {
    0x016EA6EC: 20,
    0x016EB7DC: 36,
    0x016EB8E4: 28,
    0x016EBC84: 60,
    0x016F53F0: 16,
}

INLINE_STOCK: Dict[int, Tuple[int, ...]] = {
    0x013D4E4C: (0xF000AE61, 0x913B2021, 0x9141DC21),
    0x01419DBC: (0x52800001, 0x52800000),
    0x01419DCC: (0x52800001, 0x52800000),
    0x01419A64: (0x39011FFF, 0x39011BFF),
    0x0141A290: (0xD000AB13, 0xB9402A60, 0x97FFB589),
    0x0141B89C: (0x34005900,),
    0x0141C3B4: (0x97FEE90F, 0x17FFFD37, 0x9000AB00, 0x9100A001, 0xB9400421, 0xB9402800),
}
ORIGINAL_INLINE: Dict[int, int] = {
    a + 4 * i: value for a, words in INLINE_STOCK.items() for i, value in enumerate(words)
}

DATA_LITERALS: Dict[int, bytes] = {
    0x016EB724: struct.pack("<I", 0x0301B6D4),
    0x016EBE94: struct.pack("<I", 0x0301B7E0),
    0x016EBAB8: bytes((0, 0, 43, 43, 44, 45, 48, 49)),
}

HOOKS: Dict[int, Tuple[int, int]] = {
    0x01419E60: (enc_bl(0x01419E60, 0x01405E1C), enc_bl(0x01419E60, 0x016EB8E4)),
    0x0141A280: (0xD000AB00, 0x510006D6),  # sub w22, w22, #1
    0x0141A284: (0xB9402800, 0xB9402A60),  # ldr w0, [x19, #0x28]
    0x0141A868: (enc_b(0x0141A868, 0x0141A290), enc_b(0x0141A868, 0x016EA6EC)),
}

# Reserved windows owned by hazards, Open Gate 24P, or Oversampled 4K
RESERVED_RANGES: Tuple[Tuple[int, int], ...] = (
    *HAZARD_RANGES,
    (0x016F5368, 0x016F53F0),  # og-24p pre-trampoline cave
    (0x016F5400, 0x016F6000),  # og-24p + oversampled-4k trampoline & stubs
    (0x01B32450 + 13 * 40, 0x01B32450 + 14 * 40),
    (0x01C7E638 + 120 * 64, 0x01C7E638 + 132 * 64),
    (0x03869608 + 17 * 8, 0x03869608 + 21 * 8),
)


def _require(ok: bool, detail: object) -> None:
    if not ok:
        raise ValueError(str(detail))


def assemble_follow_s() -> Dict[int, bytes]:
    """Assemble `follow.S` via clang and verify all section bounds, branches, and 0 FP/SIMD."""
    clang_bin = shutil.which("clang")
    if clang_bin is None:
        raise RuntimeError(
            "`clang` is required on PATH to assemble `src/shutter_180/follow.S` "
            "(macOS: `xcode-select --install`, Linux: `sudo apt install clang`, "
            "Windows: `winget install LLVM.LLVM`)."
        )
    with tempfile.TemporaryDirectory(prefix="ogfx_shutter_") as td:
        obj_path = Path(td) / "follow.o"
        proc = subprocess.run(
            [
                clang_bin,
                "--target=aarch64-none-elf",
                "-x",
                "assembler",
                "-c",
                str(FOLLOW_ASM),
                "-o",
                str(obj_path),
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"clang assemble failed for follow.S:\n{proc.stderr}")
        obj_bytes = obj_path.read_bytes()
    elf = ELFFile(io.BytesIO(obj_bytes))
    _require(
        not any(s["sh_type"] in ("SHT_REL", "SHT_RELA") for s in elf.iter_sections()),
        "unresolved ELF relocations in follow.S",
    )
    section = elf.get_section_by_name(".text").data()
    origin = min(INLINE_STOCK)
    used = bytearray(len(section))
    parts: Dict[int, bytes] = {}
    lines: Dict[int, str] = {}

    ranges = {
        **CODE_RANGES,
        **{a: len(v) for a, v in DATA_LITERALS.items()},
        **{a: 4 * len(v) for a, v in INLINE_STOCK.items()},
        **{a: size for a, (size, _) in REPACKED.items()},
    }
    for address, size in ranges.items():
        off = address - origin
        part = section[off : off + size]
        _require(len(part) == size and not any(used[off : off + size]), f"overlapping/truncated range {address:#x}")
        used[off : off + size] = part
        parts[address] = part
        if address in DATA_LITERALS:
            _require(part == DATA_LITERALS[address], f"literal mismatch @ {address:#x}")
        else:
            errors = validate_cave_instructions(address, part, require_no_fp=True)
            _require(not errors, errors)
            lines.update(disasm_block(address, part))
    _require(bytes(used) == section, "assembly emitted outside designated ranges")

    allowed_targets = {
        0x01405E1C, 0x01422828, 0x013D67F0, 0x0141A29C, 0x014078BC, 0x0141B894,
        0x011F68D8, 0x011F3604, 0x011F6978, 0x011F6938, 0x01422814, 0x01422A30,
        0x01422A84, 0x011F59D4,
    }
    for pc, op in lines.items():
        if op.startswith(("b ", "bl ", "b.", "cbnz ", "cbz ")):
            _require(int(op.split("#")[1], 16) in (lines.keys() | allowed_targets), f"unexpected branch {(hex(pc), op)}")

    for pc, op in {
        0x014228FC: "adrp x19, #0x1df5000",
        0x01422900: "ldr w20, [x19, #0xffc]",
        0x01422974: "str wzr, [x19, #0xffc]",
        0x0142298C: "adrp x20, #0x1df5000",
        0x01422990: "str w3, [x20, #0xffc]",
        0x01422A64: "adrp x3, #0x1df5000",
        0x01422A20: "ldr w0, [x3, #0xffc]",
        0x01422A28: "strh w1, [x3, #0xffe]",
        0x0141C3C4: "adrp x0, #0x297c000",
        0x0141C3C8: "ldp w0, w1, [x0, #0x28]",
        0x016EBC90: "adrp x20, #0x2a16000",
        0x016F53F0: "adr x20, #0x16ebaba",
        0x013D4E4C: "adrp x1, #0x2a1a000",
        0x016EB7F0: "adrp x20, #0x297c000",
        0x016EB7DC: "ldr w20, #0x16eb724",
        0x016EB8E4: "ldr w20, #0x16ebe94",
    }.items():
        _require(lines[pc] == op, f"instruction mismatch @ {pc:#x}: {lines[pc]}")
    return parts


def build_shutter_180(gfx: FirmwareImage, version: str) -> Tuple[List[dict], dict]:
    """Build and verify the 189-word reload-safe `shutter-180` Section 4 patch list."""
    if version not in ("2.50", "2.51"):
        raise ValueError(f"Unsupported firmware version for shutter-180: {version}")

    parts = assemble_follow_s()
    mmu_delta = 8 if version == "2.51" else 0
    mmu = 0x015D8224 + mmu_delta
    rw = mmu + 0x30

    _require(
        list(disasm_block(rw, gfx.read(rw, 24)).values())
        == [
            "mov w2, #3",
            "adrp x1, #0x1df6000",
            "add x1, x1, #0",
            "adrp x0, #0x1cac000",
            "add x0, x0, #0",
            f"bl #{0x015D7C38 + mmu_delta:#x}",
        ],
        "RW MMU mapping check failed",
    )
    _require(
        STATE_VA + 4 == SEC4_INIT_HI and gfx.read(STATE_VA + 4 - 0x500, 0x500) == bytes(0x500),
        "stream_00 RW tail is not zero-initialized",
    )
    ops = list(disasm_block(mmu, gfx.read(mmu, 24)).values())
    _require(
        ops[:5] == ["mov w2, #7", "adrp x1, #0x16f6000", "add x1, x1, #0", "adrp x0, #0x11c1000", "add x0, x0, #0"]
        and ops[5].startswith("bl "),
        f"RX MMU mapping check failed: {ops}",
    )

    for pc, callee in (
        (0x0301B6D0, 0x013D4E3C),
        (0x0301B9C0, 0x013D4E3C),
        (0x0301BA54, 0x0141D814),
        (0x0301B7DC, 0x0141D814),
        (0x0141D850, 0x01419A44),
        (0x02F3F938, 0x0141D8AC),
        (0x02F3F9D0, 0x01422AD4),
        (0x0141DBCC, 0x014078BC),
        (0x01417818, 0x013D67F0),
        (0x030D5D18, 0x014FA604),
        (0x0141A298, 0x014078BC),
        (0x014078C4, 0x01422828),
        (0x014078C8, 0x013D67F0),
    ):
        _require(gfx.unpack("<I", pc)[0] == enc_bl(pc, callee), f"callsite mismatch @ {pc:#x}")

    for a in (0x016EA6EC, 0x016EB724, 0x016EB7DC, 0x016EB8E4, 0x016EBC84, 0x016EBE94, 0x016F5368):
        _require(gfx.unpack("<I", a - 4)[0] == 0xD65F03C0, f"cave gap not preceded by RET @ {a:#x}")
    _require(decode_b_target(0x016EBAB4, gfx.unpack("<I", 0x016EBAB4)[0]) == 0x016EB93C, "literal pool predecessor")

    for rec, denom in ((43, 48), (44, 50), (45, 60), (48, 100), (49, 120), (52, 200), (53, 240)):
        _require(gfx.unpack("<I", 0x01C76BE0 + rec * 16)[0] == denom * 100, f"shutter table entry {rec}")

    for pc, expected in (
        (0x03015C54, "stp x29, x30, [sp, #-0x90]!"),
        (0x03015C68, "str x25, [sp, #0x40]"),
        (0x03015CE0, "stp xzr, xzr, [sp, #0x50]"),
        (0x013D4E44, "stp x19, x20, [sp, #0x10]"),
        (0x013D4E58, "ldrb w0, [x1, #0x9c4]"),
        (0x013D4E94, "str w19, [x0, #0x690]"),
        (0x013D4E3C, "stp x29, x30, [sp, #-0x20]!"),
        (0x0141D814, "stp x29, x30, [sp, #-0x20]!"),
        (0x01419A44, "stp x29, x30, [sp, #-0x50]!"),
        (0x01419CE8, "adrp x19, #0x297c000"),
        (0x0141A144, "adrp x19, #0x297c000"),
        (0x0141A288, "cmp w0, #0x2d"),
        (0x0141A28C, "b.eq #0x141a864"),
        (0x013D6848, "str w19, [x0, #0x18c]"),
        (0x01417814, "mov w0, #1"),
        (0x01422828, "stp x29, x30, [sp, #-0x30]!"),
        (0x0142299C, "stp x29, x30, [sp, #-0x40]!"),
    ):
        _require(disasm_block(pc, gfx.read(pc, 4))[pc] == expected, f"stock anchor mismatch @ {pc:#x}")

    edits: Dict[int, Tuple[int, int]] = dict(HOOKS)
    for a, blob in parts.items():
        if a in REPACKED:
            _require(hashlib.sha256(gfx.read(a, len(blob))).hexdigest() == REPACKED[a][1], f"repack hash @ {a:#x}")
        elif a not in INLINE_STOCK:
            _require(gfx.read(a, len(blob)) == bytes(len(blob)), f"nonzero padding @ {a:#x}")
        for off in range(0, len(blob), 4):
            _require(a + off not in edits, f"overlapping edit @ {a + off:#x}")
            old = gfx.unpack("<I", a + off)[0] if a in REPACKED else ORIGINAL_INLINE.get(a + off, 0)
            new = struct.unpack_from("<I", blob, off)[0]
            if a + off == 0x01422A14:
                _require(new == old, "expected unchanged MOV @ 0x01422A14")
                continue
            edits[a + off] = (old, new)

    words: List[dict] = []
    for a, (old, new) in sorted(edits.items()):
        _require(gfx.unpack("<I", a)[0] == old and old != new, f"word verification failed @ {a:#x}")
        if a in HOOKS:
            errors = validate_cave_instructions(a, struct.pack("<I", new), require_no_fp=True)
            _require(not errors, errors)
        words.append({"address": a, "old": old, "new": new})

    spans = [(w["address"], w["address"] + 4) for w in words]
    _require(spans == sorted(set(spans)), "unordered or duplicate words")
    _require(all(a % 4 == 0 and SEC4_RX_LO <= a < b <= SEC4_RX_HI for a, b in spans), "word outside RX window")
    overlaps = find_range_overlaps(spans + [(STATE_VA, STATE_VA + 4)], RESERVED_RANGES)
    _require(not overlaps, f"overlap with reserved ranges: {overlaps}")

    meta = {
        "version": version,
        "words": len(words),
        "volatile_state_va": hex(STATE_VA),
    }
    return words, meta
