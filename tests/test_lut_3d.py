"""Offline unit & Unicorn ARM64 replay tests for Track 1A `lut-3d` (bake-in 17^3 hardware 3D LUT)."""

from __future__ import annotations

import importlib.util
import os
import struct
import tempfile
import unittest
from pathlib import Path

from src.aarch64 import TRAMPOLINE_ADDR
from src.firmware_dat import load_firmware_image
from src.flog2c_cinema import build_flog2c_cinema_sec5_patches
from src.lut_3d import (
    CAVE_A_START,
    LUT_BUF_PAGE_OFF,
    LUT_MAGIC_OFF_IN_PAGE,
    LUT_MAGIC_U64,
    LUT_META_PAGE_OFF,
    LUT_PACKED_BYTES,
    LUT_SETUP_EPILOGUE_HOOK,
    LUT_STATE_OFF_IN_PAGE,
    LUT_WORK_BASE_PTR,
    PATH_SLOT1_A,
    PATH_SLOT2_B,
    YCPI_3DLUT_DISPATCH_DONE,
    YCPI_3DLUT_DISPATCH_HOOK,
    YCPI_3DLUT_DISPATCH_RESUME,
    build_lut_3d,
    build_lut_3d_sec5_patches,
    build_unpacked_18cube,
    convert_cube_to_xp5_lut,
    make_identity_17_grid,
    pack_17cube_to_xp5_8bank,
    parse_cube_text,
    parse_lut_trigger,
    resample_cube_to_17_u12,
    resolve_lut_fw_apis,
)
from src.opengate_48p import build_opengate_48p
from src.video_layout import video_layout


def _make_synthetic_cube_text(size: int, fn, title: str = "Synthetic") -> str:
    lines = [
        f'# Synthetic {size}^3 test LUT',
        f'TITLE "{title}"',
        f'LUT_3D_SIZE {size}',
        'DOMAIN_MIN 0.0 0.0 0.0',
        'DOMAIN_MAX 1.0 1.0 1.0',
    ]
    for b in range(size):
        bf = b / (size - 1)
        for g in range(size):
            gf = g / (size - 1)
            for r in range(size):
                rf = r / (size - 1)
                ro, go, bo = fn(rf, gf, bf)
                lines.append(f"{ro:.6f} {go:.6f} {bo:.6f}")
    return "\n".join(lines) + "\n"


