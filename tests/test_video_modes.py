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

from src.aarch64 import enc_bl
from src.bundle_r3 import build_r3_video_quartet
from src.customizer.engine import ALL_9IN1_IDS, FULL_6IN1_IDS, PLAN_B_IDS, compose_custom_manifest
from src.firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES, load_firmware_image
from src.hdmi_monitor.builder import HDMI_LEAF_BASE, HDMI_SITE, assemble_hdmi_leaf, assemble_hdmi_sec5_runtime
from src.opengate_24p import (
    OG_SEC5_TERMINATOR,
    OG_SEC6_TERMINATOR,
    build_opengate_24p,
    read_eterna_rows,
)
from src.raw_a.builder import (
    BSS_BASE as RAW_BSS_BASE,
    CAVE_BASE as RAW_CAVE_BASE,
    FW_PROFILES as RAW_FW_PROFILES,
    RA5A_MAGIC,
    VA_CCD_ID,
    VA_MOVIE_CTX_PTR,
    VA_RECMR_POOL_TBL,
    VA_RECMR_PROFILE,
    VA_RECMR_RING_PTRS,
    VA_UI_MOVIE_FPS,
    compile_raw_a_recorder,
)
from src.shutter_180.builder import STATE_VA as SHUTTER_STATE_VA, build_shutter_180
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
            UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X4, UC_ARM64_REG_X5,
            UC_ARM64_REG_X6, UC_ARM64_REG_X19, UC_ARM64_REG_X20, UC_ARM64_REG_X21,
            UC_ARM64_REG_X24, UC_ARM64_REG_X25, UC_ARM64_REG_X28, UC_ARM64_REG_X30,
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
        self.assertEqual(len(writes), 184 + 11 * bundle + wave)
        for addr, val, label in writes:
            self.assertEqual(read(addr), (val,), label)
        # Verify timing_row[113] TROW_AUX0/1/2 match stock GFX row 79 (HTS=494/496 FreqMode=4 / AUX2=408)
        for aux_base in (0x041912E0, 0x04191508, 0x04191730):
            self.assertEqual(read(aux_base + 113 * 4), read(aux_base + 79 * 4))
        self.assertEqual(read(OG_SEC5_TERMINATOR, "<2I"), (0, 0))
        self.assertEqual(read(OG_SEC6_TERMINATOR, "<2I"), (0, 0))
        self.assertEqual(read(0x03318710), (enc_bl(0x03318710, 0x016F5928),))  # BL dpc_stub @ 0x016F5928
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
        # Pair 52/53 belong to a separate stock mode and MUST remain untouched.
        for row in (52, 53):
            self.assertEqual(read(0x03869608 + row * 8, "<II"), gfx.unpack("<II", 0x03869608 + row * 8))
        for row in range(132, 138):
            self.assertEqual(read(0x01C7E638 + row * 64 + 16, "<II"), (3840, 2880))

        # 4-framerate Open Gate verification (23.98P / 24.00P / 25.00P / 29.97P):
        # 1. UI menu FPS rule matrix (`0x01709CF0`, Row 5 matches Row 6 = 16:9).
        self.assertEqual(
            read(0x01709CF0 + 5 * 36, "<9I"),
            (0x7FFFFFFE, 13, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 2, 3),
        )

        # 2. CCD-pair routing (`0x0340A44C`): 25.00P (0x15ee5) -> 0x15ee3 (Pair 54 -> CCD 348),
        #    29.97P (0x15ee6) -> 0x15ee4 (Pair 55 -> CCD 348); Pair 52/53 and 16:9 untouched.
        for row_idx, want_ek in (
            (74064, 0x15EE3), (74066, 0x15EE4), (74068, 0x15EE3), (74070, 0x15EE4),
            (74088, 0x15EE3), (74090, 0x15EE4),
            (72584, 0x15EC5), (72586, 0x15EC6), (72588, 0x15EC7), (72590, 0x15EC8),
            (73784, 0x15EDD), (73786, 0x15EDE),
        ):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            cpu.reg_write(UC_ARM64_REG_X0, row_idx)
            cpu.reg_write(UC_ARM64_REG_X1, 0)
            run(0x0340A44C, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF, want_ek, f"0x0340A44C row {row_idx}")

        # 3. Dual-HTS 0.000 ppm sensor timing (`0x034B243C`) + max FPS ceiling (`0x034C30E8`).
        aux1_key, = read(0x04191508 + 79 * 4)
        cpu.mem_write(eeprom_va + aux1_key, bytes([2]))
        cpu.mem_write(eeprom_va + 0x179F0, bytes([0]))
        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
        cpu.reg_write(UC_ARM64_REG_X30, ret)
        cpu.reg_write(UC_ARM64_REG_X0, 348)
        run(0x034C30E8, ret)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 29970)
        for fps100, num, den, want_vts, want_v1, want_blank, want_ticks in (
            (2397, 1001, 24000, 6078, 5844, 2589, 3_003_000),
            (2400, 1000, 24000, 6072, 5856, 2583, 3_000_000),
            (2500, 1000, 25000, 5828, 5344, 2339, 2_880_000),
            (2997, 1001, 30000, 4862, 4576, 1373, 2_402_400),
        ):
            arg_va = out_va + 0x400
            cpu.mem_write(arg_va, struct.pack("<IHHIII", fps100, 1, 0, 2, num, den))
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            cpu.reg_write(UC_ARM64_REG_X0, 348)
            cpu.reg_write(UC_ARM64_REG_X1, arg_va)
            run(0x034B243C, ret, count=50000)
            x0, x1 = cpu.reg_read(UC_ARM64_REG_X0), cpu.reg_read(UC_ARM64_REG_X1)
            vts, blank, v1 = x0 & 0xFFFFFFFF, x0 >> 32, x1 & 0xFFFFFFFF
            v2 = vts - v1
            self.assertEqual((vts, v1, blank), (want_vts, want_v1, want_blank))
            self.assertEqual(vts % 2, 0)
            self.assertEqual(vts - blank, 3489)
            self.assertEqual(v1 * 494 + v2 * 496, want_ticks)

        # 4. ProRes & H.265 codec format lookup (`0x015E5EC0`) across all 4 framerates.
        for aspect in (1, 2):
            for fps, want_rows in (
                (1, (359, 360, 361) if aspect == 1 else (371, 372, 373)),
                (2, (356, 357, 358) if aspect == 1 else (368, 369, 370)),
                (3, (365, 366, 367)),
                (4, (362, 363, 364)),
            ):
                for tier, want_row in zip((1, 0, 2), want_rows):
                    cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                    cpu.reg_write(UC_ARM64_REG_X30, ret)
                    for r, v in zip(
                        (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                         UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X6),
                        (2, tier, aspect, 15, fps, fps, 21),
                    ):
                        cpu.reg_write(r, v)
                    run(0x015E5EC0 + shift, ret, count=50000)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_row, (aspect, fps, tier))
            for fps in (1, 2, 3, 4):
                for br_tier in (7, 5, 4, 3, 2):
                    cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                    cpu.reg_write(UC_ARM64_REG_X30, ret)
                    for r, v in zip(
                        (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                         UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X6),
                        (0, 4, aspect, 15, fps, 255, br_tier),
                    ):
                        cpu.reg_write(r, v)
                    run(0x015E5EC0 + shift, ret, count=50000)
                    row_idx = cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                    self.assertTrue(140 <= row_idx <= 159, (aspect, fps, br_tier, row_idx))

        # 5. HDMI output mode selectors (Sec4 `0x014066DC` & Sec5 `0x02F370F4`) at 25P & 29.97P.
        write(0x0297C6E4, 0)
        for fps, aspect, want_w5, want_w4 in (
            (3, 1, 0xEA, 0xF2), (3, 2, 0xEA, 0xF2), (3, 3, 0xE3, 0xE3),
            (4, 1, 0xEB, 0xF3), (4, 2, 0xEB, 0xF3), (4, 3, 0xE3, 0xE3),
        ):
            write(0x0297C690, fps)
            write(0x0297C144, aspect)
            run(0x014066DC, 0x014069C8)
            self.assertEqual(
                (cpu.reg_read(UC_ARM64_REG_X5) & 0xFFFFFFFF, cpu.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF),
                (want_w5, want_w4),
                ("sec4_hdmi", fps, aspect),
            )
            cpu.reg_write(UC_ARM64_REG_X19, fps)
            want_end = 0x02F36FF4 if aspect <= 2 else 0x02F36CA8
            run(0x02F370F4, want_end)
            if aspect <= 2:
                self.assertEqual(
                    (cpu.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF, cpu.reg_read(UC_ARM64_REG_X5) & 0xFFFFFFFF),
                    (want_w5, want_w4),
                    ("sec5_hdmi", fps, aspect),
                )
            else:
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF, 0xE3)

        # 6. S1/AF-ON FOV Crop Fix (`0x03302C24` / `s_fov`) for all 4 Open Gate framerates + misses
        #    (explicitly confirming stock 35mm 4.8K 16:9 `aspect=2` is NOT hijacked at any framerate).
        for ccd, mode, slot, aspect, fps, w19, want_hit in (
            (348, 0, 0, 0, 0, 0x13, True),
            (413, 0x2D, 15, 1, 1, 0x13, True),
            (413, 0x2D, 15, 1, 2, 0x13, True),
            (413, 0x2D, 15, 1, 3, 0x13, True),
            (413, 0x2D, 15, 1, 4, 0x13, True),
            (413, 0x2D, 15, 2, 1, 0x13, False),
            (413, 0x2D, 15, 2, 2, 0x13, False),
            (413, 0x2D, 15, 2, 3, 0x13, False),
            (413, 0x2D, 15, 2, 4, 0x13, False),
            (356, 0x2D, 15, 2, 3, 0x13, False),
            (355, 0x2D, 15, 2, 4, 0x13, False),
            (413, 0x2D, 15, 1, 0, 0x13, False),
            (413, 0x2D, 15, 1, 5, 0x13, False),
            (413, 0x2D, 15, 1, 6, 0x13, False),
            (413, 0x2D, 16, 1, 3, 0x13, False),
            (413, 0x00, 15, 1, 3, 0x13, False),
            (348, 0x2D, 15, 1, 3, 0x12, False),
        ):
            write(0x05873938, ccd)
            write(0x0297C028, mode)
            write(0x0297C13C, slot)
            write(0x0297C144, aspect)
            write(0x0297C690, fps)
            cpu.reg_write(UC_ARM64_REG_X19, w19)
            run(0x03302C24, 0x03302C34 if want_hit else 0x03302C28)

        # 7. Compact PDAF stubs s3..s9 (hit for CCD 348, exact passthrough for CCD 311).
        et_5190_va, et_5330_va = 0x016F5998, 0x016F59A8
        ctx_va = out_va + 0x500
        for site, end_pc, ccd_reg, ccd_mem_off, dst_reg, zero_reg, ptr_reg, want_va in (
            (0x0350DC98, 0x0350DC9C, UC_ARM64_REG_X21, None, UC_ARM64_REG_X2, UC_ARM64_REG_X0, UC_ARM64_REG_X1, et_5330_va),
            (0x03511870, 0x03511874, UC_ARM64_REG_X25, None, UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X1, et_5330_va),
            (0x03511940, 0x03511944, UC_ARM64_REG_X25, None, UC_ARM64_REG_X3, UC_ARM64_REG_X0, UC_ARM64_REG_X2, et_5190_va),
            (0x0351244C, 0x03512450, UC_ARM64_REG_X21, 0x40, UC_ARM64_REG_X2, UC_ARM64_REG_X0, UC_ARM64_REG_X1, et_5190_va),
            (0x03512484, 0x03512488, UC_ARM64_REG_X21, 0x40, UC_ARM64_REG_X2, UC_ARM64_REG_X0, UC_ARM64_REG_X1, et_5330_va),
            (0x03514930, 0x03514934, UC_ARM64_REG_X21, 0x40, UC_ARM64_REG_X2, UC_ARM64_REG_X1, UC_ARM64_REG_X0, et_5330_va),
            (0x0352A8E0, 0x0352A8E4, UC_ARM64_REG_X28, 0x14, UC_ARM64_REG_X2, UC_ARM64_REG_X0, UC_ARM64_REG_X1, et_5190_va),
        ):
            for ccd in (348, 311):
                if ccd_mem_off is None:
                    cpu.reg_write(ccd_reg, ccd)
                else:
                    cpu.reg_write(ccd_reg, ctx_va)
                    write(ctx_va + ccd_mem_off, ccd)
                cpu.reg_write(zero_reg, 0x1000)
                cpu.reg_write(ptr_reg, 0x2000)
                run(site, end_pc)
                if ccd == 348:
                    self.assertEqual(cpu.reg_read(dst_reg), want_va, (hex(site), ccd))
                    self.assertEqual(cpu.reg_read(zero_reg), 0, (hex(site), ccd))
                else:
                    self.assertEqual(cpu.reg_read(dst_reg), 0x3000, (hex(site), ccd))

        # 8. E3 hardware-freeze fixes:
        #    (a) RECCONT `0x0316A96C` (`0x0316B31C`): aspect=1 at 23.98/24/25/29.97P -> 0x1B/0x1E/0x21/0x24 (no 0x7F deadlock)
        for aspect in (1, 2):
            for fps, want_prio in ((1, 0x1B), (2, 0x1E), (3, 0x21), (4, 0x24)):
                cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                cpu.reg_write(UC_ARM64_REG_X1, aspect)
                cpu.reg_write(UC_ARM64_REG_X21, fps)
                run(0x0316B318, 0x0316A998)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_prio, (aspect, fps))
        #    (b) Sec5 ProRes lookup `0x02D626EC`: aspect=1 at 23.98/24P keep 359..361/356..358; 25/29.97P reach 0x02D62740
        for fps, prof, want_end, want_idx in (
            (1, 0, 0x02D619A4, 0x168), (1, 1, 0x02D619A4, 0x167), (1, 2, 0x02D619A4, 0x169),
            (2, 0, 0x02D619A4, 0x165), (2, 1, 0x02D619A4, 0x164), (2, 2, 0x02D619A4, 0x166),
            (3, 0, 0x02D62740, None), (4, 0, 0x02D62740, None),
        ):
            cpu.reg_write(UC_ARM64_REG_X21, fps)
            cpu.reg_write(UC_ARM64_REG_X24, prof)
            run(0x02D626DC, want_end)
            if want_idx is not None:
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_idx, (fps, prof))
        #    (c) Dynamic CCD 348 fps_tier (`0x03337A10`, `0x03337A44`, `0x03337AE4`) + non-348 stock preservation
        for ui_fps, want_num, want_den, want_tier in (
            (1, 24, 2400, 5), (2, 24, 2400, 5), (3, 25, 2500, 6), (4, 30, 3000, 8), (0, 24, 2400, 5),
        ):
            write(0x0297C690, ui_fps)
            for fn, want in ((0x03337A10, want_num), (0x03337A44, want_den), (0x03337AE4, want_tier)):
                cpu.reg_write(UC_ARM64_REG_X0, 0xDEADBEEF00000000 | 348)
                cpu.reg_write(UC_ARM64_REG_X3, 0xCAFEBABE)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                run(fn, ret)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want, (ui_fps, hex(fn)))
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X3), 0xCAFEBABE)
        # Stock CCDs 345 (30fps), 346 (25fps), 347 (24fps) must remain 100% untouched regardless of UI FPS
        write(0x0297C690, 4)
        for ccd, want_num, want_den, want_tier in ((345, 30, 3000, 8), (346, 25, 2500, 6), (347, 24, 2400, 5)):
            for fn, want in ((0x03337A10, want_num), (0x03337A44, want_den), (0x03337AE4, want_tier)):
                cpu.reg_write(UC_ARM64_REG_X0, 0x123400000000 | ccd)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                run(fn, ret)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want, (ccd, hex(fn)))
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


