"""Offline unit & Unicorn ARM64 replay tests for `flog2c-cinema` (Track 2) and opengate-48p composition."""

from __future__ import annotations

import importlib.util
import os
import struct
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

from src.aarch64 import (
    TRAMPOLINE_ADDR,
    disasm_one,
    enc_add_x_imm_lsl12,
    enc_cbnz_x,
    enc_cbz_x,
    enc_cmp_w_reg,
    enc_cmp_x_reg,
    enc_ldp_x_off,
    enc_ldp_x_post,
    enc_ldrb_w_reg,
    enc_ldrh_w_post,
    enc_movk_x,
    enc_ret,
    enc_stp_x_off,
    enc_stp_x_pre,
    enc_str_x_post,
    enc_str_x_uimm,
    enc_strb_w_uimm,
    enc_sub_x_imm,
    enc_tbnz,
    enc_ubfx_w,
)
from src.firmware_dat import FirmwareImage, SUPPORTED_FIRMWARES, load_firmware_image
from src.flog2c_cinema import (
    CAVE_C_START,
    CMTX_HOOK_ADDR,
    FLOG2C_MATRIX_IDX,
    SHARP_FLOG_BRANCH,
    build_flog2c_cinema,
    build_flog2c_cinema_sec5_patches,
    extract_eterna_flog2_sharpness,
    extract_eterna_flog2c_matrix,
    load_iq_tuning_db,
)
from src.opengate_48p import SEC4_DATA_CAVE_START, build_opengate_48p
from src.video_layout import video_layout