class TestLut3dGuards(unittest.TestCase):
    def test_parse_cube_and_tetrahedral_resample_exactness(self):
        # 17^3 identity must round-trip cleanly
        txt17 = _make_synthetic_cube_text(17, lambda r, g, b: (r, g, b), title="ID17")
        lut17 = parse_cube_text(txt17)
        self.assertEqual(lut17.size, 17)
        self.assertEqual(lut17.title, "ID17")
        self.assertEqual(resample_cube_to_17_u12(lut17), make_identity_17_grid())

        # 33^3 affine channel-swap + lift must be exact under tetrahedral interpolation
        def affine(r, g, b):
            return (0.1 + 0.8 * b, 0.05 + 0.9 * r, 0.85 * g)

        lut33 = parse_cube_text(_make_synthetic_cube_text(33, affine, title="Affine33"))
        grid17 = resample_cube_to_17_u12(lut33)
        for b in range(17):
            for g in range(17):
                for r in range(17):
                    exp = tuple(int(round(c * 4095.0)) for c in affine(r / 16.0, g / 16.0, b / 16.0))
                    got = grid17[(b * 17 + g) * 17 + r]
                    for ch in range(3):
                        self.assertLessEqual(abs(got[ch] - exp[ch]), 1)

        # Reject 1D LUTs and truncated cubes
        with self.assertRaisesRegex(ValueError, "1D LUT"):
            parse_cube_text("LUT_1D_SIZE 1024\n0 0 0\n")
        with self.assertRaisesRegex(ValueError, "entry count mismatch"):
            parse_cube_text("LUT_3D_SIZE 2\n0 0 0\n1 1 1\n")

    def test_trigger_parser_and_cli_convert_cube(self):
        import build as cli

        self.assertEqual(parse_lut_trigger("flog2c"), ("flog2c", None))
        self.assertEqual(parse_lut_trigger("FLOG2"), ("flog2", None))
        self.assertEqual(parse_lut_trigger("all"), ("all", None))
        self.assertEqual(parse_lut_trigger("fsim:10"), ("fsim", 10))
        self.assertEqual(parse_lut_trigger("fsim:0x0f"), ("fsim", 15))
        with self.assertRaises(ValueError):
            parse_lut_trigger("fsim:256")
        with self.assertRaises(ValueError):
            parse_lut_trigger("hlg")

        parser = cli.build_arg_parser()
        args = parser.parse_args(["--target", "lut-3d", "--lut-trigger", "fsim:7"])
        self.assertEqual(args.target, "lut-3d")
        self.assertEqual(args.lut_trigger, "fsim:7")
        self.assertNotIn("lut-3d", cli.TARGETS)
        self.assertIn("lut-3d", cli.EXPERIMENTAL_TARGETS)

        with tempfile.TemporaryDirectory() as td:
            in_cube = Path(td) / "test33.cube"
            out_lut = Path(td) / "CUSTOM.LUT"
            in_cube.write_text(_make_synthetic_cube_text(33, lambda r, g, b: (r, g, b)), encoding="utf-8")
            cli_args = parser.parse_args(["--convert-cube", str(in_cube), str(out_lut)])
            info = cli.run_build(cli_args)
            self.assertEqual(info["output_bytes"], LUT_PACKED_BYTES)
            self.assertEqual(out_lut.stat().st_size, LUT_PACKED_BYTES)
            self.assertEqual(out_lut.read_bytes(), pack_17cube_to_xp5_8bank(make_identity_17_grid()))


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for offline replay",
)
class TestLut3dUnicorn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"])
        cache_dir = Path(os.environ.get("GFX_CACHE_DIR", str(fw_dir / "cache")))
        cls.gfx = load_firmware_image("gfx100ii-2.51", firmware_dir=fw_dir, cache_dir=cache_dir)
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir, cache_dir=cache_dir)

    def test_xp5_8bank_packer_bit_exact_against_stock_0x0146F768(self):
        """Execute GFX100 II's actual Section 4 packer `0x0146F768` in Unicorn and prove 46,656/46,656 bit identity."""
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X30

        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        sec4_base, sec4_data = self.gfx.regions[0]
        mu.mem_map(sec4_base, (len(sec4_data) + 0xFFF) & ~0xFFF)
        mu.mem_write(sec4_base, sec4_data)

        src_va = 0x09000000
        dst_va = 0x09020000
        stack_va = 0x09040000
        sentinel_lr = 0x0905F000
        mu.mem_map(0x09000000, 0x60000)

        # Case 1: Nonlinear synthetic 33^3 .cube -> resampled 17^3 -> unpacked 18^3
        def film_curve(r, g, b):
            # Non-symmetric color transform so axis/channel/octant bugs are impossible to hide
            ro = min(1.0, max(0.0, 0.85 * (r ** 0.8) + 0.12 * g - 0.04 * b + 0.03))
            go = min(1.0, max(0.0, 0.05 * r + 0.90 * (g ** 1.15) + 0.04 * b))
            bo = min(1.0, max(0.0, 0.02 * r + 0.08 * g + 0.88 * (b ** 0.9) + 0.02))
            return (ro, go, bo)

        lut33 = parse_cube_text(_make_synthetic_cube_text(33, film_curve, title="FilmCurve33"))
        grid17 = resample_cube_to_17_u12(lut33)
        unpacked = build_unpacked_18cube(grid17)
        py_packed = pack_17cube_to_xp5_8bank(grid17)

        for label, raw_unpacked, expected_packed in (
            ("identity17", build_unpacked_18cube(make_identity_17_grid()), pack_17cube_to_xp5_8bank(make_identity_17_grid())),
            ("film_curve33", unpacked, py_packed),
        ):
            mu.mem_write(src_va, raw_unpacked)
            mu.mem_write(dst_va, b"\xAA" * LUT_PACKED_BYTES)
            mu.reg_write(UC_ARM64_REG_SP, stack_va + 0x10000)
            mu.reg_write(UC_ARM64_REG_X0, src_va)
            mu.reg_write(UC_ARM64_REG_X1, dst_va)
            mu.reg_write(UC_ARM64_REG_X30, sentinel_lr)
            mu.emu_start(0x0146F768, sentinel_lr, count=5_000_000)
            fw_packed = bytes(mu.mem_read(dst_va, LUT_PACKED_BYTES))
            self.assertEqual(fw_packed, expected_packed, f"8-bank packing mismatch on {label}")

    def _make_runtime_emu(self, trigger: str, files: dict[str, bytes], short_read_len: int | None = None):
        from unicorn import UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM, Uc
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_W0,
            UC_ARM64_REG_W1,
            UC_ARM64_REG_W2,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X30,
        )

        apis = resolve_lut_fw_apis(self.gfx)
        patches, meta = build_lut_3d_sec5_patches(self.gfx, trigger=trigger)
        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for base, data in self.gfx.regions[:2]:
            mu.mem_map(base, (len(data) + 0xFFF) & ~0xFFF)
            mu.mem_write(base, data)
        for addr, (_old, new_val, _desc) in patches.items():
            mu.mem_write(addr, struct.pack("<I", new_val))

        # Global pointer table `[0x05874AC8]` -> 1 MiB work area at `0x4A63F000`
        work_base = 0x4A63F000
        mu.mem_map(0x05874000, 0x2000)
        mu.mem_write(LUT_WORK_BASE_PTR, struct.pack("<Q", work_base))
        mu.mem_map(work_base, 0x100000)

        # Stack & YCPI structs
        mu.mem_map(0x08000000, 0x40000)

        # Replace Section 4 FATFS & cache_clean entries with `ret` and intercept via UC_HOOK_CODE
        ret_word = struct.pack("<I", 0xD65F03C0)
        for addr in apis.values():
            mu.mem_write(addr, ret_word)

        events: list[tuple] = []
        open_fds: dict[int, bytes] = {}
        next_fd = [10]

        def _read_cstr(addr: int) -> str:
            raw = bytes(mu.mem_read(addr, 64))
            return raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")

        def on_api(uc, address, size, user_data):
            if address == apis["fs_open"]:
                path = _read_cstr(uc.reg_read(UC_ARM64_REG_X0))
                out_fd_ptr = uc.reg_read(UC_ARM64_REG_X3)
                events.append(("open", path))
                if path in files:
                    fd = next_fd[0]
                    next_fd[0] += 1
                    open_fds[fd] = files[path]
                    uc.mem_write(out_fd_ptr, struct.pack("<I", fd))
                    uc.reg_write(UC_ARM64_REG_W0, 0)
                else:
                    uc.reg_write(UC_ARM64_REG_W0, 0xFFFFFFFF)
            elif address == apis["fs_read"]:
                dst = uc.reg_read(UC_ARM64_REG_X0)
                req_len = uc.reg_read(UC_ARM64_REG_W1)
                fd = uc.reg_read(UC_ARM64_REG_W2)
                out_len_ptr = uc.reg_read(UC_ARM64_REG_X4)
                events.append(("read", fd, dst, req_len))
                payload = open_fds.get(fd)
                if payload is None:
                    uc.reg_write(UC_ARM64_REG_W0, 0xFFFFFFFF)
                else:
                    chunk = payload[:req_len]
                    if short_read_len is not None:
                        chunk = chunk[:short_read_len]
                    uc.mem_write(dst, chunk)
                    uc.mem_write(out_len_ptr, struct.pack("<I", len(chunk)))
                    uc.reg_write(UC_ARM64_REG_W0, 0)
            elif address == apis["fs_close"]:
                fd = uc.reg_read(UC_ARM64_REG_W0)
                events.append(("close", fd))
                open_fds.pop(fd, None)
                uc.reg_write(UC_ARM64_REG_W0, 0)
            elif address == apis["cache_clean"]:
                ptr = uc.reg_read(UC_ARM64_REG_X0)
                length = uc.reg_read(UC_ARM64_REG_X1)
                events.append(("cache_clean", ptr, length))
                uc.reg_write(UC_ARM64_REG_W0, 0)

        for addr in apis.values():
            mu.hook_add(UC_HOOK_CODE, on_api, begin=addr, end=addr)

        return mu, work_base, events, open_fds, meta

    def _run_reset_epilogue(self, mu):
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X19, UC_ARM64_REG_X20, UC_ARM64_REG_X30

        sp_frame = 0x08010000
        sentinel_lr = 0x0803F000
        mu.mem_write(sp_frame, struct.pack("<12Q", 0x080100B0, sentinel_lr, 0x1111, 0x2222, 0x3333, 0x4444, 0x5555, 0x6666, 0x7777, 0x8888, 0x9999, 0xAAAA))
        mu.reg_write(UC_ARM64_REG_SP, sp_frame)
        mu.reg_write(UC_ARM64_REG_X30, sentinel_lr)
        mu.emu_start(LUT_SETUP_EPILOGUE_HOOK, sentinel_lr, count=500)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X19), 0x1111)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X20), 0x2222)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_SP), sp_frame + 0xB0)

    def _run_dispatch(self, mu, *, log_mode: int, widecine: int, fsim_id: int, stock_en: int = 0):
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W0,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X21,
            UC_ARM64_REG_X22,
            UC_ARM64_REG_X23,
            UC_ARM64_REG_X24,
            UC_ARM64_REG_X25,
        )

        ycpi_in = 0x08020000
        ycpi_out = 0x08022000
        ycpi_3dlut = ycpi_out + 0x4A0
        mu.mem_write(ycpi_in, bytes(0x400))
        mu.mem_write(ycpi_out, bytes(0x600))
        mu.mem_write(ycpi_in + 0x58, struct.pack("<I", stock_en))
        mu.mem_write(ycpi_in + 0x130, struct.pack("<I", fsim_id))
        mu.mem_write(ycpi_in + 0x2A0, struct.pack("<I", log_mode))
        mu.mem_write(ycpi_in + 0x300, struct.pack("<I", widecine))
        mu.mem_write(ycpi_3dlut + 0x00, bytes([stock_en]))

        sp0 = 0x08018000
        mu.reg_write(UC_ARM64_REG_SP, sp0)
        mu.reg_write(UC_ARM64_REG_X19, ycpi_in)
        mu.reg_write(UC_ARM64_REG_X20, ycpi_out)
        mu.reg_write(UC_ARM64_REG_X21, ycpi_3dlut)
        mu.reg_write(UC_ARM64_REG_X22, 0x22222222)
        mu.reg_write(UC_ARM64_REG_X23, 0x33333333)
        mu.reg_write(UC_ARM64_REG_X24, 0x44444444)
        mu.reg_write(UC_ARM64_REG_X25, 0x55555555)

        # Stop either at stock resume (`0x032CC620`, fallback) or at done (`0x032CC628`, custom LUT applied)
        # Note: Unicorn stops on exact `until`; hook `0x032CC620` to stop immediately when fallback resumes
        from unicorn import UC_HOOK_CODE

        hit_stop = []

        def stop_at(uc, addr, size, _ud):
            hit_stop.append(addr)
            uc.emu_stop()

        h1 = mu.hook_add(UC_HOOK_CODE, stop_at, begin=YCPI_3DLUT_DISPATCH_RESUME, end=YCPI_3DLUT_DISPATCH_RESUME)
        h2 = mu.hook_add(UC_HOOK_CODE, stop_at, begin=YCPI_3DLUT_DISPATCH_DONE, end=YCPI_3DLUT_DISPATCH_DONE)
        try:
            mu.emu_start(YCPI_3DLUT_DISPATCH_HOOK, 0xFFFFFFFF, count=2000)
        finally:
            mu.hook_del(h1)
            mu.hook_del(h2)

        # Callee-saved regs and SP must always be preserved
        self.assertEqual(mu.reg_read(UC_ARM64_REG_SP), sp0)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X22), 0x22222222)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X23), 0x33333333)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X24), 0x44444444)
        self.assertEqual(mu.reg_read(UC_ARM64_REG_X25), 0x55555555)
        self.assertEqual(len(hit_stop), 1)
        blk_en = mu.mem_read(ycpi_3dlut + 0x00, 1)[0]
        tbl_en = mu.mem_read(ycpi_3dlut + 0x30, 1)[0]
        lut_ptr = struct.unpack("<Q", mu.mem_read(ycpi_3dlut + 0x28, 8))[0]
        w0 = mu.reg_read(UC_ARM64_REG_W0)
        return hit_stop[0], blk_en, tbl_en, lut_ptr, w0

    def test_lazy_loader_slot2_slot1_missing_short_read_and_triggers(self):
        lut_blob = pack_17cube_to_xp5_8bank(make_identity_17_grid())
        magic_off = (LUT_META_PAGE_OFF << 12) + LUT_MAGIC_OFF_IN_PAGE
        state_off = (LUT_META_PAGE_OFF << 12) + LUT_STATE_OFF_IN_PAGE
        buf_off = LUT_BUF_PAGE_OFF << 12

        # Scenario 1: Reset hook clears dirty magic/state; Slot 2 B:\CUSTOM.LUT loads once, then fast-path on Frame 2
        mu, base, events, open_fds, _ = self._make_runtime_emu("flog2c", {PATH_SLOT2_B: lut_blob})
        mu.mem_write(base + magic_off, struct.pack("<2Q", LUT_MAGIC_U64, 99))
        self._run_reset_epilogue(mu)
        self.assertEqual(struct.unpack("<2Q", mu.mem_read(base + magic_off, 16)), (0, 0))

        # Unmatched mode (F-Log2 without WideCine) must NOT trigger FATFS load
        stop, blk_en, tbl_en, ptr, w0 = self._run_dispatch(mu, log_mode=2, widecine=0, fsim_id=0, stock_en=0)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(events, [])

        # Frame 1 in F-Log2 C: lazy-loads from B:\CUSTOM.LUT once, cleans D-cache, enables 3DLUT!
        stop, blk_en, tbl_en, ptr, _ = self._run_dispatch(mu, log_mode=2, widecine=1, fsim_id=0, stock_en=0)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_DONE)
        self.assertEqual((blk_en, tbl_en, ptr), (1, 1, base + buf_off))
        self.assertEqual(events, [
            ("open", PATH_SLOT2_B),
            ("read", 10, base + buf_off, LUT_PACKED_BYTES),
            ("close", 10),
            ("cache_clean", base + buf_off, LUT_PACKED_BYTES),
        ])
        self.assertEqual(open_fds, {})
        self.assertEqual(bytes(mu.mem_read(base + buf_off, LUT_PACKED_BYTES)), lut_blob)
        self.assertEqual(struct.unpack("<Q", mu.mem_read(base + magic_off, 8))[0], LUT_MAGIC_U64)

        # Frame 2 in F-Log2 C: ZERO FATFS or cache_clean calls (fast path!)
        events.clear()
        stop, blk_en, tbl_en, ptr, _ = self._run_dispatch(mu, log_mode=2, widecine=1, fsim_id=0, stock_en=0)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_DONE)
        self.assertEqual((blk_en, tbl_en, ptr), (1, 1, base + buf_off))
        self.assertEqual(events, [])

        # Scenario 2: Fallback Slot 2 missing -> Slot 1 A:\CUSTOM.LUT succeeds
        mu, base, events, open_fds, _ = self._make_runtime_emu("flog2", {PATH_SLOT1_A: lut_blob})
        stop, blk_en, tbl_en, ptr, _ = self._run_dispatch(mu, log_mode=2, widecine=0, fsim_id=0, stock_en=0)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_DONE)
        self.assertEqual((blk_en, tbl_en, ptr), (1, 1, base + buf_off))
        self.assertEqual([e[0:2] for e in events], [
            ("open", PATH_SLOT2_B),
            ("open", PATH_SLOT1_A),
            ("read", 10),
            ("close", 10),
            ("cache_clean", base + buf_off),
        ])
        self.assertEqual(open_fds, {})

        # Scenario 3: Both slots missing -> graceful stock fallback + one-shot no-spam on Frame 2
        mu, base, events, _fds, _ = self._make_runtime_emu("all", {})
        stop, blk_en, tbl_en, ptr, w0 = self._run_dispatch(mu, log_mode=0, widecine=0, fsim_id=1, stock_en=1)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(w0, 1)
        self.assertEqual(events, [("open", PATH_SLOT2_B), ("open", PATH_SLOT1_A)])
        self.assertEqual(struct.unpack("<2Q", mu.mem_read(base + magic_off, 16)), (0, 1))
        events.clear()
        stop, _, _, _, w0 = self._run_dispatch(mu, log_mode=0, widecine=0, fsim_id=1, stock_en=1)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(events, [])

        # Scenario 4: Short read -> closes FD, skips cache_clean, falls back to stock
        mu, base, events, open_fds, _ = self._make_runtime_emu("all", {PATH_SLOT2_B: lut_blob}, short_read_len=0x1000)
        stop, blk_en, tbl_en, ptr, _ = self._run_dispatch(mu, log_mode=2, widecine=1, fsim_id=0, stock_en=0)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(open_fds, {})
        self.assertEqual([e[0] for e in events], ["open", "read", "close"])
        self.assertEqual(struct.unpack("<2Q", mu.mem_read(base + magic_off, 16)), (0, 1))

        # Scenario 5: FilmSim trigger (`fsim:7`) matches ONLY log_mode==0 && fsim_id==7
        mu, base, events, _fds, _ = self._make_runtime_emu("fsim:7", {PATH_SLOT2_B: lut_blob})
        self.assertEqual(self._run_dispatch(mu, log_mode=0, widecine=0, fsim_id=6)[0], YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(self._run_dispatch(mu, log_mode=2, widecine=1, fsim_id=7)[0], YCPI_3DLUT_DISPATCH_RESUME)
        self.assertEqual(events, [])
        stop, blk_en, tbl_en, ptr, _ = self._run_dispatch(mu, log_mode=0, widecine=0, fsim_id=7)
        self.assertEqual(stop, YCPI_3DLUT_DISPATCH_DONE)
        self.assertEqual((blk_en, tbl_en, ptr), (1, 1, base + buf_off))

    def test_standalone_lut3d_and_triple_composition_trampoline_replay(self):
        """Replay standalone `lut-3d` AND triple-composed `opengate-48p + flog2c-cinema + lut-3d` in Unicorn."""
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X30

        layout = video_layout(self.gfx, "2.51")

        def replay(words, sec5_pairs):
            mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            for base, data in self.gfx.regions[:2]:
                mu.mem_map(base, (len(data) + 0xFFF) & ~0xFFF)
                mu.mem_write(base, data)
            for w in words:
                cur = struct.unpack("<I", mu.mem_read(w["address"], 4))[0]
                self.assertEqual(cur, w["old"], f"old mismatch @ {w['address']:#x}")
                mu.mem_write(w["address"], struct.pack("<I", w["new"]))
            stub_loader = struct.pack("<3I", 0x52824680, 0x72B95FC0, 0xD65F03C0)
            mu.mem_write(layout.sec5_loader_target, stub_loader)
            sentinel_lr = 0x0800F000
            mu.mem_map(0x08000000, 0x20000)
            mu.reg_write(UC_ARM64_REG_SP, 0x08018000)
            mu.reg_write(UC_ARM64_REG_X30, sentinel_lr)
            mu.emu_start(TRAMPOLINE_ADDR, sentinel_lr, count=300000)
            self.assertEqual(mu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, 0xCAFE1234)
            for addr, val, desc in sec5_pairs:
                got = struct.unpack("<I", mu.mem_read(addr, 4))[0]
                self.assertEqual(got, val, f"sec5 trampoline mismatch @ {addr:#x} ({desc})")

        # Standalone lut-3d across all trigger kinds
        for trig in ("flog2c", "flog2", "all", "fsim:10"):
            words, sec5_pairs, meta = build_lut_3d(self.gfx, version="2.51", trigger=trig)
            self.assertGreater(meta["cave_free_bytes"], 2200)
            self.assertLess(meta["cave_a_used_bytes"], 400)
            replay(words, sec5_pairs)

        # Triple composition: Open Gate 48P (48.00 & 47.95) + F-Log2 C Cinema (eterna+mtx) + Track 1A 3D LUT!
        cinema_sec5, _ = build_flog2c_cinema_sec5_patches(
            self.gfx, sharpness="eterna", cinema_matrix=True, et=self.et
        )
        lut_sec5, _ = build_lut_3d_sec5_patches(self.gfx, trigger="flog2c")
        self.assertEqual(set(cinema_sec5) & set(lut_sec5), set())
        combined_extra = {**cinema_sec5, **lut_sec5}
        for fps_mode in ("48.00", "47.95"):
            words, sec5_pairs, meta = build_opengate_48p(
                self.gfx, self.et, version="2.51", fps_mode=fps_mode, extra_sec5_patches=combined_extra
            )
            self.assertGreater(meta["data_cave_used_bytes"], 0)
            self.assertLessEqual(meta["data_cave_used_bytes"], 912)
            replay(words, sec5_pairs)


if __name__ == "__main__":
    unittest.main()