class TestRawRing(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("unicorn"), "requires Unicorn")
    def test_raw_a_ring_wrap_without_firmware(self):
        """Run the linked pump and write callbacks over two non-contiguous AAV slots."""
        import zlib
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
        from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                         UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X30)
        from src.raw_a.builder import CAVE_SIZE_RA_ONLY, RA10_META_BYTES, make_raw_a_v10_c
        from src.raw_a.compiler import compile_and_link_c

        for version, prof in RAW_FW_PROFILES.items():
            calls = prof["external_calls"]
            linked = compile_and_link_c(make_raw_a_v10_c(fw_ver_num=prof["fw_ver_num"]),
                                        extern_syms=calls, cave_va=RAW_CAVE_BASE, cave_cap=CAVE_SIZE_RA_ONLY)
            cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            cpu.mem_map(0x01000000, 0x06000000)
            cpu.mem_write(RAW_CAVE_BASE, linked["bytes"])
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            base = RAW_BSS_BASE
            slots = (0x100000000, 0x180000000)
            record = 4096
            cpu.mem_write(base, struct.pack("<I", RA5A_MAGIC))
            cpu.mem_write(base + 0x20, struct.pack("<I", 1))  # writing
            cpu.mem_write(base + 0x60, struct.pack("<3I", record - 128, record, 6))  # records per slot
            cpu.mem_write(base + 0x78, struct.pack("<I", 12))  # ring capacity
            cpu.mem_write(base + 0x88, struct.pack("<2Q", *slots))
            cpu.mem_write(base + 0x160, struct.pack("<I", 11))  # ring head
            cpu.mem_write(base + 0x178, struct.pack("<I", 9))  # tail: two pending records
            cpu.mem_write(base + 0x168, struct.pack("<I", 6))  # six more in the ISR queue
            for i in range(6):
                cpu.mem_write(base + 0x198 + i * 16, struct.pack("<QII", 0x200000000, i + 1, 100 + i))

            writes, copies, tails = [], [], []

            def stub(uc, addr, _size, _data):
                if addr not in calls.values():
                    return
                dst, src = uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_X1)
                if addr == calls["fw_dmac_copy_sync"]:
                    if src == base + RA10_META_BYTES:
                        tails.append(bytes(uc.mem_read(src, 128)))
                    else:
                        copies.append(dst)
                elif addr == calls["fw_fs_write_nondcf"]:
                    writes.append((dst, src))
                uc.reg_write(UC_ARM64_REG_X0, int(addr == calls["fw_dmac_copy_sync"]))
                uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

            cpu.hook_add(UC_HOOK_CODE, stub)

            def invoke(name, written=0):
                stop = 0x02000000
                cpu.reg_write(UC_ARM64_REG_X30, stop)
                cpu.reg_write(UC_ARM64_REG_X1, written)
                cpu.reg_write(UC_ARM64_REG_X2, 0)  # callback error
                cpu.emu_start(linked["symbols"][name], stop, count=100000)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), stop, version)

            invoke("ra10_hook_recmvf_dmac_copy")
            self.assertEqual(copies, [slots[1] + 5 * record] + [slots[0] + i * record for i in range(5)])
            self.assertEqual(len(tails), 6)
            for seq, tail in enumerate(tails, 1):
                self.assertEqual(struct.unpack_from("<I", tail, 68)[0], seq)
                for off in (0, 64):
                    self.assertEqual(zlib.crc32(tail[off:off + 60]), struct.unpack_from("<I", tail, off + 60)[0])
            for index, (addr, count) in enumerate(((slots[1] + 3 * record, 3), (slots[0], 4),
                                                   (slots[0] + 4 * record, 1))):
                self.assertEqual(len(writes), index + 1)
                self.assertEqual(writes[index], (addr, count * record))
                invoke("ra10_fs_write_cb", count * record)
            self.assertEqual(len(writes), 3)
            self.assertEqual(struct.unpack("<II", cpu.mem_read(base + 0x178, 8)), (17, 0))

            # Restart idle to exercise lazy-open alignment before the packing guard.
            # Both stride matches must prefer the second triple; range is [-1 MiB, 1 MiB).
            limit = 1 << 20
            for delta, expected in [(-limit - 1, 0), (-limit, -limit), (limit - 1, limit - 1), (limit, 0)]:
                with self.subTest(version=version, delta=delta):
                    cpu.mem_write(base, bytes(RA10_META_BYTES))
                    cpu.mem_write(base, struct.pack("<I", RA5A_MAGIC))
                    cpu.mem_write(base + 0x58, struct.pack("<I", 6144))
                    cpu.mem_write(base + 0xc8, struct.pack("<10Q", *([slots[0]] * 10)))
                    cpu.mem_write(base + 0x52c, struct.pack("<QI", slots[0] + 64, 6144))
                    cpu.mem_write(base + 0x538, struct.pack("<QI", slots[0] + delta, 6144))
                    invoke("ra10_hook_recmvf_dmac_copy")
                    self.assertEqual(struct.unpack("<10Q", cpu.mem_read(base + 0xc8, 80)),
                                     (slots[0] + expected,) * 10)


