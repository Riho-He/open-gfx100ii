"""Clean-room freestanding integer AArch64 C compiler, linker, and instruction auditor.

Invokes `clang --target=aarch64-none-elf -Oz -mgeneral-regs-only`, resolves ELF relocations into
a target virtual address cave using `pyelftools`, and enforces:
  - Zero SHT_NOBITS sections (mutable runtime state must live explicitly in `SAFE_LOW_BSS`).
  - Zero FP / AdvSIMD instructions (verified via Capstone).
  - Zero indirect branches (`br`/`blr`/`braa`/`brab`/`blraa`/`blrab`).
  - Every `b` / `bl` target strictly inside either the linked cave or `extern_syms`.
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs
from elftools.elf.elffile import ELFFile

from ..aarch64 import decode_b_target, decode_bl_target, validate_cave_instructions

R_AARCH64_ADR_PREL_LO21 = 274
R_AARCH64_ADR_PREL_PG_HI21 = 275
R_AARCH64_ADD_ABS_LO12_NC = 277
R_AARCH64_LDST8_ABS_LO12_NC = 278
R_AARCH64_TSTBR14 = 279
R_AARCH64_CONDBR19 = 280
R_AARCH64_JUMP26 = 282
R_AARCH64_CALL26 = 283
R_AARCH64_LDST16_ABS_LO12_NC = 284
R_AARCH64_LDST32_ABS_LO12_NC = 285
R_AARCH64_LDST64_ABS_LO12_NC = 286


def _align_up(val: int, align: int) -> int:
    a = max(4, align)
    return (val + a - 1) & ~(a - 1)


def compile_and_link_c(
    c_source: str,
    extern_syms: Dict[str, int],
    cave_va: int,
    cave_cap: int,
) -> Dict[str, Any]:
    """Compile freestanding pure-integer AArch64 C, link at `cave_va`, and run strict audits."""
    clang_bin = shutil.which("clang")
    if clang_bin is None:
        raise RuntimeError(
            "`clang` is required on PATH to compile the AArch64 RAW-A recorder "
            "(macOS: `xcode-select --install`, Linux: `sudo apt install clang`, "
            "Windows: `winget install LLVM.LLVM`)."
        )

    with tempfile.TemporaryDirectory(prefix="ogfx_a64_") as td:
        src_path = Path(td) / "payload.c"
        obj_path = Path(td) / "payload.o"
        src_path.write_text(c_source, encoding="utf-8")

        cmd = [
            clang_bin,
            "--target=aarch64-none-elf",
            "-Oz",
            "-mgeneral-regs-only",
            "-fomit-frame-pointer",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-fno-jump-tables",
            "-fno-unwind-tables",
            "-fno-asynchronous-unwind-tables",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-c",
            str(src_path),
            "-o",
            str(obj_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"clang compile failed:\n{proc.stderr}")

        with obj_path.open("rb") as f:
            elf = ELFFile(f)
            symtab = elf.get_section_by_name(".symtab")

            items: List[Dict[str, Any]] = []
            for idx, sec in enumerate(elf.iter_sections()):
                flags = sec.header.sh_flags
                if (flags & 0x2) and sec.data_size > 0:
                    if sec.header.sh_type == "SHT_NOBITS":
                        raise RuntimeError(
                            f"Unexpected BSS section '{sec.name}' ({sec.data_size} B); "
                            "all mutable state must live explicitly in SAFE_LOW_BSS."
                        )
                    items.append(
                        {
                            "shndx": idx,
                            "name": sec.name,
                            "data": bytearray(sec.data()),
                            "size": sec.data_size,
                            "align": max(4, sec.header.sh_addralign),
                            "is_exec": bool(flags & 0x4),
                        }
                    )

            buf = bytearray()
            sec_va: Dict[int, int] = {}
            layout: List[Dict[str, Any]] = []
            for it in sorted(items, key=lambda x: (not x["is_exec"], x["name"])):
                off = _align_up(len(buf), it["align"])
                if off + it["size"] > cave_cap:
                    raise RuntimeError(
                        f"Cave overflow at '{it['name']}': {off + it['size']} B > {cave_cap} B"
                    )
                if off > len(buf):
                    buf.extend(b"\x00" * (off - len(buf)))
                sec_va[it["shndx"]] = off
                buf.extend(it["data"])
                layout.append(
                    {
                        "name": it["name"],
                        "va": cave_va + off,
                        "size": it["size"],
                        "is_exec": it["is_exec"],
                    }
                )

            sym_va: Dict[int, int] = {}
            named_va: Dict[str, int] = {}
            for si, sym in enumerate(symtab.iter_symbols()):
                shndx = sym["st_shndx"]
                if isinstance(shndx, int) and shndx in sec_va:
                    va = cave_va + sec_va[shndx] + sym["st_value"]
                    sym_va[si] = va
                    if sym.name:
                        named_va[sym.name] = va
                elif sym.name in extern_syms:
                    sym_va[si] = extern_syms[sym.name]
                    named_va[sym.name] = extern_syms[sym.name]

            for sec in elf.iter_sections():
                if sec.header.sh_type != "SHT_RELA":
                    continue
                target_shndx = sec.header.sh_info
                if target_shndx not in sec_va:
                    continue
                base_off = sec_va[target_shndx]
                for rel in sec.iter_relocations():
                    rtype = rel["r_info_type"]
                    si = rel["r_info_sym"]
                    addend = rel["r_addend"]
                    if si not in sym_va:
                        sname = symtab.get_symbol(si).name
                        raise RuntimeError(f"Unresolved symbol '{sname}' (type={rtype})")
                    S = sym_va[si] + addend
                    P_off = base_off + rel["r_offset"]
                    P = cave_va + P_off
                    (word,) = struct.unpack_from("<I", buf, P_off)

                    if rtype in (R_AARCH64_CALL26, R_AARCH64_JUMP26):
                        delta = S - P
                        if delta % 4 != 0 or not (-(1 << 27) <= delta < (1 << 27)):
                            raise RuntimeError(f"Branch out of range: {P:#x} -> {S:#x}")
                        word = (word & 0xFC000000) | ((delta >> 2) & 0x03FFFFFF)
                    elif rtype == R_AARCH64_CONDBR19:
                        delta = S - P
                        if delta % 4 != 0 or not (-(1 << 20) <= delta < (1 << 20)):
                            raise RuntimeError(f"Cond branch out of range: {P:#x} -> {S:#x}")
                        word = (word & 0xFF00001F) | (((delta >> 2) & 0x7FFFF) << 5)
                    elif rtype == R_AARCH64_TSTBR14:
                        delta = S - P
                        if delta % 4 != 0 or not (-(1 << 15) <= delta < (1 << 15)):
                            raise RuntimeError(f"Test branch out of range: {P:#x} -> {S:#x}")
                        word = (word & 0xFFF8001F) | (((delta >> 2) & 0x3FFF) << 5)
                    elif rtype == R_AARCH64_ADR_PREL_LO21:
                        delta = S - P
                        if not (-(1 << 20) <= delta < (1 << 20)):
                            raise RuntimeError(f"ADR out of range: {P:#x} -> {S:#x}")
                        word = (
                            (word & 0x9F00001F)
                            | ((delta & 3) << 29)
                            | (((delta >> 2) & 0x7FFFF) << 5)
                        )
                    elif rtype == R_AARCH64_ADR_PREL_PG_HI21:
                        page_delta = (S & ~0xFFF) - (P & ~0xFFF)
                        imm = page_delta >> 12
                        if not (-(1 << 20) <= imm < (1 << 20)):
                            raise RuntimeError(f"ADRP out of range: {P:#x} -> {S:#x}")
                        word = (
                            (word & 0x9F00001F)
                            | ((imm & 3) << 29)
                            | (((imm >> 2) & 0x7FFFF) << 5)
                        )
                    elif rtype in (R_AARCH64_ADD_ABS_LO12_NC, R_AARCH64_LDST8_ABS_LO12_NC):
                        word = (word & 0xFFC003FF) | ((S & 0xFFF) << 10)
                    elif rtype == R_AARCH64_LDST16_ABS_LO12_NC:
                        if S & 1:
                            raise RuntimeError(f"Unaligned 16-bit reloc target {S:#x}")
                        word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 1) << 10)
                    elif rtype == R_AARCH64_LDST32_ABS_LO12_NC:
                        if S & 3:
                            raise RuntimeError(f"Unaligned 32-bit reloc target {S:#x}")
                        word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 2) << 10)
                    elif rtype == R_AARCH64_LDST64_ABS_LO12_NC:
                        if S & 7:
                            raise RuntimeError(f"Unaligned 64-bit reloc target {S:#x}")
                        word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 3) << 10)
                    else:
                        raise RuntimeError(f"Unsupported relocation type {rtype}")

                    struct.pack_into("<I", buf, P_off, word)

    while len(buf) % 4:
        buf.append(0)
    raw = bytes(buf)

    cs = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
    allowed_extern_addrs = set(extern_syms.values())
    cave_end = cave_va + len(raw)
    total_insns = 0
    for item in layout:
        if not item["is_exec"]:
            continue
        off = item["va"] - cave_va
        code = raw[off : off + item["size"]]
        errs = validate_cave_instructions(item["va"], code, require_no_fp=True)
        if errs:
            raise RuntimeError(f"Instruction audit failed in {item['name']}: {errs}")
        decoded = list(cs.disasm(code, item["va"]))
        if len(decoded) * 4 != len(code):
            raise RuntimeError(f"Undecodable bytes in {item['name']}")
        total_insns += len(decoded)
        for ins in decoded:
            if ins.mnemonic in ("br", "blr", "braa", "brab", "blraa", "blrab"):
                raise RuntimeError(f"Indirect branch forbidden: {ins.address:#x}: {ins.mnemonic} {ins.op_str}")
            (w,) = struct.unpack_from("<I", raw, ins.address - cave_va)
            if (w & 0xFC000000) == 0x94000000:
                tgt = decode_bl_target(ins.address, w)
                if not (cave_va <= tgt < cave_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(f"Unaudited BL target {tgt:#x} from {ins.address:#x}")
            elif (w & 0xFC000000) == 0x14000000:
                tgt = decode_b_target(ins.address, w)
                if not (cave_va <= tgt < cave_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(f"Unaudited B target {tgt:#x} from {ins.address:#x}")
            elif ((w & 0xFF000010) == 0x54000000) or ((w & 0x7E000000) == 0x34000000):
                imm19 = (w >> 5) & 0x7FFFF
                if imm19 & 0x40000:
                    imm19 -= 0x80000
                tgt = ins.address + (imm19 << 2)
                if not (cave_va <= tgt < cave_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(f"Unaudited cond-branch target {tgt:#x} from {ins.address:#x}")
            elif (w & 0x7E000000) == 0x36000000:
                imm14 = (w >> 5) & 0x3FFF
                if imm14 & 0x2000:
                    imm14 -= 0x4000
                tgt = ins.address + (imm14 << 2)
                if not (cave_va <= tgt < cave_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(f"Unaudited test-branch target {tgt:#x} from {ins.address:#x}")

    return {
        "bytes": raw,
        "size": len(raw),
        "insns": total_insns,
        "symbols": named_va,
        "layout": layout,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
