#!/usr/bin/env python3
"""open-gfx100ii — One-command local builder & modular customizer for GFX100 II Slot 2 RAM-only enhancements.

Synthesizes verified Section 4 `.ram_patches.json` manifests locally from user-supplied
official Fujifilm `.DAT` firmware updaters (never distributed in this repository), and
optionally invokes an external `fujimod` packager to generate byte-audited Slot 2 SD card
boot files (`ffboot.bin` + `marble_init.bin`).

Examples:
  # Default: build the 6-in-1 Full Suite (Open Gate 24P + 8K->4K + 180° Shutter + 30 fps All-Scopes + HDMI 4:3 + RAW-A v1.0):
  python3 build.py --fw-version 2.50 --firmware-dir firmware --out-dir build

  # Classic R3 4-in-1 Video Quartet (without RAW-A / HDMI):
  python3 build.py --target r3 --fw-version 2.50 --firmware-dir firmware --out-dir build

  # Custom modular combination (any non-empty subset of the 6 modules):
  python3 build.py --features og-24p,shutter-180,hdmi-4x3,raw-a --fw-version 2.50 --firmware-dir firmware --out-dir build

  # Launch the local desktop sidebar customizer UI (http://127.0.0.1:8765/):
  python3 build.py --ui --firmware-dir firmware --out-dir build --packager build/packager/gfx100ii-sd-card

  # Package verified Slot 2 SD card files + ZIP:
  python3 build.py --fw-version 2.50 --firmware-dir firmware --out-dir build \\
      --sd-card --packager build/packager/gfx100ii-sd-card --zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.bundle_r3 import (  # noqa: E402
    build_r3_video_quartet,
    derive_slot2_recipe,
    package_slot2_sd_card,
)
from src.customizer.engine import (  # noqa: E402
    LIVE_MODULE_IDS,
    MODULE_CATALOG,
    PRESETS,
    compose_custom_manifest,
    compute_budget,
    normalize_features,
    verify_custom_in_unicorn,
)
from src.customizer.server import run_ui_server  # noqa: E402
from src.fast_waveform.builder import build_fast_waveform  # noqa: E402
from src.firmware_dat import FirmwareImage, load_firmware_image  # noqa: E402
from src.flog2c_cinema import (  # noqa: E402
    SUPPORTED_SHARPNESS_MODES,
    build_flog2c_cinema,
    build_flog2c_cinema_sec5_patches,
)
from src.hdmi_monitor.builder import build_hdmi_standalone_words  # noqa: E402
from src.lut_3d import (  # noqa: E402
    build_lut_3d,
    build_lut_3d_sec5_patches,
    convert_cube_to_xp5_lut,
)
from src.opengate_24p import build_opengate_24p  # noqa: E402
from src.opengate_48p import SUPPORTED_OG48_FPS_MODES, build_opengate_48p  # noqa: E402
from src.oversampled_4k import build_oversampled_4k  # noqa: E402
from src.raw_a.builder import build_raw_a_standalone  # noqa: E402
from src.shutter_180.builder import build_shutter_180  # noqa: E402

DEFAULT_TARGET = "full"
TARGETS = (
    "opengate-24p",
    "oversampled-4k",
    "shutter-180",
    "fast-waveform",
    "hdmi-4x3",
    "raw-a",
    "r3",
    DEFAULT_TARGET,
)
EXPERIMENTAL_TARGETS = ("opengate-48p", "flog2c-cinema", "lut-3d")
DEFAULT_RECIPE_V250 = ROOT / "recipes" / "gfx100ii_v250_slot2.json"


def _write_manifest(out_path: Path, words: List[dict]) -> str:
    payload = (json.dumps({"words": words}, indent=2) + "\n").encode("utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


class PackagerError(ValueError):
    """A requested local packager could not be used."""


def _checked_packager(value: Optional[str]) -> Path:
    hint = ("Run `python3 scripts/build_packager.py` first, then pass "
            "`--packager build/packager/gfx100ii-sd-card` or the printed executable path.")
    if not value:
        raise PackagerError(f"--sd-card requires a packager. {hint}")
    path = Path(value).expanduser()
    if os.name == "nt" and not path.suffix and not path.is_file():
        path = path.with_suffix(".exe")
    if not path.is_file() or not os.access(path, os.X_OK):
        raise PackagerError(f"Packager missing or not executable: {path}. {hint}")
    return path


def run_build(args: argparse.Namespace) -> dict:
    if not __debug__:
        raise RuntimeError("Build checks require Python without -O or PYTHONOPTIMIZE")

    if getattr(args, "convert_cube", None):
        in_cube, out_lut = args.convert_cube
        info = convert_cube_to_xp5_lut(in_cube, out_lut)
        print(
            f"[PASS] Converted {info['input']} ({info['input_size']}^3) -> "
            f"{info['output']} ({info['output_bytes']} B XP5 8-bank 17^3 hardware LUT)"
        )
        return info

    if args.list:
        out = {"modules": list(MODULE_CATALOG), "presets": list(PRESETS)}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return out

    if args.budget:
        feats = [x.strip() for x in (args.features or "").split(",") if x.strip()]
        if not feats:
            feats = list(LIVE_MODULE_IDS) if args.target == "full" else (
                ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform"] if args.target == "r3" else [args.target]
            )
        b = compute_budget(feats, compact_raw_bss=args.compact_raw_bss)
        print(json.dumps(b, ensure_ascii=False, indent=2))
        return b

    # Check the requested tool before loading firmware or starting a manifest-only UI.
    packager = _checked_packager(args.packager) if args.sd_card or (args.ui and args.packager) else None
    if args.ui:
        run_ui_server(
            port=args.port,
            firmware_dir=Path(args.firmware_dir),
            out_dir=Path(args.out_dir),
            packager=packager,
            recipe_path=Path(args.recipe) if args.recipe else None,
            eterna_dat=Path(args.eterna_dat) if args.eterna_dat else None,
        )
        return {"ui": True}

    if args.raw_ui:
        import importlib.util

        gui_py = ROOT / "tools" / "fraw-tool" / "gui.py"
        spec = importlib.util.spec_from_file_location("fraw_tool_gui", gui_py)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Failed to load {gui_py}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.run_gui_server(port=args.port if args.port != 8765 else 8766, open_browser=True)
        return {"raw_ui": True}

    fw_ver: str = args.fw_version
    fw_key = f"gfx100ii-{fw_ver}"
    tag = "v" + fw_ver.replace(".", "")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir: Optional[Path] = None if args.no_cache else (out_dir / "cache")

    fw_dir = Path(args.firmware_dir).resolve() if args.firmware_dir else None
    gfx_dat = Path(args.gfx_dat).resolve() if args.gfx_dat else None
    eterna_dat = Path(args.eterna_dat).resolve() if args.eterna_dat else None

    # Custom modular subset via `--features`
    if args.features:
        raw_feats = [x.strip() for x in args.features.split(",") if x.strip()]
        feats = normalize_features(raw_feats)
        budget = compute_budget(feats)
        if not budget["can_build_now"]:
            raise ValueError(f"Selected features cannot be built: {budget['notes']}")

        print(f"[build] Loading official GFX100 II v{fw_ver} firmware (.DAT)...")
        gfx = load_firmware_image(fw_key, explicit_path=gfx_dat, firmware_dir=fw_dir, cache_dir=cache_dir)
        print(f"  OK: {gfx.dat_path.name} (SHA-256 verified)")

        et: Optional[FirmwareImage] = None
        if budget["needs_eterna"]:
            print("[build] Loading official GFX ETERNA 55 firmware (.DAT) for Open Gate tables...")
            et = load_firmware_image("eterna55", explicit_path=eterna_dat, firmware_dir=fw_dir, cache_dir=cache_dir)
            print(f"  OK: {et.dat_path.name} (ETERNA 55 v{et.spec.version}, SHA-256 verified)")

        composed = compose_custom_manifest(gfx, et, fw_ver, feats)
        try:
            uni = verify_custom_in_unicorn(composed)
        except ImportError:
            uni = {"ok": True, "skipped": "unicorn not installed"}

        slug = "_".join(composed["features"])
        manifest_path = out_dir / f"custom_{slug}_{tag}.ram_patches.json"
        digest = _write_manifest(manifest_path, composed["words"])
        print(
            f"[PASS] {manifest_path.name}: {len(composed['words'])} words "
            f"(features={','.join(composed['features'])}, chain={'->'.join(composed['leaf_chain']) or 'sec4'}), "
            f"sha256={digest[:16]}..."
        )
        receipt: Dict[str, object] = {
            "firmware_version": fw_ver,
            "gfx_dat": gfx.dat_path.name,
            "eterna_dat": et.dat_path.name if et else None,
            "eterna_version": et.spec.version if et else None,
            "eterna_sha256": et.spec.expected_sha256 if et else None,
            "custom_features": composed["features"],
            "leaf_chain": composed["leaf_chain"],
            "manifest_path": str(manifest_path),
            "manifest_sha256": digest,
            "unicorn": uni,
            "budget": composed["budget"],
        }
        if args.sd_card:
            assert packager is not None
            recipe_path = Path(args.recipe).resolve() if args.recipe else DEFAULT_RECIPE_V250
            recipe_bytes = None if args.recipe else derive_slot2_recipe(recipe_path, gfx, fw_ver)
            sd_out = out_dir / f"sd-card-custom-{slug}-{tag}"
            zip_name = f"gfx100ii_custom_{slug}_{tag}_slot2.zip" if args.zip else None
            print(f"[build] Packaging & auditing Slot 2 SD card for custom `{slug}` (v{fw_ver})...")
            receipt["sd_card"] = package_slot2_sd_card(
                packager=packager.resolve(),
                recipe=recipe_path,
                carrier_dat=gfx.dat_path,
                patch_json=manifest_path,
                out_dir=sd_out,
                zip_name=zip_name,
                recipe_bytes=recipe_bytes,
            )
            print(f"[PASS] Slot 2 SD card ready at {sd_out} (0 unapproved ffboot bytes, marble_init CRC32 verified)")
        receipt_path = out_dir / f"build_receipt_custom_{slug}_{tag}.json"
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(f"[build] Receipt written to {receipt_path}")
        return receipt

    # Preset target mode (`--target ...`)
    target = args.target
    if target not in (*TARGETS, *EXPERIMENTAL_TARGETS, "all"):
        raise ValueError(f"Unsupported build target: {target}")
    targets = TARGETS if target == "all" else (target,)
    cinema_sharp = getattr(args, "cinema_sharpness", "eterna")
    cinema_matrix = bool(getattr(args, "cinema_matrix", False))
    with_flog2c_cinema = bool(getattr(args, "flog2c_cinema", False))
    flog2c_needs_eterna = (cinema_sharp == "eterna") or cinema_matrix
    needs_eterna = any(
        t in ("opengate-24p", "opengate-48p", "r3", "full") or (t == "flog2c-cinema" and flog2c_needs_eterna)
        for t in targets
    )

    print(f"[build] Loading official GFX100 II v{fw_ver} firmware (.DAT)...")
    gfx = load_firmware_image(fw_key, explicit_path=gfx_dat, firmware_dir=fw_dir, cache_dir=cache_dir)
    print(f"  OK: {gfx.dat_path.name} (SHA-256 verified)")

    et = None
    if needs_eterna:
        print("[build] Loading official GFX ETERNA 55 firmware (.DAT) for Open Gate / Cinema tables...")
        et = load_firmware_image("eterna55", explicit_path=eterna_dat, firmware_dir=fw_dir, cache_dir=cache_dir)
        print(f"  OK: {et.dat_path.name} (ETERNA 55 v{et.spec.version}, SHA-256 verified)")

    receipt = {
        "firmware_version": fw_ver,
        "gfx_dat": gfx.dat_path.name,
        "eterna_dat": et.dat_path.name if et else None,
        "eterna_version": et.spec.version if et else None,
        "eterna_sha256": et.spec.expected_sha256 if et else None,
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

        elif item == "hdmi-4x3":
            words, meta = build_hdmi_standalone_words(gfx, version=fw_ver)
            path = out_dir / f"hdmi_4x3_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(f"[PASS] {path.name}: {len(words)} words (site={meta['site']}), sha256={digest[:16]}...")

        elif item == "raw-a":
            words, meta = build_raw_a_standalone(gfx, version=fw_ver)
            path = out_dir / f"raw_a_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(lzss={meta['compressed_bytes']}B->{meta['raw_bytes']}B, hooks={meta['hooks']}), "
                f"sha256={digest[:16]}..."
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

        elif item == "opengate-48p":
            assert et is not None
            fps_mode = getattr(args, "og48_fps", "48.00")
            with_lut_3d = bool(getattr(args, "lut_3d", False))
            lut_trigger = getattr(args, "lut_trigger", "flog2c")
            extra_sec5: Dict[int, tuple] = {}
            cinema_meta = None
            lut_meta = None
            if with_flog2c_cinema:
                c_patches, cinema_meta = build_flog2c_cinema_sec5_patches(
                    gfx, sharpness=cinema_sharp, cinema_matrix=cinema_matrix, et=et
                )
                extra_sec5.update(c_patches)
            if with_lut_3d:
                l_patches, lut_meta = build_lut_3d_sec5_patches(gfx, trigger=lut_trigger)
                overlap = set(extra_sec5) & set(l_patches)
                assert not overlap, f"Section 5 patch conflict between flog2c-cinema and lut-3d: {overlap}"
                extra_sec5.update(l_patches)
            words, _sec5, meta = build_opengate_48p(
                gfx, et, version=fw_ver, fps_mode=fps_mode, extra_sec5_patches=extra_sec5 or None
            )
            if cinema_meta is not None:
                meta["flog2c_cinema"] = cinema_meta
            if lut_meta is not None:
                meta["lut_3d"] = lut_meta
            suffix = "_4795" if fps_mode == "47.95" else ""
            if with_flog2c_cinema:
                suffix += f"_cinema_{cinema_sharp}" + ("_mtx" if cinema_matrix else "")
            if with_lut_3d:
                suffix += "_lut3d_" + lut_trigger.replace(":", "_")
            path = out_dir / f"opengate_48p{suffix}_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"({meta['fps_mode']}P, {meta['sec5_writes']} sec5, {meta['sec6_writes']} sec6, "
                f"cave_free={meta['cave_free_bytes']} B), sha256={digest[:16]}..."
            )

        elif item == "flog2c-cinema":
            words, _sec5, meta = build_flog2c_cinema(
                gfx, version=fw_ver, sharpness=cinema_sharp, cinema_matrix=cinema_matrix, et=et
            )
            suffix = f"_{cinema_sharp}" + ("_mtx" if cinema_matrix else "")
            path = out_dir / f"flog2c_cinema{suffix}_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(sharpness={meta['sharpness_mode']}, matrix={meta['cinema_matrix']}, "
                f"{meta['sec5_writes']} sec5, cave_free={meta['cave_free_bytes']} B), sha256={digest[:16]}..."
            )

        elif item == "lut-3d":
            lut_trigger = getattr(args, "lut_trigger", "flog2c")
            words, _sec5, meta = build_lut_3d(gfx, version=fw_ver, trigger=lut_trigger)
            trig_slug = lut_trigger.strip().lower().replace(":", "_")
            path = out_dir / f"lut_3d_{trig_slug}_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(trigger={meta['trigger']}, cave_a={meta['cave_a_used_bytes']} B, "
                f"{meta['sec5_writes']} sec5, cave_free={meta['cave_free_bytes']} B), sha256={digest[:16]}..."
            )

        elif item == "r3":
            assert et is not None
            words, _sec5, meta = build_r3_video_quartet(gfx, et, version=fw_ver, wave_ms=30)
            path = out_dir / f"r3_video_quartet_{tag}.ram_patches.json"
            digest = _write_manifest(path, words)
            manifests[item] = {"path": str(path), "sha256": digest, **meta}
            print(
                f"[PASS] {path.name}: {len(words)} words "
                f"(base={meta['base_words']} [1 tail-branch], fast-waveform={meta['fast_waveform_words']} "
                f"[{meta['wave_ms']} ms / {meta['nominal_max_fps']} fps], cave_free={meta['cave_free_bytes']} B), "
                f"sha256={digest[:16]}..."
            )

        elif item == "full":
            assert et is not None
            composed = compose_custom_manifest(gfx, et, fw_ver, list(LIVE_MODULE_IDS))
            try:
                uni = verify_custom_in_unicorn(composed)
            except ImportError:
                uni = {"ok": True, "skipped": "unicorn not installed"}
            path = out_dir / f"full_6in1_{tag}.ram_patches.json"
            digest = _write_manifest(path, composed["words"])
            manifests[item] = {
                "path": str(path),
                "sha256": digest,
                "version": fw_ver,
                "features": composed["features"],
                "leaf_chain": composed["leaf_chain"],
                "total_words": len(composed["words"]),
                "unicorn": uni,
            }
            print(
                f"[PASS] {path.name}: {len(composed['words'])} words "
                f"(6-in-1: {','.join(composed['features'])}), sha256={digest[:16]}..."
            )

    receipt["manifests"] = manifests

    if args.sd_card:
        assert packager is not None
        sd_target = DEFAULT_TARGET if target == "all" else target
        patch_path = Path(manifests[sd_target]["path"])
        recipe_path = Path(args.recipe).resolve() if args.recipe else DEFAULT_RECIPE_V250
        recipe_bytes = None if args.recipe else derive_slot2_recipe(recipe_path, gfx, fw_ver)
        sd_out = out_dir / f"sd-card-{sd_target}-{tag}"
        zip_name = f"gfx100ii_{sd_target}_{tag}_slot2.zip" if args.zip else None
        print(f"[build] Packaging & auditing Slot 2 SD card for `{sd_target}` (v{fw_ver})...")
        sd_receipt = package_slot2_sd_card(
            packager=packager.resolve(),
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
        description="Locally synthesize GFX100 II RAM-only Slot 2 patches & custom bundles from official Fujifilm .DAT files."
    )
    p.add_argument(
        "--target",
        choices=(*TARGETS, *EXPERIMENTAL_TARGETS, "all"),
        default=DEFAULT_TARGET,
        help="Default: full (6-in-1). Also supports r3 (4-in-1), individual modules, opengate-48p, flog2c-cinema, lut-3d, or all.",
    )
    p.add_argument(
        "--og48-fps",
        choices=SUPPORTED_OG48_FPS_MODES,
        default="48.00",
        help="High-framerate mode for `--target opengate-48p`: 48.00 (default, true 48.000 fps) or 47.95 (48000/1001 fps).",
    )
    p.add_argument(
        "--flog2c-cinema",
        action="store_true",
        help="Compose `flog2c-cinema` ISP tuning onto `--target opengate-48p` in a single Slot 2 boot.",
    )
    p.add_argument(
        "--cinema-sharpness",
        choices=SUPPORTED_SHARPNESS_MODES,
        default="eterna",
        help="F-Log/2/2C base sharpness mode for `flog2c-cinema`: eterna (default, ETERNA 55 [5..0]), half (stock>>1), or zero (0).",
    )
    p.add_argument(
        "--cinema-matrix",
        action="store_true",
        help="Experimental: also override F-Log2 C 3x3 color matrix (idx 22) with ETERNA 55's matrix (verify on ColorChecker).",
    )
    p.add_argument(
        "--lut-3d",
        action="store_true",
        help="Compose Track 1A bake-in hardware 17^3 3D LUT (`lut-3d`) onto `--target opengate-48p`.",
    )
    p.add_argument(
        "--lut-trigger",
        type=str,
        default="flog2c",
        help="Activation mode for `lut-3d`: flog2c (default), flog2, all, or fsim:<id>.",
    )
    p.add_argument(
        "--convert-cube",
        nargs=2,
        metavar=("IN_CUBE", "OUT_LUT"),
        default=None,
        help="Convert a 17^3/33^3/65^3 Adobe `.cube` file into a 46,656 B XP5 8-bank `CUSTOM.LUT` and exit.",
    )
    p.add_argument(
        "--features",
        type=str,
        default=None,
        help="Comma-separated modular subset (e.g. og-24p,shutter-180,hdmi-4x3,raw-a). Overrides --target.",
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
    p.add_argument("--eterna-dat", type=str, default=None, help="Official GXUP0009.DAT (v1.20 or v1.10, auto-detected).")
    p.add_argument(
        "--out-dir",
        type=str,
        default="build",
        help="Output directory for local manifests and stream cache (gitignored; default: ./build).",
    )
    p.add_argument("--no-cache", action="store_true", help="Disable unpacked stream cache under <out-dir>/cache.")
    p.add_argument("--sd-card", action="store_true", help="Package Slot 2 SD card files via external fujimod packager.")
    p.add_argument("--packager", type=str, default=None, help="Slot 2 executable built by python3 scripts/build_packager.py.")
    p.add_argument("--recipe", type=str, default=None, help="Path to Slot 2 boot recipe JSON (default: recipes/gfx100ii_v250_slot2.json).")
    p.add_argument("--zip", action="store_true", help="Also emit a verified ZIP archive alongside the SD card folder.")
    p.add_argument("--list", action="store_true", help="Print the available modular catalog and presets as JSON.")
    p.add_argument("--budget", action="store_true", help="Calculate Section-4/Section-5/BSS byte budget and exit.")
    p.add_argument("--compact-raw-bss", action="store_true", help="Simulate compact 960 B RAW-A log buffer in --budget.")
    p.add_argument("--ui", action="store_true", help="Launch the local desktop sidebar customizer web UI.")
    p.add_argument("--raw-ui", action="store_true", help="Launch the local desktop fraw-tool batch CinemaDNG transcode GUI.")
    p.add_argument("--port", type=int, default=8765, help="Local HTTP port for --ui / --raw-ui (default: 8765 / 8766).")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        run_build(args)
    except PackagerError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