@unittest.skipUnless(os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
                     "Set GFX_FIRMWARE_DIR and install Unicorn for offline replay")
class TestFourFpsCoupledModules(unittest.TestCase):
    """Dual-version Unicorn verification for HDMI 4:3, 180-deg shutter, RAW-A 29.97P guard, and 63x2 coexistence."""

    def test_hdmi_shutter_raw_a_and_all_subsets(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1,
            UC_ARM64_REG_X3, UC_ARM64_REG_X19, UC_ARM64_REG_X22, UC_ARM64_REG_X30,
        )

        folder = Path(os.environ["GFX_FIRMWARE_DIR"])
        et = load_firmware_image("eterna55", firmware_dir=folder)
        ret_va = 0x02701000

        for version in ("2.50", "2.51"):
            if version == "2.51" and not (folder / "GFX100II_v2.51_GXUP0006.DAT").is_file():
                continue
            gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=folder)

            # 1. HDMI 4:3 (both standalone leaf & compact 6-in-1 Section-5 runtime) across all 4 OG framerates
            leaf_blob, leaf_branch, _, _ = assemble_hdmi_leaf(gfx, cave_addr=HDMI_LEAF_BASE, next_target=None)
            rt_va = RAW_CAVE_BASE + 3744
            rt_blob, _, rt_branch = assemble_hdmi_sec5_runtime(gfx, rt_va)
            for variant, base_va, blob, branch_word in (
                ("leaf", HDMI_LEAF_BASE, leaf_blob, leaf_branch),
                ("sec5_runtime", rt_va, rt_blob, rt_branch),
            ):
                cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                cpu.mem_map(0x01000000, 0x06000000)
                cpu.mem_write(base_va, blob)
                cpu.mem_write(HDMI_SITE, struct.pack("<I", branch_word))
                sp = 0x02800000
                for fps in (0, 1, 2, 3, 4, 5, 6):
                    for mode, slot, aspect, raw_out, ch, timing, res_type in (
                        (0x2D, 15, 1, 0, 2, 0, 0),
                        (0x2D, 15, 1, 0, 2, 0, 1),
                        (0x2D, 15, 2, 0, 2, 0, 0),
                        (0x2D, 15, 1, 1, 2, 0, 0),
                    ):
                        cpu.mem_write(0x0297C028, struct.pack("<I", mode))
                        cpu.mem_write(0x0297C13C, struct.pack("<I", slot))
                        cpu.mem_write(0x0297C144, struct.pack("<I", aspect))
                        cpu.mem_write(0x0297C690, struct.pack("<I", fps))
                        cpu.mem_write(0x0297C6E4, struct.pack("<I", raw_out))
                        cpu.mem_write(sp + 0x6C, struct.pack("<I", ch))
                        cpu.mem_write(sp + 0x8C, struct.pack("<I", res_type))
                        cpu.mem_write(sp + 0x90, struct.pack("<I", timing))
                        cpu.reg_write(UC_ARM64_REG_SP, sp)
                        cpu.reg_write(UC_ARM64_REG_X1, 0x11110000)
                        cpu.reg_write(UC_ARM64_REG_X19, 7)
                        cpu.emu_start(HDMI_SITE, HDMI_SITE + 4, count=500)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), HDMI_SITE + 4)
                        expect_hit = (mode == 0x2D and slot == 15 and aspect == 1 and raw_out == 0 and 1 <= fps <= 4)
                        x1 = cpu.reg_read(UC_ARM64_REG_X1)
                        w19 = cpu.reg_read(UC_ARM64_REG_X19) & 0xFFFFFFFF
                        if expect_hit:
                            self.assertEqual(w19, res_type, (version, variant, fps, res_type))
                            win = struct.unpack("<4I", cpu.mem_read(x1 + w19 * 36, 16))
                            want_win = (240, 0, 1440, 1080) if res_type == 0 else (480, 0, 2880, 2160)
                            self.assertEqual(win, want_win, (version, variant, fps, res_type))
                        else:
                            self.assertEqual((x1, w19), (0x11110000, 7), (version, variant, fps, aspect, raw_out))

            # 2. 180-deg shutter follow (`follow.S` filter/select/stamp & manual dial handoff)
            sh_words, _ = build_shutter_180(gfx, version=version)
            scpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            scpu.mem_map(0x01000000, 0x06000000)
            for addr, blob in gfx.regions:
                if addr < 0x02000000:
                    scpu.mem_write(addr, blob)
            for w in sh_words:
                scpu.mem_write(w["address"], struct.pack("<I", w["new"]))
            scpu.mem_write(0x0297C02C, struct.pack("<I", 2))   # Movie S mode
            scpu.mem_write(0x02A16180, struct.pack("<I", 1))   # eHsMovieMode OFF
            scpu.mem_write(0x0297C910, struct.pack("<I", 0))   # HF flickerless OFF
            scpu.mem_write(0x02A16088, struct.pack("<I", 0))   # not temporary copy
            scpu.mem_write(SHUTTER_STATE_VA, struct.pack("<I", 0))
            for prev_fps, new_fps, want_speed in ((2, 3, 44), (3, 4, 45), (4, 1, 43), (1, 2, 43)):
                scpu.mem_write(0x0297C690, struct.pack("<I", new_fps))
                scpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                scpu.reg_write(UC_ARM64_REG_X19, 0x0297C000)
                scpu.reg_write(UC_ARM64_REG_X22, prev_fps - 1)
                scpu.reg_write(UC_ARM64_REG_X0, 35)   # unrelated previous shutter
                scpu.reg_write(UC_ARM64_REG_X3, 2 | (new_fps << 8) | (35 << 16))
                scpu.emu_start(0x016EBC84, 0x0141A298, count=200)
                self.assertEqual(scpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_speed, (version, prev_fps, new_fps))
                state_bytes = bytes(scpu.mem_read(SHUTTER_STATE_VA, 4))
                self.assertEqual(state_bytes, bytes((2, new_fps, 35, want_speed)))
            # Manual dial turn to 1/125 (50) clears auto target and preserves manual speed on re-entry
            scpu.reg_write(UC_ARM64_REG_X1, 50)
            scpu.emu_start(0x01422A58, 0x01422A84, count=200)
            state_bytes = bytes(scpu.mem_read(SHUTTER_STATE_VA, 4))
            self.assertEqual((state_bytes[2], state_bytes[3]), (50, 0))
            scpu.mem_write(0x0297C690, struct.pack("<I", 4))
            scpu.reg_write(UC_ARM64_REG_X19, 0x0297C000)
            scpu.reg_write(UC_ARM64_REG_X22, 3)  # same fps (4 - 1 = 3): no transition
            scpu.reg_write(UC_ARM64_REG_X0, 50)
            scpu.emu_start(0x016EBC84, 0x0141A298, count=200)
            self.assertEqual(scpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 50)

            # 3. RAW-A Open Gate 25P allow vs fail-closed 29.97P bandwidth guard (including NULL/stale movie_ctx)
            compiled_raw = compile_raw_a_recorder(gfx, version=version)
            raw_syms = compiled_raw["linked"]["symbols"]
            ext_calls = RAW_FW_PROFILES[version]["external_calls"]
            for label, ccd_id, fbytes, mctx_va, mc_fps, ui_fps, want_state, want_skip, want_opened in (
                ("OG_23.98P", 348, 17_635_968, 0x08000000, 1, 1, 1, 0, True),
                ("OG_24.00P", 348, 17_635_968, 0x08000000, 2, 2, 1, 0, True),
                ("OG_25.00P", 348, 17_635_968, 0x08000000, 3, 3, 1, 0, True),
                ("OG_25.00P_null_mctx_ui_ok", 348, 17_635_968, 0, 0, 3, 1, 0, True),
                ("OG_29.97P_guarded", 348, 17_635_968, 0x08000000, 4, 4, 2, 1, False),
                ("OG_29.97P_null_mctx_guarded", 348, 17_635_968, 0, 0, 4, 2, 1, False),
                ("OG_29.97P_stale_mctx_guarded", 348, 17_635_968, 0x08000000, 3, 4, 2, 1, False),
                ("OG_unknown_fps_fail_closed", 348, 17_635_968, 0, 0, 0, 2, 1, False),
                ("4K_29.97P_allowed", 311, 13_390_336, 0x08000000, 4, 4, 1, 0, True),
                ("4K_29.97P_null_mctx_allowed", 311, 13_390_336, 0, 0, 4, 1, 0, True),
            ):
                rcpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                rcpu.mem_map(0x01000000, 0x06000000)
                rcpu.mem_map(0x40000000, 0x00100000)
                rcpu.mem_map(0x08000000, 0x00020000)
                rcpu.mem_write(RAW_CAVE_BASE, compiled_raw["linked"]["bytes"])
                rcpu.mem_write(RAW_BSS_BASE + 0x00, struct.pack("<I", RA5A_MAGIC))
                rcpu.mem_write(RAW_BSS_BASE + 0x30, struct.pack("<I", ccd_id))
                rcpu.mem_write(RAW_BSS_BASE + 0x34, struct.pack("<I", 1))
                rcpu.mem_write(RAW_BSS_BASE + 0x5C, struct.pack("<I", fbytes))
                pool_ptr = 0x03800000
                ent_va = VA_RECMR_POOL_TBL + (10 * 26 + 0x0F) * 32
                rcpu.mem_write(VA_RECMR_PROFILE, struct.pack("<I", 10))
                rcpu.mem_write(VA_CCD_ID, struct.pack("<I", ccd_id))
                rcpu.mem_write(ent_va, struct.pack("<IIQ", 7, 0, pool_ptr))
                rcpu.mem_write(pool_ptr + 24, struct.pack("<I", 225 * 1024 * 1024))
                for si in range(7):
                    rcpu.mem_write(pool_ptr + si * 48 + 8, struct.pack("<Q", 0x1_0000_0000 + si * 0x10000000))
                aav_hdr = 0x40010000
                rcpu.mem_write(VA_RECMR_RING_PTRS + 0x0F * 8, struct.pack("<Q", aav_hdr))
                rcpu.mem_write(aav_hdr, struct.pack("<4I", 0, 0, 0, 7))
                rcpu.mem_write(VA_MOVIE_CTX_PTR, struct.pack("<Q", mctx_va))
                if mctx_va:
                    rcpu.mem_write(mctx_va + 0x3FA0, struct.pack("<I", mc_fps))
                rcpu.mem_write(VA_UI_MOVIE_FPS, struct.pack("<I", ui_fps))

                opened_paths = []
                def raw_stub(uc_cpu, addr, _sz, _u):
                    if addr == ext_calls["fw_recmvf_dmac_copy"]:
                        uc_cpu.reg_write(UC_ARM64_REG_PC, uc_cpu.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_tick_ms"]:
                        uc_cpu.reg_write(UC_ARM64_REG_X0, 1000)
                        uc_cpu.reg_write(UC_ARM64_REG_PC, uc_cpu.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_fs_open_nondcf"]:
                        mode_arg = uc_cpu.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                        out_fd_ptr = uc_cpu.reg_read(UC_ARM64_REG_X3)
                        if mode_arg == 0:
                            uc_cpu.reg_write(UC_ARM64_REG_X0, 1)
                        else:
                            opened_paths.append(bytes(uc_cpu.mem_read(uc_cpu.reg_read(UC_ARM64_REG_X0), 13)).decode("ascii", "replace"))
                            uc_cpu.mem_write(out_fd_ptr, struct.pack("<I", 42))
                            uc_cpu.reg_write(UC_ARM64_REG_X0, 0)
                        uc_cpu.reg_write(UC_ARM64_REG_PC, uc_cpu.reg_read(UC_ARM64_REG_X30))
                rcpu.hook_add(UC_HOOK_CODE, raw_stub)
                rcpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                rcpu.reg_write(UC_ARM64_REG_X30, ret_va)
                rcpu.reg_write(UC_ARM64_REG_X0, 0)
                rcpu.emu_start(raw_syms["ra10_hook_recmvf_dmac_copy"], ret_va, count=20000)
                stream_state, skip_reason = struct.unpack("<2I", rcpu.mem_read(RAW_BSS_BASE + 0x20, 8))
                self.assertEqual((stream_state, skip_reason, bool(opened_paths)), (want_state, want_skip, want_opened), (version, label))

            # 4. All 63 non-empty classic 6-in-1 subsets + v0.4.0 Plan B / RF Crop / UI Turbo
            # combinations compose with zero address/terminator conflict
            for mask in range(1, 1 << len(FULL_6IN1_IDS)):
                feats = [m for i, m in enumerate(FULL_6IN1_IDS) if mask & (1 << i)]
                res = compose_custom_manifest(gfx, et, version, feats, cached_raw=compiled_raw)
                self.assertEqual(len(res["words"]), len({w["address"] for w in res["words"]}), (version, feats))

            for feats in (
                ["ui-turbo"],
                [*FULL_6IN1_IDS, "ui-turbo"],
                list(PLAN_B_IDS),
                [*PLAN_B_IDS, "rf-crop"],
                [*PLAN_B_IDS, "ui-turbo"],
                list(ALL_9IN1_IDS),
            ):
                res = compose_custom_manifest(gfx, et, version, feats, cached_raw=compiled_raw)
                self.assertEqual(len(res["words"]), len({w["address"] for w in res["words"]}), (version, feats))

            with self.assertRaises(ValueError):
                compose_custom_manifest(gfx, et, version, ["rf-crop"], cached_raw=compiled_raw)
