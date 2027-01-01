"""Dual-version (v2.50 & v2.51) unit & Unicorn ARM64 E2 tests for Global UI Turbo (`ui-turbo`)."""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import unittest
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.customizer.engine import (  # noqa: E402
    ALL_9IN1_IDS,
    FULL_6IN1_IDS,
    compose_custom_manifest,
    verify_custom_in_unicorn,
)
from src.firmware_dat import FirmwareImage, load_firmware_image  # noqa: E402
from src.ui_turbo import UI_TURBO_BASE, UI_TURBO_LIMIT, build_ui_turbo  # noqa: E402
from src.ui_turbo.keys import LONG_ACTIVE, LONG_INIT, PHASE  # noqa: E402


def _resolve_firmware_dir() -> Optional[Path]:
    env = os.getenv("GFX_FIRMWARE_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    for cand in (ROOT / "firmware", ROOT.parents[2] / "firmware"):
        if (cand / "GFX100II_v2.50_GXUP0006.DAT").is_file():
            return cand
    return None


@unittest.skipUnless(
    _resolve_firmware_dir() is not None and importlib.util.find_spec("unicorn"),
    "Requires official GFX100 II v2.50/v2.51 firmware DATs and Unicorn",
)
class TestUiTurbo(unittest.TestCase):
    fw_dir: Path
    et: FirmwareImage
    gfx: Dict[str, FirmwareImage]

    @classmethod
    def setUpClass(cls) -> None:
        fw_dir = _resolve_firmware_dir()
        assert fw_dir is not None
        cls.fw_dir = fw_dir
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir)
        cls.gfx = {
            ver: load_firmware_image(f"gfx100ii-{ver}", firmware_dir=fw_dir)
            for ver in ("2.50", "2.51")
        }

    def _make_cpu(self, gfx: FirmwareImage, ui_info: Dict):
        import unicorn as uc

        mu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        mu.mem_map(0x00640000, 0x07100000 - 0x00640000)
        for addr, blob in gfx.regions:
            mu.mem_write(addr, blob)
        for edits in (ui_info["sec4_words"], ui_info["sec5_edits"], ui_info["sec6_edits"]):
            for va, (_old, new) in edits.items():
                mu.mem_write(va, struct.pack("<I", new))
        mu.mem_write(UI_TURBO_BASE, ui_info["payload_bytes"])

        # Hard read-only EEPROM mirror & zero-NVRAM traps
        model_va = 0x06F00000
        mu.mem_write(0x022661D8, struct.pack("<Q", model_va))
        mu.mem_protect(model_va, 0x30000, uc.UC_PROT_READ)

        def trap_eeprom(_uc, _acc, addr, _sz, _val, _u):
            raise AssertionError(f"EEPROM pointer modified at {addr:#x}")

        def trap_nvram(_uc, addr, _sz, _u):
            raise AssertionError(f"Unexpected SET_SETTING call at {addr:#x}")

        mu.hook_add(uc.UC_HOOK_MEM_WRITE, trap_eeprom, begin=0x022661D8, end=0x022661DF)
        for va in (0x011F35DC, 0x01392F30):
            mu.hook_add(uc.UC_HOOK_CODE, trap_nvram, begin=va, end=va)
        return mu

    def test_01_dual_version_standalone_and_9in1_unicorn_boot_chains(self) -> None:
        for ver in ("2.50", "2.51"):
            gfx = self.gfx[ver]
            for mode in ("fast", "instant"):
                for single in (False, True):
                    with self.subTest(kind="standalone", version=ver, mode=mode, single=single):
                        comp = compose_custom_manifest(
                            gfx, None, ver, ["ui-turbo"],
                            ui_turbo_mode=mode, ui_turbo_single_vsync=single,
                        )
                        self.assertEqual(len(comp["payload_blobs"]), 1)
                        self.assertEqual(comp["payload_blobs"][0]["address"], UI_TURBO_BASE)
                        self.assertLessEqual(
                            UI_TURBO_BASE + len(comp["payload_blobs"][0]["bytes"]), UI_TURBO_LIMIT
                        )
                        uni = verify_custom_in_unicorn(comp)
                        self.assertTrue(uni["ok"])

            for label, feats in (
                ("full+ui-turbo", [*FULL_6IN1_IDS, "ui-turbo"]),
                ("all-9in1", list(ALL_9IN1_IDS)),
            ):
                with self.subTest(kind=label, version=ver):
                    comp = compose_custom_manifest(gfx, self.et, ver, feats)
                    uni = verify_custom_in_unicorn(comp)
                    self.assertTrue(uni["ok"])

    def test_02_animation_fast_and_instant_end_state(self) -> None:
        from unicorn.arm64_const import (
            UC_ARM64_REG_LR,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W0,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X11,
            UC_ARM64_REG_X12,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
        )

        sp = 0x070E0000
        for ver in ("2.50", "2.51"):
            gfx = self.gfx[ver]
            for mode, single, slide_want, ok_want in (
                ("fast", False, 64, 1),
                ("fast", True, 64, 1),
                ("instant", False, None, None),
            ):
                with self.subTest(version=ver, mode=mode, single=single):
                    info = build_ui_turbo(gfx, mode=mode, single=single)
                    mu = self._make_cpu(gfx, info)
                    if mode == "fast":
                        # Motion kind 2 (VALUE_SILIDE_IN) -> 64 ms; non-motion kind 9 (VALUEOK_BLINK) -> 1 ms
                        for kind, orig_ms, want_ms in ((2, 240, slide_want), (9, 280, ok_want), (17, 760, ok_want)):
                            mu.reg_write(UC_ARM64_REG_SP, sp)
                            mu.reg_write(UC_ARM64_REG_X11, 0x070C0000)
                            mu.reg_write(UC_ARM64_REG_X12, 0)
                            mu.reg_write(UC_ARM64_REG_X19, kind)
                            mu.reg_write(UC_ARM64_REG_X20, orig_ms)
                            mu.emu_start(0x05FE6FAC, 0x05FE6FB0, count=64)
                            from unicorn.arm64_const import UC_ARM64_REG_W5
                            self.assertEqual(mu.reg_read(UC_ARM64_REG_W5), want_ms)
                    # Verify 1-based initial step for one-shot (`+0x14 == 0`) vs 0-based for recurring (`+0x14 == 1`)
                    st = 0x070C1000
                    for recur, want_cur in ((0, 1), (1, 0)):
                        mu.mem_write(st + 0x14, struct.pack("<I", recur))
                        mu.mem_write(st + 0x18, struct.pack("<H", 0xBEEF))
                        mu.reg_write(UC_ARM64_REG_SP, sp)
                        mu.reg_write(UC_ARM64_REG_X0, st)
                        mu.emu_start(0x063ED184, 0x063ED188, count=32)
                        self.assertEqual(struct.unpack("<H", mu.mem_read(st + 0x18, 2))[0], want_cur)
                    self.assertEqual(mu.reg_read(UC_ARM64_REG_PC), 0x063ED188)

    def test_03_keys_submcu_divider_and_repeat_clamp(self) -> None:
        from unicorn.arm64_const import (
            UC_ARM64_REG_LR,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W0,
            UC_ARM64_REG_W1,
            UC_ARM64_REG_W2,
            UC_ARM64_REG_W19,
        )

        sp = 0x070E0000
        for ver in ("2.50", "2.51"):
            with self.subTest(version=ver):
                gfx = self.gfx[ver]
                info = build_ui_turbo(gfx, mode="fast", single=False)
                mu = self._make_cpu(gfx, info)

                # Sub-MCU poll divider alternates: odd tick -> 0x14cbc5c, even tick -> skips to 0x14ffc44
                mu.mem_write(PHASE, struct.pack("<I", 0))
                mu.reg_write(UC_ARM64_REG_SP, sp)
                mu.reg_write(UC_ARM64_REG_LR, 0x014FFBD4)
                mu.emu_start(0x014FFBD0, 0x014CBC5C, count=32)
                self.assertEqual(mu.reg_read(UC_ARM64_REG_PC), 0x014CBC5C)
                self.assertEqual(struct.unpack("<I", mu.mem_read(PHASE, 4))[0], 1)

                mu.reg_write(UC_ARM64_REG_SP, sp)
                mu.reg_write(UC_ARM64_REG_LR, 0x014FFBD4)
                mu.emu_start(0x014FFBD0, 0x014FFC44, count=32)
                self.assertEqual(mu.reg_read(UC_ARM64_REG_PC), 0x014FFC44)
                self.assertEqual(struct.unpack("<I", mu.mem_read(PHASE, 4))[0], 0)

                # Menu mode (9): 8-way lever key (0x31) 1000 ms / 250 ms clamped to 200 ms / 60 ms
                mu.mem_write(0x021C91C8, struct.pack("<I", 9))
                mu.mem_write(LONG_INIT, bytes(64))
                mu.mem_write(LONG_ACTIVE, bytes(16))
                mu.reg_write(UC_ARM64_REG_SP, sp)
                mu.reg_write(UC_ARM64_REG_W0, 0x31)
                mu.reg_write(UC_ARM64_REG_W1, 1000)
                mu.reg_write(UC_ARM64_REG_W2, 250)
                mu.emu_start(0x01501318, 0x0150131C, count=128)
                self.assertEqual(mu.reg_read(UC_ARM64_REG_W19), 200)
                self.assertEqual(mu.reg_read(UC_ARM64_REG_W2), 60)

    def test_04_display_vsync_and_touch_clamps(self) -> None:
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_W0, UC_ARM64_REG_W2, UC_ARM64_REG_X3

        sp = 0x070E0000
        for ver in ("2.50", "2.51"):
            delta = 8 if ver == "2.51" else 0
            gfx = self.gfx[ver]
            with self.subTest(version=ver):
                # Dual-VSYNC keeps stock prologue; single-VSYNC branches directly to signal
                safe_info = build_ui_turbo(gfx, mode="fast", single=False)
                fast_info = build_ui_turbo(gfx, mode="fast", single=True)
                self.assertNotIn(0x01571810 + delta, safe_info["sec4_words"])
                self.assertIn(0x01571810 + delta, fast_info["sec4_words"])
                self.assertIn(0x01571790 + delta, fast_info["sec4_words"])

                # Touch long-press runtime cap: 900 -> 500, 300 -> 300
                mu = self._make_cpu(gfx, safe_info)
                for raw_val, want in ((900, 500), (300, 300)):
                    mu.reg_write(UC_ARM64_REG_SP, sp)
                    mu.reg_write(UC_ARM64_REG_X3, 0x01DCC000)
                    mu.reg_write(UC_ARM64_REG_W2, raw_val)
                    mu.emu_start(0x0150FE30, 0x0150FE34, count=32)
                    self.assertEqual(mu.reg_read(UC_ARM64_REG_PC), 0x0150FE34)
                    self.assertEqual(struct.unpack("<I", mu.mem_read(0x01DCC398, 4))[0], want)

                # Touch repeat cap: 120 ms -> 60 ms, 40 ms -> 40 ms
                for raw_ms, want in ((120, 60), (40, 40)):
                    mu.reg_write(UC_ARM64_REG_SP, sp)
                    mu.reg_write(UC_ARM64_REG_W0, raw_ms)
                    mu.emu_start(0x00EFB020, 0x02FF3280, count=32)
                    self.assertEqual(mu.reg_read(UC_ARM64_REG_W0), want)


if __name__ == "__main__":
    unittest.main()
