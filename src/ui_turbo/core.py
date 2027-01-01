"""Checked instruction edits and a cross-platform, relocation-free AArch64 assembler."""
from __future__ import annotations

import functools
import io
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs
from elftools.elf.elffile import ELFFile

BASE, LIMIT = 0x00EF8000, 0x00F00000
STATE = range(0x00EF8FC0, 0x00EF9000)
SECTIONS = {
    4: (0x011C1000, 0x01DF6000),
    5: (0x02D13000, 0x0429F000),
    6: (0x05FB7000, 0x06E6D000),
}
DECODER = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)


def normalize(insn: str) -> str:
    text = re.sub(r"\s+", "", insn.lower())
    return re.sub(r"#(-?(?:0x[\da-f]+|\d+))", lambda m: "#" + str(int(m[1], 0)), text)


def branch(pc: int, target: int, link: bool = False) -> int:
    offset = target - pc
    if offset % 4 or not -(1 << 27) <= offset < (1 << 27):
        raise ValueError(f"Bad branch {pc:#x} -> {target:#x}")
    return (0x94000000 if link else 0x14000000) | ((offset // 4) & 0x3FFFFFF)


@functools.lru_cache(maxsize=512)
def assemble(va: int, asm: str) -> bytes:
    """Resolve explicit @VA branch targets relative to the start of this stub."""
    clang = shutil.which("clang")
    if not clang:
        hint = (
            "winget install LLVM.LLVM"
            if os.name == "nt"
            else "xcode-select --install (macOS) / sudo apt install clang (Linux)"
        )
        raise RuntimeError(f"AArch64 assembler `clang` not found in PATH ({hint})")

    asm = re.sub(r"@(0x[\da-fA-F]+|\d+)", lambda m: f".Lbase{int(m[1], 0) - va:+d}", asm)
    source = ".text\n.Lbase:\n" + asm + "\n"
    with tempfile.TemporaryDirectory(prefix="ogfx_uiturbo_") as td:
        src_path = Path(td) / "stub.S"
        obj_path = Path(td) / "stub.o"
        src_path.write_text(source, encoding="utf-8")
        proc = subprocess.run(
            [clang, "--target=aarch64-none-elf", "-c", str(src_path), "-o", str(obj_path)],
            capture_output=True,
        )
        if proc.returncode:
            raise ValueError(f"Assembly at {va:#x}: {proc.stderr.decode(errors='replace')}")
        raw_obj = obj_path.read_bytes()

    obj = ELFFile(io.BytesIO(raw_obj))
    if any(s["sh_type"] in ("SHT_REL", "SHT_RELA") for s in obj.iter_sections()):
        raise ValueError(f"Unresolved relocation at {va:#x}")
    code = obj.get_section_by_name(".text").data()
    insns = list(DECODER.disasm_lite(code, va))
    if not code or len(insns) * 4 != len(code):
        raise ValueError(f"Invalid code at {va:#x}")
    for addr, _, mn, args in insns:
        if mn.startswith(("f", "udf", "svc", "hvc", "smc", "brk")) or re.search(
            r"\b[vqdsbh]\d+\b", args
        ):
            raise ValueError(f"Forbidden instruction at {addr:#x}: {mn} {args}")
    return code


def word(va: int, asm: str) -> int:
    m = re.fullmatch(r"(b|bl)\s+#?(0x[\da-fA-F]+|\d+)", asm.strip())
    if m:
        return branch(va, int(m[2], 0), m[1] == "bl")
    asm = re.sub(r"^(b\.\w+)\s+#?(0x[\da-fA-F]+|\d+)$", r"\1 @\2", asm.strip())
    return struct.unpack("<I", assemble(va if "@" in asm else 0, asm))[0]


class PatchSet:
    def __init__(self, gfx) -> None:
        self.gfx = gfx
        self.version = gfx.spec.version
        if self.version not in ("2.50", "2.51"):
            raise ValueError(f"Unsupported GFX100 II firmware version: {self.version}")
        self.edits = {s: {} for s in SECTIONS}
        self.blobs = {}
        self.checked = {}

    def check(self, va: int, expected: str) -> int:
        decoded = next(DECODER.disasm_lite(self.gfx.read(va, 4), va), None)
        actual = f"{decoded[2]} {decoded[3]}".strip() if decoded else None
        if va % 4 or actual is None or normalize(actual) != normalize(expected):
            raise ValueError(f"v{self.version} {va:#x}: expected {expected}, found {actual}")
        self.checked[va] = actual
        return self.gfx.unpack("<I", va)[0]

    def replace(self, va: int, expected: str, new: str) -> None:
        self.data(va, self.check(va, expected), word(va, new))

    def data(self, va: int, old: int, new: int) -> None:
        for section, (lo, hi) in SECTIONS.items():
            if lo <= va < hi:
                if va % 4 or va in self.edits[section] or old == new or not 0 <= new < (1 << 32):
                    raise ValueError(f"Invalid or duplicate edit at {va:#x}")
                if self.gfx.unpack("<I", va)[0] != old:
                    raise ValueError(f"Unexpected data at {va:#x}")
                self.edits[section][va] = (old, new)
                return
        raise ValueError(f"Outside initialized sections at {va:#x}")

    def place(self, va: int, blob: bytes) -> None:
        end = va + len(blob)
        if va % 4 or len(blob) % 4 or not BASE <= va < end <= LIMIT:
            raise ValueError(f"Outside payload at {va:#x}")
        if va < STATE.stop and end > STATE.start:
            raise ValueError("Overlaps key timer state")
        for address, data in self.blobs.items():
            if va < address + len(data) and end > address:
                raise ValueError(f"Payload overlap {va:#x} / {address:#x}")
        self.blobs[va] = blob

    def stub(self, va: int, asm: str) -> None:
        self.place(va, assemble(va, asm))

    def payload(self) -> bytes:
        data = bytearray(max([STATE.stop] + [a + len(b) for a, b in self.blobs.items()]) - BASE)
        for a, blob in self.blobs.items():
            data[a - BASE : a - BASE + len(blob)] = blob
        return bytes(data)
