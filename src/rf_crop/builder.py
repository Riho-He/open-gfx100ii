"""GFX100 II v2.50 & v2.51 RF Digital Crop freestanding C compiler, linker, and builder.

Compiles the 6 freestanding C translation units separately with
`clang --target=aarch64-none-elf -O2 -ffreestanding -fno-builtin
-fno-stack-protector -mgeneral-regs-only -c` inside a temporary directory
(leaving ZERO `.o` files in the repository), links them in pure Python via
`pyelftools` into a single 4 KiB-aligned RWX slab in `SHADOW_TBL`, appends the
verified Section-5 stills trampolines (`stills_spec.py`) and Section-6 live-view
trampolines (`liveview_spec.py`), and enforces strict safety audits:

  - Zero `SHT_NOBITS` (`.bss`) and zero writable (`SHF_WRITE`) static sections.
  - Zero FP / AdvSIMD instructions (verified via Capstone).
  - Zero indirect branches (`br`/`blr`/`braa`/`brab`/`blraa`/`blrab`).
  - Zero external libc symbols; every `B`/`BL` resolves inside the slab or an
    explicit audited firmware `extern_syms` entry.
  - Build-time stock instruction verification across BOTH v2.50 and v2.51.
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs
from elftools.elf.elffile import ELFFile

from ..aarch64 import decode_b_target, decode_bl_target, validate_cave_instructions
from ..firmware_dat import FirmwareImage
from .liveview_spec import LV_CALLED_FW_FUNCS, build_liveview_sec6_patches
from .menu_strings import (
    MSG_RF_CROP_45,
    MSG_RF_CROP_63,
    MSG_RF_CROP_80,
    MSG_RF_CROP_DISABLE,
    MSG_RF_CROP_HELP_45,
    MSG_RF_CROP_HELP_63,
    MSG_RF_CROP_HELP_80,
    MSG_RF_CROP_HELP_OFF,
    MSG_RF_CROP_TITLE,
    RF_CUSTOM_MSG_IDS,
    RF_MODES,
    STOCK_MSG_OFF,
    build_rf_msg_table_blob,
)
from .stills_spec import (
    STOCK_CENTERING_VA,
    STOCK_CTX_SNAPSHOT_VA,
    STOCK_FRAMEID_ALLOC_VA,
    STOCK_FRAMEID_FREE_RESUME_VA,
    STOCK_REC_SIZE_APPLIED_RESUME_VA,
    STOCK_REC_SIZE_STOCK_RESUME_VA,
    emit_stills_trampolines,
    verify_stills_sites,
)

# ---------------------------------------------------------------------------
# Frozen RF Crop Constants (identical across GFX100 II v2.50 & v2.51)
# ---------------------------------------------------------------------------

RF_STATE_VA = 0x00DB1060
RF_STATE_BYTES = 32
RF_SHOT_SLOT_COUNT = 512
RF_SHOT_SLOT_BYTES = RF_SHOT_SLOT_COUNT * 8  # 4,096 B (4 KiB-aligned zero-init)

STOCK_KIND_SHOOTING_TAB = 0x084
VA_SHOOTING_TAB_NODE = 0x01983930
STOCK_MSG_SHOOTING_TAB_HDR = 0x0346
STOCK_SHOOTING_TAB_ROWS = 17  # rows 0..16 stock (row 15 = 35mm FORMAT MODE untouched); append row 17

CUSTOM_ITEM_RF_CROP = 0x0271
CUSTOM_SETP_RF_CROP = 0x0DE4
CUSTOM_NODE_ID_RF_CROP = 0x068A

RF_C_FILES: Tuple[str, ...] = (
    "rf_crop.c",
    "rf_view.c",
    "rf_xp5.c",
    "rf_stills_hooks.c",
    "rf_liveview_hooks.c",
    "rf_menu_hooks.c",
)

# AArch64 ELF relocation types
R_AARCH64_ABS64 = 257
R_AARCH64_PREL32 = 261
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


def compile_and_link_rf_c_files(
    src_dir: Path,
    c_files: Sequence[str],
    extern_syms: Mapping[str, int],
    slab_va: int,
    slab_cap: int,
) -> Dict[str, Any]:
    """Compile each `.c` file separately and link into one flat RWX slab at `slab_va`."""
    if slab_va % 0x1000 != 0:
        raise ValueError(f"RF code slab_va {slab_va:#x} must be 4 KiB-aligned")

    clang_bin = shutil.which("clang")
    if clang_bin is None:
        raise RuntimeError(
            "`clang` is required on PATH to compile the AArch64 RF Digital Crop payload."
        )

    strict_files = {"rf_stills_hooks.c", "rf_liveview_hooks.c", "rf_menu_hooks.c"}

    with tempfile.TemporaryDirectory(prefix="ogfx_rfcrop_") as td:
        td_path = Path(td)
        obj_paths: List[Tuple[str, Path]] = []

        for fname in c_files:
            src_path = src_dir / fname
            if not src_path.is_file():
                raise FileNotFoundError(f"Missing RF Crop C source: {src_path}")
            obj_path = td_path / (Path(fname).stem + ".o")
            cmd = [
                clang_bin,
                "--target=aarch64-none-elf",
                "-march=armv8-a+nolse",
                "-O2",
                "-ffreestanding",
                "-fno-builtin",
                "-fno-stack-protector",
                "-mgeneral-regs-only",
                "-fno-jump-tables",
                "-fno-unwind-tables",
                "-fno-asynchronous-unwind-tables",
                "-ffunction-sections",
                "-fdata-sections",
                f"-I{src_dir}",
            ]
            if fname in strict_files:
                cmd.extend(["-Wall", "-Wextra", "-Werror"])
            cmd.extend(["-c", str(src_path), "-o", str(obj_path)])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"clang compile failed for {fname}:\n{proc.stderr}")
            obj_paths.append((fname, obj_path))

        # Pass 1: collect all allocatable sections across all object files
        items: List[Dict[str, Any]] = []
        obj_meta: List[Dict[str, Any]] = []

        for obj_idx, (fname, obj_path) in enumerate(obj_paths):
            raw_elf = obj_path.read_bytes()
            obj_meta.append({"fname": fname, "path": obj_path, "raw": raw_elf})
            with obj_path.open("rb") as f:
                elf = ELFFile(f)
                for shndx, sec in enumerate(elf.iter_sections()):
                    flags = sec.header.sh_flags
                    if not (flags & 0x2) or sec.data_size == 0:  # SHF_ALLOC
                        continue
                    if sec.header.sh_type == "SHT_NOBITS":
                        raise RuntimeError(
                            f"Forbidden BSS section '{sec.name}' ({sec.data_size} B) in {fname}; "
                            "all mutable state must live explicitly at RF_STATE_VA / shot_slots_va."
                        )
                    if flags & 0x1:  # SHF_WRITE
                        raise RuntimeError(
                            f"Forbidden writable static section '{sec.name}' ({sec.data_size} B) in {fname}; "
                            "zero writable static storage allowed inside RF code slab."
                        )
                    items.append(
                        {
                            "obj_idx": obj_idx,
                            "fname": fname,
                            "shndx": shndx,
                            "name": sec.name,
                            "data": bytearray(sec.data()),
                            "size": sec.data_size,
                            "align": max(4, sec.header.sh_addralign),
                            "is_exec": bool(flags & 0x4),
                        }
                    )

        # Place executable sections first, then read-only data sections
        buf = bytearray()
        sec_off: Dict[Tuple[int, int], int] = {}
        layout: List[Dict[str, Any]] = []
        for it in sorted(items, key=lambda x: (not x["is_exec"], x["obj_idx"], x["name"])):
            off = _align_up(len(buf), it["align"])
            if off + it["size"] > slab_cap:
                raise RuntimeError(
                    f"RF code slab overflow at {it['fname']}:{it['name']}: {off + it['size']} B > {slab_cap} B"
                )
            if off > len(buf):
                buf.extend(b"\x00" * (off - len(buf)))
            sec_off[(it["obj_idx"], it["shndx"])] = off
            buf.extend(it["data"])
            layout.append(
                {
                    "fname": it["fname"],
                    "name": it["name"],
                    "va": slab_va + off,
                    "size": it["size"],
                    "is_exec": it["is_exec"],
                }
            )

        # Pass 2: collect global symbol table + per-object local symbol VAs
        global_syms: Dict[str, int] = {}
        global_strong: set[str] = set()
        per_obj_local: List[Dict[int, int]] = []

        for obj_idx, (fname, obj_path) in enumerate(obj_paths):
            local_map: Dict[int, int] = {}
            with obj_path.open("rb") as f:
                elf = ELFFile(f)
                symtab = elf.get_section_by_name(".symtab")
                for si, sym in enumerate(symtab.iter_symbols()):
                    shndx = sym["st_shndx"]
                    bind = sym["st_info"]["bind"]
                    if isinstance(shndx, int) and (obj_idx, shndx) in sec_off:
                        va = slab_va + sec_off[(obj_idx, shndx)] + sym["st_value"]
                        local_map[si] = va
                        if sym.name and bind in ("STB_GLOBAL", "STB_WEAK"):
                            if sym.name in global_strong and bind == "STB_GLOBAL":
                                raise RuntimeError(f"Duplicate global symbol '{sym.name}' in {fname}")
                            if sym.name not in global_strong:
                                global_syms[sym.name] = va
                                if bind == "STB_GLOBAL":
                                    global_strong.add(sym.name)
            per_obj_local.append(local_map)

        # Pass 3: resolve all relocations across all object files
        for obj_idx, (fname, obj_path) in enumerate(obj_paths):
            local_map = per_obj_local[obj_idx]
            with obj_path.open("rb") as f:
                elf = ELFFile(f)
                symtab = elf.get_section_by_name(".symtab")
                for sec in elf.iter_sections():
                    if sec.header.sh_type != "SHT_RELA":
                        continue
                    target_shndx = sec.header.sh_info
                    if (obj_idx, target_shndx) not in sec_off:
                        continue
                    base_off = sec_off[(obj_idx, target_shndx)]
                    for rel in sec.iter_relocations():
                        rtype = rel["r_info_type"]
                        si = rel["r_info_sym"]
                        addend = rel["r_addend"]
                        sym = symtab.get_symbol(si)
                        if si in local_map:
                            sym_addr = local_map[si]
                        elif sym.name in global_syms:
                            sym_addr = global_syms[sym.name]
                        elif sym.name in extern_syms:
                            sym_addr = int(extern_syms[sym.name])
                        else:
                            raise RuntimeError(
                                f"Unresolved symbol '{sym.name}' (reloc type={rtype}) in {fname}"
                            )
                        S = sym_addr + addend
                        P_off = base_off + rel["r_offset"]
                        P = slab_va + P_off

                        if rtype == R_AARCH64_ABS64:
                            struct.pack_into("<Q", buf, P_off, S & 0xFFFFFFFFFFFFFFFF)
                            continue
                        if rtype == R_AARCH64_PREL32:
                            delta = S - P
                            if not (-(1 << 31) <= delta < (1 << 31)):
                                raise RuntimeError(f"PREL32 out of range in {fname}: {P:#x} -> {S:#x}")
                            struct.pack_into("<i", buf, P_off, delta)
                            continue

                        (word,) = struct.unpack_from("<I", buf, P_off)
                        if rtype in (R_AARCH64_CALL26, R_AARCH64_JUMP26):
                            delta = S - P
                            if delta % 4 != 0 or not (-(1 << 27) <= delta < (1 << 27)):
                                raise RuntimeError(f"Branch out of range in {fname}: {P:#x} -> {S:#x}")
                            word = (word & 0xFC000000) | ((delta >> 2) & 0x03FFFFFF)
                        elif rtype == R_AARCH64_CONDBR19:
                            delta = S - P
                            if delta % 4 != 0 or not (-(1 << 20) <= delta < (1 << 20)):
                                raise RuntimeError(f"Cond branch out of range in {fname}: {P:#x} -> {S:#x}")
                            word = (word & 0xFF00001F) | (((delta >> 2) & 0x7FFFF) << 5)
                        elif rtype == R_AARCH64_TSTBR14:
                            delta = S - P
                            if delta % 4 != 0 or not (-(1 << 15) <= delta < (1 << 15)):
                                raise RuntimeError(f"Test branch out of range in {fname}: {P:#x} -> {S:#x}")
                            word = (word & 0xFFF8001F) | (((delta >> 2) & 0x3FFF) << 5)
                        elif rtype == R_AARCH64_ADR_PREL_LO21:
                            delta = S - P
                            if not (-(1 << 20) <= delta < (1 << 20)):
                                raise RuntimeError(f"ADR out of range in {fname}: {P:#x} -> {S:#x}")
                            word = (
                                (word & 0x9F00001F)
                                | ((delta & 3) << 29)
                                | (((delta >> 2) & 0x7FFFF) << 5)
                            )
                        elif rtype == R_AARCH64_ADR_PREL_PG_HI21:
                            page_delta = (S & ~0xFFF) - (P & ~0xFFF)
                            imm = page_delta >> 12
                            if not (-(1 << 20) <= imm < (1 << 20)):
                                raise RuntimeError(f"ADRP out of range in {fname}: {P:#x} -> {S:#x}")
                            word = (
                                (word & 0x9F00001F)
                                | ((imm & 3) << 29)
                                | (((imm >> 2) & 0x7FFFF) << 5)
                            )
                        elif rtype in (R_AARCH64_ADD_ABS_LO12_NC, R_AARCH64_LDST8_ABS_LO12_NC):
                            word = (word & 0xFFC003FF) | ((S & 0xFFF) << 10)
                        elif rtype == R_AARCH64_LDST16_ABS_LO12_NC:
                            if S & 1:
                                raise RuntimeError(f"Unaligned 16-bit reloc target {S:#x} in {fname}")
                            word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 1) << 10)
                        elif rtype == R_AARCH64_LDST32_ABS_LO12_NC:
                            if S & 3:
                                raise RuntimeError(f"Unaligned 32-bit reloc target {S:#x} in {fname}")
                            word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 2) << 10)
                        elif rtype == R_AARCH64_LDST64_ABS_LO12_NC:
                            if S & 7:
                                raise RuntimeError(f"Unaligned 64-bit reloc target {S:#x} in {fname}")
                            word = (word & 0xFFC003FF) | (((S & 0xFFF) >> 3) << 10)
                        else:
                            raise RuntimeError(f"Unsupported relocation type {rtype} in {fname}")

                        struct.pack_into("<I", buf, P_off, word)

    while len(buf) % 4:
        buf.append(0)
    raw = bytes(buf)

    # Strict machine-code audit across every executable section
    cs = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
    allowed_extern_addrs = {int(v) for v in extern_syms.values()}
    lse_prefixes = (
        "ldadd",
        "ldclr",
        "ldeor",
        "ldset",
        "ldsmax",
        "ldsmin",
        "ldumax",
        "ldumin",
        "swp",
        "cas",
    )
    slab_end = slab_va + len(raw)
    total_insns = 0
    for item in layout:
        if not item["is_exec"]:
            continue
        off = item["va"] - slab_va
        code = raw[off : off + item["size"]]
        errs = validate_cave_instructions(item["va"], code, require_no_fp=True)
        if errs:
            raise RuntimeError(
                f"RF instruction audit failed in {item['fname']}:{item['name']}: {errs}"
            )
        decoded = list(cs.disasm(code, item["va"]))
        if len(decoded) * 4 != len(code):
            raise RuntimeError(f"Undecodable bytes in {item['fname']}:{item['name']}")
        total_insns += len(decoded)
        for ins in decoded:
            if ins.mnemonic in ("br", "blr", "braa", "brab", "blraa", "blrab"):
                raise RuntimeError(
                    f"Indirect branch forbidden in {item['fname']}:{item['name']} @ "
                    f"{ins.address:#x}: {ins.mnemonic} {ins.op_str}"
                )
            if ins.mnemonic.startswith(lse_prefixes):
                raise RuntimeError(
                    f"ARMv8.1+ LSE atomic forbidden in {item['fname']}:{item['name']} @ "
                    f"{ins.address:#x}: {ins.mnemonic} {ins.op_str}"
                )
            (w,) = struct.unpack_from("<I", raw, ins.address - slab_va)
            if (w & 0xFC000000) == 0x94000000:
                tgt = decode_bl_target(ins.address, w)
                if not (slab_va <= tgt < slab_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(
                        f"Unaudited BL target {tgt:#x} from {item['fname']} @ {ins.address:#x}"
                    )
            elif (w & 0xFC000000) == 0x14000000:
                tgt = decode_b_target(ins.address, w)
                if not (slab_va <= tgt < slab_end or tgt in allowed_extern_addrs):
                    raise RuntimeError(
                        f"Unaudited B target {tgt:#x} from {item['fname']} @ {ins.address:#x}"
                    )

    return {
        "va": slab_va,
        "bytes": raw,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "insns": total_insns,
        "symbols": global_syms,
        "layout": layout,
    }


def _make_visual_entry(header: int, short_val: int, opt_label: int, help_id: int, v4: int = 0) -> bytes:
    return struct.pack("<12Q", header, short_val, opt_label, help_id, v4, 0, 0, 0, 0, 0, 0, 0)


def _make_visual_sentinel() -> bytes:
    return b"\xFF" * 0x60


def _make_menu_node(
    *,
    kind: int,
    style: int,
    setp: int,
    ipp: int,
    parent_va: int,
    children_va: int,
    visuals_va: int,
    node_id: int,
) -> bytes:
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


def _clone_shooting_tab_arrays(gfx: FirmwareImage) -> Tuple[List[Tuple[int, int]], List[bytes]]:
    ch_va, vis_va = gfx.unpack("<2Q", VA_SHOOTING_TAB_NODE + 0x20)
    children: List[Tuple[int, int]] = []
    visuals: List[bytes] = []
    for i in range(128):
        iid, pad, cptr = gfx.unpack("<IIQ", ch_va + i * 16)
        if iid == 0x7FFFFFFE:
            break
        if pad != 0:
            raise ValueError(f"Unexpected SHOOTING SETTING MenuChild pad @ {ch_va + i * 16:#x}: {pad}")
        children.append((iid, cptr))
        visuals.append(gfx.read(vis_va + i * 0x60, 0x60))
    if len(children) != STOCK_SHOOTING_TAB_ROWS:
        raise ValueError(
            f"Expected {STOCK_SHOOTING_TAB_ROWS} stock rows in SHOOTING SETTING ({VA_SHOOTING_TAB_NODE:#x}), "
            f"got {len(children)}"
        )
    # Verify row 15 is stock 35mm FORMAT MODE (0x1ED -> 0x01943120) and untouched
    if children[15] != (0x1ED, 0x01943120):
        raise ValueError(
            f"Unexpected SHOOTING SETTING row 15: got {children[15]}, expected (0x1ed, 0x01943120)"
        )
    return children, visuals


def build_rf_crop_assets(
    gfx: FirmwareImage,
    version: str,
    *,
    alloc_shadow: Callable[[bytes, int], int],
    peek_shadow_va: Callable[[int], int],
    cavity_end: int,
) -> Dict[str, Any]:
    """Build all RF Digital Crop data, bilingual strings, compiled code, and Sec5/Sec6 hook groups.

    Allocates everything cleanly inside `SHADOW_TBL` (`< 0x00F00000`), leaving
    `MSG_POOL_VA`, `MENU_DATA_VA`, `CODE_CAVE_VA`, and `STUB_CAVE_VA` uncrowded.
    """
    if version not in ("2.50", "2.51"):
        raise ValueError(f"Unsupported firmware version for RF Crop: {version!r}")

    # 1. Verify all 8 stills Sec5 sites + extra fingerprints on official firmware
    verify_stills_sites(gfx, version)

    # 2. Allocate 4 KiB-aligned zero-init per-FrameId shot slots (512 * 8 B = 4,096 B)
    shot_slots_va = alloc_shadow(bytes(RF_SHOT_SLOT_BYTES), 0x1000)

    # 3. Allocate RF Crop 4-option style=0 drawer MenuNode (OFF, RF 45, RF 63, RF 80)
    rf_opt_ch = b"".join(struct.pack("<IIQ", k, 0, 0) for k in (0, 1, 2, 3, 0x7FFFFFFE))
    rf_opt_ch_va = alloc_shadow(rf_opt_ch, 8)
    rf_opt_vis = (
        _make_visual_entry(MSG_RF_CROP_TITLE, STOCK_MSG_OFF, STOCK_MSG_OFF, MSG_RF_CROP_HELP_OFF)
        + _make_visual_entry(MSG_RF_CROP_TITLE, MSG_RF_CROP_45, MSG_RF_CROP_45, MSG_RF_CROP_HELP_45)
        + _make_visual_entry(MSG_RF_CROP_TITLE, MSG_RF_CROP_63, MSG_RF_CROP_63, MSG_RF_CROP_HELP_63)
        + _make_visual_entry(MSG_RF_CROP_TITLE, MSG_RF_CROP_80, MSG_RF_CROP_80, MSG_RF_CROP_HELP_80)
        + _make_visual_sentinel()
    )
    rf_opt_vis_va = alloc_shadow(rf_opt_vis, 8)
    node_rf_crop_va = alloc_shadow(
        _make_menu_node(
            kind=STOCK_KIND_SHOOTING_TAB,
            style=0,
            setp=CUSTOM_SETP_RF_CROP,
            ipp=8,
            parent_va=VA_SHOOTING_TAB_NODE,
            children_va=rf_opt_ch_va,
            visuals_va=rf_opt_vis_va,
            node_id=CUSTOM_NODE_ID_RF_CROP,
        ),
        8,
    )

    # 4. Clone SHOOTING SETTING (0x01983930, 17 stock rows) and append row 17 as atomic sentinel (0x7FFFFFFE, 0)
    stock_ch, stock_vis = _clone_shooting_tab_arrays(gfx)
    ext_ch = list(stock_ch) + [(0x7FFFFFFE, 0)]  # row 17 published atomically by rf_try_publish_row17()
    ext_vis = list(stock_vis) + [
        _make_visual_entry(STOCK_MSG_SHOOTING_TAB_HDR, MSG_RF_CROP_TITLE, 0, MSG_RF_CROP_DISABLE)
    ]
    shooting_ch_bytes = b"".join(struct.pack("<IIQ", iid, 0, cptr) for iid, cptr in ext_ch) + struct.pack(
        "<IIQ", 0x7FFFFFFE, 0, 0
    )
    shooting_vis_bytes = b"".join(ext_vis) + _make_visual_sentinel()
    shooting_ch_va = alloc_shadow(shooting_ch_bytes, 8)
    shooting_vis_va = alloc_shadow(shooting_vis_bytes, 8)
    row17_va = shooting_ch_va + STOCK_SHOOTING_TAB_ROWS * 16

    # 5. Build & glyph-audit bilingual UTF-16LE message table in SHADOW_TBL (< 0x00F00000)
    msg_table_va = peek_shadow_va(16)
    msg_info = build_rf_msg_table_blob(gfx, msg_table_va)
    actual_msg_va = alloc_shadow(msg_info["blob"], 16)
    assert actual_msg_va == msg_table_va

    # 6. Compile & link the 6 C files into a single 4 KiB-aligned slab in SHADOW_TBL
    code_slab_va = peek_shadow_va(0x1000)
    slab_cap = cavity_end - code_slab_va
    if slab_cap < 0x8000:
        raise RuntimeError(f"Insufficient cavity space for RF Crop code slab: {slab_cap} B")

    extern_syms: Dict[str, int] = {
        "rf_crop_node_sym": node_rf_crop_va,
        "rf_msg_table_sym": msg_table_va,
        **LV_CALLED_FW_FUNCS,
    }
    linked = compile_and_link_rf_c_files(
        src_dir=Path(__file__).resolve().parent,
        c_files=RF_C_FILES,
        extern_syms=extern_syms,
        slab_va=code_slab_va,
        slab_cap=slab_cap,
    )
    c_syms = linked["symbols"]

    # 7. Emit verified Section-5 stills trampolines & Section-6 live-view trampolines immediately after C slab
    stills_tramp_va = code_slab_va + _align_up(linked["size"], 16)
    stills_tramp_bytes, stills_tramp_vas, stills_sec5_patches = emit_stills_trampolines(
        stills_tramp_va, version, c_syms
    )
    lv_tramp_va = stills_tramp_va + _align_up(len(stills_tramp_bytes), 16)
    lv_info = build_liveview_sec6_patches(gfx, lv_tramp_va, c_syms)
    lv_tramp_bytes = lv_info["blob"]
    lv_sec6_patches: List[Tuple[int, int, int]] = lv_info["sec6_patches"]

    # Pack C slab + stills trampolines + LV trampolines into one contiguous 4 KiB-aligned block
    code_total_len = (lv_tramp_va - code_slab_va) + len(lv_tramp_bytes)
    code_block = bytearray(_align_up(code_total_len, 16))
    code_block[0 : linked["size"]] = linked["bytes"]
    s_off = stills_tramp_va - code_slab_va
    code_block[s_off : s_off + len(stills_tramp_bytes)] = stills_tramp_bytes
    l_off = lv_tramp_va - code_slab_va
    code_block[l_off : l_off + len(lv_tramp_bytes)] = lv_tramp_bytes

    actual_code_va = alloc_shadow(bytes(code_block), 0x1000)
    assert actual_code_va == code_slab_va

    # 8. Emit atomic GuardedPatch3 tables for Sec5 stills (8 + sentinel) and Sec6 LV (4 + sentinel)
    stills_tbl_bytes = (
        b"".join(struct.pack("<3I", site, ow, nw) for site, ow, nw in stills_sec5_patches)
        + bytes(12)
    )
    lv_tbl_bytes = (
        b"".join(struct.pack("<3I", site, ow, nw) for site, ow, nw in lv_sec6_patches)
        + bytes(12)
    )
    stills_tbl_va = alloc_shadow(stills_tbl_bytes, 4)
    lv_tbl_va = alloc_shadow(lv_tbl_bytes, 4)

    # 9. Build initial 32-byte zero-init struct rf_crop_state @ RF_STATE_VA (0x00DB1060)
    rf_state_blob = struct.pack(
        "<4I2Q",
        0,  # selected_idx = 0 (cold boot OFF)
        0,  # commit_seq = 0
        0,  # installed_mask = 0
        0,  # applied_count = 0
        shot_slots_va,
        row17_va,
    )
    assert len(rf_state_blob) == RF_STATE_BYTES

    sec4_u64_patches: Dict[int, int] = {
        VA_SHOOTING_TAB_NODE + 0x20: shooting_ch_va,
        VA_SHOOTING_TAB_NODE + 0x28: shooting_vis_va,
    }
    sec4_sites = [
        VA_SHOOTING_TAB_NODE + 0x20,
        VA_SHOOTING_TAB_NODE + 0x24,
        VA_SHOOTING_TAB_NODE + 0x28,
        VA_SHOOTING_TAB_NODE + 0x2C,
    ]

    meta: Dict[str, Any] = {
        "modes": list(RF_MODES),
        "default": "OFF",
        "ram_only": True,
        "code_va": hex(code_slab_va),
        "code_bytes": len(code_block),
        "c_code_bytes": linked["size"],
        "c_insns": linked["insns"],
        "code_sha256": hashlib.sha256(bytes(code_block)).hexdigest(),
        "state_va": hex(RF_STATE_VA),
        "shot_slots_va": hex(shot_slots_va),
        "shot_slots_bytes": RF_SHOT_SLOT_BYTES,
        "node_va": hex(node_rf_crop_va),
        "shooting_tab_va": hex(VA_SHOOTING_TAB_NODE),
        "shooting_tab_rows": len(ext_ch),
        "shooting_ch_va": hex(shooting_ch_va),
        "shooting_vis_va": hex(shooting_vis_va),
        "row17_va": hex(row17_va),
        "item_id": CUSTOM_ITEM_RF_CROP,
        "setp_id": CUSTOM_SETP_RF_CROP,
        "node_id": CUSTOM_NODE_ID_RF_CROP,
        "sec4_sites": [hex(a) for a in sec4_sites],
        "sec5_sites": [hex(site) for site, _, _ in stills_sec5_patches],
        "sec6_sites": [hex(site) for site, _, _ in lv_sec6_patches],
        "sec5_group_va": hex(stills_tbl_va),
        "sec6_group_va": hex(lv_tbl_va),
        "sec5_patch_count": len(stills_sec5_patches),
        "sec6_patch_count": len(lv_sec6_patches),
        "stills_trampolines": {k: hex(v) for k, v in stills_tramp_vas.items()},
        "liveview_trampolines": {k: hex(v) for k, v in lv_info["trampolines"].items()},
        "strings": {
            "table_va": hex(msg_table_va),
            "table_bytes": msg_info["size"],
            "entry_count": msg_info["entry_count"],
            "unique_strings": msg_info["unique_strings"],
            "msg_ids": list(msg_info["msg_ids"]),
            "dimensions_4_3": msg_info["dimensions_4_3"],
            "glyph_audit": msg_info["glyph_audit"],
        },
    }

    return {
        "rf_state_va": RF_STATE_VA,
        "rf_state_blob": rf_state_blob,
        "node_va": node_rf_crop_va,
        "row17_va": row17_va,
        "shot_slots_va": shot_slots_va,
        "msg_table_va": msg_table_va,
        "code_va": code_slab_va,
        "code_bytes": len(code_block),
        "stills_tbl_va": stills_tbl_va,
        "lv_tbl_va": lv_tbl_va,
        "stills_sec5_patches": stills_sec5_patches,
        "lv_sec6_patches": lv_sec6_patches,
        "sec4_u64_patches": sec4_u64_patches,
        "symbols": {
            **c_syms,
            **stills_tramp_vas,
            **lv_info["trampolines"],
        },
        "meta": meta,
    }
