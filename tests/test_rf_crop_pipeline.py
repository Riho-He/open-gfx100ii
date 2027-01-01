"""Exhaustive offline Unicorn ARM64 stills pipeline tests for Plan B + RF Digital Crop.

Tests the ACTUAL compiled & linked Plan B + RF Digital Crop payload (and flat
`ffboot.bin` boot image) across BOTH official GFX100 II v2.50 and v2.51 firmwares.

Verification Scope, Simulated Inputs & Skipped Hardware Stages (Section 5 Audit):
- Executed natively in Unicorn ARM64 using the real linked C/ASM payload + decoded
  official Section-4 (`stream_00`), Section-5 (`stream_01`), and Section-6 (`stream_02`)
  firmware code:
    * Boot installers (`sec5` & `sec6` trampolines + atomic `GuardedPatch3` install &
      rollback on fault injection).
    * Native stills menu commit/get/gate (`VA_MENU_COMMIT`, `VA_MENU_GET`, `VA_MENU_GATE`).
    * Per-shot FrameId lifecycle (`H2a` `0x031B5F60 -> 0x031CA5F8`, `H2b` `0x031CA0E4`).
    * Live capture-start snapshot lock (`H1a` `0x031B6058`, `H1b` `0x031B6250` calling
      real `0x015DC7D0` v2.50 / `0x015DC7D8` v2.51 `memcpy` + `rf_lock_shot`).
    * Stock RAW/active dimension record generator (`0x015E6184` v2.50 / `0x015E618C`
      v2.51) verifying RAW `11808x8754` and active `11648x8736` remain untouched.
    * Stock bordered-buffer normalization (`0x0317A88C`: `11664x8752 -> 11648x8736`,
      both `0x100402` packed and `0x100802` semi-planar layouts).
    * All three stills centering callsites (`H3a` `0x03184944` ConvertToYC, `H3b`
      `0x03184AA8` PostYC, `H3c` `0x03182BEC` RSZ_SW) + stock skip-centering branches +
      real stock centering fallback (`0x0317A77C`) for `OFF` and rejected modes.
    * Real stock resize writeback (`0x031EA060..0x031EA0A4`: `+0x34E0` backup & `+0x3450`
      output).
    * Real stock record-size check & EXIF dimension commit (`H4` `0x031DFA24` inside
      `0x031DF98C`, `0x031DFAA8` anti-double-resize gate, `recbfCreateExifHead`
      `0x031EBB78..0x031EBAE8` writing `[ctx+0x4A1C]`/`[ctx+0x4A18]`, plus stock
      passthrough for RAF embedded preview `flag=1` and 160x120 thumbnail `kind=1`).
    * Real stock `RSZL2` crop-rect helper (`0x03182398`, `purpose=3`) proving
      `recbfCreateInnerYC` preview/screennail and 160x120 thumbnail incur zero double-crop.
    * Real stock JPEG hardware compression parameter assembly (`0x03177858..0x031778FC`)
      writing the HW JPEG descriptor at `0x043AD540`.
- Simulated inputs (in-memory only, zero hardware/NVRAM/SD card I/O):
    * Live camera RAM settings (`0x0297C028..0x0297C618`, `0x0260BAD0..0x0260C0C0`).
    * Per-shot `ctx` pool (`0x08000000`, stride `0x81B8`, registered at `[0x051BAD70]`).
    * Synthetic 48-byte XP5 YC buffer descriptors (packed `0x100402` and semi-planar
      `0x100802`, real row strides `23616` and `23808`, plus negative-test descriptors).
- Skipped hardware stages (require authorized on-camera verification):
    * Physical sensor readout, XP5 RAW-to-YC ISP DMA (`0x031A0874`/`0x031A0B40`),
      XP5 HW `RSZL2` DMA (`0x031A0FF8`), XP5 HW JPEG bitstream silicon (`0x068B9A0C`),
      SD card filesystem writes, and RTOS semaphore/mutex primitives (`0x015D6724`,
      `0x068B9448` stubbed to return 0 during `0x03177858..0x031778FC` replay; Sec5/Sec6
      decompression loaders stubbed to return 0 during boot harness).
- Uncovered branches (explicitly gated out of scope and tested to fall back to stock):
    * Advanced Filter callers 4–7 of `0x0317A77C` (`0x0319B4D0/BF40/E030/E4DC`), HDR
      (`0x2C`), Pixel Shift (`drive=12`), Panorama (`0x1D`), Multi-Exposure (`0x1F`),
      HEIF (`0x80402`), TIFF 8/16 (`qual=5/6`), RAW-only (`rec_kind=1`), 35mm Format Mode
      (`size=4`), M/S sizes, video (`recmvr`), playback RAW convert (`recmbProcessingFunc`),
      and USB RAW development (`reccfUsbRaw*`).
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

from src.aarch64 import decode_bl_target
from src.customizer.engine import PLAN_B_IDS, compose_custom_manifest
from src.firmware_dat import load_firmware_image
from src.native_menu.builder import (
    CAVITY_BASE,
    CAVITY_END,
    VA_MENU_COMMIT,
    VA_MENU_GATE,
    VA_MENU_GET,
)
from src.rf_crop.builder import (
    CUSTOM_ITEM_RF_CROP,
    CUSTOM_SETP_RF_CROP,
    RF_STATE_VA,
)
from src.rf_crop.menu_strings import load_rf_crop_dimensions
from src.rf_crop.stills_spec import (
    STILLS_HOOKS_BY_VERSION,
    STOCK_CENTERING_VA,
    STOCK_FRAMEID_FREE_VA,
    STOCK_REC_SIZE_SITE_VA,
)
from src.video_layout import video_layout

if __package__:
    from . import test_native_menu as harness
else:
    import test_native_menu as harness


# Per-shot ctx pool & scratch regions mapped outside firmware [0x00D00000..0x07000000)
CTX_POOL_BASE = 0x08000000
CTX_STRIDE = 0x81B8
CTX_POOL_SLOTS = 6
CTX_POOL_SIZE = 0x00040000  # 256 KiB (fits 6 full 0x81B8 ctx structs)
SCRATCH_BASE = 0x08100000
SCRATCH_SIZE = 0x00020000
TRACE_TBL_BASE = 0x08200000
TRACE_TBL_SIZE = 0x00100000  # 1 MiB zeroed production trace-flag byte table (for real 0x015EF654/5C)

# Stock firmware VAs verified identical in v2.50 & v2.51
VA_CTX_POOL_PTR = 0x051BAD70
VA_TRACE_TBL_PTR = 0x022661D8
VA_NORM_11648 = 0x0317A88C
VA_REC_SIZE_CHECK = 0x031DF98C
VA_RESIZE_NEEDED = 0x031DFAA8
VA_WRITEBACK_START = 0x031EA060
VA_WRITEBACK_END = 0x031EA0A4
VA_EXIF_HEAD_CHECK = 0x031EBB78
VA_EXIF_HEAD_DONE = 0x031EBAE8
VA_RSZL2_CROP_HELPER = 0x03182398
VA_JPEG_PARAM_START = 0x03177858
VA_JPEG_PARAM_END = 0x031778FC
VA_JPEG_HW_DESC = 0x043AD540
VA_HW_LOCK_FUNC = 0x068B9448

# OS wait helper called at 0x03177878 inside 0x03177728 (v2.50 = 0x015D6724, v2.51 = 0x015D672C)
VA_OS_SEM_WAIT_BY_VER = {"2.50": 0x015D6724, "2.51": 0x015D672C}
# Stock RAW/active dims generator (`recRestGetStillRemainIndex` consumer): untouched by RF Crop
VA_DIMS_GEN_BY_VER = {"2.50": 0x015E6184, "2.51": 0x015E618C}

# Stock 48-byte XP5 YC buffer layout
BUF_FMT = "<QQQIIIIII"
BUF_SIZE = 48
assert struct.calcsize(BUF_FMT) == BUF_SIZE

# Expected RF crop dimensions parsed directly from verbatim rf_crop.c (7 aspects x 4 modes)
MODE_BY_IDX = (0, 45, 63, 80)
_DIM_ROWS = load_rf_crop_dimensions()
RF_SIZES: Dict[Tuple[int, int], Tuple[int, int]] = {
    (MODE_BY_IDX[m_idx], asp): _DIM_ROWS[asp][m_idx]
    for asp in range(7)
    for m_idx in range(4)
}


def _va(value) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)

# Hard ground-truth 4:3 table from rf_crop.c / GEMINI_RF_CROP_PROMPT.md
EXPECTED_4_3_WINDOW = {
    0: (0, 0, 11648, 8736),
    45: (1296, 972, 9056, 6792),
    63: (2600, 1948, 6448, 4840),
    80: (3264, 2448, 5120, 3840),
}

# Verified RF window calculator matching rf_crop.c (optical center, even x/y)
def _expected_window(mode: int, aspect: int) -> Tuple[int, int, int, int]:
    w, h = RF_SIZES[(mode, aspect)]
    x = ((11648 - w) // 2) & ~1
    y = ((8736 - h) // 2) & ~1
    return (x, y, w, h)


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn",
)
class TestRfCropPipeline(unittest.TestCase):
    """Joint Unicorn ARM64 replay of Plan B + RF Crop stills capture-to-encode pipeline."""

    _boot_plan_b_cpu = harness.TestNativeMenuPlanB._boot_plan_b_cpu
    _call = harness.TestNativeMenuPlanB._call

    @classmethod
    def setUpClass(cls) -> None:
        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"])
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir)
        cls.targets: List[Tuple[str, object, Dict]] = []
        for version in ("2.50", "2.51"):
            dat = fw_dir / f"GFX100II_v{version}_GXUP0006.DAT"
            if not dat.is_file():
                raise FileNotFoundError(f"Missing required official firmware: {dat}")
            gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=fw_dir)
            composed = compose_custom_manifest(
                gfx,
                cls.et,
                version,
                PLAN_B_IDS,
                raw_a_default_on=False,
                rf_crop=True,
            )
            cls.targets.append((version, gfx, composed))

    # ------------------------------------------------------------------
    # Harness helpers
    # ------------------------------------------------------------------

    def _boot_stills_cpu(self, gfx, composed, *, stub_jpeg_locks: bool = True):
        """Boot Plan B + RF Crop in Unicorn and map per-shot ctx pool & scratch."""
        cpu = self._boot_plan_b_cpu(gfx, composed)
        cpu.mem_map(CTX_POOL_BASE, CTX_POOL_SIZE)
        cpu.mem_map(SCRATCH_BASE, SCRATCH_SIZE)
        cpu.mem_map(TRACE_TBL_BASE, TRACE_TBL_SIZE)
        cpu.mem_write(VA_CTX_POOL_PTR, struct.pack("<Q", CTX_POOL_BASE))
        cpu.mem_write(VA_TRACE_TBL_PTR, struct.pack("<Q", TRACE_TBL_BASE))

        # Initialize unused stock sub-handle sentinels inside every ctx slot
        # so real FrameId_free (0x031CA0E4 -> 0x031C99B8 / 0x031C9A3C) executes cleanly.
        for fid in range(CTX_POOL_SLOTS):
            ctx = CTX_POOL_BASE + fid * CTX_STRIDE
            cpu.mem_write(ctx + 0x81A8, struct.pack("<iii", -1, -1, 0))

        # Verify RF Crop Sec5 + Sec6 boot install succeeded atomically
        rf_meta = composed["native_menu"]["meta"]["rf_crop"]
        shot_slots_va = _va(rf_meta["shot_slots_va"])
        row17_va = _va(rf_meta["row17_va"])
        node_va = _va(rf_meta["node_va"])
        st = struct.unpack("<IIIIQQ", cpu.mem_read(RF_STATE_VA, 32))
        self.assertEqual(st[0], 0, "Cold boot selected_idx must be 0 (OFF)")
        self.assertEqual(st[2] & 0x1F, 0x1F, f"Expected installed_mask 0x1F, got {st[2]:#x}")
        self.assertEqual(st[4], shot_slots_va)
        self.assertEqual(st[5], row17_va)
        row17 = struct.unpack("<IIQ", cpu.mem_read(row17_va, 16))
        self.assertEqual(row17, (CUSTOM_ITEM_RF_CROP, 0, node_va))

        if stub_jpeg_locks:
            ver = composed["version"]
            for fn in (VA_OS_SEM_WAIT_BY_VER[ver], VA_HW_LOCK_FUNC):
                cpu.mem_write(fn, struct.pack("<II", 0x52800000, 0xD65F03C0))  # mov w0, #0; ret
                cpu.ctl_remove_cache(fn, fn + 8)
        return cpu

    def _boot_stock_cpu(self, gfx, version: str):
        """Map unmodified stock firmware for OFF-vs-stock equivalence baseline."""
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x00D00000, 0x06300000)
        for addr, blob in gfx.regions:
            cpu.mem_write(addr, blob)
        cpu.mem_map(CTX_POOL_BASE, CTX_POOL_SIZE)
        cpu.mem_map(SCRATCH_BASE, SCRATCH_SIZE)
        cpu.mem_map(TRACE_TBL_BASE, TRACE_TBL_SIZE)
        cpu.mem_write(VA_CTX_POOL_PTR, struct.pack("<Q", CTX_POOL_BASE))
        cpu.mem_write(VA_TRACE_TBL_PTR, struct.pack("<Q", TRACE_TBL_BASE))
        for fn in (VA_OS_SEM_WAIT_BY_VER[version], VA_HW_LOCK_FUNC):
            cpu.mem_write(fn, struct.pack("<II", 0x52800000, 0xD65F03C0))
        return cpu

    @staticmethod
    def _set_live_stills_state(
        cpu,
        *,
        aspect: int = 0,
        rec_mode: int = 0x24,
        drive: int = 0,
        size: int = 0,
        qual: int = 1,
        raw_mode: int = 2,
        heif: int = 0,
        f35: int = 0,
        alt_yc: int = 0,
        multi_exp: int = 0,
    ) -> None:
        """Populate BOTH UI live RAM (0x0297C*) and snapshot globals (0x0260BAD0)."""
        # UI live RAM (0x0297C*)
        cpu.mem_write(0x0297C028, struct.pack("<I", rec_mode))
        cpu.mem_write(0x0297C038, struct.pack("<I", drive))
        cpu.mem_write(0x0297C138, struct.pack("<I", size))
        cpu.mem_write(0x0297C140, struct.pack("<I", qual))
        cpu.mem_write(0x0297C144, struct.pack("<I", aspect))
        cpu.mem_write(0x0297C148, struct.pack("<I", raw_mode))
        cpu.mem_write(0x0297C150, struct.pack("<I", heif))
        cpu.mem_write(0x0297C184, struct.pack("<I", multi_exp))  # live eMultiExposureMode
        cpu.mem_write(0x0297C618, struct.pack("<I", f35))

        # Capture-snapshot global block 0x0260BAD0 (copied to ctx+0x3F48 by 0x015DC7D0/D8)
        # Note: real 0x015E90FC populates 0x0260BB24 (-> ctx+0x3F9C), NOT 0x0260C08C (-> ctx+0x4504).
        cpu.mem_write(0x0260BAD4, struct.pack("<I", drive))     # -> ctx+0x3F4C
        cpu.mem_write(0x0260BAD8, struct.pack("<I", alt_yc))    # -> ctx+0x3F50
        cpu.mem_write(0x0260BAE0, struct.pack("<I", rec_mode))  # -> ctx+0x3F58
        cpu.mem_write(0x0260BB00, struct.pack("<I", size))      # -> ctx+0x3F78
        cpu.mem_write(0x0260BB08, struct.pack("<I", aspect))    # -> ctx+0x3F80
        cpu.mem_write(0x0260BB24, struct.pack("<I", qual))      # -> ctx+0x3F9C (live eQuality)
        cpu.mem_write(0x0260BB98, struct.pack("<I", raw_mode))  # -> ctx+0x4010
        cpu.mem_write(0x0260C08C, struct.pack("<I", 0))         # -> ctx+0x4504 (zero in live capture)
        cpu.mem_write(0x0260C0B8, struct.pack("<I", heif))      # -> ctx+0x4530
        cpu.mem_write(0x0260C29C, struct.pack("<I", size))      # -> ctx+0x4714

    def _run_h2a_alloc(self, cpu) -> int:
        """Execute real H2a (`0x031B5F60`: bl rf_alloc_fid_tramp -> 0x031CA5F8 -> clear)."""
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_W0

        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.emu_start(0x031B5F60, 0x031B5F64, count=50000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x031B5F64)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), harness.STACK_TOP)
        return cpu.reg_read(UC_ARM64_REG_W0)

    def _run_h1_snapshot(self, cpu, ctx: int, site: int = 0x031B6058) -> None:
        """Execute real H1a (`0x031B6058`) or H1b (`0x031B6250`) capture snapshot + lock."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X21,
        )

        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X0, ctx)
        cpu.reg_write(UC_ARM64_REG_X21, 0xCAFEBABE12345678)
        cpu.emu_start(site, site + 4, count=100000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), site + 4)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), harness.STACK_TOP)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X21), 0xCAFEBABE12345678)

    def _run_stock_normalize(
        self,
        cpu,
        buf_va: int,
        stride: int,
        y_base: int,
        *,
        c_base: int = 0,
        flags: int = 0x00101402,
    ) -> Tuple[int, ...]:
        """Run real stock `0x0317A88C` normalization on a bordered 11664x8752 buffer."""
        # Initial bordered allocation matching 0x0318370C (11664x8752 -> 11648x8736 active)
        src_va = SCRATCH_BASE + 0x1000
        init_buf = struct.pack(
            BUF_FMT,
            0x55AA55AA,
            y_base,
            c_base,
            stride * 8752,
            (stride * 8752) // 2 if c_base else 0,
            stride,
            2 * 11664,
            8752,
            flags,  # e.g. 0x100402 | 0x1000 or 0x100802 | 0x1000 (unnormalized)
        )
        cpu.mem_write(buf_va, init_buf)
        cpu.mem_write(src_va, init_buf)
        # Real stock ABI: 0x0317A88C(w0=size(0), w1=aspect(0), w2=0, w3=0, w4=1, x5=src, x6=dst, x7=0)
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

        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X30, harness.RET_TRAP)
        cpu.reg_write(UC_ARM64_REG_X0, 0)       # size = L
        cpu.reg_write(UC_ARM64_REG_X1, 0)       # aspect = 4:3 (11648x8736 active)
        cpu.reg_write(UC_ARM64_REG_X2, 0)
        cpu.reg_write(UC_ARM64_REG_X3, 0)
        cpu.reg_write(UC_ARM64_REG_X4, 1)       # standard active-area normalize mode
        cpu.reg_write(UC_ARM64_REG_X5, src_va)
        cpu.reg_write(UC_ARM64_REG_X6, buf_va)
        cpu.reg_write(UC_ARM64_REG_X7, 0)
        cpu.emu_start(VA_NORM_11648, harness.RET_TRAP, count=50000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), harness.RET_TRAP)
        return struct.unpack(BUF_FMT, cpu.mem_read(buf_va, BUF_SIZE))

    def _run_h3_centering(
        self,
        cpu,
        site: int,
        size: int,
        aspect: int,
        buf_va: int,
        ctx: int,
    ) -> None:
        """Execute real H3a (`0x03184944`), H3b (`0x03184AA8`), or H3c (`0x03182BEC`)."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X22,
        )

        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X0, size)
        cpu.reg_write(UC_ARM64_REG_X1, aspect)
        cpu.reg_write(UC_ARM64_REG_X2, buf_va)
        if site in (0x03184944, 0x03184AA8):
            cpu.reg_write(UC_ARM64_REG_X19, buf_va)
            cpu.reg_write(UC_ARM64_REG_X20, ctx)
            canary_x22 = 0x1122334455667788
            cpu.reg_write(UC_ARM64_REG_X22, canary_x22)
        else:
            self.assertEqual(site, 0x03182BEC)
            cpu.reg_write(UC_ARM64_REG_X19, ctx)
            cpu.reg_write(UC_ARM64_REG_X20, 0x8877665544332211)
            cpu.reg_write(UC_ARM64_REG_X22, buf_va)
            canary_x22 = buf_va

        cpu.emu_start(site, site + 4, count=100000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), site + 4)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), harness.STACK_TOP)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X22), canary_x22)
        if site in (0x03184944, 0x03184AA8):
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), buf_va)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X20), ctx)
        else:
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), ctx)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X20), 0x8877665544332211)

    def _run_writeback(self, cpu, ctx: int, backup_bytes: bytes, out_bytes: bytes) -> None:
        """Execute real `0x031EA060..0x031EA0A4` writeback (`+0x34E0` backup, `+0x3450` out)."""
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X19

        owner_va = SCRATCH_BASE + 0x2000
        frame_sp = harness.STACK_TOP - 0x100
        cpu.mem_write(owner_va, struct.pack("<Q", ctx))
        cpu.mem_write(frame_sp + 0x40, backup_bytes)
        cpu.mem_write(frame_sp + 0xA0, out_bytes)
        cpu.reg_write(UC_ARM64_REG_SP, frame_sp)
        cpu.reg_write(UC_ARM64_REG_X19, owner_va)
        cpu.emu_start(VA_WRITEBACK_START, VA_WRITEBACK_END, count=5000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), VA_WRITEBACK_END)

    def _run_exif_head_dims(self, cpu, ctx: int, buf_va: int, flag_w21: int = 0) -> Tuple[int, int]:
        """Execute real `recbfCreateExifHead` (`0x031EBB78..0x031EBAE8`) via `0x031DF98C`."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X21,
        )

        owner_va = SCRATCH_BASE + 0x2100
        cpu.mem_write(owner_va, struct.pack("<Q", ctx))
        cpu.mem_write(ctx + 0x4A18, struct.pack("<II", 0, 0))
        cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X19, buf_va)
        cpu.reg_write(UC_ARM64_REG_X20, owner_va)
        cpu.reg_write(UC_ARM64_REG_X21, flag_w21)
        cpu.emu_start(VA_EXIF_HEAD_CHECK, VA_EXIF_HEAD_DONE, count=50000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), VA_EXIF_HEAD_DONE)
        h, w = struct.unpack("<II", cpu.mem_read(ctx + 0x4A18, 8))
        return w, h

    def _run_jpeg_compress_desc(self, cpu, buf_va: int) -> Tuple[int, int, int, int, int]:
        """Execute real `0x03177858..0x031778FC` HW JPEG descriptor setup (`0x043AD540`)."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X22,
        )

        mode_struct_va = SCRATCH_BASE + 0x2200
        cpu.mem_write(mode_struct_va, struct.pack("<II", 0, 0))
        cpu.mem_write(VA_JPEG_HW_DESC, b"\x00" * 0x50)
        frame_sp = harness.STACK_TOP - 0x100
        cpu.reg_write(UC_ARM64_REG_SP, frame_sp)
        cpu.reg_write(UC_ARM64_REG_X19, buf_va)
        cpu.reg_write(UC_ARM64_REG_X20, mode_struct_va)
        cpu.reg_write(UC_ARM64_REG_X22, SCRATCH_BASE)
        cpu.emu_start(VA_JPEG_PARAM_START, VA_JPEG_PARAM_END, count=50000)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), VA_JPEG_PARAM_END)
        w = struct.unpack("<I", cpu.mem_read(VA_JPEG_HW_DESC + 0x08, 4))[0]
        row_skip_px = struct.unpack("<I", cpu.mem_read(VA_JPEG_HW_DESC + 0x0C, 4))[0]
        h = struct.unpack("<I", cpu.mem_read(VA_JPEG_HW_DESC + 0x10, 4))[0]
        y_ptr = struct.unpack("<Q", cpu.mem_read(VA_JPEG_HW_DESC + 0x18, 8))[0]
        c_ptr = struct.unpack("<Q", cpu.mem_read(VA_JPEG_HW_DESC + 0x20, 8))[0]
        return w, row_skip_px, h, y_ptr, c_ptr

    # ------------------------------------------------------------------
    # Test 1: 2 versions x 7 aspects x 4 modes x 2 layouts + real strides
    # ------------------------------------------------------------------

    def test_1_full_matrix_joint_pipeline_both_versions(self) -> None:
        h3_sites = (0x03184944, 0x03184AA8, 0x03182BEC)  # ConvertToYC, PostYC, RSZ_SW
        h1_sites = (0x031B6058, 0x031B6250)              # Capture-start #1 & #2
        packed_strides = (23616, 23808)                  # Real XP5 packed YUV422 row strides
        planar_strides = (11808, 11904)                  # Corresponding 1 B/px planar strides

        for version, gfx, composed in self.targets:
            cpu = self._boot_stills_cpu(gfx, composed)
            stock_cpu = self._boot_stock_cpu(gfx, version)
            rf_meta = composed["native_menu"]["meta"]["rf_crop"]
            slots_va = _va(rf_meta["shot_slots_va"])

            # 1a-0. Verify stock dims generator (0x015E6184 v2.50 / 0x015E618C v2.51) preserves
            # RAW 11808x8754 and active 11648x8736 even when RF Crop 80 is selected!
            self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 3)
            dims_cfg_va = SCRATCH_BASE + 0x2F00
            dims_out_va = SCRATCH_BASE + 0x2F80
            cpu.mem_write(dims_cfg_va, bytes(0x80))
            cpu.mem_write(dims_cfg_va + 0x00, struct.pack("<I", 0x24))  # Manual
            cpu.mem_write(dims_cfg_va + 0x08, struct.pack("<I", 2))     # RAW+JPEG
            cpu.mem_write(dims_cfg_va + 0x14, struct.pack("<I", 0))     # L
            cpu.mem_write(dims_cfg_va + 0x18, struct.pack("<I", 0))     # 4:3
            cpu.mem_write(dims_cfg_va + 0x1C, struct.pack("<I", 1))     # FINE
            cpu.mem_write(dims_out_va, bytes(16))
            self._call(cpu, VA_DIMS_GEN_BY_VER[version], dims_cfg_va, dims_out_va)
            dims_rec = struct.unpack("<8H", cpu.mem_read(dims_out_va, 16))
            self.assertEqual(dims_rec[4:6], (11808, 8754), "RAW 11808x8754 must stay untouched")
            self.assertEqual(dims_rec[6:8], (11648, 8736), "Active 11648x8736 must stay untouched")
            self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 0)

            # 1a. Verify real stock 0x0317A88C normalization (11664x8752 -> 11648x8736)
            # across BOTH 0x100402 packed and 0x100802 semi-planar layouts + real strides
            for stride in packed_strides:
                norm_buf_va = SCRATCH_BASE + 0x3000
                norm = self._run_stock_normalize(cpu, norm_buf_va, stride, 0x20000000)
                self.assertEqual(norm[1], 0x20000000)
                self.assertEqual(norm[3], stride * 8736)
                self.assertEqual(norm[4], 0)
                self.assertEqual(norm[5], stride)
                self.assertEqual(norm[6], 2 * 11648)
                self.assertEqual(norm[7], 8736)
                self.assertEqual(norm[8], 0x00100402)
            for stride in planar_strides:
                norm_buf_va = SCRATCH_BASE + 0x3080
                norm = self._run_stock_normalize(
                    cpu, norm_buf_va, stride, 0x20000000, c_base=0x30000000, flags=0x00101802
                )
                self.assertEqual(norm[1], 0x20000000)
                self.assertEqual(norm[2], 0x30000000)
                self.assertEqual(norm[3], stride * 8736)
                self.assertEqual(norm[4], (stride * 8736) // 2)
                self.assertEqual(norm[5], stride)
                self.assertEqual(norm[6], 2 * 11648)
                self.assertEqual(norm[7], 8736)
                self.assertEqual(norm[8], 0x00100802)

            # 1b. Full 4 modes x 7 aspects x 2 layouts matrix (56 full joint replays per FW!)
            case_idx = 0
            for mode_idx, mode in enumerate(MODE_BY_IDX):
                for aspect in range(7):
                    exp_x, exp_y, exp_w, exp_h = _expected_window(mode, aspect)
                    if aspect == 0:
                        self.assertEqual((exp_x, exp_y, exp_w, exp_h), EXPECTED_4_3_WINDOW[mode])

                    for layout_idx, (fmt_flag, step, strides) in enumerate(
                        ((0x100402, 2, packed_strides), (0x100802, 1, planar_strides))
                    ):
                        stride = strides[(case_idx + layout_idx) % 2]
                        h3_site = h3_sites[case_idx % 3]
                        h1_site = h1_sites[case_idx % 2]
                        with_0x1000 = (case_idx % 2 == 1)
                        case_idx += 1

                        with self.subTest(
                            version=version,
                            mode=mode,
                            aspect=aspect,
                            layout=hex(fmt_flag),
                            stride=stride,
                            h3=hex(h3_site),
                        ):
                            self._set_live_stills_state(
                                cpu,
                                aspect=aspect,
                                rec_mode=0x21 + (case_idx % 4),  # rotate P/S/A/M
                                drive=case_idx % 2,              # rotate Single / CL-CH
                                raw_mode=0 if (case_idx % 2 == 0) else 2,  # JPEG & RAW+JPEG
                            )

                            # Step 1: Menu commit via real VA_MENU_COMMIT(0xDE4, mode_idx)
                            self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, mode_idx)
                            self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RF_CROP), mode_idx)

                            # Step 2: FrameId alloc via real H2a (0x031B5F60)
                            fid = self._run_h2a_alloc(cpu)
                            self.assertLess(fid, CTX_POOL_SLOTS)
                            ctx = CTX_POOL_BASE + fid * CTX_STRIDE
                            self.assertEqual(cpu.mem_read(slots_va + fid * 8 + 7, 1)[0], 0)

                            # Step 3: Capture snapshot lock via real H1a / H1b
                            self._run_h1_snapshot(cpu, ctx, site=h1_site)
                            sw, sh, sm, sa, sl, sstate = struct.unpack(
                                "<HHBBBB", cpu.mem_read(slots_va + fid * 8, 8)
                            )
                            self.assertEqual((sstate, sm, sa, sl), (1, mode_idx, aspect, 1))

                            # Step 4: Normalized 11648x8736 YC buffer (+ paired 0x03000000, opt 0x1000)
                            y_base = 0x20000000 + 8 * stride + 8 * step
                            c_base = (0x30000000 + 4 * stride + 8) if step == 1 else 0
                            y_span_in = stride * 8736
                            c_span_in = (y_span_in // 2) if step == 1 else 0
                            flags_in = 0x03000000 | fmt_flag | (0x1000 if with_0x1000 else 0)
                            backup_bytes = struct.pack(
                                BUF_FMT,
                                0xABCD0000 + case_idx,
                                y_base,
                                c_base,
                                y_span_in,
                                c_span_in,
                                stride,
                                2 * 11648,
                                8736,
                                flags_in,
                            )
                            buf_va = SCRATCH_BASE + 0x4000
                            cpu.mem_write(buf_va, backup_bytes)

                            # Step 5: Centering via real H3a / H3b / H3c
                            self._run_h3_centering(cpu, h3_site, 0, aspect, buf_va, ctx)
                            out_bytes = bytes(cpu.mem_read(buf_va, BUF_SIZE))
                            opaque, ny, nc, nys, ncs, nst, nw2, nh, nfl = struct.unpack(BUF_FMT, out_bytes)

                            # Verify geometry, center & 4 corners, chroma offset, row tail, flags!
                            self.assertEqual(opaque, 0xABCD0000 + case_idx)
                            self.assertEqual(nst, stride)
                            self.assertEqual(nw2, 2 * exp_w)
                            self.assertEqual(nh, exp_h)
                            self.assertEqual(nys, stride * exp_h)
                            self.assertEqual(ny, y_base + exp_y * stride + exp_x * step)
                            if step == 1:
                                self.assertEqual(nc, c_base + (exp_y // 2) * stride + exp_x)
                                self.assertEqual(ncs, y_span_in // 2)  # nominal input chroma span
                                self.assertEqual(exp_y % 2, 0)
                            else:
                                self.assertEqual(nc, 0)
                                self.assertEqual(ncs, 0)
                            self.assertEqual(nfl, 0x03000000 | fmt_flag)
                            self.assertEqual(nfl & 0x1000, 0)

                            # Center & 4 corners inside 11648x8736 active area
                            self.assertGreaterEqual(exp_x, 0)
                            self.assertGreaterEqual(exp_y, 0)
                            self.assertLessEqual(exp_x + exp_w, 11648)
                            self.assertLessEqual(exp_y + exp_h, 8736)
                            self.assertLessEqual(abs((exp_x + exp_w / 2.0) - 5824.0), 1.0)
                            self.assertLessEqual(abs((exp_y + exp_h / 2.0) - 4368.0), 1.0)

                            # OFF equivalence against unmodified same-version stock firmware!
                            if mode_idx == 0:
                                stock_buf_va = SCRATCH_BASE + 0x4100
                                stock_cpu.mem_write(stock_buf_va, backup_bytes)
                                self._call(stock_cpu, STOCK_CENTERING_VA, 0, aspect, stock_buf_va)
                                self.assertEqual(
                                    out_bytes,
                                    bytes(stock_cpu.mem_read(stock_buf_va, BUF_SIZE)),
                                    "OFF must be byte-for-byte identical to unmodified stock 0x0317A77C",
                                )

                            # Step 6: Writeback via real 0x031EA060 (+0x34E0 backup, +0x3450 out)
                            self._run_writeback(cpu, ctx, backup_bytes, out_bytes)
                            self.assertEqual(bytes(cpu.mem_read(ctx + 0x34E0, BUF_SIZE)), backup_bytes)
                            self.assertEqual(bytes(cpu.mem_read(ctx + 0x3450, BUF_SIZE)), out_bytes)

                            # Step 7: H4 anti-double-resize (`0x031DFAA8`) & EXIF (`recbfCreateExifHead`)
                            owner_va = SCRATCH_BASE + 0x4200
                            cpu.mem_write(owner_va, struct.pack("<Q", ctx))
                            needs_resize = self._call(cpu, VA_RESIZE_NEEDED, owner_va, ctx + 0x3450, 0)
                            self.assertEqual(needs_resize, 0, "0x031DFAA8 must skip resize after crop")

                            exif_w, exif_h = self._run_exif_head_dims(cpu, ctx, ctx + 0x3450, flag_w21=0)
                            self.assertEqual((exif_w, exif_h), (exp_w, exp_h))

                            # RAF embedded 4000px preview (flag=1) & 160x120 thumb (kind=1) bypass H4!
                            raf_prev_va = SCRATCH_BASE + 0x4300
                            cpu.mem_write(
                                raf_prev_va,
                                struct.pack(BUF_FMT, 0, 0x25000000, 0, 8000 * 3000, 0, 8000, 8000, 3000, 0x03100402),
                            )
                            self.assertEqual(
                                self._call(cpu, VA_REC_SIZE_CHECK, owner_va, raf_prev_va, 0, 1),
                                1,
                                "RAF 4000x3000 preview (flag=1) must remain 100% stock",
                            )
                            thumb_va = SCRATCH_BASE + 0x4380
                            cpu.mem_write(
                                thumb_va,
                                struct.pack(BUF_FMT, 0, 0x26000000, 0, 320 * 120, 0, 320, 320, 120, 0x03100402),
                            )
                            self.assertEqual(
                                self._call(cpu, VA_REC_SIZE_CHECK, owner_va, thumb_va, 1, 0),
                                1,
                                "160x120 thumbnail (kind=1) must remain 100% stock",
                            )
                            # 320x240 thumbnail (kind=2) & HDR ([ctx+0x3F58]==0x2C) must bypass H4 even when slot==APPLIED!
                            thumb2_va = SCRATCH_BASE + 0x43C0
                            cpu.mem_write(
                                thumb2_va,
                                struct.pack(BUF_FMT, 0, 0x26100000, 0, 640 * 240, 0, 640, 640, 240, 0x03100402),
                            )
                            self.assertEqual(
                                self._call(cpu, VA_REC_SIZE_CHECK, owner_va, thumb2_va, 2, 0),
                                1,
                                "320x240 thumbnail (kind=2) must remain 100% stock",
                            )
                            if mode_idx != 0:
                                self.assertEqual(
                                    self._call(cpu, VA_REC_SIZE_CHECK, owner_va, ctx + 0x3450, 2, 0),
                                    0,
                                    "kind=2 must check 320x240, not cropped slot dims",
                                )
                                saved_rec_mode = struct.unpack("<I", cpu.mem_read(ctx + 0x3F58, 4))[0]
                                cpu.mem_write(ctx + 0x3F58, struct.pack("<I", 0x2C))  # HDR
                                self.assertEqual(
                                    self._call(cpu, VA_REC_SIZE_CHECK, owner_va, ctx + 0x3450, 0, 0),
                                    0,
                                    "HDR (mode=0x2C) must exit stock 0x031DF9C8 before H4",
                                )
                                cpu.mem_write(ctx + 0x3F58, struct.pack("<I", saved_rec_mode))

                            # Step 8: Preview/thumbnail RSZL2 crop helper (`0x03182398`, purpose=3)
                            # Must leave crop rect +0x30..+0x3C all zero (zero double-crop!)
                            rszl2_src_va = SCRATCH_BASE + 0x4400
                            cpu.mem_write(
                                rszl2_src_va,
                                struct.pack(
                                    BUF_FMT + "IIII",
                                    opaque, ny, nc, nys, ncs, nst, nw2, nh,
                                    nfl | 0x08000000,  # recbfCreateInnerYC sets bit 27
                                    0, 0, 0, 0,
                                ),
                            )
                            self._call(cpu, VA_RSZL2_CROP_HELPER, ctx, 3, rszl2_src_va)
                            self.assertEqual(
                                struct.unpack("<IIII", cpu.mem_read(rszl2_src_va + 0x30, 16)),
                                (0, 0, 0, 0),
                                "recbfCreateInnerYC RSZL2 must not double-crop cropped ctx+0x3450",
                            )

                            # Step 9: JPEG HW compress descriptor (`0x03177858..0x031778FC`, packed 0x100402)
                            if fmt_flag == 0x100402:
                                jw, jskip, jh, jy, jc = self._run_jpeg_compress_desc(cpu, ctx + 0x3450)
                                self.assertEqual(
                                    (jw, jskip, jh, jy, jc),
                                    (exp_w, (stride >> 1) - exp_w, exp_h, ny, 0),
                                )
                                if mode_idx == 0:
                                    stock_buf_va = SCRATCH_BASE + 0x4100
                                    self.assertEqual(
                                        (jw, jskip, jh, jy, jc),
                                        self._run_jpeg_compress_desc(stock_cpu, stock_buf_va),
                                    )

                            # Step 10: Release FrameId via real H2b (`0x031CA0E4`)
                            self._call(cpu, STOCK_FRAMEID_FREE_VA, fid)
                            self.assertEqual(cpu.mem_read(slots_va + fid * 8 + 7, 1)[0], 0)

            # 1c. Verify stock skip-centering branches remain intact (AdvFilter & w26!=0 RAW-only)
            from unicorn.arm64_const import (
                UC_ARM64_REG_PC,
                UC_ARM64_REG_SP,
                UC_ARM64_REG_X19,
                UC_ARM64_REG_X20,
                UC_ARM64_REG_X26,
            )

            ctx0 = CTX_POOL_BASE
            buf0 = SCRATCH_BASE + 0x4500
            raw_buf = struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x03100402)
            cpu.mem_write(buf0, raw_buf)
            # 0x03184910: cbnz w26, #0x0318489c (skips centering completely!)
            cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
            cpu.reg_write(UC_ARM64_REG_X19, buf0)
            cpu.reg_write(UC_ARM64_REG_X20, ctx0)
            cpu.reg_write(UC_ARM64_REG_X26, 1)
            cpu.emu_start(0x03184910, 0x0318489C, count=10)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x0318489C)
            self.assertEqual(bytes(cpu.mem_read(buf0, BUF_SIZE)), raw_buf)

            # 0x03184914: [ctx+0x3F58]==0x20 && [ctx+0x3FBC]==3 -> skips to 0x0318489c
            cpu.mem_write(ctx0 + 0x3F58, struct.pack("<I", 0x20))
            cpu.mem_write(ctx0 + 0x3FBC, struct.pack("<I", 3))
            cpu.reg_write(UC_ARM64_REG_X26, 0)
            cpu.emu_start(0x03184910, 0x0318489C, count=20)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x0318489C)
            self.assertEqual(bytes(cpu.mem_read(buf0, BUF_SIZE)), raw_buf)

    # ------------------------------------------------------------------
    # Test 2: Interleaved CL/CH burst, mid-burst dial switch, cancel/reuse, idempotence
    # ------------------------------------------------------------------

    def test_2_burst_interleaving_midshot_dial_switch_and_cancel_reuse(self) -> None:
        for version, gfx, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_stills_cpu(gfx, composed)
                slots_va = _va(composed["native_menu"]["meta"]["rf_crop"]["shot_slots_va"])

                # Allocate & lock 3 concurrent frames in a CL/CH burst while user switches menu!
                # Frame 0: RF 45 (4:3), Frame 1: RF 80 (16:9), Frame 2: OFF (3:2)
                plan = [
                    (1, 0, 0x031B6058),  # RF 45, 4:3
                    (3, 2, 0x031B6250),  # RF 80, 16:9
                    (0, 1, 0x031B6058),  # OFF,   3:2
                ]
                fids: List[int] = []
                for mode_idx, asp, h1_site in plan:
                    self._set_live_stills_state(cpu, aspect=asp, drive=1, raw_mode=2)
                    self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, mode_idx)
                    fid = self._run_h2a_alloc(cpu)
                    self._run_h1_snapshot(cpu, CTX_POOL_BASE + fid * CTX_STRIDE, site=h1_site)
                    fids.append(fid)

                self.assertEqual(len(set(fids)), 3, "Burst frames must get distinct FrameIds")

                # User rapidly flips menu to RF 63 AND switches live aspect to 1:1 BEFORE any encode!
                self._set_live_stills_state(cpu, aspect=3, drive=1, raw_mode=0)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)

                # Encode OUT OF ORDER: Frame 1 -> Frame 2 -> Frame 0
                stride = 23616
                encode_order = [
                    (fids[1], 3, 2, 0x03184AA8),
                    (fids[2], 0, 1, 0x03182BEC),
                    (fids[0], 1, 0, 0x03184944),
                ]
                for fid, locked_idx, locked_asp, h3_site in encode_order:
                    ctx = CTX_POOL_BASE + fid * CTX_STRIDE
                    buf_va = ctx + 0x3450
                    cpu.mem_write(
                        buf_va,
                        struct.pack(
                            BUF_FMT, 0, 0x20000000 + fid * 0x1000000, 0,
                            stride * 8736, 0, stride, 2 * 11648, 8736, 0x03100402,
                        ),
                    )
                    self._run_h3_centering(cpu, h3_site, 0, locked_asp, buf_va, ctx)
                    _, _, _, _, _, _, nw2, nh, _ = struct.unpack(BUF_FMT, cpu.mem_read(buf_va, BUF_SIZE))
                    exp_w, exp_h = RF_SIZES[(MODE_BY_IDX[locked_idx], locked_asp)]
                    self.assertEqual((nw2 // 2, nh), (exp_w, exp_h))

                    # EXIF H4 must read THIS shot's locked dimensions, ignoring current RF 63 menu!
                    exif_w, exif_h = self._run_exif_head_dims(cpu, ctx, buf_va, flag_w21=0)
                    self.assertEqual((exif_w, exif_h), (exp_w, exp_h))

                # Duplicate H3 call on already-cropped Frame 0 MUST be idempotent (zero double-crop!)
                ctx0 = CTX_POOL_BASE + fids[0] * CTX_STRIDE
                buf0_before = bytes(cpu.mem_read(ctx0 + 0x3450, BUF_SIZE))
                applied_before = struct.unpack("<I", cpu.mem_read(RF_STATE_VA + 0x0C, 4))[0]
                self._run_h3_centering(cpu, 0x03182BEC, 0, 0, ctx0 + 0x3450, ctx0)
                self.assertEqual(bytes(cpu.mem_read(ctx0 + 0x3450, BUF_SIZE)), buf0_before)
                self.assertEqual(
                    struct.unpack("<I", cpu.mem_read(RF_STATE_VA + 0x0C, 4))[0],
                    applied_before,
                )

                # Cancel / release Frame 1 via real H2b (`0x031CA0E4`) and verify slot reuse has 0 stale state
                fid_cancel = fids[1]
                self._call(cpu, STOCK_FRAMEID_FREE_VA, fid_cancel)
                self.assertEqual(cpu.mem_read(slots_va + fid_cancel * 8 + 7, 1)[0], 0)

                # Simulate USB RAW dev reusing `fid_cancel` WITHOUT calling H1 capture-start lock:
                # Menu is still RF 63, yet centering MUST fall back to stock 11648x8736!
                ctx_reuse = CTX_POOL_BASE + fid_cancel * CTX_STRIDE
                cpu.mem_write(
                    ctx_reuse + 0x3450,
                    struct.pack(BUF_FMT, 0, 0x22000000, 0, stride * 8736, 0, stride, 2 * 11648, 8736, 0x03100402),
                )
                self._run_h3_centering(cpu, 0x03184944, 0, 0, ctx_reuse + 0x3450, ctx_reuse)
                _, _, _, _, _, _, nw2, nh, _ = struct.unpack(BUF_FMT, cpu.mem_read(ctx_reuse + 0x3450, BUF_SIZE))
                self.assertEqual((nw2 // 2, nh), (11648, 8736))

                # Pre-dirty a slot and confirm H2a (`0x031B5F60`) clears it on reallocation!
                self._call(cpu, STOCK_FRAMEID_FREE_VA, fids[0])
                cpu.mem_write(slots_va + fids[0] * 8, struct.pack("<HHBBBB", 9056, 6792, 1, 0, 1, 2))
                new_fid = self._run_h2a_alloc(cpu)
                self.assertEqual(cpu.mem_read(slots_va + new_fid * 8 + 7, 1)[0], 0)

    # ------------------------------------------------------------------
    # Test 3: Negative buffer / flag / mode / out-of-pool guards
    # ------------------------------------------------------------------

    def test_3_negative_guards_and_unsupported_modes(self) -> None:
        for version, gfx, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_stills_cpu(gfx, composed)
                rf_meta = composed["native_menu"]["meta"]["rf_crop"]
                slots_va = _va(rf_meta["shot_slots_va"])
                tramp_va = _va(rf_meta["stills_trampolines"]["rf_center_x20_tramp"])
                bl_pc = tramp_va + 0x28
                bl_word = struct.unpack("<I", cpu.mem_read(bl_pc, 4))[0]
                center_c = decode_bl_target(bl_pc, bl_word)
                self.assertIsNotNone(center_c, "Expected BL rf_center_hook at rf_center_x20_tramp+0x28")

                self._set_live_stills_state(cpu, aspect=0, drive=0, raw_mode=0)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)  # RF 63
                fid = self._run_h2a_alloc(cpu)
                ctx = CTX_POOL_BASE + fid * CTX_STRIDE
                self._run_h1_snapshot(cpu, ctx, site=0x031B6058)
                buf_va = SCRATCH_BASE + 0x5000

                # 3a. Descriptor / layout / flag negatives: rf_center_hook MUST return 0,
                # leave *buf byte-identical, and keep slot.state == LOCKED (1), never APPLIED (2).
                bad_bufs = [
                    ("short_y_span", struct.pack(BUF_FMT, 0, 0x20000000, 0, 1024, 0, 23616, 23296, 8736, 0x03100402)),
                    ("short_c_span", struct.pack(BUF_FMT, 0, 0x20000000, 0x30000000, 11808 * 8736, 1024, 11808, 23296, 8736, 0x03100802)),
                    ("odd_stride", struct.pack(BUF_FMT, 0, 0x20000000, 0, 23617 * 8736, 0, 23617, 23296, 8736, 0x03100402)),
                    ("half_pair_bit24", struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x01100402)),
                    ("half_pair_bit25", struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x02100402)),
                    ("heif_0x80402", struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x03080402)),
                    ("unnormalized_11664", struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8752, 0, 23616, 23328, 8752, 0x03100402)),
                    ("null_y_ptr", struct.pack(BUF_FMT, 0, 0, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x03100402)),
                ]
                for label, raw in bad_bufs:
                    with self.subTest(bad_buf=label):
                        cpu.mem_write(buf_va, raw)
                        ret = self._call(cpu, center_c, 0, 0, buf_va, ctx)
                        self.assertEqual(ret, 0)
                        self.assertEqual(bytes(cpu.mem_read(buf_va, BUF_SIZE)), raw)
                        self.assertEqual(cpu.mem_read(slots_va + fid * 8 + 7, 1)[0], 1)

                # 3a-tramp. Execute bad buffer (short_y_span -> RF_INVALID) through real H3c ASM
                # trampoline (`0x03182BEC`) on 3:2 (aspect=1) to prove `cmp w0, #1; b.eq` genuinely
                # falls back to stock `0x0317A77C` (11648x7768, NOT RF 63 6448x4296) and leaves slot LOCKED!
                self._set_live_stills_state(cpu, aspect=1, drive=0, raw_mode=0)
                fid_tr = self._run_h2a_alloc(cpu)
                ctx_tr = CTX_POOL_BASE + fid_tr * CTX_STRIDE
                self._run_h1_snapshot(cpu, ctx_tr, site=0x031B6058)
                bad_span_32 = struct.pack(BUF_FMT, 0, 0x20000000, 0, 1024, 0, 23616, 23296, 8736, 0x03100402)
                cpu.mem_write(buf_va, bad_span_32)
                self._run_h3_centering(cpu, 0x03182BEC, 0, 1, buf_va, ctx_tr)
                _, _, _, _, _, _, tw2, th, _ = struct.unpack(BUF_FMT, cpu.mem_read(buf_va, BUF_SIZE))
                self.assertEqual((tw2 // 2, th), (11648, 7768), "H3c trampoline must fall back to stock 3:2 on RF_INVALID")
                self.assertEqual(cpu.mem_read(slots_va + fid_tr * 8 + 7, 1)[0], 1)
                self._call(cpu, STOCK_FRAMEID_FREE_VA, fid_tr)

                # 3b. Unsupported ctx mode/format gates (even with a valid LOCKED slot & valid buf!)
                good_raw = struct.pack(BUF_FMT, 0, 0x20000000, 0, 23616 * 8736, 0, 23616, 23296, 8736, 0x03100402)
                bad_ctx_mutations = [
                    ("35mm_mode", 0x3F78, 4),
                    ("size_M", 0x4714, 1),
                    ("size_S", 0x4714, 2),
                    ("raw_only", 0x4010, 1),
                    ("heif_flag", 0x4530, 1),
                    ("live_qual_basic", 0x3F9C, 3),
                    ("live_qual_raw", 0x3F9C, 4),
                    ("live_qual_tiff8", 0x3F9C, 5),
                    ("live_qual_tiff16", 0x3F9C, 6),
                    ("live_qual_tiff_yc", 0x3F9C, 7),
                    ("tiff_8bit_4504", 0x4504, 5),
                    ("tiff_16bit_4504", 0x4504, 6),
                    ("alt_yc", 0x3F50, 1),
                    ("movie_mode", 0x3F58, 0x2D),
                    ("hdr_mode", 0x3F58, 0x2C),
                    ("adv_filter", 0x3F58, 0x20),
                    ("panorama", 0x3F58, 0x1D),
                    ("multi_exp", 0x3F58, 0x1F),
                    ("preshot_drive", 0x3F4C, 2),
                    ("ae_bracket", 0x3F4C, 5),
                    ("pixel_shift", 0x3F4C, 12),
                ]
                for label, off, bad_val in bad_ctx_mutations:
                    with self.subTest(bad_ctx=label):
                        orig_val = struct.unpack("<I", cpu.mem_read(ctx + off, 4))[0]
                        cpu.mem_write(ctx + off, struct.pack("<I", bad_val))
                        cpu.mem_write(buf_va, good_raw)
                        self.assertEqual(self._call(cpu, center_c, 0, 0, buf_va, ctx), 0)
                        self.assertEqual(bytes(cpu.mem_read(buf_va, BUF_SIZE)), good_raw)
                        self.assertEqual(cpu.mem_read(slots_va + fid * 8 + 7, 1)[0], 1)
                        cpu.mem_write(ctx + off, struct.pack("<I", orig_val))

                # 3c. Out-of-pool / misaligned / null ctx pointers (playback recmbProcessingFunc / movie recmvr)
                for bad_ctx in (0, 0x045FA000, CTX_POOL_BASE + 0x10, CTX_POOL_BASE + 511 * CTX_STRIDE):
                    cpu.mem_write(buf_va, good_raw)
                    self.assertEqual(self._call(cpu, center_c, 0, 0, buf_va, bad_ctx), 0)
                    self.assertEqual(bytes(cpu.mem_read(buf_va, BUF_SIZE)), good_raw)

                # 3d. Live eMultiExposureMode (`0x0297C184`) blocks H1 lock even when snapshot 0x0260BAD8 == 0,
                # and clearing `0x0297C184 = 0` immediately recovers without waiting for async snapshot sync!
                self._set_live_stills_state(cpu, aspect=0, drive=0, raw_mode=0, alt_yc=0, multi_exp=1)
                fid_me = self._run_h2a_alloc(cpu)
                ctx_me = CTX_POOL_BASE + fid_me * CTX_STRIDE
                self._run_h1_snapshot(cpu, ctx_me, site=0x031B6058)
                self.assertEqual(cpu.mem_read(slots_va + fid_me * 8 + 4, 1)[0], 0, "Live 0x0297C184=1 must lock mode_idx=0")
                self._set_live_stills_state(cpu, aspect=0, drive=0, raw_mode=0, alt_yc=0, multi_exp=0)
                self._run_h1_snapshot(cpu, ctx_me, site=0x031B6058)
                self.assertEqual(cpu.mem_read(slots_va + fid_me * 8 + 4, 1)[0], 2, "Clearing 0x0297C184=0 must recover RF 63 immediately")
                self._call(cpu, STOCK_FRAMEID_FREE_VA, fid_me)

    # ------------------------------------------------------------------
    # Test 4: Wrong-version Sec5 atomic rollback + flat ffboot.bin boot replay
    # ------------------------------------------------------------------

    def test_4_sec5_fault_injection_rollback_and_ffboot_replay(self) -> None:
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X30

        for version, gfx, composed in self.targets:
            with self.subTest(version=version):
                info = composed["native_menu"]
                rf_meta = info["meta"]["rf_crop"]
                row17_va = _va(rf_meta["row17_va"])
                node_va = _va(rf_meta["node_va"])
                hooks = STILLS_HOOKS_BY_VERSION[version]
                self.assertEqual(len(hooks), 8)

                # 4a. Fault-inject EVERY SINGLE ONE of the 8 Sec5 stills hook sites:
                # verify 0 partial writes, installed_mask bit 2 = 0, row 17 stays hidden sentinel,
                # AND rf_crop_effective_idx() fails closed to 0 even if selected_idx was non-zero!
                cpu = self._boot_stills_cpu(gfx, composed)
                self._set_live_stills_state(cpu, aspect=0, drive=0, raw_mode=0)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)  # arm RF 63
                self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RF_CROP), 2)
                for bad_h in hooks:
                    # Reset all 8 sites back to stock words, reset RF installed_mask & row17 sentinel
                    for h in hooks:
                        cpu.mem_write(h.site, struct.pack("<I", h.old_word))
                    cpu.mem_write(RF_STATE_VA + 0, struct.pack("<I", 2))     # simulate pre-armed RF 63
                    cpu.mem_write(RF_STATE_VA + 8, struct.pack("<I", 0x0B))  # menu + msg + LV only
                    cpu.mem_write(row17_va, struct.pack("<IIQ", 0x7FFFFFFE, 0, 0))

                    # Corrupt 1 word (wrong-version firmware simulation)
                    cpu.mem_write(bad_h.site, struct.pack("<I", bad_h.old_word ^ 1))
                    cpu.ctl_remove_cache(0x03180000, 0x031E1000)
                    self._call(cpu, info["sec5_install_only"])

                    # Assert 0 of 8 stills hooks modified + row17 stays hidden + effective idx == 0!
                    for h in hooks:
                        want = h.old_word ^ int(h.site == bad_h.site)
                        got = struct.unpack("<I", cpu.mem_read(h.site, 4))[0]
                        self.assertEqual(got, want, f"Partial write at {h.hook_id} when {bad_h.hook_id} corrupted")
                    mask = struct.unpack("<I", cpu.mem_read(RF_STATE_VA + 8, 4))[0]
                    self.assertEqual(mask & 0x14, 0)
                    self.assertEqual(
                        struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                        (0x7FFFFFFE, 0, 0),
                    )
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP), 3)
                    self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RF_CROP), 0)

                # Restore clean stock words -> re-install succeeds atomically and publishes row17
                for h in hooks:
                    cpu.mem_write(h.site, struct.pack("<I", h.old_word))
                cpu.ctl_remove_cache(0x03180000, 0x031E1000)
                self._call(cpu, info["sec5_install_only"])
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RF_STATE_VA + 8, 4))[0] & 0x1F, 0x1F)
                self.assertEqual(
                    struct.unpack("<IIQ", cpu.mem_read(row17_va, 16)),
                    (CUSTOM_ITEM_RF_CROP, 0, node_va),
                )

                # 4b. Construct flat ffboot.bin [0x00000000..0x01DF6000) and boot directly from it!
                ffboot = bytearray(0x01DF6000)
                for addr, blob in gfx.regions:
                    if addr < 0x01DF6000:
                        end = min(addr + len(blob), 0x01DF6000)
                        ffboot[addr:end] = blob[: end - addr]
                for w in composed["words"]:
                    a = int(w["address"])
                    self.assertEqual(struct.unpack_from("<I", ffboot, a)[0], w["old"])
                    struct.pack_into("<I", ffboot, a, w["new"])
                for p in composed["payload_blobs"]:
                    a = int(p["address"])
                    b = p["bytes"]
                    self.assertGreaterEqual(a, CAVITY_BASE)
                    self.assertLessEqual(a + len(b), CAVITY_END)
                    self.assertEqual(ffboot[a : a + len(b)], bytes(len(b)))
                    ffboot[a : a + len(b)] = b

                # Boot Unicorn directly from flat ffboot[0x00D00000..0x01DF6000) + stock Sec5/Sec6!
                fb_cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                fb_cpu.mem_map(0x00D00000, 0x06300000)
                fb_cpu.mem_write(0x00D00000, bytes(ffboot[0x00D00000:0x01DF6000]))
                for addr, blob in gfx.regions:
                    if addr >= 0x01DF6000:
                        fb_cpu.mem_write(addr, blob)
                fb_cpu.mem_map(CTX_POOL_BASE, CTX_POOL_SIZE)
                fb_cpu.mem_map(SCRATCH_BASE, SCRATCH_SIZE)
                fb_cpu.mem_map(TRACE_TBL_BASE, TRACE_TBL_SIZE)
                fb_cpu.mem_write(VA_CTX_POOL_PTR, struct.pack("<Q", CTX_POOL_BASE))
                fb_cpu.mem_write(VA_TRACE_TBL_PTR, struct.pack("<Q", TRACE_TBL_BASE))
                for i in range(CTX_POOL_SLOTS):
                    fb_cpu.mem_write(CTX_POOL_BASE + i * CTX_STRIDE + 0x81A8, struct.pack("<iii", -1, -1, 0))
                layout = video_layout(gfx, version)
                for loader in (composed["original_target"], layout.sec6_loader_target):
                    fb_cpu.mem_write(loader, struct.pack("<II", 0x52800000, 0xD65F03C0))
                for fn in (VA_OS_SEM_WAIT_BY_VER[version], VA_HW_LOCK_FUNC):
                    fb_cpu.mem_write(fn, struct.pack("<II", 0x52800000, 0xD65F03C0))
                for site in (composed["boot_site"], layout.sec6_hook_addr):
                    fb_cpu.reg_write(UC_ARM64_REG_SP, harness.STACK_TOP)
                    fb_cpu.reg_write(UC_ARM64_REG_X30, harness.RET_TRAP)
                    fb_cpu.emu_start(site, site + 4, count=200000)
                    self.assertEqual(fb_cpu.reg_read(UC_ARM64_REG_PC), site + 4)

                # Confirm atomic boot install from flat ffboot.bin published row17
                self.assertEqual(struct.unpack("<I", fb_cpu.mem_read(RF_STATE_VA + 8, 4))[0] & 0x1F, 0x1F)
                self.assertEqual(
                    struct.unpack("<IIQ", fb_cpu.mem_read(row17_va, 16)),
                    (CUSTOM_ITEM_RF_CROP, 0, node_va),
                )

                # Execute full RF 63 (6448x4840) capture -> center -> H4 EXIF -> JPEG desc -> H2b free from ffboot.bin!
                self._set_live_stills_state(fb_cpu, aspect=0, drive=0, raw_mode=2)
                self._call(fb_cpu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)
                fid = self._run_h2a_alloc(fb_cpu)
                ctx = CTX_POOL_BASE + fid * CTX_STRIDE
                self._run_h1_snapshot(fb_cpu, ctx, site=0x031B6250)
                buf_va = ctx + 0x3450
                fb_cpu.mem_write(
                    buf_va,
                    struct.pack(BUF_FMT, 0, 0x20000000, 0, 23808 * 8736, 0, 23808, 23296, 8736, 0x03100402),
                )
                self._run_h3_centering(fb_cpu, 0x03184944, 0, 0, buf_va, ctx)
                exif_w, exif_h = self._run_exif_head_dims(fb_cpu, ctx, buf_va, flag_w21=0)
                self.assertEqual((exif_w, exif_h), (6448, 4840))
                jw, jskip, jh, jy, jc = self._run_jpeg_compress_desc(fb_cpu, buf_va)
                self.assertEqual((jw, jskip, jh, jc), (6448, (23808 >> 1) - 6448, 4840, 0))
                self.assertEqual(jy, 0x20000000 + 1948 * 23808 + 2600 * 2)
                self._call(fb_cpu, STOCK_FRAMEID_FREE_VA, fid)
                self.assertEqual(fb_cpu.mem_read(_va(rf_meta["shot_slots_va"]) + fid * 8 + 7, 1)[0], 0)


if __name__ == "__main__":
    unittest.main()
