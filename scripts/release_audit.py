#!/usr/bin/env python3
"""Automated copyright, DMCA, privacy, and build-hygiene audit gate for the release package.

Run before every `git commit` or GitHub release:
  python3 scripts/release_audit.py

Verifies:
  1. Zero vendor firmware binaries, compiled blobs, archives, or generated `.ram_patches.json` files.
  2. Zero leaked absolute user paths, hardware backup references, or personal camera identifiers.
  3. Zero large embedded hex/integer blobs in source files that could indicate copied vendor tables.
  4. Zero legacy `vN_*` filenames.
  5. Verbatim GNU GPL-3.0 `LICENSE`, `UPSTREAM.md`, explicit `GPL-2.0-only` SPDX header on
     `tools/gfx100ii-sd-card.rs`, and required disclaimers in both `README.md` and `README.en.md`.
  6. Every `.py` file compiles cleanly with `py_compile`.
"""

from __future__ import annotations

import argparse
import json
import py_compile
import re
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache"}

FORBIDDEN_SUFFIXES = {
    ".dat",
    ".bin",
    ".elf",
    ".zip",
    ".img",
    ".rom",
    ".bak",
    ".raw",
    ".mp4",
    ".mov",
    ".raf",
    ".jpg",
    ".jpeg",
    ".png",
    ".o",
    ".so",
    ".dylib",
}

# Constructed dynamically so this audit script does not self-match its own needles
FORBIDDEN_LITERALS: Tuple[Tuple[str, str], ...] = (
    ("/Us" + "ers/", "leaked macOS home directory path"),
    ("/ho" + "me/", "leaked Linux home directory path"),
    ("C:\\Us" + "ers\\", "leaked Windows home directory path"),
    ("hardware-" + "backups", "reference to private hardware backups"),
    ("fla" + "sh.bin", "reference to private NOR flash dump"),
    ("0a193cff" + "0c0c180a", "reference to private camera EEPROM identifier"),
    ("r1-og24p-" + "subject-af", "out-of-scope internal AF bundle reference"),
    ("custom-" + "3dlut", "out-of-scope unreleased module reference"),
)

LEGACY_PREFIX_RE = re.compile(r"^v\d+_")
HEX_RUN_RE = re.compile(r"(?:0x[0-9a-fA-F]{2,8}\s*,\s*){32,}")
BYTE_BLOB_RE = re.compile(r"(?:\\x[0-9a-fA-F]{2}){64,}")

REQUIRED_FILES = (
    "LICENSE",
    "UPSTREAM.md",
    ".gitignore",
    "README.md",
    "README.en.md",
    "ACHIEVEMENTS.md",
    "CHANGELOG.md",
    "DEPLOY_PROMPT.md",
    "build.py",
    "scripts/build_packager.py",
    "tools/gfx100ii-sd-card.rs",
    "requirements.txt",
    "recipes/gfx100ii_v250_slot2.json",
    "src/aarch64.py",
    "src/firmware_dat.py",
    "src/opengate_24p.py",
    "src/video_layout.py",
    "src/oversampled_4k.py",
    "src/shutter_180/follow.S",
    "src/shutter_180/builder.py",
    "src/fast_waveform/__init__.py",
    "src/fast_waveform/wave.S",
    "src/fast_waveform/builder.py",
    "src/hdmi_monitor/__init__.py",
    "src/hdmi_monitor/monitor.S",
    "src/hdmi_monitor/builder.py",
    "src/raw_a/__init__.py",
    "src/raw_a/compiler.py",
    "src/raw_a/lzss.py",
    "src/raw_a/builder.py",
    "src/native_menu/__init__.py",
    "src/native_menu/builder.py",
    "src/native_menu/ffvg_icons.py",
    "src/opengate_48p.py",
    "src/flog2c_cinema.py",
    "src/rf_crop/__init__.py",
    "src/rf_crop/builder.py",
    "src/rf_crop/menu_strings.py",
    "src/rf_crop/stills_spec.py",
    "src/rf_crop/liveview_spec.py",
    "src/rf_crop/rf_crop.h",
    "src/rf_crop/rf_crop.c",
    "src/rf_crop/rf_view.c",
    "src/rf_crop/rf_xp5.c",
    "src/rf_crop/rf_crop_shared.h",
    "src/rf_crop/rf_stills_hooks.c",
    "src/rf_crop/rf_liveview_hooks.c",
    "src/rf_crop/rf_menu_hooks.c",
    "src/ui_turbo/__init__.py",
    "src/ui_turbo/core.py",
    "src/ui_turbo/animation.py",
    "src/ui_turbo/keys.py",
    "src/ui_turbo/display.py",
    "src/ui_turbo/touch.py",
    "src/ui_turbo/builder.py",
    "src/customizer/__init__.py",
    "src/customizer/engine.py",
    "src/customizer/server.py",
    "src/customizer/ui.html",
    "src/bundle_r3.py",
    "tools/fraw-tool/Cargo.toml",
    "tools/fraw-tool/src/main.rs",
    "tools/fraw-tool/src/ljpeg_sof3.rs",
    "tools/fraw-tool/src/nr.rs",
    "tools/fraw-tool/locales.json",
    "tools/fraw-tool/gui.py",
    "tools/fraw-tool/gui.html",
)


