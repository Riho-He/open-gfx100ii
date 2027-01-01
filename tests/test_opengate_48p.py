"""Offline unit & full Unicorn ARM64 replay verification for 5-framerate Open Gate 48P (48.00P & 47.95P)."""

from __future__ import annotations

import importlib.util
import os
import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from src.aarch64 import (
    disasm_one,
    enc_add_w_imm,
    enc_add_x_imm,
    enc_br,
    enc_cbnz_w,
    enc_cbz_w,
    enc_csel_w,
    enc_ldr_x_uimm,
    enc_movk_w_lsl16,
    enc_subs_w_imm,
)
from src.firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES, load_firmware_image
from src.opengate_24p import (
    AF_REGION_TABLE,
    CCD_FPS_DEN_FN,
    CCD_FPS_NUM_FN,
    CCD_FPS_TIER_FN,
    PROF_AUX_U32,
    PROF_AUX_U8,
    PROF_T1A,
    PROF_T1B,
    PROF_T2,
    PROF_T3,
    RATE_BANK_0,
    RATE_BANK_1,
    SPI_BANKS_BASE,
    TARGET_PROF,
    TARGET_SPI_BANK,
    TROW_AUX0,
    TROW_AUX1,
    TROW_AUX2,
    read_eterna_rows,
)
from src.opengate_48p import (
    AUDIO_4795_MASK_SITE,
    CCD_TIMING_ROWS,
    CODEC_TABLE,
    H265_CODEC_TABLE,
    HEVC_FPS_INT_FN,
    MASTER_AUDIO_RATE_FN,
    MASTER_FPS_DEN_FN,
    MASTER_FPS_INT_FN,
    MASTER_FPS_NUM1_FN,
    MASTER_FPS_NUM2_FN,
    MASTER_FPS_X100_FN,
    TARGET_CCD_48P,
    TARGET_PROF_48P,
    TARGET_SPI_BANK_48P,
    TARGET_TROW_48P,
    TG_FPS_FN,
    build_opengate_48p,
    read_eterna_48p_rows,
)


