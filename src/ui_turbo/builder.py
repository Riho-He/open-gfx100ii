"""Build GFX100 II v2.50/v2.51 Global UI Responsiveness Boost (`ui-turbo`) payload."""
from __future__ import annotations

import hashlib
from typing import Any, Dict, Tuple

from ..firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES
from . import animation, display, keys, touch
from .core import BASE, LIMIT, PatchSet

SUPPORTED_UI_TURBO_MODES: Tuple[str, ...] = ("fast", "instant")

# Use the MOV after the loader BL. Video / Plan B trampolines own the two BLs.
LOAD = {5: (0x015D71FC, 0x0158F288), 6: (0x015D73AC, 0x0158F478)}
INSTALL = {5: 0x00EFC000, 6: 0x00EFD000}


def loaders(version: str) -> Dict[int, Tuple[int, int]]:
    d = 8 if version == "2.51" else 0
    return {s: (pc + d, target + d) for s, (pc, target) in LOAD.items()}


def _constant(reg: int, value: int) -> str:
    return f"movz w{reg}, #{value & 65535}\nmovk w{reg}, #{value >> 16}, lsl #16"


def _install(p: PatchSet, section: int, call: int, target: int) -> None:
    """One guarded transaction per overlay. Addresses are baked into code, never RAM pointers."""
    p.check(call, f"bl #{target:#x}")
    entry = INSTALL[section]
    p.replace(call + 4, "mov w24, w0", f"b #{entry:#x}")
    code = ["mov w24, w0", "cbnz w0, 1f"]
    for va, (old, _) in sorted(p.edits[section].items()):
        code += [
            _constant(9, va),
            _constant(10, old),
            "ldr w11, [x9]",
            "eor w11, w11, w10",
            "cbnz w11, 1f",
        ]
    for va, (_, new) in sorted(p.edits[section].items()):
        code += [_constant(9, va), _constant(10, new), "str w10, [x9]", "dc cvac, x9"]
    code += ["dsb ish", "ic ialluis", "dsb ish", "isb", "1:", f"b @{call + 8:#x}"]
    p.stub(entry, "\n".join(code))
    if len(p.blobs[entry]) > 0x1000:
        raise ValueError(f"Section {section} installer overflow")


def build_ui_turbo(
    gfx: FirmwareImage,
    *,
    mode: str = "fast",
    single: bool = False,
) -> Dict[str, Any]:
    """Synthesize verified UI Turbo Section-4 edits + `[0x00EF8000, ...)` payload."""
    if mode not in SUPPORTED_UI_TURBO_MODES:
        raise ValueError(f"Unsupported UI Turbo animation mode: {mode!r}")
    if type(single) is not bool:
        raise ValueError("UI Turbo single-VSYNC flag must be a bool")
    ver = gfx.spec.version
    if ver not in ("2.50", "2.51") or gfx.spec != SUPPORTED_FIRMWARES[f"gfx100ii-{ver}"]:
        raise ValueError(f"Unsupported firmware image for UI Turbo: {gfx.spec}")

    p = PatchSet(gfx)
    animation.apply(p, mode, single)
    keys.apply(p)
    display.apply(p, single)
    touch.apply(p)
    for section, (call, target) in loaders(p.version).items():
        _install(p, section, call, target)

    payload_bytes = p.payload()
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    replaces_sha256 = hashlib.sha256(bytes(len(payload_bytes))).hexdigest()
    return {
        "version": ver,
        "mode": mode,
        "single_vsync": single,
        "vsync": 1 if single else 2,
        "patchset": p,
        "sec4_words": dict(p.edits[4]),
        "sec5_edits": dict(p.edits[5]),
        "sec6_edits": dict(p.edits[6]),
        "payload_address": BASE,
        "payload_limit": LIMIT,
        "payload_bytes": payload_bytes,
        "payload_size": len(payload_bytes),
        "payload_sha256": payload_sha256,
        "replaces_sha256": replaces_sha256,
        "loaders": loaders(ver),
        "installers": dict(INSTALL),
        "meta": {
            "version": ver,
            "animation": mode,
            "vsync": 1 if single else 2,
            "single_vsync": single,
            "payload_address": hex(BASE),
            "payload_bytes": len(payload_bytes),
            "payload_sha256": payload_sha256,
            "sec4_words": len(p.edits[4]),
            "sec5_writes": len(p.edits[5]),
            "sec6_writes": len(p.edits[6]),
            "stock_checks": len(p.checked),
        },
    }