def audit_repository(root: Path = ROOT) -> List[str]:
    findings: List[str] = []

    for rel in REQUIRED_FILES:
        if not (root / rel).is_file():
            findings.append(f"MISSING required file: {rel}")

    # Verify verbatim GNU GPL-3.0 LICENSE
    lic = root / "LICENSE"
    if lic.is_file():
        lic_text = lic.read_text(encoding="utf-8", errors="replace")
        lic_lines = lic_text.splitlines()
        if "GNU GENERAL PUBLIC LICENSE" not in lic_text or "Version 3, 29 June 2007" not in lic_text:
            findings.append("LICENSE is missing verbatim GNU GPL v3 header")
        if len(lic_lines) < 650:
            findings.append(f"LICENSE appears truncated ({len(lic_lines)} lines; full GPL-3.0 is ~674 lines)")

    # Verify explicit GPL-2.0-only SPDX header on the host packager wrapper
    wrapper = root / "tools/gfx100ii-sd-card.rs"
    if wrapper.is_file():
        wrapper_head = "\n".join(wrapper.read_text(encoding="utf-8", errors="replace").splitlines()[:10])
        if "SPDX-License-Identifier: GPL-2.0-only" not in wrapper_head:
            findings.append("tools/gfx100ii-sd-card.rs missing explicit `SPDX-License-Identifier: GPL-2.0-only` header")

    # Verify required legal/safety disclaimers in both README.md and README.en.md
    for readme_name in ("README.md", "README.en.md"):
        readme = root / readme_name
        if readme.is_file():
            r_low = readme.read_text(encoding="utf-8", errors="replace").lower()
            for token, label in (
                ("not affiliated", "unofficial / non-affiliation disclaimer"),
                ("trademark", "FUJIFILM trademark disclaimer"),
                ("warranty", "no-warranty / use-at-your-own-risk disclaimer"),
                ("ram-only", "Slot 2 RAM-only hardware safety notice"),
                ("gpl-3.0", "GPL-3.0 license reference"),
                ("upstream.md", "UPSTREAM.md attribution link"),
            ):
                if token not in r_low:
                    findings.append(f"{readme_name} missing required {label} (`{token}`)")

    # Walk every file in the release tree (excluding git metadata / caches)
    for path in sorted(root.rglob("*")):
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if path.is_dir():
            if path.name in ("build", "firmware", "target") or path.name.startswith("sd-card-"):
                findings.append(f"FORBIDDEN local/build directory present in release tree: {path.relative_to(root)}")
            continue

        rel_str = str(path.relative_to(root))
        name_low = path.name.lower()

        if LEGACY_PREFIX_RE.match(path.name):
            findings.append(f"FORBIDDEN legacy vN_ filename: {rel_str}")

        if name_low.endswith(".ram_patches.json"):
            findings.append(f"FORBIDDEN generated patch manifest in release tree: {rel_str}")

        if path.suffix.lower() in FORBIDDEN_SUFFIXES:
            findings.append(f"FORBIDDEN binary/vendor/artifact file in release tree: {rel_str}")

        # Text hygiene scans on source/docs/config files
        if path.suffix.lower() in (".py", ".c", ".h", ".s", ".rs", ".toml", ".html", ".md", ".json", ".txt", ".yml", ".yaml", "") and path.name != "LICENSE":
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                findings.append(f"Non-UTF-8 / unexpected binary content in text file: {rel_str}")
                continue

            for needle, reason in FORBIDDEN_LITERALS:
                if needle in text:
                    findings.append(f"FORBIDDEN token ({reason}) in {rel_str}")

            if path.suffix.lower() in (".py", ".s"):
                if HEX_RUN_RE.search(text):
                    findings.append(f"Suspicious >=32-word hex blob literal in {rel_str}")
                if BYTE_BLOB_RE.search(text):
                    findings.append(f"Suspicious >=64-byte escaped blob literal in {rel_str}")

            if path.suffix.lower() == ".json":
                try:
                    json.loads(text)
                except json.JSONDecodeError as exc:
                    findings.append(f"Invalid JSON in {rel_str}: {exc}")

            if path.suffix.lower() == ".py":
                try:
                    py_compile.compile(str(path), doraise=True)
                except py_compile.PyCompileError as exc:
                    findings.append(f"Python syntax error in {rel_str}: {exc}")

    return findings


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=str, default=str(ROOT), help="Directory to audit (default: repo root).")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON report.")
    args = parser.parse_args(argv)

    target_root = Path(args.root).resolve()
    findings = audit_repository(target_root)

    if args.json:
        print(json.dumps({"root": str(target_root), "ok": not findings, "findings": findings}, indent=2))
    elif findings:
        print(f"[FAIL] Release audit found {len(findings)} issue(s) under {target_root}:")
        for f in findings:
            print(f"  - {f}")
    else:
        print(f"[PASS] Release audit clean (0 findings) under {target_root}")

    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
