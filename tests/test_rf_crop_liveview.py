"""Exhaustive offline Unicorn ARM64 E2E tests for GFX100 II RF Digital Crop Live-View (LCD & EVF).

Exercises the actual compiled & linked Plan B + RF Crop payload across BOTH
GFX100 II v2.50 and v2.51 decoded firmware:
  1. LV1 (`0x06012DB0` is_crop_frame_active): 9 aspect-override LR rejections, all 119
     allowed stills live-view screens, excluded screens (Postview/RecSecPrev, PINTZOOM,
     AFAREA, Movie, Panorama, MultiExp, PixelShift, Playback, Menu, WLAN), and full
     disable-blocker + recovery matrix.
  2. LV2 (`0x06012E08` calc_crop_rect): all 84 (display x aspect x mode) cases per
     firmware version (168 total) across LCD 1024x768, EVF Large 2048x1536, EVF Small
     1600x1200, and EVF Full 2048x1536, plus +/-3 px panel calibration deltas, shrunk
     sub-window fallback, and OFF stock-fallback verification.
  3. LV3 (`0x063C0348` EVF) & LV4 (`0x063C08E0` LCD): full real `draw_crop_evf`
     (`0x063C02E8`) and `draw_crop_lcd` (`0x063C0880`) replay in landscape (`_H`) and
     portrait (`_V`), verifying container open -> rotation reset -> 4 disjoint
     semi-transparent black mask strips (`alpha=58%`, zero overlap, exact `act \\ crop`
     area partition, zero spill) -> 8 stock border lines -> rotation restore ->
     container close, zero stock template mutation, and 0 mask widgets when OFF,
     blocked, or in Postview.
  4. Section-6 atomic fault-injection rollback: corrupting any 1 of the 4 LV hook sites
     aborts with 0 LV writes, leaves `installed_mask` bit 3 = 0, and keeps `SHOOTING
     SETTING` row 17 hidden at sentinel `(0x7FFFFFFE, 0, 0)`.

Simulation scope & explicit non-simulated hardware boundaries:
  - Executes real decoded GFX100 II v2.50 & v2.51 AArch64 Section-4/5/6 code and real
    compiled/linked RF Crop C + ASM trampolines in Unicorn ARM64.
  - Stubs hardware-dependent OSD/compositor leaf routines (`0x05FBA400` widget submit,
    `0x0601334C` scene luma histogram, `0x05FF358C` palette lookup, `0x05FFF4A4..968`
    active-rect query, `0x0600EC9C` EVF adjustment) to capture exact submitted widgets
    and drive controlled display geometries.
  - Physical LCD/EVF OLED panel readability, eye-sensor switching latency, and live
    compositor frame pacing remain authorized on-camera hardware verification items.
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.customizer.engine import PLAN_B_IDS, compose_custom_manifest
from src.firmware_dat import load_firmware_image
from src.native_menu import builder as nm
from src.raw_a.builder import compile_raw_a_recorder
from src.rf_crop import liveview_spec as lv
from src.rf_crop.builder import (
    CUSTOM_ITEM_RF_CROP,
    CUSTOM_SETP_RF_CROP,
    RF_STATE_VA,
)
from src.rf_crop.menu_strings import load_rf_crop_dimensions
from src.video_layout import video_layout

if __package__:
    from . import test_native_menu as harness
else:
    import test_native_menu as harness

# Stock Section-6 screen name table (`50 B` fixed-stride ASCII, delta = 0 in v2.50 & v2.51)
VA_SCREEN_NAME_TABLE = 0x064392D0
SCREEN_NAME_STRIDE = 0x32

# Stock live-view entry points (delta = 0 in v2.50 & v2.51)
VA_DRAW_CROP_EVF_ENTRY = 0x063C02E8
VA_DRAW_CROP_LCD_ENTRY = 0x063C0880
VA_ROT_SAVE_ZERO = 0x05FBA20C
VA_ROT_RESTORE = 0x05FBA24C
VA_LUMA_HIST = 0x0601334C
VA_WIDGET_PREP = 0x05FF358C
VA_DRAW_WIDGET = 0x05FBA400

# Live camera RAM addresses (delta = 0 in v2.50 & v2.51)
VA_UI_CTX_PTR = 0x025F4C28
VA_UI_CTX_MOCK = 0x025F6000
VA_DISP_DEV = 0x0297019C
VA_REC_MODE = 0x0297C028
VA_DRIVE_MODE = 0x0297C038
VA_STILL_SIZE = 0x0297C138
VA_JPEG_QUAL = 0x0297C140
VA_STILL_ASPECT = 0x0297C144
VA_RAW_MODE = 0x0297C148
VA_HEIF_MODE = 0x0297C150
VA_MULTI_EXP_MODE = 0x0297C184
VA_35MM_ACTIVE = 0x0297C618
VA_SNAP_ALT_YC = 0x0260BAD8
VA_SNAP_QUAL = 0x0260C08C
VA_EVF_SMALL = 0x05E41548
VA_OSD_CANVAS_W = 0x05E2DA5A
VA_OSD_CANVAS_H = 0x05E2DA5E
VA_DISP_ID = 0x05ED7798

# Scratch RAM inside mapped [0x00D00000..0x07000000) window
SCRATCH_OUT_RECT = 0x02702000
SCRATCH_WIDGET_COPY = 0x02704000

MODE_BY_IDX = {0: 0, 1: 45, 2: 63, 3: 80}


def _as_int(val) -> int:
    return int(val, 0) if isinstance(val, str) else int(val)


def _ref_rf_crop_plan(sizes: List[List[Tuple[int, int]]], mode: int, aspect: int) -> Tuple[int, int, int, int]:
    col = {0: 0, 45: 1, 63: 2, 80: 3}[mode]
    rw, rh = sizes[aspect][col]
    return ((11648 - rw) // 2, (8736 - rh) // 2, rw, rh)


def _ref_rf_crop_preview(
    sizes: List[List[Tuple[int, int]]],
    mode: int,
    aspect: int,
    width: int,
    height: int,
) -> Tuple[int, int, int, int]:
    """Exact pure-Python mirror of `rf_crop_preview()` from `src/rf_crop/rf_crop.c`."""
    assert ((width | height) & 1) == 0 and width * 3 == height * 4
    rx, ry, _rw, _rh = _ref_rf_crop_plan(sizes, mode, aspect)
    x = 2 * ((width * rx + 11648) // (2 * 11648))
    y = 2 * ((height * ry + 8736) // (2 * 8736))
    return (x, y, width - 2 * x, height - 2 * y)


def _classify_firmware_screens(gfx) -> Tuple[List[Tuple[int, str]], List[Tuple[int, str]]]:
    """Read stock Section-6 screen names from `gfx` and classify allowed vs excluded dispIds."""
    raw = gfx.read(VA_SCREEN_NAME_TABLE, 512 * SCREEN_NAME_STRIDE)
    allowed: List[Tuple[int, str]] = []
    excluded: List[Tuple[int, str]] = []
    for did in range(0x1B0):
        name = raw[did * SCREEN_NAME_STRIDE : (did + 1) * SCREEN_NAME_STRIDE].split(b"\x00")[0].decode(
            "ascii", "replace"
        )
        if not name:
            continue
        is_bad = any(
            tok in name
            for tok in ("MOVIE", "PANORAMA", "MULTIEXP", "PIXELSHIFT", "POSTVIEW", "RECSECPREV", "PINTZOOM")
        )
        is_stills_lv = any(
            tok in name
            for tok in (
                "RECSTART",
                "RECMODE",
                "RECZOOM",
                "RECHISTOGRAM",
                "RECS1START",
                "FOCUSLOCK",
                "CAFCONTINUOUS",
                "SELFTIMER",
                "INTERVALTIMER",
                "FOCUS_BKT_TIMER",
            )
        )
        if is_stills_lv and not is_bad and did < 0x0CF:
            allowed.append((did, name))
        elif is_bad or did >= 0x0CF and any(
            tok in name for tok in ("AFAREA", "PLAYSTART", "MENU", "WLAN", "STILLRECMODECHANGE", "CONTSAVE")
        ):
            excluded.append((did, name))
    return allowed, excluded


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for offline RF Crop live-view E2E tests",
)
class TestRfCropLiveView(unittest.TestCase):
    """Dual-version (v2.50 & v2.51) Unicorn ARM64 live-view framing & mask E2E suite."""

    _boot_plan_b_cpu = harness.TestNativeMenuPlanB._boot_plan_b_cpu
    _call = harness.TestNativeMenuPlanB._call

    @classmethod
    def setUpClass(cls) -> None:
        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"])
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir)
        cls.sizes = load_rf_crop_dimensions()

        cls.builds: List[Tuple[str, object, Dict]] = []
        for version in ("2.50", "2.51"):
            dat_path = fw_dir / f"GFX100II_v{version}_GXUP0006.DAT"
            if not dat_path.is_file():
                raise FileNotFoundError(
                    f"Required dual-version firmware image missing for zero-skip suite: {dat_path}"
                )
            gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=fw_dir)
            lv.verify_liveview_sites(gfx)
            cached_raw = compile_raw_a_recorder(gfx, version=version)
            composed = compose_custom_manifest(
                gfx,
                cls.et,
                version,
                list(PLAN_B_IDS),
                raw_a_default_on=False,
                rf_crop=True,
                cached_raw=cached_raw,
            )
            cls.builds.append((version, gfx, composed))

        cls.allowed_screens, cls.excluded_screens = _classify_firmware_screens(cls.builds[0][1])
        assert len(cls.allowed_screens) == 119, f"Expected 119 allowed LV screens, got {len(cls.allowed_screens)}"

    def _boot_lv_cpu(self, gfx, composed):
        """Boot Plan B + RF Crop in Unicorn, enable FP/SIMD for stock scalers, seed eligible still RAM."""
        from unicorn.arm64_const import UC_ARM64_REG_CPACR_EL1

        cpu = self._boot_plan_b_cpu(gfx, composed)
        cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)

        rf_meta = composed["native_menu"]["meta"]["rf_crop"]
        self.assertIsNotNone(rf_meta)
        self.assertEqual(rf_meta["sec6_patch_count"], 4)
        self.assertEqual(tuple(_as_int(x) for x in rf_meta["sec6_sites"]), lv.LV_SEC6_SITES)

        # Verify atomic Section-5 + Section-6 install published row 17 and set bit 3 (LIVEVIEW)
        sel_idx, _seq, inst_mask, _app = struct.unpack("<4I", cpu.mem_read(RF_STATE_VA, 16))
        self.assertEqual(sel_idx, 0, "Cold boot RF crop must start OFF")
        self.assertEqual(inst_mask & 0x1F, 0x1F, f"Expected all install bits set, got {inst_mask:#x}")
        row17_va = _as_int(rf_meta["row17_va"])
        node_va = _as_int(rf_meta["node_va"])
        row17 = struct.unpack("<IIQ", cpu.mem_read(row17_va, 16))
        self.assertEqual(row17, (CUSTOM_ITEM_RF_CROP, 0, node_va))

        self._seed_eligible_still_state(cpu)
        return cpu

    @staticmethod
    def _seed_eligible_still_state(cpu) -> None:
        """Populate live RAM with an eligible Still A / Size L / JPEG / 4:3 / 35mm-OFF / LCD state."""
        cpu.mem_write(VA_UI_CTX_PTR, struct.pack("<Q", VA_UI_CTX_MOCK))
        cpu.mem_write(VA_UI_CTX_MOCK + 0x110, struct.pack("<I", 3))  # UI Size L
        cpu.mem_write(VA_UI_CTX_MOCK + 0x11C, struct.pack("<I", 0))  # 4:3
        cpu.mem_write(VA_UI_CTX_MOCK + 0x8F8, struct.pack("<I", 0))  # Sports Finder OFF

        cpu.mem_write(VA_REC_MODE, struct.pack("<I", 0x24))     # Still A
        cpu.mem_write(VA_DRIVE_MODE, struct.pack("<I", 0))      # Single
        cpu.mem_write(VA_STILL_SIZE, struct.pack("<I", 0))      # L
        cpu.mem_write(VA_JPEG_QUAL, struct.pack("<I", 1))       # JPEG Fine
        cpu.mem_write(VA_STILL_ASPECT, struct.pack("<I", 0))    # 4:3
        cpu.mem_write(VA_RAW_MODE, struct.pack("<I", 0))        # JPEG
        cpu.mem_write(VA_HEIF_MODE, struct.pack("<I", 0))       # JPEG (not HEIF)
        cpu.mem_write(VA_MULTI_EXP_MODE, struct.pack("<I", 0))  # Multi-Exposure OFF
        cpu.mem_write(VA_35MM_ACTIVE, struct.pack("<I", 0))     # 35mm OFF
        cpu.mem_write(VA_SNAP_ALT_YC, struct.pack("<I", 0))     # normal YC
        cpu.mem_write(VA_SNAP_QUAL, struct.pack("<I", 1))       # Fine

        cpu.mem_write(VA_DISP_DEV, struct.pack("<I", 0))        # LCD 1024x768
        cpu.mem_write(VA_EVF_SMALL, struct.pack("<I", 0))
        cpu.mem_write(VA_OSD_CANVAS_W, struct.pack("<H", 640))
        cpu.mem_write(VA_OSD_CANVAS_H, struct.pack("<H", 480))
        cpu.mem_write(VA_DISP_ID, struct.pack("<H", 0x004))     # RECSTART

    def _call8(self, cpu, pc: int, args: Tuple[int, ...], max_insns: int = 50000) -> int:
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X5,
            UC_ARM64_REG_X6,
            UC_ARM64_REG_X7,
            UC_ARM64_REG_X30,
        )

        reg_ids = (
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X5,
            UC_ARM64_REG_X6,
            UC_ARM64_REG_X7,
        )
        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X30, harness.RET_TRAP)
        for reg_id, val in zip(reg_ids, args):
            cpu.reg_write(reg_id, val)
        cpu.emu_start(pc, harness.RET_TRAP, count=max_insns)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), harness.RET_TRAP)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), harness.STACK_TOP)
        return cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF

    @staticmethod
    def _word(cpu, addr: int) -> int:
        return struct.unpack("<I", cpu.mem_read(addr, 4))[0]

    # ------------------------------------------------------------------
    # Test 1: LV1 (0x06012DB0) LR-Whitelist, Screen Matrix & Gate Matrix
    # ------------------------------------------------------------------
    def test_1_lv1_lr_whitelist_dispids_and_blockers(self) -> None:
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X30

        for version, gfx, composed in self.builds:
            with self.subTest(version=version):
                cpu = self._boot_lv_cpu(gfx, composed)

                # Cold boot OFF -> LV1 must return 0 via stock fallback
                self.assertEqual(self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF, 0)

                # Commit RF 80 via real native menu commit (pure volatile RAM)
                self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 3)
                self.assertEqual(self._call(cpu, nm.VA_MENU_GET, CUSTOM_SETP_RF_CROP) & 0xFFFFFFFF, 3)

                # 1a) All 9 stock aspect-override caller LRs MUST return 0 (zero double-crop!)
                for ovr_lr in lv.LV_ASPECT_OVERRIDE_LRS:
                    cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X30, ovr_lr)
                    cpu.emu_start(lv.VA_LV_IS_CROP_ACTIVE, ovr_lr, count=50000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), ovr_lr)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), harness.STACK_TOP)
                    self.assertEqual(
                        cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF,
                        0,
                        f"Aspect-override LR {ovr_lr:#x} leaked 1",
                    )

                # 1b) ALL 119 allowed stills live-view dispIds MUST return 1
                for did, name in self.allowed_screens:
                    cpu.mem_write(VA_DISP_ID, struct.pack("<H", did))
                    self.assertEqual(
                        self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF,
                        1,
                        f"Allowed LV dispId {did:#x} ({name}) returned 0",
                    )

                # 1c) Excluded screens (Postview/RecSecPrev, PINTZOOM, AFAREA, Movie,
                #     Panorama, MultiExp, PixelShift, Playback, Menu, WLAN) MUST return 0
                must_exclude = set(self.excluded_screens) | {
                    (0x0CF, "POSTVIEW"),
                    (0x0D0, "POSTVIEW_EVF_H"),
                    (0x0D1, "CONTPOSTVIEW"),
                    (0x0D5, "RECSECPREV"),
                    (0x0D6, "RECSECPREV_EVF_H"),
                    (0x099, "PINTZOOM_PSAM_LCD_H"),
                    (0x09B, "PINTZOOM_PSAM_EVF_H"),
                    (0x0FB, "AFAREASTART"),
                    (0x0FD, "AFAREA"),
                    (0x0FE, "AFAREA_EVF_H"),
                    (0x0C7, "PIXELSHIFT_REC"),
                    (0x000, "RECSTART_MOVIE"),
                    (0x001, "RECSTART_MOVIE_EVF_H"),
                    (0x111, "PLAYSTART"),
                    (0x19E, "WLANSSIDSET"),
                }
                for did, name in sorted(must_exclude):
                    cpu.mem_write(VA_DISP_ID, struct.pack("<H", did))
                    self.assertEqual(
                        self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF,
                        0,
                        f"Excluded dispId {did:#x} ({name}) leaked 1",
                    )

                # Restore allowed live-view screen RECSTART_EVF_H (0x006)
                cpu.mem_write(VA_DISP_ID, struct.pack("<H", 0x006))
                self.assertEqual(self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF, 1)

                # 1d) Positive eligible toggles: RAW+JPEG (2) and CL/CH burst (1) stay active
                for addr, ok_val, restore_val in (
                    (VA_RAW_MODE, 2, 0),
                    (VA_DRIVE_MODE, 1, 0),
                ):
                    cpu.mem_write(addr, struct.pack("<I", ok_val))
                    self.assertEqual(self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF, 1)
                    cpu.mem_write(addr, struct.pack("<I", restore_val))

                # 1e) Every disable blocker MUST suppress LV1 to 0 and immediately recover on clear
                blockers = [
                    ("Movie mode", VA_REC_MODE, 0x2D, 0x24),
                    ("Multi-Exposure", VA_REC_MODE, 0x1F, 0x24),
                    ("35mm active", VA_35MM_ACTIVE, 1, 0),
                    ("Size M", VA_STILL_SIZE, 1, 0),
                    ("Size S", VA_STILL_SIZE, 2, 0),
                    ("Size 35mm", VA_STILL_SIZE, 4, 0),
                    ("Aspect invalid", VA_STILL_ASPECT, 7, 0),
                    ("RAW-only", VA_RAW_MODE, 1, 0),
                    ("HEIF", VA_HEIF_MODE, 1, 0),
                    ("TIFF qual", VA_JPEG_QUAL, 5, 1),
                    ("TIFF snap qual", VA_SNAP_QUAL, 5, 1),
                    ("Pre-Shot ES", VA_DRIVE_MODE, 2, 0),
                    ("Bracket", VA_DRIVE_MODE, 5, 0),
                    ("Pixel Shift", VA_DRIVE_MODE, 12, 0),
                    ("Multi-Exp live 0x0297C184", VA_MULTI_EXP_MODE, 1, 0),
                ]
                for label, addr, bad_val, good_val in blockers:
                    cpu.mem_write(addr, struct.pack("<I", bad_val))
                    self.assertEqual(
                        self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF,
                        0,
                        f"Blocker '{label}' failed to suppress LV1",
                    )
                    cpu.mem_write(addr, struct.pack("<I", good_val))
                    self.assertEqual(
                        self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF,
                        1,
                        f"Clearing blocker '{label}' failed to recover LV1",
                    )

                # 1f) Audit #36 LOW-1: invalidating any required installed_mask bit
                #     must immediately force LV1 -> 0 even while selected_idx == 3
                saved_mask = self._word(cpu, RF_STATE_VA + 0x08)
                for dropped_bit in (0, 1, 2, 3):
                    cpu.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", saved_mask & ~(1 << dropped_bit)))
                    self.assertEqual(
                        self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF,
                        0,
                        f"Clearing installed_mask bit {dropped_bit} failed to suppress LV1",
                    )
                cpu.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", saved_mask))
                self.assertEqual(self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF, 1)

                # OFF via menu commit -> LV1 immediately returns 0
                self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 0)
                self.assertEqual(self._call(cpu, lv.VA_LV_IS_CROP_ACTIVE) & 0xFFFFFFFF, 0)

    # ------------------------------------------------------------------
    # Test 2: LV2 (0x06012E08) 84-Case Geometry, Calibration & Sub-Window
    # ------------------------------------------------------------------
    def test_2_lv2_geometry_84_cases_and_fallbacks(self) -> None:
        displays = (
            ("LCD", 0, 0, 1024, 768),
            ("EVF_LARGE", 1, 0, 2048, 1536),
            ("EVF_SMALL", 1, 1, 1600, 1200),
            ("EVF_FULL", 2, 0, 2048, 1536),
        )

        # Exercise both v2.50 and v2.51
        for version, gfx, composed in self.builds:
            with self.subTest(version=version):
                cpu = self._boot_lv_cpu(gfx, composed)
                cpu.mem_write(VA_DISP_ID, struct.pack("<H", 0x006))

                cases_checked = 0
                for dname, disp_dev, evf_small, dw, dh in displays:
                    cpu.mem_write(VA_DISP_DEV, struct.pack("<I", disp_dev))
                    cpu.mem_write(VA_EVF_SMALL, struct.pack("<I", evf_small))
                    self.assertEqual(self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_disp_w"]) & 0xFFFFFFFF, dw)
                    self.assertEqual(self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_disp_h"]) & 0xFFFFFFFF, dh)

                    for aspect in range(7):
                        cpu.mem_write(VA_STILL_ASPECT, struct.pack("<I", aspect))
                        cpu.mem_write(VA_UI_CTX_MOCK + 0x11C, struct.pack("<I", aspect))
                        ax, ay, aw, ah = _ref_rf_crop_preview(self.sizes, 0, aspect, dw, dh)

                        for mode_idx in (1, 2, 3):
                            mode = MODE_BY_IDX[mode_idx]
                            self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, mode_idx)
                            rc = self._call8(
                                cpu,
                                lv.VA_LV_CALC_CROP_RECT,
                                (
                                    SCRATCH_OUT_RECT,
                                    SCRATCH_OUT_RECT + 4,
                                    SCRATCH_OUT_RECT + 8,
                                    SCRATCH_OUT_RECT + 12,
                                    aw,
                                    ah,
                                    ax,
                                    ay,
                                ),
                            )
                            ox, oy, ow, oh = struct.unpack("<4I", cpu.mem_read(SCRATCH_OUT_RECT, 16))
                            ref_x, ref_y, ref_w, ref_h = _ref_rf_crop_preview(self.sizes, mode, aspect, dw, dh)
                            self.assertEqual(rc, 1)
                            self.assertEqual(
                                (ox, oy, ow, oh),
                                (ref_x, ref_y, ref_w, ref_h),
                                f"v{version} {dname} asp={aspect} RF{mode}",
                            )

                            # Edge accuracy <= 1.0 px vs continuous sensor plan + strict containment
                            px, py, _pw, _ph = _ref_rf_crop_plan(self.sizes, mode, aspect)
                            self.assertLessEqual(abs(ox - dw * px / 11648.0), 1.0 + 1e-9)
                            self.assertLessEqual(abs(oy - dh * py / 8736.0), 1.0 + 1e-9)
                            self.assertGreaterEqual(ox, ax)
                            self.assertGreaterEqual(oy, ay)
                            self.assertLessEqual(ox + ow, ax + aw)
                            self.assertLessEqual(oy + oh, ay + ah)
                            cases_checked += 1

                self.assertEqual(cases_checked, 84)

                # Panel calibration delta resilience (+/-3 px from stock 0x064450C0..5380)
                cpu.mem_write(VA_DISP_DEV, struct.pack("<I", 1))
                cpu.mem_write(VA_EVF_SMALL, struct.pack("<I", 0))
                self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 3)  # RF 80
                for aspect in (0, 2, 3, 4):
                    cpu.mem_write(VA_STILL_ASPECT, struct.pack("<I", aspect))
                    ax, ay, aw, ah = _ref_rf_crop_preview(self.sizes, 0, aspect, 2048, 1536)
                    d_ax, d_ay, d_aw, d_ah = ax + 2, ay + 1, aw + 3, ah - 2
                    rc = self._call8(
                        cpu,
                        lv.VA_LV_CALC_CROP_RECT,
                        (
                            SCRATCH_OUT_RECT,
                            SCRATCH_OUT_RECT + 4,
                            SCRATCH_OUT_RECT + 8,
                            SCRATCH_OUT_RECT + 12,
                            d_aw,
                            d_ah,
                            d_ax,
                            d_ay,
                        ),
                    )
                    ox, oy, ow, oh = struct.unpack("<4I", cpu.mem_read(SCRATCH_OUT_RECT, 16))
                    _rx, _ry, ref_w, ref_h = _ref_rf_crop_preview(self.sizes, 80, aspect, 2048, 1536)
                    self.assertEqual(rc, 1)
                    self.assertEqual((ow, oh), (ref_w, ref_h))
                    self.assertEqual(ox, d_ax + ((d_aw - ref_w) >> 1))
                    self.assertEqual(oy, d_ay + ((d_ah - ref_h) >> 1))

                # Shrunk sub-window fallback across letterboxed (4:3, 16:9) & pillarboxed (1:1, 5:4)
                cpu.mem_write(VA_DISP_DEV, struct.pack("<I", 0))  # LCD 1024x768
                for aspect, sub_x, sub_y, sub_w, sub_h in (
                    (0, 100, 80, 640, 480),   # 4:3 -> k=80 (640x480)
                    (2, 100, 120, 640, 360),  # 16:9 -> k=80 (640x480)
                    (3, 160, 80, 480, 480),   # 1:1 -> k=80 (640x480)
                    (5, 130, 80, 600, 480),   # 5:4 -> k=80 (640x480)
                ):
                    cpu.mem_write(VA_STILL_ASPECT, struct.pack("<I", aspect))
                    rc = self._call8(
                        cpu,
                        lv.VA_LV_CALC_CROP_RECT,
                        (
                            SCRATCH_OUT_RECT,
                            SCRATCH_OUT_RECT + 4,
                            SCRATCH_OUT_RECT + 8,
                            SCRATCH_OUT_RECT + 12,
                            sub_w,
                            sub_h,
                            sub_x,
                            sub_y,
                        ),
                    )
                    ox, oy, ow, oh = struct.unpack("<4I", cpu.mem_read(SCRATCH_OUT_RECT, 16))
                    _rx, _ry, exp_w, exp_h = _ref_rf_crop_preview(self.sizes, 80, aspect, 640, 480)
                    self.assertEqual(rc, 1)
                    self.assertEqual((ow, oh), (exp_w, exp_h))
                    self.assertGreaterEqual(ox, sub_x)
                    self.assertGreaterEqual(oy, sub_y)
                    self.assertLessEqual(ox + ow, sub_x + sub_w)
                    self.assertLessEqual(oy + oh, sub_y + sub_h)

                # OFF fallback: must restore x0..x7 and enter stock 0x06012E0C cleanly
                self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 0)
                cpu.mem_write(VA_UI_CTX_MOCK + 0x110, struct.pack("<I", 0))  # stock size != 3 -> fast stock 0
                # Stub stock 0x02D6184C (sensor ID check inside stock calc_crop_rect) to return 0
                cpu.mem_write(0x02D6184C, struct.pack("<II", 0x52800000, 0xD65F03C0))
                rc = self._call8(
                    cpu,
                    lv.VA_LV_CALC_CROP_RECT,
                    (
                        SCRATCH_OUT_RECT,
                        SCRATCH_OUT_RECT + 4,
                        SCRATCH_OUT_RECT + 8,
                        SCRATCH_OUT_RECT + 12,
                        1024,
                        768,
                        0,
                        0,
                    ),
                )
                self.assertEqual(rc, 0)
                self.assertEqual(struct.unpack("<4I", cpu.mem_read(SCRATCH_OUT_RECT, 16)), (0, 0, 0, 0))

    # ------------------------------------------------------------------
    # Test 3: LV3 (EVF) & LV4 (LCD) End-to-End draw_crop Widget Capture
    # ------------------------------------------------------------------
    def test_3_lv3_lv4_end_to_end_widget_capture(self) -> None:
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_W0, UC_ARM64_REG_X0, UC_ARM64_REG_X30

        for version, gfx, composed in self.builds:
            with self.subTest(version=version):
                cpu = self._boot_lv_cpu(gfx, composed)
                self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 3)  # RF 80

                events: List[Tuple] = []
                cur_act = [0, 0, 1024, 768]

                # Save pristine EVF + LCD stock template regions before any draw calls
                evf_tmpl_before = bytes(cpu.mem_read(lv.VA_EVF_CROP_CONTAINER + 0x68, 0x4E0))
                lcd_tmpl_before = bytes(cpu.mem_read(lv.VA_LCD_CROP_CONTAINER + 0x68, 0x4E0))

                def _stub_hook(uc, addr, _size, _ud):
                    lr = uc.reg_read(UC_ARM64_REG_X30)
                    if addr == VA_LUMA_HIST:
                        # Dark scene (w0 == 0) -> 1 so stock draws inner bright border
                        uc.reg_write(UC_ARM64_REG_W0, 1 if (uc.reg_read(UC_ARM64_REG_W0) == 0) else 0)
                    elif addr == VA_WIDGET_PREP:
                        # Return a scratch copy of the stock template so stock border draws
                        # never mutate [0x0686DE88+0x68..0x0686E9E8] in place
                        src = uc.reg_read(UC_ARM64_REG_X0)
                        uc.mem_write(SCRATCH_WIDGET_COPY, bytes(uc.mem_read(src, 0x68)))
                        uc.reg_write(UC_ARM64_REG_X0, SCRATCH_WIDGET_COPY)
                    elif addr == VA_ROT_SAVE_ZERO:
                        events.append(("rot_save_0",))
                    elif addr == VA_ROT_RESTORE:
                        events.append(("rot_restore",))
                    elif addr == lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_x"]:
                        uc.reg_write(UC_ARM64_REG_W0, cur_act[0])
                    elif addr == lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_y"]:
                        uc.reg_write(UC_ARM64_REG_W0, cur_act[1])
                    elif addr == lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_w"]:
                        uc.reg_write(UC_ARM64_REG_W0, cur_act[2])
                    elif addr == lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_h"]:
                        uc.reg_write(UC_ARM64_REG_W0, cur_act[3])
                    elif addr == lv.LV_CALLED_FW_FUNCS["fw_lv_evf_adjust"]:
                        pass
                    elif addr == VA_DRAW_WIDGET:
                        wptr = uc.reg_read(UC_ARM64_REG_X0)
                        raw = bytes(uc.mem_read(wptr, 0x68))
                        wtype = struct.unpack_from("<I", raw, 0x18)[0]
                        x, y, dx, dy, w, h = struct.unpack_from("<hhhhHH", raw, 0x1C)
                        m48, alpha, c1, c2, c3 = raw[0x48], raw[0x4C], raw[0x4D], raw[0x4E], raw[0x4F]
                        events.append(("widget", wptr, wtype, x, y, dx, dy, w, h, m48, alpha, c1, c2, c3))
                    uc.reg_write(UC_ARM64_REG_PC, lr)

                for hook_va in (
                    VA_LUMA_HIST,
                    VA_WIDGET_PREP,
                    VA_ROT_SAVE_ZERO,
                    VA_ROT_RESTORE,
                    lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_x"],
                    lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_y"],
                    lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_w"],
                    lv.LV_CALLED_FW_FUNCS["fw_lv_get_act_h"],
                    lv.LV_CALLED_FW_FUNCS["fw_lv_evf_adjust"],
                    VA_DRAW_WIDGET,
                ):
                    cpu.hook_add(UC_HOOK_CODE, _stub_hook, begin=hook_va, end=hook_va)

                scenarios = (
                    ("EVF_L_H_16_9", 1, 0, VA_DRAW_CROP_EVF_ENTRY, 0x006, 2, 2048, 1536, 5, -2),
                    ("EVF_L_V_4_3", 1, 0, VA_DRAW_CROP_EVF_ENTRY, 0x007, 0, 2048, 1536, 0, 0),
                    ("EVF_S_H_1_1", 1, 1, VA_DRAW_CROP_EVF_ENTRY, 0x0BD, 3, 1600, 1200, 3, 4),
                    ("LCD_H_65_24", 0, 0, VA_DRAW_CROP_LCD_ENTRY, 0x004, 4, 1024, 768, 7, -3),
                    ("LCD_V_3_2", 0, 0, VA_DRAW_CROP_LCD_ENTRY, 0x005, 1, 1024, 768, 0, 0),
                    ("LCD_S1_5_4", 0, 0, VA_DRAW_CROP_LCD_ENTRY, 0x0B0, 5, 1024, 768, 0, 0),
                    ("LCD_OSDOFF_7_6", 0, 0, VA_DRAW_CROP_LCD_ENTRY, 0x008, 6, 1024, 768, 0, 0),
                )

                for label, disp_dev, esml, draw_fn, disp_id, asp, dw, dh, dx_in, dy_in in scenarios:
                    cpu.mem_write(VA_DISP_DEV, struct.pack("<I", disp_dev))
                    cpu.mem_write(VA_EVF_SMALL, struct.pack("<I", esml))
                    cpu.mem_write(VA_STILL_ASPECT, struct.pack("<I", asp))
                    cpu.mem_write(VA_UI_CTX_MOCK + 0x11C, struct.pack("<I", asp))
                    cpu.mem_write(VA_DISP_ID, struct.pack("<H", disp_id))

                    ax, ay, aw, ah = _ref_rf_crop_preview(self.sizes, 0, asp, dw, dh)
                    cur_act[:] = [ax, ay, aw, ah]
                    events.clear()

                    self._call(cpu, draw_fn, dx_in & 0xFFFF, dy_in & 0xFFFF, 0)

                    # Exact sequence: rot_save_0 -> container open (0x4C) -> 4 dark mask strips
                    # -> 4 outer + 4 inner stock borders -> rot_restore -> container close (0x4C)
                    self.assertEqual(len(events), 16, f"{label}: unexpected event count {len(events)}")
                    self.assertEqual(events[0], ("rot_save_0",))
                    self.assertEqual(events[1][0], "widget")
                    self.assertEqual(events[1][2], 0x4C)

                    masks = events[2:6]
                    rects = []
                    for m in masks:
                        _, wptr, wtype, x, y, dx, dy, w, h, m48, alpha, c1, c2, c3 = m
                        self.assertEqual(wtype, 0x0B, label)
                        self.assertEqual(m48, 0, label)
                        self.assertEqual(alpha, 58, label)
                        self.assertEqual((c1, c2, c3), (0, 0, 0), label)
                        self.assertEqual((dx, dy), (dx_in, dy_in), label)
                        self.assertGreater(w, 0, label)
                        self.assertGreater(h, 0, label)
                        self.assertTrue(
                            harness.STACK_TOP - 0x4000 <= wptr < harness.STACK_TOP,
                            f"{label}: mask widget must be stack-local, got {wptr:#x}",
                        )
                        rects.append((x, y, x + w, y + h))

                    # Verify pairwise disjointness (zero corner overlap)
                    for i in range(4):
                        for j in range(i + 1, 4):
                            ix = max(0, min(rects[i][2], rects[j][2]) - max(rects[i][0], rects[j][0]))
                            iy = max(0, min(rects[i][3], rects[j][3]) - max(rects[i][1], rects[j][1]))
                            self.assertEqual(ix * iy, 0, f"{label}: overlapping strips {rects[i]} vs {rects[j]}")

                    # Verify exact area partition: sum(mask strips) == osd_act - osd_crop, zero spill
                    oax0 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_x"], ax) & 0xFFFF
                    oay0 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_y"], ay) & 0xFFFF
                    oax1 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_x"], ax + aw) & 0xFFFF
                    oay1 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_y"], ay + ah) & 0xFFFF
                    cx, cy, cw, ch = _ref_rf_crop_preview(self.sizes, 80, asp, dw, dh)
                    ocx0 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_x"], cx) & 0xFFFF
                    ocy0 = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_y"], cy) & 0xFFFF
                    ocw = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_x"], cw) & 0xFFFF
                    och = self._call(cpu, lv.LV_CALLED_FW_FUNCS["fw_lv_scale_y"], ch) & 0xFFFF
                    for x0, y0, x1, y1 in rects:
                        self.assertGreaterEqual(x0, oax0, label)
                        self.assertGreaterEqual(y0, oay0, label)
                        self.assertLessEqual(x1, oax1, label)
                        self.assertLessEqual(y1, oay1, label)
                    strip_area = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in rects)
                    expect_area = (oax1 - oax0) * (oay1 - oay0) - ocw * och
                    self.assertEqual(strip_area, expect_area, f"{label}: mask area mismatch")

                    # Verify 8 stock borders drawn AFTER masks, followed by rot_restore + container close
                    borders = events[6:14]
                    for b in borders:
                        self.assertEqual(b[0], "widget")
                        self.assertEqual(b[2], 0x0B)
                        self.assertEqual(b[10], 100)
                    self.assertEqual(events[14], ("rot_restore",))
                    self.assertEqual(events[15][0], "widget")
                    self.assertEqual(events[15][2], 0x4C)

                # Stock EVF/LCD widget templates (+0x68..+0x548) MUST be 100% unmodified!
                self.assertEqual(bytes(cpu.mem_read(lv.VA_EVF_CROP_CONTAINER + 0x68, 0x4E0)), evf_tmpl_before)
                self.assertEqual(bytes(cpu.mem_read(lv.VA_LCD_CROP_CONTAINER + 0x68, 0x4E0)), lcd_tmpl_before)

                # Verify 0 mask strips emitted on BOTH EVF & LCD when OFF, in Postview, or blocked.
                # Stub stock 0x02D6184C (sensor ID check inside stock calc_crop_rect) so the
                # inactive LV2 stock fallback completes cleanly without walking unmapped NVRAM.
                cpu.mem_write(0x02D6184C, struct.pack("<II", 0x52800000, 0xD65F03C0))
                saved_mask = self._word(cpu, RF_STATE_VA + 0x08)
                for draw_entry in (VA_DRAW_CROP_EVF_ENTRY, VA_DRAW_CROP_LCD_ENTRY):
                    for suppress_lbl, setup_fn in (
                        ("POSTVIEW_0x0D0", lambda c: c.mem_write(VA_DISP_ID, struct.pack("<H", 0x0D0))),
                        ("35MM_ON", lambda c: c.mem_write(VA_35MM_ACTIVE, struct.pack("<I", 1))),
                        ("MOVIE", lambda c: c.mem_write(VA_REC_MODE, struct.pack("<I", 0x2D))),
                        ("RAW_ONLY", lambda c: c.mem_write(VA_RAW_MODE, struct.pack("<I", 1))),
                        ("HEIF", lambda c: c.mem_write(VA_HEIF_MODE, struct.pack("<I", 1))),
                        ("PIXEL_SHIFT", lambda c: c.mem_write(VA_DRIVE_MODE, struct.pack("<I", 12))),
                        ("MULTI_EXP_LIVE", lambda c: c.mem_write(VA_MULTI_EXP_MODE, struct.pack("<I", 1))),
                        ("MASK_INVALIDATED", lambda c: c.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", saved_mask & ~0x04))),
                        ("RF_OFF", lambda c: self._call(c, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 0)),
                    ):
                        cpu.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", saved_mask))
                        self._seed_eligible_still_state(cpu)
                        self._call(cpu, nm.VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 3)
                        setup_fn(cpu)
                        events.clear()
                        self._call(cpu, draw_entry, 0, 0, 0)
                        mask_widgets = [e for e in events if e[0] == "widget" and e[2] == 0x0B and e[10] == 58]
                        self.assertEqual(
                            len(mask_widgets),
                            0,
                            f"{suppress_lbl} @ {draw_entry:#x} must emit 0 mask strips, got {len(mask_widgets)}",
                        )
                cpu.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", saved_mask))

    # ------------------------------------------------------------------
    # Test 4: Section-6 Fault-Injection Atomic Rollback
    # ------------------------------------------------------------------
    def test_4_sec6_fault_injection_atomic_rollback(self) -> None:
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X30

        for version, gfx, composed in self.builds:
            with self.subTest(version=version):
                cpu = self._boot_lv_cpu(gfx, composed)
                rf_meta = composed["native_menu"]["meta"]["rf_crop"]
                layout = video_layout(gfx, version)
                row17_va = _as_int(rf_meta["row17_va"])
                node_va = _as_int(rf_meta["node_va"])

                # Corrupt each of the 4 LV Section-6 sites one by one and replay real Section-6 boot hook
                for bad_site in lv.LV_HOOK_SITES:
                    # Restore all 4 LV sites to pristine stock words + reset bit3/bit4 & row17 sentinel
                    for s in lv.LV_HOOK_SITES:
                        cpu.mem_write(s.va, struct.pack("<I", s.orig_word))
                    # Also restore base Sec6 msg/icon hooks to stock so the full Sec6 boot hook replays cleanly
                    for pc, old_w, _new_w in composed["native_menu"]["sec6_patches"]:
                        cpu.mem_write(pc, struct.pack("<I", old_w))
                    # Reset installed_mask bits 1, 3, 4 (keep bits 0 & 2 from Sec5) and row17 to sentinel
                    cur_mask = self._word(cpu, RF_STATE_VA + 0x08)
                    cpu.mem_write(RF_STATE_VA + 0x08, struct.pack("<I", cur_mask & 0x05))
                    cpu.mem_write(row17_va, struct.pack("<IIQ", 0x7FFFFFFE, 0, 0))

                    # Inject single-bit stock mismatch at bad_site
                    corrupted = bad_site.orig_word ^ 1
                    cpu.mem_write(bad_site.va, struct.pack("<I", corrupted))
                    cpu.ctl_remove_cache(bad_site.va, bad_site.va + 4)

                    # Replay real Section-6 boot installer hook
                    cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X30, harness.RET_TRAP)
                    cpu.emu_start(layout.sec6_hook_addr, layout.sec6_hook_addr + 4, count=200000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), layout.sec6_hook_addr + 4)

                    # Assert 0 of 4 LV sites patched!
                    for s in lv.LV_HOOK_SITES:
                        want = corrupted if s.va == bad_site.va else s.orig_word
                        self.assertEqual(
                            self._word(cpu, s.va),
                            want,
                            f"v{version} partial LV write at {s.va:#x} when {bad_site.hook_id} faulted",
                        )

                    # Assert installed_mask bit 3 (LIVEVIEW) & bit 4 (PUBLISHED) stay 0, row 17 stays hidden
                    mask_after = self._word(cpu, RF_STATE_VA + 0x08)
                    self.assertEqual(mask_after & (1 << 3), 0, f"bit 3 set on {bad_site.hook_id} fault")
                    self.assertEqual(mask_after & (1 << 4), 0, f"bit 4 set on {bad_site.hook_id} fault")
                    self.assertEqual(
                        struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                        (0x7FFFFFFE, 0, 0),
                        f"row 17 leaked on {bad_site.hook_id} fault",
                    )
                    self.assertEqual(
                        self._call(cpu, nm.VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP) & 0xFFFFFFFF,
                        3,
                        f"row 17 gate must be 3 (hidden) on {bad_site.hook_id} fault",
                    )

                # Restore clean stock words and confirm clean Sec6 replay recovers all 4 patches & publishes row 17
                for pc, old_w, _new_w in composed["native_menu"]["sec6_patches"]:
                    cpu.mem_write(pc, struct.pack("<I", old_w))
                for s in lv.LV_HOOK_SITES:
                    cpu.mem_write(s.va, struct.pack("<I", s.orig_word))
                cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
                cpu.reg_write(UC_ARM64_REG_X30, harness.RET_TRAP)
                cpu.emu_start(layout.sec6_hook_addr, layout.sec6_hook_addr + 4, count=200000)

                mask_ok = self._word(cpu, RF_STATE_VA + 0x08)
                self.assertEqual(mask_ok & 0x1F, 0x1F)
                self.assertEqual(
                    struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                    (CUSTOM_ITEM_RF_CROP, 0, node_va),
                )
                for s in lv.LV_HOOK_SITES:
                    self.assertNotEqual(self._word(cpu, s.va), s.orig_word)


if __name__ == "__main__":
    unittest.main()
