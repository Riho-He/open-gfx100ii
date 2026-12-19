"""Exercise the actual generated branches on decoded firmware. No camera I/O."""

import hashlib
import importlib.util
import os
import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.bundle_r3 import build_r3_video_quartet
from src.firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES, load_firmware_image
from src.opengate_24p import build_opengate_24p, read_eterna_rows
from src.video_layout import video_layout


class TestVersionGuard(unittest.TestCase):
    def test_eterna_detection_and_explicit_path(self):
        # Small synthetic DATs of identical length exercise SHA selection without vendor data.
        old, new = b"old", b"new"
        specs = {
            key: replace(SUPPORTED_FIRMWARES[key], expected_size=len(data),
                         expected_sha256=hashlib.sha256(data).hexdigest(), streams=())
            for key, data in (("eterna55-1.10", old), ("eterna55-1.20", new))
        }
        with tempfile.TemporaryDirectory() as tmp, patch.dict(SUPPORTED_FIRMWARES, specs):
            folder = Path(tmp)
            first = folder / "GXUP0009.DAT"
            second = folder / "other.dat"
            first.write_bytes(old)
            self.assertEqual(load_firmware_image("eterna55", firmware_dir=folder).spec.version, "1.10")
            second.write_bytes(new)
            self.assertEqual(load_firmware_image("eterna55", firmware_dir=folder).spec.version, "1.20")
            self.assertEqual(load_firmware_image("eterna55", first, folder).spec.version, "1.10")
            with self.assertRaises(FileNotFoundError):
                load_firmware_image("eterna55-1.10", second, folder)
            first.write_bytes(b"bad")
            with self.assertRaisesRegex(FileNotFoundError, r"1\.20.*1\.10"):
                load_firmware_image("eterna55", first, folder)

    def test_reject_wrong_eterna_model_or_tables(self):
        other = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.51"], Path("unused"), [])
        with self.assertRaisesRegex(ValueError, "Unsupported ETERNA"):
            read_eterna_rows(other)
        for version in ("1.10", "1.20"):
            image = FirmwareImage(SUPPORTED_FIRMWARES[f"eterna55-{version}"], Path("unused"), [])
            with patch.object(image, "read", side_effect=lambda addr, n: bytes(n)):
                with self.assertRaisesRegex(ValueError, "table SHA-256 mismatch"):
                    read_eterna_rows(image)

    def test_reject_mismatched_image_before_reading(self):
        image = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.50"], Path("unused"), [])
        for version in ("2.51", "unknown"):
            with self.assertRaises(ValueError):
                video_layout(image, version)


@unittest.skipUnless(os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
                     "Set GFX_FIRMWARE_DIR and install Unicorn for offline replay")
class TestVideoModes(unittest.TestCase):
    def test_both_versions(self):
        folder = Path(os.environ["GFX_FIRMWARE_DIR"])
        et = load_firmware_image("eterna55", firmware_dir=folder)
        for version in ("2.50", "2.51"):
            if version == "2.51" and not (folder / "GFX100II_v2.51_GXUP0006.DAT").is_file():
                continue
            gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=folder)
            og, writes, _ = build_opengate_24p(gfx, et, version)
            with self.subTest(version=version, target="opengate-24p"):
                self.replay(gfx, og, writes, False, False)
            with self.subTest(version=version, target="r3"):
                words, extra, _ = build_r3_video_quartet(gfx, et, version)
                self.replay(gfx, words, writes + extra, True, True)

    def replay(self, gfx, words, writes, bundle, wave):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1,
            UC_ARM64_REG_X5, UC_ARM64_REG_X19, UC_ARM64_REG_X21, UC_ARM64_REG_X30,
        )

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x01000000, 0x06000000)
        for addr, blob in gfx.regions:
            cpu.mem_write(addr, blob)

        def write(addr, n):
            cpu.mem_write(addr, struct.pack("<I", n))

        def read(addr, fmt="<I"):
            return struct.unpack(fmt, cpu.mem_read(addr, struct.calcsize(fmt)))

        def run(start, end):
            cpu.emu_start(start, end, count=5000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), end)

        for w in words:
            self.assertEqual(read(w["address"]), (w["old"],))
            write(w["address"], w["new"])

        # Only the firmware decompression calls are stubbed. Execute both real
        # call sites, installers and returns, using independent reference PCs.
        shift = 8 if gfx.spec.version == "2.51" else 0
        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
        cpu.reg_write(UC_ARM64_REG_X19, 0x12345678)
        for hook, loader in ((0x015D71FC, 0x0158F288), (0x015D73AC, 0x0158F478)):
            cpu.mem_write(loader + shift, struct.pack("<II", 0x52800000, 0xD65F03C0))
            run(hook + shift, hook + shift + 4)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), 0)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), 0x12345678)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
        self.assertEqual(len(writes), 168 + 11 * bundle + wave)
        for addr, val, label in writes:
            self.assertEqual(read(addr), (val,), label)
        # Verify timing_row[113] TROW_AUX0/1/2 match stock GFX row 79 (HTS=494/496 FreqMode=4 / AUX2=408)
        for aux_base in (0x041912E0, 0x04191508, 0x04191730):
            self.assertEqual(read(aux_base + 113 * 4), read(aux_base + 79 * 4))
        self.assertEqual(read(0x068F6E6C), (0x52800000,))
        for addr in (0x069F60DC, 0x069F7118):
            self.assertEqual(read(addr, "<HH"), (3840, 2880))
        for row in (54, 55):
            self.assertEqual(read(0x03869608 + row * 8, "<II"), (348, 348))
        for row in range(132, 138):
            self.assertEqual(read(0x01C7E638 + row * 64 + 16, "<II"), (3840, 2880))
        if wave:
            for raw in (17, 30, 200):
                cpu.reg_write(UC_ARM64_REG_X0, raw)
                run(0x034DC9AC, 0x034DC9B0)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), min(raw, 30))

        # Exercise original aspect stores through RET and both AF routes on
        # the same CPU, including photo mode, unrelated slots and switching back.
        for mode, slot in ((45, 15), (45, 16), (45, 3), (0, 15), (0, 16), (45, 15)):
            og = mode == 45 and slot == 15
            os4k = mode == 45 and slot == 16 and bundle
            for aspect, entry, expected in (
                (1, 0x015EA0C8, (3, 4) if og else (2, 3)),
                (7, 0x015EA0EC, (9, 16) if os4k else (9, 17)),
            ):
                write(0x0297C028, mode)
                write(0x0297C13C, slot)
                write(0x02700000, 0)
                cpu.reg_write(UC_ARM64_REG_X0, 0x02700000)
                cpu.reg_write(UC_ARM64_REG_X30, 0x02701000)
                run(entry + shift, 0x02701000)
                self.assertEqual(read(0x02700000, "<HH"), expected)
                box = 0 if og and aspect == 1 else 2 if os4k and aspect == 7 else aspect
                cpu.reg_write(UC_ARM64_REG_X5, aspect)
                run(0x0313F1A0, 0x0313F1A4)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X21), box)
                cpu.reg_write(UC_ARM64_REG_X21, aspect)
                run(0x015E8164 + shift, 0x015E8168 + shift)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X21), box << 4)
