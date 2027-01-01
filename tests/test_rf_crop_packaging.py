"""Packaging, determinism & ffboot.bin replay tests for RF Digital Crop & UI Turbo.

Covers:
  1. CLI `--rf-crop` & `--ui-turbo` positive & negative argument validation (never silently ignored).
  2. Dual-version final Slot 2 SD-card + ZIP artifact matrix (`plan-b --rf-crop` both without
     and with `--ui-turbo` on v2.50 & v2.51): distinct filenames, receipt metadata, 0 unapproved
     `ffboot.bin` bytes, `marble_init.bin` CRC32 + zero-run disjointness, ZIP integrity, and
     two-pass rebuild determinism.
  3. Actual packaged `ffboot.bin` readback Unicorn ARM64 boot replay:
     - Same-version v2.50 & v2.51 boot -> `installed_mask == 0x1F`, row 17 published, live
       menu commit/get + LV1 active check + H1a/H3c/H4 stills crop check all succeed.
     - Cross-version fail-closed (`v2.50 ffboot.bin` on `v2.51` Sec5 & `v2.51 ffboot.bin` on
       `v2.50` Sec5) -> 0 of 8 stills Sec5 patches written, `installed_mask` bit 2 stays 0,
       row 17 stays sentinel `(0x7FFFFFFE, 0, 0)`, and menu gate hides row 17 (`3`).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build as cli  # noqa: E402
from src.bundle_r3 import _xp5_zero_runs  # noqa: E402
from src.firmware_dat import load_firmware_image  # noqa: E402
from src.native_menu.builder import (  # noqa: E402
    CAVITY_BASE,
    CAVITY_END,
    NATIVE_MENU_MAGIC,
    STATE_VA,
    VA_MENU_COMMIT,
    VA_MENU_GATE,
    VA_MENU_GET,
)
from src.rf_crop.builder import (  # noqa: E402
    CUSTOM_ITEM_RF_CROP,
    CUSTOM_SETP_RF_CROP,
    RF_STATE_VA,
)
from src.rf_crop.liveview_spec import LV_SEC6_SITES  # noqa: E402
from src.rf_crop.stills_spec import (  # noqa: E402
    STILLS_HOOKS_BY_VERSION,
    STOCK_CTX_SNAPSHOT_VA,
)
from src.video_layout import video_layout  # noqa: E402

SEC4_INIT_LO = 0x011C1000
SEC4_INIT_HI = 0x01DF6000
FFBOOT_SIZE = 31_416_320
MARBLE_INIT_SIZE = 141_824

# Live stills RAM globals (identical v2.50 & v2.51)
VA_LIVE_EXP_MODE = 0x0297C028
VA_LIVE_DRIVE_MODE = 0x0297C038
VA_LIVE_IMG_SIZE = 0x0297C138
VA_LIVE_IMG_QUAL = 0x0297C140
VA_LIVE_IMG_ASPECT = 0x0297C144
VA_LIVE_RAW_MODE = 0x0297C148
VA_LIVE_HEIF_MODE = 0x0297C150
VA_LIVE_35MM_ACT = 0x0297C618
VA_SNAP_ALTYC = 0x0260BAD8
VA_SNAP_QUAL = 0x0260C08C
VA_LV_DISP_ID = 0x05ED7798
VA_POOL_BASE_PTR = 0x051BAD70
VA_STILL_CENTER_H3C = 0x03182BEC
VA_STILL_RECSIZE_H4 = 0x031DFA24
VA_STILL_RECSIZE_APPLIED = 0x031DFA64
VA_LV_IS_ACTIVE = LV_SEC6_SITES[0]  # 0x06012DB0

RET_TRAP = 0x02701000
STACK_TOP = 0x02800000


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_va(val: object) -> int:
    return int(val, 16) if isinstance(val, str) else int(val)


def _locate_workspace_root() -> Optional[Path]:
    # When nested inside `<workspace>/output/github-release/open-gfx100ii`, parents[2] is workspace root.
    if len(ROOT.parents) >= 3:
        cand = ROOT.parents[2]
        if (cand / "output" / "video").is_dir():
            return cand
    return None


def _locate_packager() -> Optional[Path]:
    env_p = os.environ.get("GFX_PACKAGER")
    if env_p:
        p = Path(env_p).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return p
    local_p = ROOT / "build" / "packager" / "gfx100ii-sd-card"
    if local_p.is_file() and os.access(local_p, os.X_OK):
        return local_p
    ws = _locate_workspace_root()
    if ws is not None:
        ws_p = ws / "output" / "video" / "issue5-packager-local" / "gfx100ii-sd-card"
        if ws_p.is_file() and os.access(ws_p, os.X_OK):
            return ws_p
    return None


def _locate_plan_b_ref_dir() -> Optional[Path]:
    env_d = os.environ.get("GFX_PLAN_B_REF_DIR")
    if env_d:
        p = Path(env_d).expanduser()
        if p.is_dir():
            return p
    ws = _locate_workspace_root()
    if ws is not None:
        p = ws / "output" / "video" / "plan-b-native-menu"
        if p.is_dir():
            return p
    return None


class TestRfCropCliValidation(unittest.TestCase):
    """Verify `--rf-crop` CLI argument validation rejects every invalid combination."""

    def test_rf_crop_positive_and_negative_cli_combinations(self) -> None:
        parser = cli.build_arg_parser()

        # Default is False
        self.assertFalse(parser.parse_args([]).rf_crop)
        self.assertFalse(parser.parse_args(["--target", "plan-b"]).rf_crop)
        self.assertTrue(parser.parse_args(["--target", "plan-b", "--rf-crop"]).rf_crop)

        # Positive combinations pass _validate_experimental_args
        for argv in (
            ["--target", "plan-b", "--rf-crop"],
            ["--target", "plan-b", "--rf-crop", "--ui-turbo"],
            ["--target", "plan-b", "--rf-crop", "--ui-turbo", "--ui-turbo-mode", "instant"],
            ["--target", "plan-b"],
            ["--target", "ui-turbo"],
            ["--target", "ui-turbo", "--ui-turbo-mode", "instant", "--ui-turbo-60fps"],
        ):
            with self.subTest(positive=argv):
                cli._validate_experimental_args(parser.parse_args(argv))

        # Negative combinations MUST raise ValueError before loading firmware (never silently ignored)
        bad_argvs = (
            ["--rf-crop"],
            ["--target", "full", "--rf-crop"],
            ["--target", "r3", "--rf-crop"],
            ["--target", "all", "--rf-crop"],
            ["--target", "opengate-24p", "--rf-crop"],
            ["--target", "oversampled-4k", "--rf-crop"],
            ["--target", "shutter-180", "--rf-crop"],
            ["--target", "fast-waveform", "--rf-crop"],
            ["--target", "hdmi-4x3", "--rf-crop"],
            ["--target", "raw-a", "--rf-crop"],
            ["--target", "ui-turbo", "--rf-crop"],
            ["--target", "opengate-48p", "--rf-crop"],
            ["--target", "flog2c-cinema", "--rf-crop"],
            ["--target", "plan-b", "--rf-crop", "--features", "og-24p"],
            ["--target", "plan-b", "--rf-crop", "--budget"],
            ["--target", "plan-b", "--rf-crop", "--ui"],
            ["--target", "plan-b", "--rf-crop", "--raw-ui"],
            ["--target", "plan-b", "--rf-crop", "--list"],
            ["--target", "plan-b", "--rf-crop", "--flog2c-cinema"],
            ["--target", "plan-b", "--rf-crop", "--og48-fps", "48.00"],
            ["--target", "plan-b", "--rf-crop", "--ui-turbo-mode", "instant"],
            ["--target", "plan-b", "--rf-crop", "--ui-turbo-60fps"],
        )
        for argv in bad_argvs:
            with self.subTest(negative=argv), patch.object(cli, "load_firmware_image") as loader:
                with self.assertRaises(ValueError):
                    cli.run_build(parser.parse_args(argv))
                loader.assert_not_called()


@unittest.skipUnless(
    os.environ.get("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for end-to-end RF Crop packaging & replay tests",
)
class TestRfCropFinalArtifactsAndReplay(unittest.TestCase):
    """End-to-end Slot 2 packaging, baseline parity, determinism & ffboot.bin Unicorn replay."""

    tmp_dir: Path
    fw_dir: Path
    packager: Path
    gfx_by_ver: Dict[str, object]
    builds: Dict[Tuple[str, str], Tuple[Path, dict]]
    rebuilds: Dict[Tuple[str, str], Tuple[Path, dict]]

    @classmethod
    def setUpClass(cls) -> None:
        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"]).resolve()
        packager = _locate_packager()
        if packager is None:
            raise unittest.SkipTest("Local gfx100ii-sd-card packager not found")

        cls.fw_dir = fw_dir
        cls.packager = packager
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="gfx_rf_crop_pkg_"))

        # Share decoded firmware stream cache across all builds in this class for speed (<45s total).
        shared_cache = cls.tmp_dir / "_shared_cache"
        shared_cache.mkdir()
        cls.gfx_by_ver = {}
        for ver in ("2.50", "2.51"):
            cls.gfx_by_ver[ver] = load_firmware_image(
                f"gfx100ii-{ver}", firmware_dir=fw_dir, cache_dir=shared_cache
            )
        load_firmware_image("eterna55", firmware_dir=fw_dir, cache_dir=shared_cache)

        cls.builds = {}
        cls.rebuilds = {}
        parser = cli.build_arg_parser()

        def run_one(sub: str, ver: str, *, rf_crop: bool, ui_turbo: bool) -> Tuple[Path, dict]:
            out_dir = cls.tmp_dir / sub
            out_dir.mkdir()
            os.symlink(shared_cache, out_dir / "cache")
            argv = [
                "--target", "plan-b",
                "--fw-version", ver,
                "--firmware-dir", str(fw_dir),
                "--gfx-dat", str(fw_dir / f"GFX100II_v{ver}_GXUP0006.DAT"),
                "--eterna-dat", str(fw_dir / "ETERNA55_v1.20_GXUP0009.DAT"),
                "--out-dir", str(out_dir),
                "--sd-card",
                "--packager", str(packager),
                "--zip",
            ]
            if rf_crop:
                argv.append("--rf-crop")
            if ui_turbo:
                argv.append("--ui-turbo")
            receipt = cli.run_build(parser.parse_args(argv))
            return out_dir, receipt

        # Pass 1: Plan B + RF Crop (with and without UI Turbo) on v2.50 & v2.51
        for ver in ("2.50", "2.51"):
            cls.builds[("rf_only", ver)] = run_one(f"rf_only_{ver}", ver, rf_crop=True, ui_turbo=False)
            cls.builds[("rf_ui_turbo", ver)] = run_one(f"rf_ui_turbo_{ver}", ver, rf_crop=True, ui_turbo=True)

        # Pass 2: Independent rebuilds into fresh directories for rebuild determinism check
        for ver in ("2.50", "2.51"):
            cls.rebuilds[("rf_only", ver)] = run_one(f"rebuild_rf_only_{ver}", ver, rf_crop=True, ui_turbo=False)
            cls.rebuilds[("rf_ui_turbo", ver)] = run_one(f"rebuild_rf_ui_turbo_{ver}", ver, rf_crop=True, ui_turbo=True)

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "tmp_dir") and cls.tmp_dir.exists():
            shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def test_1_rf_crop_and_ui_turbo_dual_version_artifact_matrix_and_determinism(self) -> None:
        seen_stems = set()
        seen_ffboot_shas = set()
        for kind, prefix, want_payloads, want_sec5, want_sec6 in (
            ("rf_only", "plan_b_rf_crop_", 1, 223, 26),
            ("rf_ui_turbo", "plan_b_rf_crop_ui_turbo_fast_safe_", 2, 240, 34),
        ):
            for ver in ("2.50", "2.51"):
                tag = "v" + ver.replace(".", "")
                out_dir, rec = self.builds[(kind, ver)]
                out_dir2, rec2 = self.rebuilds[(kind, ver)]
                with self.subTest(kind=kind, version=ver):
                    m = rec["manifests"]["plan-b"]
                    mp = Path(m["path"])
                    self.assertTrue(mp.name.startswith(prefix), mp.name)
                    self.assertTrue(mp.name.endswith(f"_{tag}.ram_patches.json"), mp.name)
                    stem = mp.name.removesuffix(f"_{tag}.ram_patches.json")
                    self.assertNotIn(stem, seen_stems)
                    seen_stems.add(stem)

                    # Distinct receipt, payload .bin(s), sd-card dir, and ZIP names
                    receipt_path = out_dir / f"build_receipt_{stem}_{tag}.json"
                    self.assertTrue(receipt_path.is_file())
                    sd_dir = Path(rec["sd_card"]["out_dir"])
                    zip_path = Path(rec["sd_card"]["zip_path"])
                    self.assertEqual(sd_dir.name, f"sd-card-{stem}-{tag}")
                    self.assertEqual(zip_path.name, f"gfx100ii_{stem}_{tag}_slot2.zip")

                    manifest_doc = json.loads(mp.read_text(encoding="utf-8"))
                    self.assertEqual(len(manifest_doc["payloads"]), want_payloads)

                    # Receipt metadata & Unicorn boot audit
                    self.assertEqual(rec["sd_card"]["unapproved_ffboot_bytes"], 0)
                    self.assertTrue(m["unicorn"]["ok"])
                    self.assertEqual(m["unicorn"]["cases"], 11)
                    self.assertEqual(m["sec5_writes"], want_sec5)
                    self.assertEqual(m["sec6_writes"], want_sec6)
                    rf = m["rf_crop"]
                    self.assertEqual(rf, m["native_menu"]["rf_crop"])
                    self.assertEqual(rf["modes"], [0, 45, 63, 80])
                    self.assertEqual(rf["default"], "OFF")
                    self.assertTrue(rf["ram_only"])
                    self.assertEqual(rf["sec5_patch_count"], 8)
                    self.assertEqual(rf["sec6_patch_count"], 4)
                    self.assertEqual(_parse_va(rf["state_va"]), RF_STATE_VA)
                    self.assertEqual(_parse_va(rf["item_id"]), CUSTOM_ITEM_RF_CROP)
                    self.assertEqual(_parse_va(rf["setp_id"]), CUSTOM_SETP_RF_CROP)

                    # ffboot.bin / marble_init.bin exact sizes, zero-runs disjoint from ALL payloads, ZIP exactness
                    ffboot_p = sd_dir / "ffboot.bin"
                    marble_p = sd_dir / "marble_init.bin"
                    ffboot_bytes = ffboot_p.read_bytes()
                    marble_bytes = marble_p.read_bytes()
                    self.assertEqual(len(ffboot_bytes), FFBOOT_SIZE)
                    self.assertEqual(len(marble_bytes), MARBLE_INIT_SIZE)
                    zruns = _xp5_zero_runs(ffboot_bytes)
                    for pay_spec in manifest_doc["payloads"]:
                        bin_path = out_dir / pay_spec["file"]
                        self.assertTrue(bin_path.is_file())
                        pay_addr = int(pay_spec["address"])
                        pay_len = bin_path.stat().st_size
                        self.assertGreaterEqual(pay_addr, CAVITY_BASE)
                        self.assertLessEqual(pay_addr + pay_len, CAVITY_END)
                        for r_off, r_len in zruns:
                            self.assertTrue(
                                (pay_addr + pay_len) <= r_off or pay_addr >= (r_off + r_len),
                                f"Zero run [{r_off:#x}, {r_off + r_len:#x}) overlaps payload {pay_spec['file']}",
                            )
                        self.assertEqual(
                            ffboot_bytes[pay_addr : pay_addr + pay_len],
                            bin_path.read_bytes(),
                        )
                        self.assertEqual(
                            _sha256_file(out_dir2 / pay_spec["file"]),
                            _sha256_file(bin_path),
                        )
                    with zipfile.ZipFile(zip_path) as zf:
                        self.assertEqual(sorted(zf.namelist()), ["ffboot.bin", "marble_init.bin"])
                        self.assertIsNone(zf.testzip())
                        self.assertEqual(zf.read("ffboot.bin"), ffboot_bytes)
                        self.assertEqual(zf.read("marble_init.bin"), marble_bytes)

                    ff_sha = _sha256_file(ffboot_p)
                    self.assertNotIn(ff_sha, seen_ffboot_shas)
                    seen_ffboot_shas.add(ff_sha)

                    # Rebuild determinism: pass 2 produces bit-for-bit identical binaries & manifest
                    m2 = rec2["manifests"]["plan-b"]
                    sd_dir2 = Path(rec2["sd_card"]["out_dir"])
                    self.assertEqual(m2["sha256"], m["sha256"])
                    self.assertEqual(_sha256_file(sd_dir2 / "ffboot.bin"), ff_sha)
                    self.assertEqual(_sha256_file(sd_dir2 / "marble_init.bin"), _sha256_file(marble_p))

    def _boot_from_ffboot(
        self,
        ffboot_bytes: bytes,
        built_ver: str,
        target_ver: str,
    ):
        """Load packaged `ffboot.bin` cavity + Sec4 directly into Unicorn against `target_ver` Sec5/Sec6."""
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X30,
        )

        built_gfx = self.gfx_by_ver[built_ver]
        target_gfx = self.gfx_by_ver[target_ver]
        built_layout = video_layout(built_gfx, built_ver)

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x00D00000, 0x06300000)  # 0x00D00000..0x07000000

        # Populate Section-5 & Section-6 from target_ver (and Section-4 baseline before overlaying ffboot)
        for addr, blob in target_gfx.regions:
            cpu.mem_write(addr, blob)

        # Overlay ACTUAL packaged ffboot.bin cavity [0x00DB1000..0x00F00000) & Section-4 [0x011C1000..0x01DF6000)
        cpu.mem_write(CAVITY_BASE, ffboot_bytes[CAVITY_BASE:CAVITY_END])
        cpu.mem_write(SEC4_INIT_LO, ffboot_bytes[SEC4_INIT_LO:SEC4_INIT_HI])

        # Stub only the two firmware decompression loaders to return 0 (success)
        for loader in (built_layout.sec5_loader_target, built_layout.sec6_loader_target):
            cpu.mem_write(loader, struct.pack("<II", 0x52800000, 0xD65F03C0))  # mov w0, #0; ret

        # Execute Section-5 and Section-6 boot trampolines (+ optional UI Turbo installer @ site+4)
        for site in (built_layout.sec5_hook_addr, built_layout.sec6_hook_addr):
            step_end = site + (8 if struct.unpack("<I", cpu.mem_read(site + 4, 4))[0] != 0x2A0003F8 else 4)
            cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
            cpu.reg_write(UC_ARM64_REG_X19, 0x13572468)
            cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
            cpu.emu_start(site, step_end, count=500000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), step_end)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), 0x13572468)

        return cpu

    def _call(self, cpu, pc: int, *args: int, max_insns: int = 50000) -> int:
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X30,
        )

        regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3)
        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
        for r, v in zip(regs, args):
            cpu.reg_write(r, v)
        cpu.emu_start(pc, RET_TRAP, count=max_insns)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), RET_TRAP)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
        return cpu.reg_read(UC_ARM64_REG_X0)

    def test_3_packaged_ffboot_same_version_boot_and_live_smoke(self) -> None:
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X21,
            UC_ARM64_REG_X22,
            UC_ARM64_REG_X23,
            UC_ARM64_REG_X30,
        )

        for kind in ("rf_only", "rf_ui_turbo"):
            for ver in ("2.50", "2.51"):
                _out_dir, rec = self.builds[(kind, ver)]
                rf = rec["manifests"]["plan-b"]["rf_crop"]
                ffboot_bytes = (Path(rec["sd_card"]["out_dir"]) / "ffboot.bin").read_bytes()
                node_va = _parse_va(rf["node_va"])
                row17_va = _parse_va(rf["row17_va"])
                slots_va = _parse_va(rf["shot_slots_va"])

                with self.subTest(kind=kind, version=ver):
                    cpu = self._boot_from_ffboot(ffboot_bytes, built_ver=ver, target_ver=ver)

                    # Verify NativeMenuState & RF_STATE_VA after booting real ffboot.bin
                    nm_hdr = struct.unpack("<8I", cpu.mem_read(STATE_VA, 32))
                    self.assertEqual(nm_hdr[0], NATIVE_MENU_MAGIC)
                    self.assertEqual(nm_hdr[6], 1)
                    self.assertEqual(nm_hdr[7], 1)

                    sel_idx, commit_seq, inst_mask, app_cnt, rd_slots, rd_row17 = struct.unpack(
                        "<4I2Q", cpu.mem_read(RF_STATE_VA, 32)
                    )
                    self.assertEqual((sel_idx, commit_seq, app_cnt), (0, 0, 0))
                    self.assertEqual(inst_mask & 0x1F, 0x1F)
                    self.assertEqual(rd_slots, slots_va)
                    self.assertEqual(rd_row17, row17_va)
                    self.assertEqual(
                        struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                        (CUSTOM_ITEM_RF_CROP, 0, node_va),
                    )

                    # Configure eligible L 4:3 JPEG Still P mode in live RAM
                    for addr, val in (
                        (VA_LIVE_EXP_MODE, 0x21),
                        (VA_LIVE_DRIVE_MODE, 0),
                        (VA_LIVE_IMG_SIZE, 0),
                        (VA_LIVE_IMG_QUAL, 1),
                        (VA_LIVE_IMG_ASPECT, 0),
                        (VA_LIVE_RAW_MODE, 0),
                        (VA_LIVE_HEIF_MODE, 0),
                        (VA_LIVE_35MM_ACT, 0),
                        (VA_SNAP_ALTYC, 0),
                        (VA_SNAP_QUAL, 1),
                    ):
                        cpu.mem_write(addr, struct.pack("<I", val))

                    # 1) Menu commit -> RF 63 (idx=2) & verify getter + LV1 active
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP) & 0xFFFFFFFF, 0)
                    self.assertEqual(self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2), 0xFFFFFFFFFFFFFFFF)
                    self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RF_CROP) & 0xFFFFFFFF, 2)
                    cpu.mem_write(VA_LV_DISP_ID, struct.pack("<H", 0x0012))  # allowed stills LV dispId
                    self.assertEqual(self._call(cpu, VA_LV_IS_ACTIVE) & 0xFFFFFFFF, 1)

                    # 2) Stills capture lock (H1a) -> RSZ_SW centering (H3c) -> rec-size/EXIF (H4)
                    pool_base = 0x05200000
                    fid = 3
                    ctx = pool_base + fid * 0x81B8
                    buf = 0x02710000
                    owner = 0x02711000
                    cpu.mem_write(VA_POOL_BASE_PTR, struct.pack("<Q", pool_base))
                    cpu.mem_write(owner, struct.pack("<Q", ctx))
                    # Populate ctx snapshot fields & stub stock ctx snapshot to return
                    for off, val in (
                        (0x3F4C, 0), (0x3F50, 0), (0x3F58, 0x21), (0x3F78, 0),
                        (0x3F80, 0), (0x4010, 0), (0x4504, 1), (0x4530, 0), (0x4714, 0),
                    ):
                        cpu.mem_write(ctx + off, struct.pack("<I", val))
                    cpu.mem_write(STOCK_CTX_SNAPSHOT_VA[ver], struct.pack("<I", 0xD65F03C0))  # ret

                    # Execute H1a (`0x031B6058`) single-BL instruction to lock shot slot 3
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X0, ctx)
                    cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                    cpu.emu_start(0x031B6058, 0x031B605C, count=20000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x031B605C)

                    # Prepare normalized 11648x8736 single-plane 0x100402 YC buffer (stride 23616)
                    # struct rf_xp5_buffer: { u64 opaque, y, c; u32 y_span, c_span, stride, width_x2, height, flags; }
                    y_base = 0x10000000
                    stride = 23616
                    span = stride * 8736
                    cpu.mem_write(
                        buf,
                        struct.pack(
                            "<QQQIIIIII",
                            0, y_base, 0,
                            span, 0, stride, 11648 * 2, 8736, 0x03100402,
                        ),
                    )
                    # Execute H3c (`0x03182BEC`, x19=ctx, w0=0, w1=0, x2=buf)
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X0, 0)
                    cpu.reg_write(UC_ARM64_REG_X1, 0)
                    cpu.reg_write(UC_ARM64_REG_X2, buf)
                    cpu.reg_write(UC_ARM64_REG_X19, ctx)
                    cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                    cpu.emu_start(VA_STILL_CENTER_H3C, VA_STILL_CENTER_H3C + 4, count=50000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), VA_STILL_CENTER_H3C + 4)

                    _op, y_new, _c_new, ysp_new, _csp, str_new, w2_new, h_new, flags_new = struct.unpack(
                        "<QQQIIIIII", cpu.mem_read(buf, 48)
                    )
                    # RF 63 4:3 -> 6448x4840 @ (2600, 1948)
                    self.assertEqual(w2_new, 6448 * 2)
                    self.assertEqual(h_new, 4840)
                    self.assertEqual(str_new, stride)
                    self.assertEqual(ysp_new, stride * 4840)
                    self.assertEqual(y_new, y_base + 1948 * stride + 2600 * 2)
                    self.assertEqual(flags_new & 0x03000000, 0x03000000)

                    # Execute H4 (`0x031DFA24`) -> must branch to `0x031DFA64` with w20=6448*2, w0=4840
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X0, ctx)
                    cpu.reg_write(UC_ARM64_REG_X19, 0)
                    cpu.reg_write(UC_ARM64_REG_X20, 0)
                    cpu.reg_write(UC_ARM64_REG_X21, 0)
                    cpu.reg_write(UC_ARM64_REG_X22, buf)
                    cpu.reg_write(UC_ARM64_REG_X23, owner)
                    cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                    cpu.emu_start(VA_STILL_RECSIZE_H4, VA_STILL_RECSIZE_APPLIED, count=20000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), VA_STILL_RECSIZE_APPLIED)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X20) & 0xFFFFFFFF, 6448 * 2)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 4840)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(RF_STATE_VA + 0x0C, 4))[0], 1)

    def test_4_cross_version_ffboot_fail_closed_zero_stills_writes(self) -> None:
        for kind in ("rf_only", "rf_ui_turbo"):
            for built_ver, target_ver in (("2.50", "2.51"), ("2.51", "2.50")):
                _out_dir, rec = self.builds[(kind, built_ver)]
                rf = rec["manifests"]["plan-b"]["rf_crop"]
                ffboot_bytes = (Path(rec["sd_card"]["out_dir"]) / "ffboot.bin").read_bytes()
                row17_va = _parse_va(rf["row17_va"])
                target_gfx = self.gfx_by_ver[target_ver]
                target_hooks = STILLS_HOOKS_BY_VERSION[target_ver]

                with self.subTest(kind=kind, built_ver=built_ver, target_ver=target_ver):
                    cpu = self._boot_from_ffboot(
                        ffboot_bytes, built_ver=built_ver, target_ver=target_ver
                    )

                    # Atomic fail-closed: ZERO of the 8 stills Sec5 patches may be written!
                    for spec in target_hooks:
                        got = struct.unpack("<I", cpu.mem_read(spec.site, 4))[0]
                        want = target_gfx.unpack("<I", spec.site)[0]
                        self.assertEqual(
                            got, want,
                            f"Cross-version partial write at {spec.hook_id} ({spec.site:#x}): "
                            f"got {got:#010x}, want stock v{target_ver} {want:#010x}",
                        )

                    # installed_mask bit 2 (stills) & bit 4 (published) MUST stay 0; row 17 stays sentinel
                    sel_idx, commit_seq, inst_mask, app_cnt = struct.unpack(
                        "<4I", cpu.mem_read(RF_STATE_VA, 16)
                    )
                    self.assertEqual((sel_idx, commit_seq, app_cnt), (0, 0, 0))
                    self.assertEqual(inst_mask & 0x04, 0, f"Stills bit set on wrong FW: {inst_mask:#x}")
                    self.assertEqual(inst_mask & 0x10, 0, f"Published bit set on wrong FW: {inst_mask:#x}")
                    self.assertEqual(
                        struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                        (0x7FFFFFFE, 0, 0),
                    )
                    # Menu gate hides row 17 (returns 3) when not fully installed
                    self.assertEqual(
                        self._call(cpu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP) & 0xFFFFFFFF,
                        3,
                    )


if __name__ == "__main__":
    unittest.main()