class TestFlog2cCinemaGuards(unittest.TestCase):
    def test_new_aarch64_encoders_roundtrip(self):
        self.assertEqual(disasm_one(0x1000, enc_ubfx_w(23, 0, 1, 7)), "ubfx w23, w0, #1, #7")
        self.assertEqual(disasm_one(0x1000, enc_ldrb_w_reg(23, 1, 0)), "ldrb w23, [x1, x0]")
        self.assertEqual(disasm_one(0x1000, enc_ldrh_w_post(3, 0, 2)), "ldrh w3, [x0], #2")
        self.assertEqual(disasm_one(0x1000, enc_str_x_post(3, 1, 8)), "str x3, [x1], #8")
        self.assertEqual(disasm_one(0x1000, enc_str_x_uimm(4, 1, 0x28)), "str x4, [x1, #0x28]")
        self.assertEqual(disasm_one(0x1000, enc_str_x_uimm(31, 19, 0x640)), "str xzr, [x19, #0x640]")
        self.assertEqual(disasm_one(0x1000, enc_strb_w_uimm(5, 1, 0x30)), "strb w5, [x1, #0x30]")
        self.assertEqual(disasm_one(0x1000, enc_add_x_imm_lsl12(4, 4, 0xA0)), "add x4, x4, #0xa0, lsl #12")
        self.assertEqual(disasm_one(0x1000, enc_sub_x_imm(31, 31, 0x30)), "sub sp, sp, #0x30")
        self.assertEqual(disasm_one(0x1000, enc_movk_x(5, 0x4F4B, 16)), "movk x5, #0x4f4b, lsl #16")
        self.assertEqual(disasm_one(0x1000, enc_movk_x(5, 0x3344, 48)), "movk x5, #0x3344, lsl #48")
        self.assertEqual(disasm_one(0x1000, enc_cmp_x_reg(5, 6)), "cmp x5, x6")
        self.assertEqual(disasm_one(0x1000, enc_cmp_w_reg(0, 1)), "cmp w0, w1")
        self.assertEqual(disasm_one(0x1000, enc_cbz_x(4, 0x1000, 0x1020)), "cbz x4, #0x1020")
        self.assertEqual(disasm_one(0x1000, enc_cbnz_x(4, 0x1000, 0x1024)), "cbnz x4, #0x1024")
        self.assertEqual(disasm_one(0x1000, enc_tbnz(0, 23, 0x1000, 0x1020)), "tbnz w0, #0x17, #0x1020")
        self.assertEqual(disasm_one(0x1000, enc_stp_x_pre(29, 30, 31, -0x30)), "stp x29, x30, [sp, #-0x30]!")
        self.assertEqual(disasm_one(0x1000, enc_ldp_x_post(29, 30, 31, 0x30)), "ldp x29, x30, [sp], #0x30")
        self.assertEqual(disasm_one(0x1000, enc_stp_x_off(19, 20, 31, 0x10)), "stp x19, x20, [sp, #0x10]")
        self.assertEqual(disasm_one(0x1000, enc_ldp_x_off(19, 20, 31, 0x10)), "ldp x19, x20, [sp, #0x10]")
        self.assertEqual(disasm_one(0x1000, enc_ret()), "ret")

    def test_reject_invalid_sharpness_and_missing_eterna(self):
        gfx = FirmwareImage(SUPPORTED_FIRMWARES["gfx100ii-2.51"], Path("unused"), [])
        with self.assertRaisesRegex(ValueError, "Unsupported sharpness mode"):
            build_flog2c_cinema_sec5_patches(gfx, sharpness="soft")
        with self.assertRaisesRegex(ValueError, "require official ETERNA 55"):
            build_flog2c_cinema_sec5_patches(gfx, sharpness="eterna", et=None)
        with self.assertRaisesRegex(ValueError, "require official ETERNA 55"):
            build_flog2c_cinema_sec5_patches(gfx, sharpness="zero", cinema_matrix=True, et=None)
        et_v110 = FirmwareImage(SUPPORTED_FIRMWARES["eterna55-1.10"], Path("unused"), [])
        with self.assertRaisesRegex(ValueError, "v1.20"):
            extract_eterna_flog2_sharpness(et_v110)
        with self.assertRaisesRegex(ValueError, "v1.20"):
            extract_eterna_flog2c_matrix(et_v110)

    def test_cli_accepts_flog2c_cinema_without_mutating_stable_targets(self):
        import build as cli

        parser = cli.build_arg_parser()
        args = parser.parse_args(["--target", "flog2c-cinema", "--cinema-sharpness", "half"])
        self.assertEqual(args.target, "flog2c-cinema")
        self.assertEqual(args.cinema_sharpness, "half")
        self.assertFalse(args.cinema_matrix)

        args_comb = parser.parse_args([
            "--target", "opengate-48p", "--og48-fps", "47.95",
            "--flog2c-cinema", "--cinema-sharpness", "eterna", "--cinema-matrix",
        ])
        self.assertTrue(args_comb.flog2c_cinema)
        self.assertTrue(args_comb.cinema_matrix)
        self.assertEqual(args_comb.cinema_sharpness, "eterna")

        self.assertNotIn("flog2c-cinema", cli.TARGETS)
        self.assertIn("flog2c-cinema", cli.EXPERIMENTAL_TARGETS)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--target", "flog2c-cinema", "--cinema-sharpness", "invalid"])


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for offline replay",
)
class TestFlog2cCinemaUnicorn(unittest.TestCase):
    version = "2.51"

    @classmethod
    def setUpClass(cls):
        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"])
        cache_dir = Path(os.environ.get("GFX_CACHE_DIR", str(fw_dir / "cache")))
        try:
            cls.gfx = load_firmware_image(f"gfx100ii-{cls.version}", firmware_dir=fw_dir, cache_dir=cache_dir)
        except FileNotFoundError as exc:
            raise unittest.SkipTest(f"No matching GFX100 II v{cls.version} DAT") from exc
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir, cache_dir=cache_dir)
        cls.gfx_iq = load_iq_tuning_db(cls.gfx.dat_path)

    def _make_isp_emu(self, sec5_patches=None):
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import UC_ARM64_REG_SP

        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        # Map Section 4 (0x011C1000..0x01DF6000) & Section 5 (0x02D13000..0x0429F000)
        for base, data in self.gfx.regions[:2]:
            size = (len(data) + 0xFFF) & ~0xFFF
            mu.mem_map(base, size)
            mu.mem_write(base, data)

        # Map IQ DB pointer global `[0x022661D8] = 0x3AC08000` and real GFX100 II IQ DB
        mu.mem_map(0x02266000, 0x2000)
        mu.mem_write(0x022661D8, struct.pack("<Q", 0x3AC08000))
        iq_sz = (len(self.gfx_iq) + 0xFFF) & ~0xFFF
        mu.mem_map(0x3AC08000, iq_sz)
        mu.mem_write(0x3AC08000, self.gfx_iq)

        # Stack + scratch I/O structs
        mu.mem_map(0x08000000, 0x40000)
        mu.reg_write(UC_ARM64_REG_SP, 0x08018000)

        if sec5_patches:
            for addr, (_old, new_val, _desc) in sec5_patches.items():
                mu.mem_write(addr, struct.pack("<I", new_val))
        return mu

    def _run_sharpness_branch(self, mu, *, log_mode: int, iso_idx: int, mode_f4: int = 0) -> int:
        """Execute Sharpness #1 base-gain lookup from 0x032CFD84..0x032CFDC8 and return w23."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W21,
            UC_ARM64_REG_W23,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
        )

        in_va = 0x08020000
        out_va = 0x08022000
        mu.mem_write(in_va, bytes(0x400))
        mu.mem_write(out_va, bytes(0x100))
        mu.mem_write(in_va + 0x2A0, struct.pack("<I", log_mode))
        mu.mem_write(in_va + 0xF4, struct.pack("<I", mode_f4))

        mu.reg_write(UC_ARM64_REG_SP, 0x08018000)
        mu.reg_write(UC_ARM64_REG_X19, in_va)
        mu.reg_write(UC_ARM64_REG_X20, out_va)
        mu.reg_write(UC_ARM64_REG_W21, iso_idx)
        mu.reg_write(UC_ARM64_REG_W23, 0xDEAD)
        mu.emu_start(0x032CFD84, 0x032CFDC8, count=200)
        return mu.reg_read(UC_ARM64_REG_W23) & 0xFFFFFFFF

    def test_sharpness_unicorn_stock_vs_eterna_half_zero(self):
        et_curve = extract_eterna_flog2_sharpness(self.et)
        self.assertEqual(len(et_curve), 16)
        self.assertEqual(et_curve[0], 5)
        self.assertEqual(et_curve[-1], 0)

        mu_stock = self._make_isp_emu()
        stock_flog2 = [self._run_sharpness_branch(mu_stock, log_mode=2, iso_idx=i) for i in range(16)]
        stock_flog1 = [self._run_sharpness_branch(mu_stock, log_mode=1, iso_idx=i) for i in range(16)]
        stock_hlg = [self._run_sharpness_branch(mu_stock, log_mode=3, iso_idx=i) for i in range(16)]
        stock_fsim = [self._run_sharpness_branch(mu_stock, log_mode=0, iso_idx=i) for i in range(16)]
        self.assertEqual(stock_flog2[0], 11)
        self.assertEqual(stock_flog1, stock_flog2)
        self.assertEqual(stock_fsim[0], 48)

        for mode in ("eterna", "half", "zero"):
            patches, meta = build_flog2c_cinema_sec5_patches(
                self.gfx,
                sharpness=mode,
                cinema_matrix=False,
                et=self.et if mode == "eterna" else None,
            )
            mu = self._make_isp_emu(patches)
            for log_mode in (1, 2):  # F-Log and F-Log2/F-Log2 C
                for mode_f4 in (0, 2, 6):
                    got = [self._run_sharpness_branch(mu, log_mode=log_mode, iso_idx=i, mode_f4=mode_f4) for i in range(16)]
                    if mode == "eterna":
                        self.assertEqual(got, list(et_curve), f"mode={mode} log={log_mode} f4={mode_f4}")
                        # Verify ISO index > 15 clamps safely to entry 15 (0)
                        self.assertEqual(self._run_sharpness_branch(mu, log_mode=log_mode, iso_idx=20), et_curve[15])
                    elif mode == "half":
                        expected = [v >> 1 for v in stock_flog2]
                        self.assertEqual(got, expected, f"mode={mode} log={log_mode} f4={mode_f4}")
                    else:
                        self.assertEqual(got, [0] * 16, f"mode={mode} log={log_mode} f4={mode_f4}")

            # Non-Log modes (HLG=3, FilmSim=0) must remain 100% stock untouched!
            got_hlg = [self._run_sharpness_branch(mu, log_mode=3, iso_idx=i) for i in range(16)]
            got_fsim = [self._run_sharpness_branch(mu, log_mode=0, iso_idx=i) for i in range(16)]
            self.assertEqual(got_hlg, stock_hlg, f"HLG mutated in sharpness={mode}")
            self.assertEqual(got_fsim, stock_fsim, f"FilmSim mutated in sharpness={mode}")

    def _run_color_matrix(self, mu, matrix_idx: int):
        """Execute ColorMatrix 0x032DB9C4..ret with a synthetic stack frame and return (enable, 9xi16)."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W21,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X29,
            UC_ARM64_REG_X30,
        )

        sentinel_lr = 0x0803F000
        sp_frame = 0x08018000 - 0x80
        in_va = 0x08024000
        out_va = 0x08026000
        mu.mem_write(in_va, bytes(0x400))
        mu.mem_write(out_va, bytes(0x100))
        # Place valid epilogue saved x29/x30 at [sp+0x00..0x0F] for `ldp x29, x30, [sp], #0x80; ret`
        mu.mem_write(sp_frame, struct.pack("<2Q", 0x08018000, sentinel_lr))

        mu.reg_write(UC_ARM64_REG_SP, sp_frame)
        mu.reg_write(UC_ARM64_REG_X29, sp_frame)
        mu.reg_write(UC_ARM64_REG_X30, sentinel_lr)
        mu.reg_write(UC_ARM64_REG_X19, out_va)
        mu.reg_write(UC_ARM64_REG_X20, in_va)
        mu.reg_write(UC_ARM64_REG_W21, matrix_idx)
        mu.emu_start(CMTX_HOOK_ADDR, sentinel_lr, count=2000)

        en = mu.mem_read(out_va, 1)[0]
        vals = struct.unpack("<9h", mu.mem_read(out_va + 2, 18))
        return en, vals

    def test_cinema_matrix_unicorn_override_flog2c_only(self):
        et_raw = extract_eterna_flog2c_matrix(self.et)
        expected_et_i16 = tuple(v - 0x2000 if (v & 0x1000) else v for v in et_raw)

        mu_stock = self._make_isp_emu()
        patches, meta = build_flog2c_cinema_sec5_patches(
            self.gfx, sharpness="eterna", cinema_matrix=True, et=self.et
        )
        self.assertEqual(meta["cave_c_used_bytes"], 68)
        mu_patched = self._make_isp_emu(patches)

        # F-Log2 C (idx 22) must adopt ETERNA 55's exact signed 13-bit Q10 matrix (rows summing to 1024)
        en_s, mtx_s = self._run_color_matrix(mu_stock, FLOG2C_MATRIX_IDX)
        en_p, mtx_p = self._run_color_matrix(mu_patched, FLOG2C_MATRIX_IDX)
        self.assertEqual(en_s, 1)
        self.assertEqual(en_p, 1)
        self.assertNotEqual(mtx_s, mtx_p)
        self.assertEqual(mtx_p, expected_et_i16)
        for row in range(3):
            self.assertEqual(sum(mtx_p[row * 3 : row * 3 + 3]), 1024)

        # Other color modes (F-Log=11, HLG=12, F-Log2=20) must remain 100% bit-identical to stock
        for other_idx in (11, 12, 20):
            self.assertEqual(
                self._run_color_matrix(mu_patched, other_idx),
                self._run_color_matrix(mu_stock, other_idx),
                f"Matrix idx {other_idx} was unexpectedly modified",
            )

    def _replay_sec4_trampoline(self, words, sec5_pairs):
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X30

        layout = video_layout(self.gfx, self.version)
        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for base, data in self.gfx.regions[:2]:
            size = (len(data) + 0xFFF) & ~0xFFF
            mu.mem_map(base, size)
            mu.mem_write(base, data)

        # Apply Section 4 words (verifying old values first)
        for w in words:
            cur = struct.unpack("<I", mu.mem_read(w["address"], 4))[0]
            self.assertEqual(cur, w["old"], f"old mismatch @ {w['address']:#x}")
            mu.mem_write(w["address"], struct.pack("<I", w["new"]))

        from unicorn.arm64_const import UC_ARM64_REG_PC
        mu.mem_write(layout.sec5_loader_target, struct.pack("<I", 0xD65F03C0))
        sentinel_lr = 0x0800F000
        mu.mem_map(0x08000000, 0x20000)
        for rc in (0xCAFE1234, 0):
            mu.reg_write(UC_ARM64_REG_SP, 0x08018000)
            mu.reg_write(UC_ARM64_REG_X30, sentinel_lr)
            mu.reg_write(UC_ARM64_REG_X0, rc)
            mu.emu_start(TRAMPOLINE_ADDR, sentinel_lr, count=300000)
            self.assertEqual(mu.reg_read(UC_ARM64_REG_PC), sentinel_lr)
            self.assertEqual(mu.reg_read(UC_ARM64_REG_SP), 0x08018000)
            self.assertEqual(mu.reg_read(UC_ARM64_REG_X0), rc)
            if rc:
                for addr, _, desc in sec5_pairs:
                    self.assertEqual(mu.mem_read(addr, 4), self.gfx.read(addr, 4), desc)
        for addr, val, desc in sec5_pairs:
            got = struct.unpack("<I", mu.mem_read(addr, 4))[0]
            self.assertEqual(got, val, f"sec5 trampoline mismatch @ {addr:#x} ({desc})")
        return mu

    def test_standalone_flog2c_cinema_trampoline_replay(self):
        for mode, mtx in (("eterna", False), ("eterna", True), ("half", False), ("zero", False)):
            words, sec5_pairs, meta = build_flog2c_cinema(
                self.gfx,
                version=self.version,
                sharpness=mode,
                cinema_matrix=mtx,
                et=self.et if (mode == "eterna" or mtx) else None,
            )
            self.assertGreater(meta["cave_free_bytes"], 2500)
            self._replay_sec4_trampoline(words, sec5_pairs)

    def test_composed_opengate_48p_plus_flog2c_cinema_inline_and_spill(self):
        # Verify stock opengate-48p without extra patches does not touch Section 4 DATA cave
        base_words, _base_sec5, _base_meta = build_opengate_48p(self.gfx, self.et, version=self.version, fps_mode="48.00")
        self.assertFalse(any(w["address"] >= SEC4_DATA_CAVE_START for w in base_words))

        cases = [
            # 48.00P + eterna (44 B -> fits inline inside 96 B RX cave!)
            ("48.00", "eterna", False, False),
            # 48.00P + eterna + cinema_matrix (124 B -> spills to SEC4_DATA_CAVE via 16 B tbnz stub!)
            ("48.00", "eterna", True, True),
            # 47.95P + eterna + cinema_matrix (tightest RX cave: 20 B free -> 16 B tbnz stub + DATA cave!)
            ("47.95", "eterna", True, True),
        ]
        for fps_mode, sharp, mtx, expect_spill in cases:
            extra_sec5, _ = build_flog2c_cinema_sec5_patches(
                self.gfx, sharpness=sharp, cinema_matrix=mtx, et=self.et
            )
            words, sec5_pairs, meta = build_opengate_48p(
                self.gfx, self.et, version=self.version, fps_mode=fps_mode, extra_sec5_patches=extra_sec5
            )
            if expect_spill:
                self.assertGreater(meta["data_cave_used_bytes"], 0)
            else:
                self.assertEqual(meta["data_cave_used_bytes"], 0)
            mu = self._replay_sec4_trampoline(words, sec5_pairs)
            # Confirm both SHARP_FLOG_BRANCH and (when enabled) CAVE_C_START landed cleanly in Section 5
            self.assertNotEqual(
                struct.unpack("<I", mu.mem_read(SHARP_FLOG_BRANCH, 4))[0],
                self.gfx.unpack("<I", SHARP_FLOG_BRANCH)[0],
            )
            if mtx:
                self.assertNotEqual(struct.unpack("<I", mu.mem_read(CAVE_C_START, 4))[0], 0)


class TestFlog2cCinemaUnicornV250(TestFlog2cCinemaUnicorn):
    version = "2.50"


if __name__ == "__main__":
    unittest.main()
