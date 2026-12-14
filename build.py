#!/usr/bin/env python3
"""open-gfx100ii — One-command local builder for GFX100 II RAM-only (Slot 2) enhancements.

Synthesizes verified Section 4 `.ram_patches.json` manifests locally from user-supplied
official Fujifilm `.DAT` firmware updaters (never distributed in this repository), and
optionally invokes an external `fujimod` packager to generate byte-audited Slot 2 SD card
boot files (`ffboot.bin` + `marble_init.bin`).

Examples:
  # Default: build the unified R3 4-in-1 Video Quartet (Open Gate 24P + 8K->4K + 180° Shutter + 30 fps Fast Waveform) for v2.50:
  python3 build.py --target r3 --firmware-dir firmware --out-dir build

  # Build standalone 30 fps Fast Waveform (30 ms) for v2.50 or v2.51 (no ETERNA DAT required):
  python3 build.py --target fast-waveform --fw-version 2.50 --firmware-dir firmware --out-dir build

  # Build all v2.50 standalone manifests + R2 Trio + R3 4-in-1 Quartet:
  python3 build.py --target all --fw-version 2.50 --firmware-dir firmware --out-dir build

  # Build v2.51 standalone manifests (8K->4K + 180° Shutter + 30 fps Fast Waveform):
  python3 build.py --target all --fw-version 2.51 --firmware-dir firmware --out-dir build

  # Package verified 4-in-1 Slot 2 SD card files using external `fujimod` packager:
  python3 build.py --target r3 --firmware-dir firmware --out-dir build \\
      --sd-card --packager /path/to/gfx100ii-sd-card --zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.bundle_r2 import (  # noqa: E402
    build_r2_video_trio,
    build_r3_video_quartet,
    derive_slot2_recipe,
    package_slot2_sd_card,
)
from src.fast_waveform.builder import build_fast_waveform  # noqa: E402
from src.firmware_dat import FirmwareImage, load_firmware_image  # noqa: E402
from src.opengate_24p import build_opengate_24p  # noqa: E402
from src.oversampled_4k import build_oversampled_4k  # noqa: E402
from src.shutter_180.builder import build_shutter_180  # noqa: E402

DEFAULT_RECIPE_V250 = ROOT / "recipes" / "gfx100ii_v250_slot2.json"


def _write_manifest(out_path: Path, words: List[dict]) -> str:
    payload = (json.dumps({"words": words}, indent=2) + "\n").encode("utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def run_build(args: argparse.Namespace) -> dict:
    fw_ver: str = args.fw_version
    fw_key = f"gfx100ii-{fw_ver}"
    tag = "v" + fw_ver.replace(".", "")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir: Optional[Path] = None if args.no_cache else (out_dir / "cache")

    fw_dir = Path(args.firmware_dir).resolve() if args.firmware_dir else None
    gfx_dat = Path(args.gfx_dat).resolve() if args.gfx_dat else None
    eterna_dat = Path(args.eterna_dat).resolve() if args.eterna_dat else None

    target: str = args.target
    if fw_ver == "2.51" and target in ("opengate-24p", "r2", "r3"):
        raise ValueError(
            f"Target `{target}` currently supports GFX100 II v2.50 only. "
            "On v2.51, use `--target fast-waveform`, `--target oversampled-4k`, "
            "`--target shutter-180`, or `--target all`."
        )

    if target == "all":
        targets = ["oversampled-4k", "shutter-180", "fast-waveform"]
        if fw_ver == "2.50":
            targets = ["opengate-24p", "oversampled-4k", "shutter-180", "fast-waveform", "r2", "r3"]
    else:
        targets = [target]

    needs_eterna = any(t in ("opengate-24p", "r2", "r3") for t in targets)

    print(f"[build] Loading official GFX100 II v{fw_ver} firmware (.DAT)...")
    gfx: FirmwareImage = load_firmware_image(
        fw_key,
        explicit_path=gfx_dat,
        firmware_dir=fw_dir,
        cache_dir=cache_dir,
    )
    print(f"  OK: {gfx.dat_path.name} (SHA-256 verified)")

    et: Optional[FirmwareImage] = None
    if needs_eterna:
        print("[build] Loading official GFX ETERNA 55 v1.10 firmware (.DAT) for Open Gate tables...")
        et = load_firmware_image(
            "eterna55-1.10",
            explicit_path=eterna_dat,
            firmware_dir=fw_dir,
            cache_dir=cache_dir,
        )
        print(f"  OK: {et.dat_path.name} (SHA-256 verified)")

    receipt: Dict[str, object] = {
        "firmware_version": fw_ver,
        "gfx_dat": gfx.dat_path.name,
        "eterna_dat": et.dat_path.name if et else None,
        "manifests": {},
    }
    manifests: Dict[str, dict] = {}

    for item in targets:
        if item == "oversampled-4k":
            words, _sec5, meta = build_oversampled_4k(gfx, version=fw_ver)
            path = out_dir / f"oversampled_4k_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(f"[PASS] {path.name}: {len(words)} words ({meta['sec5_writes']} sec5), sha256={digest[:16]}...")

        elif item == "shutter-180":
            words, meta = build_shutter_180(gfx, version=fw_ver)
            path = out_dir / f"shutter_180_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(f"[PASS] {path.name}: {len(words)} words (state={meta['volatile_state_va']}), sha256={digest[:16]}...")

        elif item == "fast-waveform":
            words, meta = build_fast_waveform(gfx, version=fw_ver, wave_ms=30)
            path = out_dir / f"fast_waveform_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"({meta['wave_ms']} ms / up to {meta['nominal_max_fps']} fps, standalone), sha256={digest[:16]}..."
            )

        elif item == "opengate-24p":
            assert et is not None
            words, _sec5, meta = build_opengate_24p(gfx, et, version=fw_ver)
            path = out_dir / f"opengate_24p_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"({meta['sec5_writes']} sec5, {meta['sec6_writes']} sec6), sha256={digest[:16]}..."
            )

        elif item == "r2":
            assert et is not None
            words, _sec5, meta = build_r2_video_trio(gfx, et, version=fw_ver)
            path = out_dir / f"r2_video_trio_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(og={meta['og_words']} [3 chained], shutter={meta['shutter_words']} [verbatim], "
                f"os4k_cave_free={meta['os4k_cave_free_bytes']} B), sha256={digest[:16]}..."
            )

        elif item == "r3":
            assert et is not None
            words, _sec5, meta = build_r3_video_quartet(gfx, et, version=fw_ver, wave_ms=30)
            path = out_dir / f"r3_video_quartet_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(r2={meta['r2_words']} [1 tail-branch], fast-waveform={meta['fast_waveform_words']} "
                f"[{meta['wave_ms']} ms / {meta['nominal_max_fps']} fps], cave_free={meta['cave_free_bytes']} B), "
                f"sha256={digest[:16]}..."
            )

    receipt["manifests"] = manifests

    if args.sd_card:
        if not args.packager:
            raise ValueError("--sd-card requires `--packager /path/to/gfx100ii-sd-card` (built from fujimod).")
        sd_target = "r3" if "r3" in manifests else ("r2" if "r2" in manifests else targets[-1])
        patch_path = Path(manifests[sd_target]["path"])
        recipe_path = Path(args.recipe).resolve() if args.recipe else DEFAULT_RECIPE_V250
        recipe_bytes = None if args.recipe else derive_slot2_recipe(recipe_path, gfx, fw_ver)
        sd_out = out_dir / f"sd-card-{sd_target}-{tag}"
        zip_name = f"gfx100ii_{sd_target}_{tag}_slot2.zip" if args.zip else None
        print(f"[build] Packaging & auditing Slot 2 SD card for `{sd_target}` (v{fw_ver})...")
        sd_receipt = package_slot2_sd_card(
            packager=Path(args.packager).resolve(),
            recipe=recipe_path,
            carrier_dat=gfx.dat_path,
            patch_json=patch_path,
            out_dir=sd_out,
            zip_name=zip_name,
            recipe_bytes=recipe_bytes,
        )
        receipt["sd_card"] = sd_receipt
        print(
            f"[PASS] Slot 2 SD card ready at {sd_out} "
            f"(0 unapproved ffboot bytes, marble_init CRC32 verified)"
        )

    receipt_path = out_dir / f"build_receipt_{tag}.json"
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"[build] Receipt written to {receipt_path}")
    return receipt


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Locally synthesize GFX100 II Video Trio RAM-only patch manifests from official Fujifilm .DAT files."
    )
    p.add_argument(
        "--target",
        choices=("r3", "r2", "all", "opengate-24p", "oversampled-4k", "shutter-180", "fast-waveform"),
        default="r3",
        help="Build target (default: r3 4-in-1 Video Quartet; use `r2` for trio or `fast-waveform` standalone).",
    )
    p.add_argument(
        "--fw-version",
        choices=("2.50", "2.51"),
        default="2.50",
        help="Target GFX100 II firmware version (default: 2.50).",
    )
    p.add_argument(
        "--firmware-dir",
        type=str,
        default="firmware",
        help="Local directory containing user-supplied official Fujifilm .DAT files (default: ./firmware).",
    )
    p.add_argument("--gfx-dat", type=str, default=None, help="Explicit path to official GXUP0006.DAT.")
    p.add_argument("--eterna-dat", type=str, default=None, help="Explicit path to official GXUP0009.DAT.")
    p.add_argument(
        "--out-dir",
        type=str,
        default="build",
        help="Output directory for local manifests and stream cache (gitignored; default: ./build).",
    )
    p.add_argument("--no-cache", action="store_true", help="Disable unpacked stream cache under <out-dir>/cache.")
    p.add_argument("--sd-card", action="store_true", help="Package Slot 2 SD card files via external fujimod packager.")
    p.add_argument("--packager", type=str, default=None, help="Path to fujimod-compatible SD card packager binary.")
    p.add_argument("--recipe", type=str, default=None, help="Path to Slot 2 boot recipe JSON (default: recipes/gfx100ii_v250_slot2.json).")
    p.add_argument("--zip", action="store_true", help="Also emit a verified ZIP archive alongside the SD card folder.")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    run_build(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