class TestOpenGate48pGuards(unittest.TestCase):
    def test_reject_spi_index_past_last_mode_before_writing(self):
        gfx = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.50"], Path("unused"), [])
        et = FirmwareImage(SUPPORTED_FIRMWARES["eterna55-1.20"], Path("unused"), [])
        for bank in (-1, 46, 47):
            with patch("src.opengate_48p.TARGET_SPI_BANK_48P", bank):
                with self.assertRaisesRegex(ValueError, "SPI bank"):
                    build_opengate_48p(gfx, et)

    def test_incompatible_experimental_options_fail_before_loading(self):
        import build as cli

        parser = cli.build_arg_parser()
        for cli_args in (
            ["--target", "opengate-48p", "--cinema-matrix"],
            ["--target", "opengate-48p", "--cinema-sharpness", "half"],
            ["--target", "opengate-48p", "--features", "raw-a"],
            ["--target", "all", "--flog2c-cinema"],
            ["--target", "full", "--og48-fps", "48.00"],
        ):
            with self.subTest(args=cli_args), patch.object(cli, "load_firmware_image") as loader:
                with self.assertRaises(ValueError):
                    cli.run_build(parser.parse_args(cli_args))
                loader.assert_not_called()

    def test_aarch64_extra_encoders_roundtrip(self):
        self.assertEqual(disasm_one(0x1000, enc_add_x_imm(1, 1, 0xFE0)), "add x1, x1, #0xfe0")
        self.assertEqual(disasm_one(0x1000, enc_add_w_imm(0, 0, 0x19E)), "add w0, w0, #0x19e")
        self.assertEqual(disasm_one(0x1000, enc_subs_w_imm(0, 0, 0x6A)), "subs w0, w0, #0x6a")
        self.assertEqual(disasm_one(0x1000, enc_movk_w_lsl16(3, 1)), "movk w3, #1, lsl #16")
        self.assertEqual(disasm_one(0x1000, enc_ldr_x_uimm(21, 31, 0x20)), "ldr x21, [sp, #0x20]")
        self.assertEqual(disasm_one(0x1000, enc_br(9)), "br x9")
        self.assertEqual(disasm_one(0x1000, enc_cbz_w(2, 0x1000, 0x1020)), "cbz w2, #0x1020")
        self.assertEqual(disasm_one(0x1000, enc_cbnz_w(9, 0x1000, 0x1024)), "cbnz w9, #0x1024")
        self.assertEqual(disasm_one(0x1000, enc_csel_w(0, 0, 31, 10)), "csel w0, w0, wzr, ge")

    def test_reject_wrong_eterna_model_or_tables(self):
        other = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.51"], Path("unused"), [])
        with self.assertRaisesRegex(ValueError, "Unsupported ETERNA"):
            read_eterna_48p_rows(other)
        for version in ("1.10", "1.20"):
            image = FirmwareImage(SUPPORTED_FIRMWARES[f"eterna55-{version}"], Path("unused"), [])
            with patch.object(image, "read", side_effect=lambda addr, n: bytes(n)):
                with self.assertRaisesRegex(ValueError, "48P table SHA-256 mismatch"):
                    read_eterna_48p_rows(image)

    def test_reject_invalid_fps_mode(self):
        gfx = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.50"], Path("unused"), [])
        et = FirmwareImage(SUPPORTED_FIRMWARES["eterna55-1.20"], Path("unused"), [])
        for bad in ("50.00", "60.00", "24.00", ""):
            with self.assertRaisesRegex(ValueError, "Unsupported Open Gate 48P fps_mode"):
                build_opengate_48p(gfx, et, version="2.50", fps_mode=bad)

    def test_cli_accepts_opengate_48p_without_mutating_stable_targets(self):
        import build as cli
        from contextlib import redirect_stderr
        from io import StringIO

        parser = cli.build_arg_parser()
        args_default = parser.parse_args(["--target", "opengate-48p"])
        self.assertEqual(args_default.target, "opengate-48p")
        self.assertIsNone(args_default.og48_fps)  # distinguish omitted from explicitly selected

        args_4795 = parser.parse_args(["--target", "opengate-48p", "--og48-fps", "47.95", "--fw-version", "2.51"])
        self.assertEqual(args_4795.og48_fps, "47.95")
        self.assertEqual(args_4795.fw_version, "2.51")

        self.assertNotIn("opengate-48p", cli.TARGETS)
        self.assertIn("opengate-48p", cli.EXPERIMENTAL_TARGETS)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--target", "opengate-48p", "--og48-fps", "60.00"])


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for offline replay",
)
class TestOpenGate48pUnicorn(unittest.TestCase):
    def test_available_versions_and_both_fps_modes(self):
        folder = Path(os.environ["GFX_FIRMWARE_DIR"])
        cache = Path(os.environ["GFX_CACHE_DIR"]) if os.getenv("GFX_CACHE_DIR") else None
        et = load_firmware_image("eterna55", firmware_dir=folder, cache_dir=cache)
        ref24 = read_eterna_rows(et)
        ref48 = read_eterna_48p_rows(et)

        tested = 0
        for version in ("2.50", "2.51"):
            try:
                gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=folder, cache_dir=cache)
            except FileNotFoundError:
                continue
            tested += 1
            for fps_mode in ("48.00", "47.95"):
                with self.subTest(version=version, fps_mode=fps_mode):
                    words, writes, meta = build_opengate_48p(gfx, et, version=version, fps_mode=fps_mode)
                    self.replay_48p(gfx, ref24, ref48, words, writes, meta, fps_mode)
        self.assertGreaterEqual(tested, 1, "No GFX100 II v2.50/v2.51 .DAT found in GFX_FIRMWARE_DIR")

    def replay_48p(self, gfx, ref24, ref48, words, writes, meta, fps_mode: str):
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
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
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X21,
            UC_ARM64_REG_X22,
            UC_ARM64_REG_X24,
            UC_ARM64_REG_X30,
        )

        is_4795 = fps_mode == "47.95"
        shift = 8 if gfx.spec.version == "2.51" else 0

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x01000000, 0x06000000)
        for addr, blob in gfx.regions:
            cpu.mem_write(addr, blob)

        def write(addr: int, n: int) -> None:
            cpu.mem_write(addr, struct.pack("<I", n))

        def read(addr: int, fmt: str = "<I"):
            return struct.unpack(fmt, cpu.mem_read(addr, struct.calcsize(fmt)))

        def run(start: int, end: int, count: int = 20000) -> None:
            cpu.emu_start(start, end, count=count)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), end, f"PC mismatch starting from {start:#x}")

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
                run(0x032FA884, ret, count=500000)
                results.append((cpu.reg_read(UC_ARM64_REG_X0), bytes(cpu.mem_read(out_va, 0xA0))))
            return modes, results

        def af_lookup(fn, ccd):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(fn, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
            return cpu.reg_read(UC_ARM64_REG_X0)

        def af_selectors():
            return [(af_lookup(0x03339828, c), af_lookup(0x0333A570, c)) for c in range(519)]

        stock_af = af_selectors()
        stock_modes, before = snapshot()
        shared = [i for i, m in enumerate(stock_modes) if m == 0x2A]
        self.assertEqual(shared, [235, 236, 237, 319, 320, 321, 322, 323, 324])

        # 1. Apply Section 4 RAM patch words and execute real Sec5 + Sec6 boot trampolines.
        for w in words:
            self.assertEqual(read(w["address"]), (w["old"],))
            write(w["address"], w["new"])

        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
        cpu.reg_write(UC_ARM64_REG_X19, 0x12345678)
        from unicorn import UC_HOOK_MEM_WRITE

        for hook, loader, overlay in (
            (0x015D71FC, 0x0158F288, gfx.regions[1]),
            (0x015D73AC, 0x0158F478, gfx.regions[2]),
        ):
            # Only replace decompression with RET. Feed both failure and success
            # statuses through the actual call sites. No overlay stores on error.
            write(loader + shift, 0xD65F03C0)
            start, image = overlay
            stores = []
            watch = cpu.hook_add(UC_HOOK_MEM_WRITE, lambda u, k, a, n, v, d: stores.append(a),
                                 begin=start, end=start + len(image) - 1)
            for rc in (0x2A, 0xFFFFFFFF, 0):
                cpu.reg_write(UC_ARM64_REG_X0, rc)
                run(hook + shift, hook + shift + 4, count=100000)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), rc)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), 0x12345678)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
                if rc:
                    self.assertEqual(stores, [])
            cpu.hook_del(watch)
            if overlay is gfx.regions[1]:
                dest = SPI_BANKS_BASE + TARGET_SPI_BANK_48P * 1640
                expected = [a for a, _, _ in writes] + list(range(dest, dest + 1640, 4))
                self.assertEqual(set(stores), set(expected))
                self.assertFalse(any(0x429A648 <= a < 0x429BDC8 for a in stores))
            else:
                self.assertEqual(stores, [0x068F6E6C, 0x069F60DC, 0x069F7118])

        # Replay the two stock startup passes, stopping at the first calibration call.
        # These 376 pairs are independent of the currently selected shooting mode.
        self.assertEqual(cpu.mem_read(0x429A648, 0x1780), gfx.read(0x429A648, 0x1780))
        cpu.mem_write(0x5AB17F8, b"\xA5" * 0xBC0)
        run(0x34AC4CC, 0x34AC794)
        self.assertEqual(cpu.mem_read(0x5AB17F8, 0xBC0), gfx.read(0x429A648, 0xBC0))
        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)

        # Drive the actual range check and 205-pair copy on each switch.
        # Terminate before the register overrides used for changed exposures.
        for ccd in (319, 348, 347, 348, 347, 356):
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x34C2268, ret)
            off = cpu.reg_read(UC_ARM64_REG_X0)
            self.assertLessEqual(off + 409, 0x4B45)
            src = gfx.read(SPI_BANKS_BASE + 4 * off, 1640)
            want = {348: ref24.spi, 347: ref48.spi}.get(ccd, src)
            cpu.mem_write(0x5AB23B8, b"\xA5" * 1640)
            cpu.reg_write(UC_ARM64_REG_X19, ccd)
            run(0x34B6CF8, 0x34B6D98)
            self.assertEqual(cpu.mem_read(0x5AB23B8, 1640), want, ccd)

        # Verify every explicit Sec5 write and both synthesized SPI banks.
        for addr, val, label in writes:
            self.assertEqual(read(addr), (val,), label)
        self.assertEqual(
            bytes(cpu.mem_read(SPI_BANKS_BASE + TARGET_SPI_BANK * 1640, 1640)),
            ref24.spi,
            "SPI[46] != ET_SPI[15]",
        )
        self.assertEqual(
            bytes(cpu.mem_read(SPI_BANKS_BASE + TARGET_SPI_BANK_48P * 1640, 1640)),
            ref48.spi,
            "48P mode != ET_SPI[16] after synthesis",
        )
        for prof, ref in ((TARGET_PROF, ref24), (TARGET_PROF_48P, ref48)):
            self.assertEqual(bytes(cpu.mem_read(PROF_T1A + prof * 0x20, 0x20)), ref.t1a)
            self.assertEqual(bytes(cpu.mem_read(PROF_T1B + prof * 0x20, 0x20)), ref.t1b)
            self.assertEqual(bytes(cpu.mem_read(PROF_T2 + prof * 0x28, 0x28)), ref.t2)
            self.assertEqual(bytes(cpu.mem_read(PROF_T3 + prof * 0x16, 0x16)), ref.t3)
            self.assertEqual(cpu.mem_read(PROF_AUX_U8 + prof, 1)[0], 15)
            self.assertEqual(read(PROF_AUX_U32 + prof * 4), (25 if prof == TARGET_PROF_48P else 14,))
        for aux_base in (TROW_AUX0, TROW_AUX1, TROW_AUX2):
            self.assertEqual(read(aux_base + 113 * 4), read(aux_base + 79 * 4))
            self.assertEqual(read(aux_base + TARGET_TROW_48P * 4), read(aux_base + 79 * 4))
        want_rb48 = ref48.rate_bank_4795 if is_4795 else ref48.rate_bank_4800
        self.assertEqual(read(RATE_BANK_0 + TARGET_TROW_48P * 32, "<8I"), want_rb48)
        self.assertEqual(read(RATE_BANK_1 + TARGET_TROW_48P * 32, "<8I"), want_rb48)
        self.assertEqual(
            read(CCD_TIMING_ROWS + TARGET_TROW_48P * 0x38, "<14I"),
            (TARGET_SPI_BANK_48P * 410, 2, 3, 3, 1048600, 3920, 16, 101922, 0, 0, 1, 514, 15, 1),
        )
        self.assertEqual(read(int(meta["sec5_terminator"], 16), "<2I"), (0, 0))
        self.assertEqual(read(int(meta["sec6_terminator"], 16), "<2I"), (0, 0))

        # Verify MOVIE_CCD_PAIRS[54]=(348,348), [55]=(347,347), [52/53] untouched
        self.assertEqual(read(0x03869608 + 54 * 8, "<II"), (348, 348))
        self.assertEqual(read(0x03869608 + 55 * 8, "<II"), (TARGET_CCD_48P, TARGET_CCD_48P))
        for row in (52, 53):
            self.assertEqual(read(0x03869608 + row * 8, "<II"), gfx.unpack("<II", 0x03869608 + row * 8))

        # Verify Section 6 playback patches
        self.assertEqual(read(0x068F6E6C), (0x52800000,))
        for addr in (0x069F60DC, 0x069F7118):
            self.assertEqual(read(addr, "<HH"), (3840, 2880))

        # 2. Verify ccd_has_pdaf (`0x034C2DBC`): CCD 348 -> 1 (PDAF ON), CCD 347 -> 0 (PDAF OFF)
        for ccd, want_pdaf in ((348, 1), (TARGET_CCD_48P, 0)):
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x034C2DBC, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), want_pdaf, f"ccd_has_pdaf({ccd})")

        # The phase flag alone cannot stop the AF task from reading a 485-row
        # profile. Exercise its independent selector and the actual dispatch.
        cpu.ctl_flush_tb()
        self.assertEqual(meta["af48p_selector"], 25)
        self.assertEqual(cpu.mem_read(AF_REGION_TABLE, 14 * 32), gfx.read(AF_REGION_TABLE, 14 * 32))
        self.assertEqual(stock_af[347:349], [(25, 0), (25, 0)])
        expected_af = stock_af.copy()
        expected_af[348] = (14, 0)
        self.assertEqual(af_selectors(), expected_af)
        for ccd in (347, 348, 347, 311, 347, 348):
            index = expected_af[ccd][0]
            self.assertEqual(af_lookup(0x03516710, ccd), read(0x041C50B0 + index * 4)[0])
            write(0x055C5A70, ccd)
            run(0x033CDB08, 0x033CDB34 if index == 25 else 0x033CDB24)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), 1)
            for fn, want in ((0x0333AB00, 48), (0x0333AB28, 94), (0x0333A7F0, 2)):
                self.assertEqual(af_lookup(fn, ccd), want)
        write(0x055C5A70, 0)

        # 3. Verify DPC (`0x032FA884`) & mode (`0x032EC2AC`) across all 519 CCDs: ONLY {347, 348} change
        modes, after = snapshot()
        self.assertEqual([i for i in range(519) if stock_modes[i] != modes[i]], [TARGET_CCD_48P, 348])
        self.assertEqual([i for i in range(519) if before[i] != after[i]], [TARGET_CCD_48P, 348])
        for ccd in (TARGET_CCD_48P, 348):
            self.assertEqual(modes[ccd], 0x2A)
            res, data = after[ccd]
            self.assertEqual(res, 0)
            self.assertEqual(struct.unpack_from("<QHHH", data, 0x38), (eeprom_va + 0x278C00, 4026, 0, 28))
            self.assertEqual(struct.unpack_from("<I", data, 0x58), (1,))

        # 4. Verify F03 GF dims (`0x0157DBB8+shift` & `0x0157DCFC+shift`): ONLY {347, 348} change
        cpu.mem_map(eeprom_va + 0x1060000, 0x1000)
        sp, dims = 0x02800000, out_va + 0x100
        table = 0x01B32C60
        original = gfx.read(table, 197 * 68)
        global_ccd, = read(0x05873938)

        def gf_size(ccd: int, row: int, nested: bool, key: int = 0, calibration: bool = False):
            cpu.mem_write(eeprom_va + 0x1060009, bytes([key]))
            write(0x05873938, 319 if ccd in (347, 348) else 348)
            write(sp + (0xE0 if nested else 0) + 0x9C, ccd)
            cpu.mem_write(sp + 0x88, struct.pack("<Q", 0x0162A090 + shift if calibration else 0x032F9D48))
            cpu.mem_write(dims, b"\xA5" * 8)
            for reg, val in zip((UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3),
                                (row, 0x2A, dims, dims + 4)):
                cpu.reg_write(reg, val)
            if calibration and not nested:
                cpu.reg_write(UC_ARM64_REG_X30, 0x01629E04 + shift)
                run(0x0157DBB8 + shift, 0x01629E04 + shift)
            else:
                site = 0x0157DCFC + shift if nested else 0x032F9CE0
                run(site, site + 4)
            width, pad1, height, pad2 = read(dims, "<4H")
            self.assertEqual((pad1, pad2), (0xA5A5, 0xA5A5))
            return width, height

        for nested in (False, True):
            old_dim = struct.unpack_from("<II", original, 84 * 68 + 60)
            changed = [c for c in range(519) if gf_size(c, 84, nested) != old_dim]
            self.assertEqual(changed, [TARGET_CCD_48P, 348])
            for ccd in (TARGET_CCD_48P, 348):
                self.assertEqual(gf_size(ccd, 84, nested), (11604, 8700))
                self.assertEqual(gf_size(ccd, 84, nested, key=1), old_dim)
                self.assertEqual(gf_size(ccd, 84, nested, calibration=True), old_dim)
        write(0x05873938, global_ccd)

        # 5. Verify F10 all 10 OB window getters for CCD 348 (+414), CCD 347 (-106), and stock CCDs
        getters = (0x3303F98, 0x3304038, 0x33040D8, 0x3304178, 0x3304218,
                   0x33042C4, 0x3304370, 0x330442C, 0x33044E8, 0x33045B0)
        context = out_va + 0x200
        for y in (125, 127):
            calibration = b"".join(struct.pack("<5H", 30, y + i, 384, 80, 0) for i in range(10))
            cpu.mem_write(eeprom_va + 0x30B58, calibration)
            for ccd in (*shared, TARGET_CCD_48P, 348):
                write(context, ccd)
                write(0x05873938, 319 if ccd in (TARGET_CCD_48P, 348) else 348)
                for kind, pc in enumerate(getters):
                    cpu.mem_write(out_va, bytes(16))
                    cpu.reg_write(UC_ARM64_REG_X0, context)
                    cpu.reg_write(UC_ARM64_REG_X1, out_va)
                    cpu.reg_write(UC_ARM64_REG_X30, ret)
                    run(pc, ret, count=50000)
                    offset = (4, 4, 4, 4, 6, 6, 4, 4, 6, 2)[kind]
                    want_y = y - 110 if kind == 9 else y + kind + 1 - 108
                    self.assertEqual(read(out_va + offset, "<H"), (want_y,), (ccd, kind))

        # Test OB clamp-to-zero guard for CCD 347 when y < 106
        cpu.ctl_flush_tb()
        rect_va = out_va + 0x280
        write(rect_va + 4, 50)
        cpu.reg_write(UC_ARM64_REG_X19, rect_va)
        cpu.reg_write(UC_ARM64_REG_X22, TARGET_CCD_48P)
        cpu.reg_write(UC_ARM64_REG_X1, 0x55AA)
        run(0x03303790, 0x03303794)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 0)
        self.assertEqual(read(rect_va + 4), (0,))
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), 0x55AA)

        # 6. Verify F02 ISP center overrides across all 519 CCDs: ONLY {347, 348} change
        for ccd in range(519):
            write(0x05873938, ccd)
            for slot, (copy, off, dest, pack) in enumerate((
                (0x03076970, 0x3A, 0, 0x03082BC0),
                (0x03076A2C, 0x3E, 4, 0x03082C44),
                (0x03076854, 0x2A, 4, 0x03082CD4),
            )):
                x, y = 1717 + slot, 1020 + slot
                want = (1943, 1486) if ccd in (TARGET_CCD_48P, 348) else (x, y)
                cpu.reg_write(UC_ARM64_REG_X19, out_va)
                cpu.mem_write(0x02800000 + off, struct.pack("<HH", x, y))
                write(out_va + dest, 0)
                run(copy, copy + 16)
                self.assertEqual(read(out_va + dest, "<HH"), want, (ccd, slot))
                cpu.reg_write(UC_ARM64_REG_X20, x)
                cpu.reg_write(UC_ARM64_REG_X1, y)
                run(pack, pack + 4)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), want[0] | (want[1] << 16), (ccd, slot))

        # 7. Verify Profile {60, 61} / CCD {347, 348} col2/col3/col4/col5/col6 helpers
        for prof in (TARGET_PROF, TARGET_PROF_48P):
            cpu.reg_write(UC_ARM64_REG_X0, prof)
            cpu.reg_write(UC_ARM64_REG_X1, 1)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x03302954, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 0, f"prof{prof}.col4")
        for ccd in (TARGET_CCD_48P, 348):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x0333B7E4, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 1, f"col2({ccd})")

            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X1, 0x1234)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x0333B764, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 0xFC0, f"col3({ccd})")

            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x03302098, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 0x0F, f"col6({ccd})")

            # Distinct marker in the slow-rate calibration byte. 48P must
            # take the default instead, including after a rate change.
            cpu.mem_write(eeprom_va + 0x1124F, b"\x39")
            cpu.mem_write(out_va, b"\xa5" * 8)
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X1, out_va)
            cpu.reg_write(UC_ARM64_REG_X2, out_va + 4)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x0352A5C4, ret)
            self.assertEqual(read(out_va, "<2I"), (0xA5A5A5A5, 100 if ccd == 347 else 0x39))

        # 8. Verify UI FPS rule matrix (Row 5 unlocks 25P, 29.97P, 50P->48P, clamps 59.94P->29.97P)
        self.assertEqual(
            read(0x01709CF0 + 5 * 36, "<9I"),
            (0x7FFFFFFE, 13, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 0x7FFFFFFE, 3),
        )

        # 9. Verify CCD-pair routing (`0x0340A44C`): 23.98..29.97P -> 0x15EE3 (CCD 348), 50P(48P) -> 0x15EE4 (CCD 347)
        for row_idx, want_ek in (
            (74064, 0x15EE3), (74066, 0x15EE3), (74068, 0x15EE3), (74070, 0x15EE3),
            (74072, 0x15EE4),
            (74074, 0x15EE8),
            (72584, 0x15EC5), (72586, 0x15EC6), (72588, 0x15EC7), (72590, 0x15EC8),
            (73784, 0x15EDD), (73786, 0x15EDE),
        ):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            cpu.reg_write(UC_ARM64_REG_X0, row_idx)
            cpu.reg_write(UC_ARM64_REG_X1, 0)
            run(0x0340A44C, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF, want_ek, f"0x0340A44C row {row_idx}")

        # 10. Verify TG FPS (`0x03418C64`), max FPS (`0x034C30E8`), and 0.000 ppm Dual-HTS (`0x034B243C`)
        #     for BOTH CCD 348 (23.98..29.97P) AND CCD 347 (48.00P / 47.95P).
        write(0x0297C028, 0x2D)
        write(0x0297C13C, 15)
        write(0x0297C144, 1)
        write(0x0297C690, 5)
        tg_out = out_va + 0x380
        want_tg_den = 1001 if is_4795 else 1000
        # Current and candidate rows can be queried under the very same UI.
        # Toggle UI out of OG48 too, so the previous row keeps its actual rate.
        for size, aspect, fps in ((15, 1, 5), (3, 2, 5), (15, 2, 5), (15, 1, 2)):
            write(0x0297C13C, size)
            write(0x0297C144, aspect)
            write(0x0297C690, fps)
            for row in (74072, 74073, 74066, 74074, 0, 20, 12345):
                cpu.mem_write(tg_out, bytes(8))
                cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                cpu.reg_write(UC_ARM64_REG_X0, row)
                cpu.reg_write(UC_ARM64_REG_X1, tg_out)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                if row in (74072, 74073):
                    run(TG_FPS_FN, ret)
                    self.assertEqual(read(tg_out, "<2I"), (want_tg_den, 48000))
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
                else:
                    run(TG_FPS_FN, TG_FPS_FN + 4)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000 - 0x30)
                    self.assertEqual(read(0x02800000 - 0x30 + 8, "<Q"), (ret,))
                    self.assertEqual(read(tg_out, "<2I"), (0, 0))
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), row)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), tg_out)

        aux1_key, = read(TROW_AUX1 + 79 * 4)
        cpu.mem_write(eeprom_va + aux1_key, bytes([2]))
        cpu.mem_write(eeprom_va + 0x179F0, bytes([0]))
        for ccd, want_max in ((348, 29970), (TARGET_CCD_48P, 47952 if is_4795 else 48000)):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            run(0x034C30E8, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_max, f"max_fps({ccd})")

        hts_cases = [
            (348, 2397, 1001, 24000, 6078, 5844, 2589, 3_003_000, 3489),
            (348, 2400, 1000, 24000, 6072, 5856, 2583, 3_000_000, 3489),
            (348, 2500, 1000, 25000, 5828, 5344, 2339, 2_880_000, 3489),
            (348, 2997, 1001, 30000, 4862, 4576, 1373, 2_402_400, 3489),
            (
                TARGET_CCD_48P,
                4795 if is_4795 else 4800,
                1001 if is_4795 else 1000,
                48000,
                3038 if is_4795 else 3036,
                2674 if is_4795 else 2928,
                68 if is_4795 else 66,
                1_501_500 if is_4795 else 1_500_000,
                2970,
            ),
        ]
        for ccd, fps100, den, num, want_vts, want_v1, want_blank, want_ticks, want_active in hts_cases:
            arg_va = out_va + 0x400
            cpu.mem_write(arg_va, struct.pack("<IHHIII", fps100, 1, 0, 2, den, num))
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            cpu.reg_write(UC_ARM64_REG_X0, ccd)
            cpu.reg_write(UC_ARM64_REG_X1, arg_va)
            run(0x034B243C, ret, count=50000)
            x0, x1 = cpu.reg_read(UC_ARM64_REG_X0), cpu.reg_read(UC_ARM64_REG_X1)
            vts, blank, v1 = x0 & 0xFFFFFFFF, x0 >> 32, x1 & 0xFFFFFFFF
            v2 = vts - v1
            self.assertEqual((vts, v1, blank), (want_vts, want_v1, want_blank), (ccd, fps100))
            self.assertEqual(vts % 2, 0)
            self.assertEqual(vts - blank, want_active)
            self.assertEqual(v1 * 494 + v2 * 496, want_ticks)

        # 11. Verify CCD_FPS_NUM/DEN/TIER (`0x03337A10/7A44/7AE4`) for CCD 347, CCD 348, and stock 345/346
        want_t12 = (47, 4795, 12) if is_4795 else (48, 4800, 12)
        for ui_fps in (1, 2, 3, 4, 5):
            write(0x0297C690, ui_fps)
            for fn, want in zip((CCD_FPS_NUM_FN, CCD_FPS_DEN_FN, CCD_FPS_TIER_FN), want_t12):
                cpu.reg_write(UC_ARM64_REG_X0, TARGET_CCD_48P)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                run(fn, ret)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want, ("ccd347", ui_fps, hex(fn)))
        for ccd, want_tuple in ((345, (30, 3000, 8)), (346, (25, 2500, 6))):
            for fn, want in zip((CCD_FPS_NUM_FN, CCD_FPS_DEN_FN, CCD_FPS_TIER_FN), want_tuple):
                cpu.reg_write(UC_ARM64_REG_X0, ccd)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                run(fn, ret)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want, (ccd, hex(fn)))

        # 12. Verify ALL 6 Master FPS getters + HEVC FPS int + Audio clock bitmask (OG48 hit vs 4K 50P / 16:9 miss)
        master_fns = (
            MASTER_FPS_X100_FN,
            MASTER_FPS_NUM1_FN,
            MASTER_FPS_NUM2_FN,
            MASTER_FPS_DEN_FN,
            MASTER_FPS_INT_FN,
            MASTER_AUDIO_RATE_FN,
            HEVC_FPS_INT_FN,
        )
        want_og48 = (4795, 48000, 48000, 1001, 48, 48048, 48) if is_4795 else (4800, 48000, 48000, 1000, 48, 48000, 48)
        want_stock50 = (5000, 50000, 50000, 1000, 50, 48000, 50)
        for label, mode, slot, asp, ui_fps, arg_fps, want_vals in (
            ("OG48_hit", 0x2D, 15, 1, 5, 5, want_og48),
            ("4K_50P_miss", 0x2D, 3, 2, 5, 5, want_stock50),
            ("35mm_16x9_miss", 0x2D, 15, 2, 5, 5, want_stock50),
            ("Photo_mode_miss", 0x00, 15, 1, 5, 5, want_stock50),
            ("OG_2997P_stock", 0x2D, 15, 1, 4, 4, (2997, 30000, 30000, 1001, 30, 48048, 30)),
            ("OG_25P_stock", 0x2D, 15, 1, 3, 3, (2500, 25000, 25000, 1000, 25, 48000, 25)),
            ("OG_24P_stock", 0x2D, 15, 1, 2, 2, (2400, 24000, 24000, 1000, 24, 48000, 24)),
            ("OG_2398P_stock", 0x2D, 15, 1, 1, 1, (2397, 24000, 24000, 1001, 24, 48048, 24)),
            ("4K_5994P_stock", 0x2D, 3, 2, 6, 6, (5994, 60000, 60000, 1001, 60, 48048, 60)),
        ):
            write(0x0297C028, mode)
            write(0x0297C13C, slot)
            write(0x0297C144, asp)
            write(0x0297C690, ui_fps)
            got = []
            for fn in master_fns:
                cpu.reg_write(UC_ARM64_REG_X0, arg_fps)
                cpu.reg_write(UC_ARM64_REG_X30, ret)
                run(fn, ret)
                got.append(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF)
            self.assertEqual(tuple(got), want_vals, label)

        # Verify Audio 47.95P clock bitmask at `0x03215A64` (OG48 -> 0x72 -> 48048 Hz branch; 4K 50P -> 0x52 -> 48000 Hz)
        for mode, slot, asp, ui_fps, want_48048 in (
            (0x2D, 15, 1, 5, is_4795),
            (0x2D, 3, 2, 5, False),
            (0x2D, 15, 2, 5, False),
            (0x2D, 15, 1, 1, True),
        ):
            write(0x0297C028, mode)
            write(0x0297C13C, slot)
            write(0x0297C144, asp)
            write(0x0297C690, ui_fps)
            cpu.reg_write(UC_ARM64_REG_X0, 1 << ui_fps)
            cpu.reg_write(UC_ARM64_REG_X1, 0)
            want_end = 0x03215EB0 if want_48048 else 0x03215A7C
            run(AUDIO_4795_MASK_SITE, want_end)

        # 13. Verify H.265 & ProRes format table lookup (`0x015E5EC0`), codec tables, and `0x032272DC` (no hang!)
        for br_tier, want_row in zip((7, 5, 4, 3, 2), range(60, 65)):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            for r, v in zip(
                (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                 UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X6),
                (0, 4, 1, 15, 5, 255, br_tier),
            ):
                cpu.reg_write(r, v)
            run(0x015E5EC0 + shift, ret, count=50000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_row, ("h265_48p", br_tier))
            hrow = read(H265_CODEC_TABLE + want_row * 0x38, "<8I")
            self.assertEqual(hrow, (10, 1, br_tier, (48 << 16) | 48, 47952 if is_4795 else 48000, 8, 36463, 36475))

        for tier, want_mfmt, want_codec in zip((1, 0, 2), (296, 297, 298), (72, 73, 74)):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            for r, v in zip(
                (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3,
                 UC_ARM64_REG_X4, UC_ARM64_REG_X5, UC_ARM64_REG_X6),
                (2, tier, 1, 15, 5, 5, 21),
            ):
                cpu.reg_write(r, v)
            run(0x015E5EC0 + shift, ret, count=50000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_mfmt, ("prores_48p", tier))
            crow = read(CODEC_TABLE + want_codec * 0x40, "<11I")
            self.assertEqual(
                crow,
                (10, 1, tier, 0, 3840, 2880, (48 << 16) | 48, 47952 if is_4795 else 48000, 8, 36463, 36475),
            )

        # Execute `0x032272DC(size=15, fps=5, which)` — proves `0x042342E0[18]` prevents `0x03227364` while(1) hang!
        cpu.mem_write(eeprom_va + 36463, struct.pack("<H", 0x1234))
        cpu.mem_write(eeprom_va + 36475, struct.pack("<H", 0x5678))
        # Exercise the actual version-specific u16 reader against the synthetic
        # parameter store above. The v2.51 entry is inside the v2.50 prologue.
        self.assertEqual(disasm_one(0x03227350, read(0x03227350)[0]), f"bl #{0x0158E510 + shift:#x}")
        for which, want_val in ((0, 0x1234), (1, 0x5678)):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X0, 15)
            cpu.reg_write(UC_ARM64_REG_X1, 5)
            cpu.reg_write(UC_ARM64_REG_X2, which)
            cpu.reg_write(UC_ARM64_REG_X30, ret)
            run(0x032272DC, ret)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), 0x02800000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_val)

        # Execute real firmware codec-table lookup (`0x015F3E14 + shift`) for both H.265 & ProRes 48P rows
        q_va = out_va + 0x480
        for codec_sub, tiers in ((4, (7, 5, 4, 3, 2)), (1, (8,)), (0, (8,)), (2, (8,))):
            for tier in tiers:
                for which, want_val in ((0, 0x1234), (1, 0x5678)):
                    cpu.mem_write(q_va, bytes(0x40))
                    write(q_va + 0x00, 10)          # size_idx = 10 (35mm 4.8K / OG)
                    write(q_va + 0x04, 1)           # fps_idx = 1 (50P slot = 48P)
                    write(q_va + 0x0C, tier)        # bitrate tier (H.265)
                    write(q_va + 0x24, codec_sub)   # 4=H.265, 0/1/2=ProRes HQ/422/LT
                    write(q_va + 0x2C, 0)           # aspect_out = 0 (4:3 / 3:2)
                    cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
                    cpu.reg_write(UC_ARM64_REG_X0, q_va)
                    cpu.reg_write(UC_ARM64_REG_X1, which)
                    cpu.reg_write(UC_ARM64_REG_X30, ret)
                    run(0x015F3E14 + shift, ret, count=50000)
                    self.assertEqual(
                        cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF,
                        want_val,
                        ("codec_lookup_48p", codec_sub, tier, which),
                    )

        # 14. Verify RECCONT (`0x0316B318`), ProRes Sec5 (`0x02D626DC`), HDMI Sec4/Sec5, and S1/AF-ON FOV (`0x03302C24`)
        for fps, want_prio in ((1, 0x1B), (2, 0x1E), (3, 0x21), (4, 0x24), (5, 0x27)):
            cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
            cpu.reg_write(UC_ARM64_REG_X1, 1)
            cpu.reg_write(UC_ARM64_REG_X21, fps)
            run(0x0316B318, 0x0316A998)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_prio, ("reccont", fps))
        cpu.reg_write(UC_ARM64_REG_SP, 0x02800000)
        cpu.reg_write(UC_ARM64_REG_X1, 1)
        cpu.reg_write(UC_ARM64_REG_X21, 6)
        run(0x0316B318, 0x0316AA8C)

        for prof, want_idx in ((1, 296), (0, 297), (2, 298), (3, 8)):
            cpu.reg_write(UC_ARM64_REG_X21, 5)
            cpu.reg_write(UC_ARM64_REG_X24, prof)
            run(0x02D626DC, 0x02D619A4)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, want_idx, ("prores_sec5_48p", prof))

        write(0x0297C6E4, 0)
        for fps, aspect, want_ok, want_lo, want_hi in (
            (3, 1, True, 0xEA, 0xF2),
            (4, 1, True, 0xEB, 0xF3),
            (5, 1, True, 0xEC, 0xF4),
            (5, 2, False, 0xE3, 0xE3),
            (6, 1, False, 0xE3, 0xE3),
        ):
            write(0x0297C690, fps)
            write(0x0297C144, aspect)
            run(0x014066DC, 0x014069C8 if want_ok else 0x014067A8)
            if want_ok:
                self.assertEqual(
                    (cpu.reg_read(UC_ARM64_REG_X5) & 0xFFFFFFFF, cpu.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF),
                    (want_lo, want_hi),
                    ("hdmi_sec4", fps, aspect),
                )
            cpu.reg_write(UC_ARM64_REG_X19, fps)
            run(0x02F370F4, 0x02F36FF4 if want_ok else 0x02F36CAC)
            if want_ok:
                self.assertEqual(
                    (cpu.reg_read(UC_ARM64_REG_X4) & 0xFFFFFFFF, cpu.reg_read(UC_ARM64_REG_X5) & 0xFFFFFFFF),
                    (want_lo, want_hi),
                    ("hdmi_sec5", fps, aspect),
                )

        # S1/AF-ON FOV (`0x03302C24`): hits for CCD {347, 348} and fps {1..5} on OG aspect=1; misses for fps=6 / aspect=2
        for ccd, mode, slot, aspect, fps, w19, want_hit in (
            (TARGET_CCD_48P, 0, 0, 0, 0, 0x13, True),
            (348, 0, 0, 0, 0, 0x13, True),
            (413, 0x2D, 15, 1, 1, 0x13, True),
            (413, 0x2D, 15, 1, 5, 0x13, True),
            (413, 0x2D, 15, 1, 6, 0x13, False),
            (413, 0x2D, 15, 2, 5, 0x13, False),
            (TARGET_CCD_48P, 0x2D, 15, 1, 5, 0x12, False),
        ):
            write(0x05873938, ccd)
            write(0x0297C028, mode)
            write(0x0297C13C, slot)
            write(0x0297C144, aspect)
            write(0x0297C690, fps)
            cpu.reg_write(UC_ARM64_REG_X19, w19)
            run(0x03302C24, 0x03302C34 if want_hit else 0x03302C28)


if __name__ == "__main__":
    unittest.main()
