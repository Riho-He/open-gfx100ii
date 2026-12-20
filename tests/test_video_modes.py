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
            UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X5, UC_ARM64_REG_X19,
            UC_ARM64_REG_X20, UC_ARM64_REG_X21,
            UC_ARM64_REG_X30,
        )

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x01000000, 0x06000000)
        for addr, blob in gfx.regions:
            cpu.mem_write(addr, blob)

        def write(addr, n):
            cpu.mem_write(addr, struct.pack("<I", n))

        def read(addr, fmt="<I"):
            return struct.unpack(fmt, cpu.mem_read(addr, struct.calcsize(fmt)))

        def run(start, end, count=5000):
            cpu.emu_start(start, end, count=count)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), end)

        # Make both rows nonempty and distinct so a shared-mode leak cannot
        # hide behind the zero count on a particular camera.
        eeprom_va, out_va, ret = 0x08000000, 0x02700200, 0x02701000
        cpu.mem_map(eeprom_va, 0x400000)
        cpu.mem_write(0x022661D8, struct.pack("<Q", eeprom_va))
        cpu.mem_write(eeprom_va + 0xB4, bytes([0x20]))
        for mode, count, dx, dy in ((0x2A, 17, 6, 8), (0x3C, 4026, 0, 28), (0x26, 3544, 0, 28)):
            key, = read(0x037A7EA0 + mode * 24)
            xkey, ykey = read(0x037A8788 + mode * 24, "<II")
            for offset, value in ((key, count), (xkey, dx), (ykey, dy)):
                cpu.mem_write(eeprom_va + offset, struct.pack("<H", value))

        def snapshot():
            modes, results = [], []
            for ccd in range(519):
                cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                cpu.reg_write(UC_ARM64_REG_X0, ccd)
                run(0x032EC2AC, ret)
                modes.append(cpu.reg_read(UC_ARM64_REG_X0))
                cpu.mem_write(out_va, bytes(0xA0))
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                cpu.reg_write(UC_ARM64_REG_X0, ccd)
                cpu.reg_write(UC_ARM64_REG_X1, out_va)
                run(0x032FA884, ret, count=500000)  # both DPC slots, including the enable decision
                results.append((cpu.reg_read(UC_ARM64_REG_X0), bytes(cpu.mem_read(out_va, 0xA0))))
            return modes, results

        stock_modes, before = snapshot()
        shared = [i for i, mode in enumerate(stock_modes) if mode == 0x2A]
        self.assertEqual(shared, [235, 236, 237, 319, 320, 321, 322, 323, 324])

        for w in words:
            self.assertEqual(read(w["address"]), (w["old"],))
            write(w["address"], w["new"])

        # Only the firmware decompression calls are stubbed. Execute both real
        # call sites, installers and returns, using independent reference PCs.
        shift = 8 if gfx.spec.version == "2.51" else 0
        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
        cpu.reg_write(UC_ARM64_REG_X19, 0x12345678)
        for hook, loader, ret_insn, ret_val in (
            (0x015D71FC, 0x0158F288, 0x52800000, 0),
            (0x015D73AC, 0x0158F478, 0x52800540, 0x2A),  # mov w0, #0x2a -> proves compact x3 trampoline preserves x0
        ):
            cpu.mem_write(loader + shift, struct.pack("<II", ret_insn, 0xD65F03C0))
            run(hook + shift, hook + shift + 4)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), ret_val)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), 0x12345678)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
        self.assertEqual(len(writes), 176 + 11 * bundle + wave)
        for addr, val, label in writes:
            self.assertEqual(read(addr), (val,), label)
        # Verify timing_row[113] TROW_AUX0/1/2 match stock GFX row 79 (HTS=494/496 FreqMode=4 / AUX2=408)
        for aux_base in (0x041912E0, 0x04191508, 0x04191730):
            self.assertEqual(read(aux_base + 113 * 4), read(aux_base + 79 * 4))
        self.assertEqual(read(0x016F58B8, "<2I"), (0, 0))
        self.assertEqual(read(0x03318710), (0x978F74A4,))  # BL 0x016F59A0
        self.assertEqual(cpu.mem_read(0x037A66E0, 0x2990), gfx.read(0x037A66E0, 0x2990))
        self.assertEqual(cpu.mem_read(0x032EC2AC, 0x28), gfx.read(0x032EC2AC, 0x28))
        cpu.ctl_flush_tb()  # discard translations made by the pre-install snapshot
        modes, after = snapshot()
        self.assertEqual(modes[348], 0x2A)  # existing Open Gate mode, including PDAF
        self.assertEqual([i for i in range(519) if stock_modes[i] != modes[i]], [348])
        self.assertEqual([i for i in range(519) if before[i] != after[i]], [348])
        for ccd, ptr, count, dx, dy in (
            (348, 0x278C00, 4026, 0, 28), (311, 0x2C5400, 3544, 0, 28),
            *((i, 0x2CD400, 17, 6, 8) for i in shared),
        ):
            result, data = after[ccd]
            self.assertEqual(result, 0, ccd)
            self.assertEqual(struct.unpack_from("<QHHH", data, 0x38), (eeprom_va + ptr, count, dx, dy), ccd)
            self.assertEqual(struct.unpack_from("<I", data, 0x58), (1,), ccd)

        # F03. Force the same row and mode on every CCD, including the nine
        # other 0x2A users. The saved CCD belongs to the caller, not the UI.
        cpu.mem_map(eeprom_va + 0x1060000, 0x1000)
        sp, dims = 0x02800000, out_va + 0x100
        table = 0x01B32C60
        original = gfx.read(table, 197 * 68)
        global_ccd, = read(0x05873938)

        def gf_size(ccd, row, nested, key=0, calibration=False):
            cpu.mem_write(eeprom_va + 0x1060009, bytes([key]))
            write(0x05873938, 319 if ccd == 348 else 348)
            write(sp + (0xE0 if nested else 0) + 0x9C, ccd)
            cpu.mem_write(sp + 0x88, struct.pack("<Q", 0x0162A090 + shift if calibration else 0x032F9D48))
            cpu.mem_write(dims, b"\xA5" * 8)
            for reg, value in zip((UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3),
                                  (row, 0x2A, dims, dims + 4)):
                cpu.reg_write(reg, value)
            if calibration and not nested:
                cpu.reg_write(UC_ARM64_REG_X30, 0x01629E04 + shift)
                run(0x0157DBB8 + shift, 0x01629E04 + shift)
            else:
                site = 0x0157DCFC + shift if nested else 0x032F9CE0
                run(site, site + 4)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), sp)
            width, pad1, height, pad2 = read(dims, "<4H")
            self.assertEqual((pad1, pad2), (0xA5A5, 0xA5A5))
            return width, height

        for nested in (False, True):
            for row in (84, 124, 128):
                old = struct.unpack_from("<II", original, row * 68 + 60)
                changed = []
                for ccd in range(519):
                    got = gf_size(ccd, row, nested)
                    if got != old:
                        changed.append(ccd)
                        self.assertEqual(got, (11604, 8700))
                self.assertEqual(changed, [348])
                for key in (1, 2, 255):
                    self.assertEqual(gf_size(348, row, nested, key), old)
                self.assertEqual(gf_size(348, row, nested, calibration=True), old)
        write(0x05873938, global_ccd)
        self.assertEqual(cpu.mem_read(table, len(original)), original)

        # F10. Exercise the stock ten getters with distinct non-default Y
        # values. Deliberately disagree with the global CCD during each query.
        getters = (0x3303F98, 0x3304038, 0x33040D8, 0x3304178, 0x3304218,
                   0x33042C4, 0x3304370, 0x330442C, 0x33044E8, 0x33045B0)
        context = out_va + 0x200
        for y in (125, 127):
            calibration = b"".join(struct.pack("<5H", 30, y + i, 384, 80, 0) for i in range(10))
            cpu.mem_write(eeprom_va + 0x30B58, calibration)
            for ccd in (*shared, 348):
                write(context, ccd)
                write(0x05873938, 319 if ccd == 348 else 348)
                for kind, pc in enumerate(getters):
                    cpu.mem_write(out_va, bytes(16))
                    cpu.reg_write(UC_ARM64_REG_X0, context)
                    cpu.reg_write(UC_ARM64_REG_X1, out_va)
                    cpu.reg_write(UC_ARM64_REG_X30, ret)
                    run(pc, ret, count=50000)
                    offset = (4, 4, 4, 4, 6, 6, 4, 4, 6, 2)[kind]
                    want_y = y - 110 if kind == 9 else y + kind + 1 - 108
                    self.assertEqual(read(out_va + offset, "<H"), (want_y,), (ccd, kind))
            self.assertEqual(cpu.mem_read(eeprom_va + 0x30B58, 100), calibration)

        # F02. Deliberately use different synthetic X/Y values in all three
        # channels. Shared mode 0x2A cannot serve as the selector.
        self.assertEqual(cpu.mem_read(0x0379AFC0, 0x1648), gfx.read(0x0379AFC0, 0x1648))
        for ccd in range(519):
            write(0x05873938, ccd)
            for slot, (copy, off, dest, pack) in enumerate((
                (0x03076970, 0x3A, 0, 0x03082BC0),
                (0x03076A2C, 0x3E, 4, 0x03082C44),
                (0x03076854, 0x2A, 4, 0x03082CD4),
            )):
                x, y = 1717 + slot, 1020 + slot
                want = (1943, 1486) if ccd == 348 else (x, y)
                cpu.reg_write(UC_ARM64_REG_X19, out_va)
                cpu.mem_write(0x02800000 + off, struct.pack("<HH", x, y))
                write(out_va + dest, 0)
                run(copy, copy + 16)
                self.assertEqual(read(out_va + dest, "<HH"), want, (ccd, slot))
                cpu.reg_write(UC_ARM64_REG_X20, x)
                cpu.reg_write(UC_ARM64_REG_X1, y)
                run(pack, pack + 4)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), want[0] | want[1] << 16, (ccd, slot))
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X30), pack + 4)

        # Exercise both misses, including a future different mode on CCD 348.
        cpu.ctl_flush_tb()  # set a new stop PC at the previously translated callee
        for ccd, mode, expected in ((348, 0x2A, 0x3C), (348, 0x26, 0x26), (319, 0x2A, 0x2A)):
            cpu.reg_write(UC_ARM64_REG_X20, ccd)
            cpu.reg_write(UC_ARM64_REG_X0, mode)
            cpu.reg_write(UC_ARM64_REG_X1, 3)
            cpu.reg_write(UC_ARM64_REG_X2, 1)
            cpu.reg_write(UC_ARM64_REG_X3, out_va)
            run(0x03318710, 0x03081020)
            regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                    UC_ARM64_REG_X20, UC_ARM64_REG_X30, UC_ARM64_REG_SP)
            self.assertEqual(tuple(map(cpu.reg_read, regs)), (expected, 3, 1, out_va, ccd, 0x03318714, 0x02800000))
        self.assertEqual(read(0x068F6E6C), (0x52800000,))
        for addr in (0x069F60DC, 0x069F7118):
            self.assertEqual(read(addr, "<HH"), (3840, 2880))
        for row in (54, 55):
            self.assertEqual(read(0x03869608 + row * 8, "<II"), (348, 348))
        for row in range(132, 138):
            self.assertEqual(read(0x01C7E638 + row * 64 + 16, "<II"), (3840, 2880))
        if wave:
            # Verify direct convergence hook at 0x034DC9B0 (all active scope modes) and ADRP x0 restoration
            for raw in (0, 1, 29, 30, 31, 200, 0xFFFF):
                cpu.reg_write(UC_ARM64_REG_X0, 0xDEADBEEF12345678)
                cpu.reg_write(UC_ARM64_REG_X1, raw)
                run(0x034DC9B0, 0x034DC9B4)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), 0x05B25000)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), min(raw, 30))
            # Verify all three stock scope branches converge through 0x034DC9B0 -> 0x034DC9B4
            for branch_pc in (0x034DC9AC, 0x034DC9F0, 0x034DC9E0):
                for raw in (17, 30, 200):
                    cpu.reg_write(UC_ARM64_REG_X0, 0x56780000 | raw)
                    run(branch_pc, 0x034DC9B4)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), 0x05B25000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), min(raw, 30))
            # Verify OFF (mode=0) and invalid mode (mode=5) bypass 0x034DC9B0 straight to 0x034DC9F8
            for bypass_mode in (0, 5):
                write(0x05D2587C, bypass_mode)
                run(0x034DC988, 0x034DC9F8)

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
