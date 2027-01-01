#!/usr/bin/env python3
"""open-gfx100ii — One-command local builder & modular customizer for GFX100 II Slot 2 RAM-only enhancements.

Synthesizes verified Section 4 `.ram_patches.json` manifests locally from user-supplied
official Fujifilm `.DAT` firmware updaters (never distributed in this repository), and
optionally invokes an external `openfugaku-tools` (`fujimod-recovery`) packager to generate byte-audited Slot 2 SD card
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
    ALL_9IN1_IDS,
    FULL_6IN1_IDS,
    LIVE_MODULE_IDS,
    MODULE_CATALOG,
    PLAN_B_IDS,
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
from src.opengate_24p import build_opengate_24p  # noqa: E402
from src.opengate_48p import SUPPORTED_OG48_FPS_MODES, build_opengate_48p  # noqa: E402
from src.oversampled_4k import build_oversampled_4k  # noqa: E402
from src.raw_a.builder import build_raw_a_standalone  # noqa: E402
from src.shutter_180.builder import build_shutter_180  # noqa: E402
from src.ui_turbo import SUPPORTED_UI_TURBO_MODES  # noqa: E402

DEFAULT_TARGET = "full"
TARGETS = (
    "opengate-24p",
    "oversampled-4k",
    "shutter-180",
    "fast-waveform",
    "hdmi-4x3",
    "raw-a",
    "ui-turbo",
    "r3",
    DEFAULT_TARGET,
    "plan-b",
)
EXPERIMENTAL_TARGETS = ("opengate-48p", "flog2c-cinema")
DEFAULT_RECIPE_V250 = ROOT / "recipes" / "gfx100ii_v250_slot2.json"


def _write_menu_files(files: dict[Path, bytes]) -> None:
    """Check the entire menu file set before changing anything in an existing build."""
    pending = []
    for dest, content in files.items():
        if dest.is_symlink() or (dest.exists() and (not dest.is_file() or dest.read_bytes() != content)):
            raise FileExistsError(f"Refusing to replace {dest}. Choose a fresh --out-dir.")
        if not dest.exists():
            pending.append((dest, content))
    for dest, content in pending:
        with dest.open("xb") as stream:
            stream.write(content)


def _write_manifest(
    out_path: Path,
    words: List[dict],
    payload_blobs: Optional[List[dict]] = None,
) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc: Dict[str, object] = {"words": words}
    menu_files = {}
    if payload_blobs:
        payload_entries: List[dict] = []
        stem = out_path.name.replace(".ram_patches.json", "")
        for idx, p in enumerate(payload_blobs):
            bin_name = p.get("filename") or f"{stem}_payload{idx}.bin"
            bin_path = out_path.parent / bin_name
            bin_bytes: bytes = p["bytes"]
            if Path(bin_name).name != bin_name or bin_path in menu_files or bin_path == out_path:
                raise ValueError(f"Invalid or duplicate menu payload filename: {bin_name}")
            menu_files[bin_path] = bin_bytes
            payload_entries.append(
                {
                    "address": int(p["address"]),
                    "file": bin_name,
                    "sha256": p["sha256"],
                    "replaces": p["replaces"],
                }
            )
        doc["payloads"] = payload_entries
    payload = (json.dumps(doc, indent=2) + "\n").encode("utf-8")
    if menu_files:
        _write_menu_files({**menu_files, out_path: payload})
    else:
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


def _validate_experimental_args(args: argparse.Namespace) -> None:
    """Reject options that would otherwise silently build a different camera image."""
    og = args.target == "opengate-48p"
    cinema = args.target == "flog2c-cinema" or args.flog2c_cinema
    rf_crop = bool(getattr(args, "rf_crop", False))
    ui_turbo_flag = bool(getattr(args, "ui_turbo", False))
    ui_turbo_mode = getattr(args, "ui_turbo_mode", None)
    ui_turbo_60fps = bool(getattr(args, "ui_turbo_60fps", False))
    feats_has_ui = bool(args.features) and ("ui-turbo" in normalize_features([x.strip() for x in args.features.split(",") if x.strip()]))
    ui_turbo_active = args.target == "ui-turbo" or ui_turbo_flag or feats_has_ui
    fused = args.target == "plan-b" and (rf_crop or ui_turbo_flag)
    if (og or cinema or fused) and (args.features or args.budget or args.ui or args.raw_ui or args.list):
        raise ValueError("Experimental/fused targets require a standalone --target build")
    if rf_crop and args.target != "plan-b":
        raise ValueError("--rf-crop requires --target plan-b")
    if ui_turbo_flag and args.target not in ("plan-b", "full", "r3"):
        raise ValueError("--ui-turbo requires --target plan-b, full, or r3 (or use --target ui-turbo / --features ...,ui-turbo)")
    if (ui_turbo_mode is not None or ui_turbo_60fps) and not ui_turbo_active:
        raise ValueError("--ui-turbo-mode and --ui-turbo-60fps require --target ui-turbo, --ui-turbo, or --features ...,ui-turbo")
    if not og and (args.flog2c_cinema or args.og48_fps is not None):
        raise ValueError("--flog2c-cinema and --og48-fps require --target opengate-48p")
    if (args.cinema_matrix or args.cinema_sharpness is not None) and not cinema:
        raise ValueError("Enable --flog2c-cinema or use --target flog2c-cinema for Cinema options")


def run_build(args: argparse.Namespace) -> dict:
    if not __debug__:
        raise RuntimeError("Build checks require Python without -O or PYTHONOPTIMIZE")

    _validate_experimental_args(args)

    if args.list:
        out = {"modules": list(MODULE_CATALOG), "presets": list(PRESETS)}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return out

    if args.budget:
        feats = [x.strip() for x in (args.features or "").split(",") if x.strip()]
        if not feats:
            if args.target == "full":
                feats = list(FULL_6IN1_IDS)
            elif args.target == "plan-b":
                feats = list(PLAN_B_IDS)
            elif args.target == "r3":
                feats = ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform"]
            elif args.target == "ui-turbo":
                feats = ["ui-turbo"]
            else:
                feats = [args.target]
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

        ui_mode = args.ui_turbo_mode or "fast"
        ui_60fps = bool(getattr(args, "ui_turbo_60fps", False))
        composed = compose_custom_manifest(
            gfx,
            et,
            fw_ver,
            feats,
            ui_turbo_mode=ui_mode,
            ui_turbo_single_vsync=ui_60fps,
        )
        try:
            uni = verify_custom_in_unicorn(composed)
        except ImportError:
            uni = {"ok": True, "skipped": "unicorn not installed"}

        slug = "_".join(composed["features"])
        manifest_path = out_dir / f"custom_{slug}_{tag}.ram_patches.json"
        digest = _write_manifest(manifest_path, composed["words"], composed.get("payload_blobs"))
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
    cinema_sharp = args.cinema_sharpness or "eterna"
    cinema_matrix = bool(getattr(args, "cinema_matrix", False))
    with_flog2c_cinema = bool(getattr(args, "flog2c_cinema", False))
    flog2c_needs_eterna = (cinema_sharp == "eterna") or cinema_matrix
    needs_eterna = any(
        t in ("opengate-24p", "opengate-48p", "r3", "full", "plan-b")
        or (t == "flog2c-cinema" and flog2c_needs_eterna)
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

        elif item == "ui-turbo":
            ui_mode = args.ui_turbo_mode or "fast"
            ui_60fps = bool(getattr(args, "ui_turbo_60fps", False))
            composed = compose_custom_manifest(
                gfx,
                None,
                fw_ver,
                ["ui-turbo"],
                ui_turbo_mode=ui_mode,
                ui_turbo_single_vsync=ui_60fps,
            )
            try:
                uni = verify_custom_in_unicorn(composed)
            except ImportError:
                uni = {"ok": True, "skipped": "unicorn not installed"}
            vsync_tag = "60fps" if ui_60fps else "safe"
            stem = f"ui_turbo_{ui_mode}_{vsync_tag}"
            path = out_dir / f"{stem}_{tag}.ram_patches.json"
            digest = _write_manifest(path, composed["words"], composed.get("payload_blobs"))
            manifests[item] = {
                "path": str(path),
                "sha256": digest,
                "version": fw_ver,
                "features": composed["features"],
                "total_words": len(composed["words"]),
                "ui_turbo": composed["ui_turbo"]["meta"],
                "unicorn": uni,
            }
            print(
                f"[PASS] {path.name}: {len(composed['words'])} words + "
                f"{composed['ui_turbo']['payload_size']} B payload "
                f"(UI Turbo {ui_mode}, {1 if ui_60fps else 2}-VSYNC), sha256={digest[:16]}..."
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
            fps_mode = args.og48_fps or "48.00"
            extra_sec5: Dict[int, tuple] = {}
            cinema_meta = None
            if with_flog2c_cinema:
                c_patches, cinema_meta = build_flog2c_cinema_sec5_patches(
                    gfx, sharpness=cinema_sharp, cinema_matrix=cinema_matrix, et=et
                )
                extra_sec5.update(c_patches)
            words, _sec5, meta = build_opengate_48p(
                gfx, et, version=fw_ver, fps_mode=fps_mode, extra_sec5_patches=extra_sec5 or None
            )
            if cinema_meta is not None:
                meta["flog2c_cinema"] = cinema_meta
            suffix = "_4795" if fps_mode == "47.95" else ""
            if with_flog2c_cinema:
                suffix += f"_cinema_{cinema_sharp}" + ("_mtx" if cinema_matrix else "")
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

        elif item == "r3":
            assert et is not None
            if getattr(args, "ui_turbo", False):
                ui_mode = args.ui_turbo_mode or "fast"
                ui_60fps = bool(getattr(args, "ui_turbo_60fps", False))
                composed = compose_custom_manifest(
                    gfx,
                    et,
                    fw_ver,
                    ["og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "ui-turbo"],
                    ui_turbo_mode=ui_mode,
                    ui_turbo_single_vsync=ui_60fps,
                )
                try:
                    uni = verify_custom_in_unicorn(composed)
                except ImportError:
                    uni = {"ok": True, "skipped": "unicorn not installed"}
                vsync_tag = "60fps" if ui_60fps else "safe"
                path = out_dir / f"r3_ui_turbo_{ui_mode}_{vsync_tag}_{tag}.ram_patches.json"
                digest = _write_manifest(path, composed["words"], composed.get("payload_blobs"))
                manifests[item] = {
                    "path": str(path),
                    "sha256": digest,
                    "version": fw_ver,
                    "features": composed["features"],
                    "leaf_chain": composed["leaf_chain"],
                    "total_words": len(composed["words"]),
                    "ui_turbo": composed["ui_turbo"]["meta"],
                    "unicorn": uni,
                }
                print(
                    f"[PASS] {path.name}: {len(composed['words'])} words + UI Turbo ({ui_mode}, {vsync_tag}), "
                    f"sha256={digest[:16]}..."
                )
            else:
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
            with_ui = bool(getattr(args, "ui_turbo", False))
            ui_mode = args.ui_turbo_mode or "fast"
            ui_60fps = bool(getattr(args, "ui_turbo_60fps", False))
            feats_full = [*FULL_6IN1_IDS, "ui-turbo"] if with_ui else list(FULL_6IN1_IDS)
            composed = compose_custom_manifest(
                gfx,
                et,
                fw_ver,
                feats_full,
                ui_turbo_mode=ui_mode,
                ui_turbo_single_vsync=ui_60fps,
            )
            try:
                uni = verify_custom_in_unicorn(composed)
            except ImportError:
                uni = {"ok": True, "skipped": "unicorn not installed"}
            vsync_tag = "60fps" if ui_60fps else "safe"
            stem = f"full_6in1_ui_turbo_{ui_mode}_{vsync_tag}" if with_ui else "full_6in1"
            path = out_dir / f"{stem}_{tag}.ram_patches.json"
            digest = _write_manifest(path, composed["words"], composed.get("payload_blobs"))
            full_entry: Dict[str, object] = {
                "path": str(path),
                "sha256": digest,
                "version": fw_ver,
                "features": composed["features"],
                "leaf_chain": composed["leaf_chain"],
                "total_words": len(composed["words"]),
                "unicorn": uni,
            }
            if with_ui:
                full_entry["ui_turbo"] = composed["ui_turbo"]["meta"]
            manifests[item] = full_entry
            print(
                f"[PASS] {path.name}: {len(composed['words'])} words "
                f"({','.join(composed['features'])}), sha256={digest[:16]}..."
            )

        elif item == "plan-b":
            assert et is not None
            with_rf_crop = bool(getattr(args, "rf_crop", False))
            with_ui_turbo = bool(getattr(args, "ui_turbo", False))
            ui_mode = args.ui_turbo_mode or "fast"
            ui_60fps = bool(getattr(args, "ui_turbo_60fps", False))
            feats_pb = list(PLAN_B_IDS)
            if with_rf_crop:
                feats_pb.append("rf-crop")
            if with_ui_turbo:
                feats_pb.append("ui-turbo")
            composed = compose_custom_manifest(
                gfx,
                et,
                fw_ver,
                feats_pb,
                raw_a_default_on=True,
                sh180_default_on=True,
                flog2_sharp=True,
                flog2_sharp_default=1,
                rf_crop=with_rf_crop,
                ui_turbo_mode=ui_mode,
                ui_turbo_single_vsync=ui_60fps,
            )
            try:
                uni = verify_custom_in_unicorn(composed)
            except ImportError:
                uni = {"ok": True, "skipped": "unicorn not installed"}
            digest12 = composed["native_menu"]["payload_sha256"][:12]
            vsync_tag = "60fps" if ui_60fps else "safe"
            stem = "plan_b_native_menu"
            if with_rf_crop or with_ui_turbo:
                if not uni.get("ok") or uni.get("skipped"):
                    raise RuntimeError("Plan B with --rf-crop / --ui-turbo requires successful Unicorn verification")
                parts = ["plan_b"]
                if with_rf_crop:
                    parts.append("rf_crop")
                if with_ui_turbo:
                    parts.extend(["ui_turbo", ui_mode, vsync_tag])
                parts.append(digest12)
                stem = "_".join(parts)
            path = out_dir / f"{stem}_{tag}.ram_patches.json"
            digest = _write_manifest(path, composed["words"], composed.get("payload_blobs"))
            plan_b_entry: Dict[str, object] = {
                "path": str(path),
                "sha256": digest,
                "version": fw_ver,
                "features": composed["features"],
                "leaf_chain": composed["leaf_chain"],
                "total_words": len(composed["words"]),
                "native_menu": composed["native_menu"]["meta"],
                "unicorn": uni,
            }
            if with_rf_crop:
                rf_meta = composed["native_menu"]["meta"]["rf_crop"]
                plan_b_entry["rf_crop"] = rf_meta
                plan_b_entry["sec5_writes"] = composed["sec5_writes"]
                plan_b_entry["sec6_writes"] = composed["sec6_writes"]
            if with_ui_turbo:
                plan_b_entry["ui_turbo"] = composed["ui_turbo"]["meta"]
            manifests[item] = plan_b_entry
            print(
                f"[PASS] {path.name}: {len(composed['words'])} words + "
                f"{composed['native_menu']['payload_size']} B native payload "
                f"({','.join(composed['features'])}), sha256={digest[:16]}..."
            )
            if with_rf_crop:
                rf_meta = composed["native_menu"]["meta"]["rf_crop"]
                print(
                    f"[RF-CROP] Stills digital crop OFF / 1.3x / 1.8x / 2.3x "
                    f"(RAM-only, code={rf_meta['code_bytes']} B, "
                    f"sec5={rf_meta['sec5_patch_count']}, sec6={rf_meta['sec6_patch_count']})"
                )
            if with_ui_turbo:
                ui_meta = composed["ui_turbo"]["meta"]
                print(
                    f"[UI-TURBO] Global UI boost ({ui_meta['animation']}, {ui_meta['vsync']}-VSYNC, "
                    f"payload={ui_meta['payload_bytes']} B @ {ui_meta['payload_address']})"
                )

    receipt["manifests"] = manifests
    # Keep variant SD pair, ZIP and receipt tied to the exact preset.
    variant = None
    with_rf_crop = bool(getattr(args, "rf_crop", False))
    with_ui_turbo = bool(getattr(args, "ui_turbo", False))
    if (
        target in (*EXPERIMENTAL_TARGETS, "ui-turbo")
        or (target == "plan-b" and (with_rf_crop or with_ui_turbo))
        or (target in ("full", "r3") and with_ui_turbo)
    ):
        variant = Path(manifests[target]["path"]).name.removesuffix(f"_{tag}.ram_patches.json")

    if args.sd_card:
        assert packager is not None
        sd_target = DEFAULT_TARGET if target == "all" else target
        patch_path = Path(manifests[sd_target]["path"])
        recipe_path = Path(args.recipe).resolve() if args.recipe else DEFAULT_RECIPE_V250
        recipe_bytes = None if args.recipe else derive_slot2_recipe(recipe_path, gfx, fw_ver)
        sd_target = variant or sd_target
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

    receipt_tag = f"{variant}_{tag}" if variant else tag
    receipt_path = out_dir / f"build_receipt_{receipt_tag}.json"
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
        help="Default: full (6-in-1). Also supports plan-b, ui-turbo, r3 (4-in-1), individual modules, opengate-48p, flog2c-cinema, or all (stable targets only).",
    )
    p.add_argument(
        "--og48-fps",
        choices=SUPPORTED_OG48_FPS_MODES,
        default=None,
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
        default=None,
        help="F-Log/2/2C base sharpness mode for `flog2c-cinema`: eterna (default, ETERNA 55 [5..0]), half (stock>>1), or zero (0).",
    )
    p.add_argument(
        "--cinema-matrix",
        action="store_true",
        help="Experimental: also override F-Log2 C 3x3 color matrix (idx 22) with ETERNA 55's matrix (verify on ColorChecker).",
    )
    p.add_argument(
        "--rf-crop",
        action="store_true",
        help="Enable GFX100RF 4-mode digital stills crop (OFF / 1.3x / 1.8x / 2.3x, RAM-only) for --target plan-b.",
    )
    p.add_argument(
        "--ui-turbo",
        action="store_true",
        help="Compose Global UI Responsiveness Boost (`ui-turbo`) onto --target plan-b, full, or r3.",
    )
    p.add_argument(
        "--ui-turbo-mode",
        choices=SUPPORTED_UI_TURBO_MODES,
        default=None,
        help="UI Turbo menu animation policy: fast (default, 64 ms slides + instant OK/fade) or instant (0-frame snap).",
    )
    p.add_argument(
        "--ui-turbo-60fps",
        action="store_true",
        help="Experimental: enable single-VSYNC 60fps OSD refresh in UI Turbo (default OFF = safe dual-VSYNC).",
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
    p.add_argument("--sd-card", action="store_true", help="Package Slot 2 SD card files via external openfugaku-tools (fujimod-recovery) packager.")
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
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
