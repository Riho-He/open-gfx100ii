"""Exhaustive offline Unicorn ARM64 tests for GFX100 II RF Digital Crop Native Stills Menu.

Exercises the actual compiled & linked Plan B + RF Crop payload across BOTH GFX100 II
v2.50 and v2.51 on decoded official firmware:
  1. Stills SHOOTING SETTING (0x01983930) traversal, stock row 0..16 preservation (incl. row 15
     35mm FORMAT MODE), row 17 RF Crop 4-option drawer structure, and zero MOVIE SETTING
     ID, SETP, MSG_ID, or patch-site collisions.
  2. Atomic Sec5/Sec6 guarded install, reverse install order, Sec5/Sec6 single-word fault-injection
     fail-closed rollback (0 partial writes, row 17 stays sentinel), and early loader-fail reset.
  3. Cold boot OFF, browse/cancel non-mutation, forward/reverse/direct 0..3 commit roundtrips via
     real VA_GET_ROW_SIMPLE -> 0x0303FEA0 -> 0x0304022C -> VA_MENU_GET, invalid value rejection,
     and hard Unicorn traps proving ZERO NVRAM writes (0x011F35DC / 0x01392F30).
  4. Complete 13-condition disable matrix (Reasons 1..6), gate==1 grey-out + stock 0x02D61864
     drawer-open block, drawer gate==2 option skip, dynamic EN/ZH-Hans/ZH-Hant disable reasons,
     CL/CH Continuous & RAW+JPEG eligibility, and immediate recovery.
  5. Poisoned [0x00F00000, 0x00F60000) language-bank reload immunity with read-trap assertion,
     84-case (7 aspects x 4 modes x 3 lang slots) dynamic per-aspect AoV+dimension verification,
     and independent DAT FONT_GB / FONT_BIG5 glyph audit.
  6. Real Section-6 UI replay (`0x060612DC`, `0x06061414`, `0x060D8BE8` footer, `0x0601FF20`
     grey check) on both the 4-option RF Crop drawer and SHOOTING SETTING row 17 (enabled & greyed).

Zero camera I/O; zero NVRAM writes.
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.customizer.engine import PLAN_B_IDS, compose_custom_manifest
from src.firmware_dat import FirmwareImage, load_firmware_image
from src.native_menu import builder as nm
from src.native_menu.builder import (
    CACHED_MENU_INFO_CMPS,
    CACHED_MENU_INFO_CMPS_RF_CROP,
    CAVITY_BASE,
    CUSTOM_ITEM_FLOG2_SHARP,
    CUSTOM_ITEM_RAW_A,
    CUSTOM_ITEM_RF_CROP,
    CUSTOM_ITEM_SH180,
    CUSTOM_NODE_ID_RF_CROP,
    CUSTOM_SETP_FLOG2_SHARP,
    CUSTOM_SETP_RAW_A,
    CUSTOM_SETP_RF_CROP,
    CUSTOM_SETP_SH180,
    RF_STATE_VA,
    STOCK_KIND_SHOOTING_TAB,
    STOCK_MSG_SHOOTING_TAB_HDR,
    VA_MENU_COMMIT,
    VA_MENU_GATE,
    VA_MENU_GET,
    VA_MOVIE_TAB_NODE,
    VA_MSG_GET_ENTRY,
    VA_MSG_MAX_WIDTH,
    VA_MSG_NUM_LINES,
    VA_SET_SETTING,
    VA_SHOOTING_TAB_NODE,
    VA_VALUE_MAPPER,
    VA_VALUE_MAPPER_ERR,
)
from src.raw_a.builder import BSS_BASE as RAW_BSS_BASE
from src.rf_crop.menu_strings import (
    DAT_BANK_IDX_ZH_HANS,
    DAT_BANK_IDX_ZH_HANT,
    MSG_RF_CROP_45,
    MSG_RF_CROP_63,
    MSG_RF_CROP_80,
    MSG_RF_CROP_DISABLE,
    MSG_RF_CROP_HELP_45,
    MSG_RF_CROP_HELP_63,
    MSG_RF_CROP_HELP_80,
    MSG_RF_CROP_HELP_OFF,
    MSG_RF_CROP_TITLE,
    RF_CUSTOM_MSG_IDS,
    STOCK_MSG_OFF,
    _extract_dat_bank_charset,
    load_rf_crop_dimensions,
)
from src.video_layout import video_layout

# Verified stock firmware VAs (delta = 0 across GFX100 II v2.50 & v2.51)
VA_STILLS_ROOT_NODE = 0x01986AD8
VA_35MM_NODE = 0x01943120
VA_COOLING_FAN_NODE = 0x01945650
VA_SET_SETTING_IMPL = 0x01392F30
VA_GET_ROW_SIMPLE = 0x02D5867C
VA_GET_ROW_VISUAL = 0x02D58D94
VA_PARENT_CAN_ENTER = 0x02D61864
VA_GREY_ROW_CHECK = 0x0601FE8C  # is_row_greyed_out(row_1idx_on_page) -> 1 iff (gate - 1) <= 1 @ 0x0601FF20
VA_ENTER_400 = 0x060612DC
VA_STYLE0_DRAW = 0x06061414
VA_FOOTER_SET_MSG = 0x060D8BE8
VA_MSG_GET_LINE_UTF16 = 0x063EFA40
VA_LANG_BANK_PTR = 0x068B2060
VA_LANG_BANK_BASE = 0x00F00000
VA_LANG_BANK_SIZE = 0x00060000

# Live camera RAM globals (delta = 0 across v2.50 & v2.51)
VA_UI_LANG = 0x029701B8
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

RET_TRAP = 0x100F0000
STACK_TOP = 0x10080000


def _resolve_firmware_dir() -> Optional[Path]:
    env = os.getenv("GFX_FIRMWARE_DIR")
    if env:
        p = Path(env)
        if p.is_dir():
            return p
    for cand in (ROOT / "firmware", ROOT.parents[2] / "firmware"):
        if (cand / "GFX100II_v2.50_GXUP0006.DAT").is_file():
            return cand
    return None


@unittest.skipUnless(
    _resolve_firmware_dir() is not None and importlib.util.find_spec("unicorn"),
    "Requires official GFX100 II v2.50/v2.51 firmware DATs and Unicorn",
)
class TestRfCropMenu(unittest.TestCase):
    """Comprehensive dual-version (v2.50 & v2.51) Unicorn tests for RF Crop Stills Menu."""

    fw_dir: Path
    et: FirmwareImage
    dims: List[List[Tuple[int, int]]]
    targets: Dict[str, Tuple[FirmwareImage, Dict]]
    base_no_rf: Dict[str, Dict]

    @classmethod
    def setUpClass(cls) -> None:
        fw_dir = _resolve_firmware_dir()
        assert fw_dir is not None
        cls.fw_dir = fw_dir
        cls.et = load_firmware_image("eterna55", firmware_dir=fw_dir)
        cls.dims = load_rf_crop_dimensions()
        cls.targets = {}
        cls.base_no_rf = {}
        for ver in ("2.50", "2.51"):
            gfx = load_firmware_image(f"gfx100ii-{ver}", firmware_dir=fw_dir)
            cls.base_no_rf[ver] = compose_custom_manifest(
                gfx, cls.et, ver, sorted(PLAN_B_IDS), rf_crop=False
            )
            cls.targets[ver] = (
                gfx,
                compose_custom_manifest(
                    gfx,
                    cls.et,
                    ver,
                    sorted(PLAN_B_IDS),
                    rf_crop=True,
                ),
            )

    # ------------------------------------------------------------------
    # Unicorn harness helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _create_cpu(
        gfx: FirmwareImage,
        composed: Dict,
        *,
        install_sec5: bool = True,
        install_sec6: bool = True,
        poison_lang_bank: bool = True,
        map_low_region: bool = False,
    ):
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc

        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        mapped: List[Tuple[int, int]] = []

        def ensure(addr: int, size: int) -> None:
            s = addr & ~0xFFF
            e = (addr + size + 0xFFF) & ~0xFFF
            p = s
            while p < e:
                if not any(a <= p < b for a, b in mapped):
                    q = p
                    while q < e and not any(a <= q < b for a, b in mapped):
                        q += 0x1000
                    mu.mem_map(p, q - p)
                    mapped.append((p, q))
                    p = q
                else:
                    p += 0x1000

        for va, buf in gfx.regions:
            ensure(va, len(buf))
            mu.mem_write(va, buf)

        if map_low_region:
            ensure(0x00000000, 0x00D00000)

        for base, sz in (
            (RAW_BSS_BASE & ~0xFFF, 0x10000),
            (0x00DB0000, 0x001B0000),  # cavity + [0x00F00000..0x00F60000) lang bank
            (0x02000000, 0x00D00000),  # live RAM globals & scratch
            (0x04000000, 0x00900000),
            (0x05000000, 0x00F00000),  # Sec6 state & ctx pool ptr
            (0x10000000, 0x00100000),  # stack + RET_TRAP
        ):
            ensure(base, sz)

        nm_info = composed["native_menu"]
        mu.mem_write(CAVITY_BASE, nm_info["payload_bytes"])
        for addr, (old_w, new_w) in nm_info["sec4_words"].items():
            got = struct.unpack("<I", mu.mem_read(addr, 4))[0]
            assert got == old_w, f"Sec4 mismatch @ {addr:#x}: {got:#x} != {old_w:#x}"
            mu.mem_write(addr, struct.pack("<I", new_w))

        # Stub fw_load_section6 to return 0 (loaded cleanly)
        vl = video_layout(gfx, gfx.spec.version)
        mu.mem_write(vl.sec6_loader_target, struct.pack("<2I", 0x52800000, 0xD65F03C0))

        # Point stock Section-6 language bank ptr at 0x00F00000
        mu.mem_write(VA_LANG_BANK_PTR, struct.pack("<Q", VA_LANG_BANK_BASE))
        if poison_lang_bank:
            mu.mem_write(VA_LANG_BANK_BASE, b"\xAA" * VA_LANG_BANK_SIZE)

        if install_sec5:
            TestRfCropMenu._call(mu, nm_info["sec5_install_only"])
        if install_sec6:
            TestRfCropMenu._call(mu, nm_info["sec6_entry"])
        return mu

    @staticmethod
    def _call(mu, pc: int, *args: int, max_insns: int = 100000) -> Tuple[int, int]:
        from unicorn.arm64_const import (
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W0,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X5,
            UC_ARM64_REG_X30,
        )

        reg_ids = (
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X5,
        )
        mu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
        for r, v in zip(reg_ids, args):
            mu.reg_write(r, v)
        mu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
        mu.emu_start(pc, RET_TRAP, count=max_insns)
        return mu.reg_read(UC_ARM64_REG_X0), mu.reg_read(UC_ARM64_REG_W0)

    @staticmethod
    def _set_cam_state(
        mu,
        *,
        mode: int = 0x21,
        drive: int = 0,
        size: int = 0,
        qual: int = 1,
        asp: int = 0,
        raw: int = 0,
        heif: int = 0,
        multi_exp: int = 0,
        f35: int = 0,
        alt_yc: int = 0,
        snap_qual: int = 1,
        lang: int = 1,
    ) -> None:
        mu.mem_write(VA_UI_LANG, struct.pack("<I", lang))
        mu.mem_write(VA_REC_MODE, struct.pack("<I", mode))
        mu.mem_write(VA_DRIVE_MODE, struct.pack("<I", drive))
        mu.mem_write(VA_STILL_SIZE, struct.pack("<I", size))
        mu.mem_write(VA_JPEG_QUAL, struct.pack("<I", qual))
        mu.mem_write(VA_STILL_ASPECT, struct.pack("<I", asp))
        mu.mem_write(VA_RAW_MODE, struct.pack("<I", raw))
        mu.mem_write(VA_HEIF_MODE, struct.pack("<I", heif))
        mu.mem_write(VA_MULTI_EXP_MODE, struct.pack("<I", multi_exp))
        mu.mem_write(VA_35MM_ACTIVE, struct.pack("<I", f35))
        mu.mem_write(VA_SNAP_ALT_YC, struct.pack("<I", alt_yc))
        mu.mem_write(VA_SNAP_QUAL, struct.pack("<I", snap_qual))

    @staticmethod
    def _read_msg_entry(mu, entry_va: int) -> Tuple[int, int, Tuple[str, ...]]:
        meta, pad, desc_va = struct.unpack("<IIQ", mu.mem_read(entry_va, 16))
        assert pad == 0
        nlines = (meta >> 16) & 0xFF
        maxw = meta & 0xFFFF
        lines: List[str] = []
        for i in range(nlines):
            str_va, sx, sy, p2 = struct.unpack("<QHHI", mu.mem_read(desc_va + i * 16, 16))
            assert sx == 100 and sy == 100 and p2 == 0
            assert str_va < VA_LANG_BANK_BASE, f"Custom string VA {str_va:#x} leaked into lang bank"
            raw = bytes(mu.mem_read(str_va, 200))
            end = 0
            while end + 2 <= len(raw) and raw[end : end + 2] != b"\x00\x00":
                end += 2
            lines.append(raw[:end].decode("utf-16le"))
        assert bytes(mu.mem_read(desc_va + nlines * 16, 16)) == bytes(16)
        return nlines, maxw, tuple(lines)

    # ------------------------------------------------------------------
    # Test 1: Stills Menu Tree Traversal & Zero Collisions
    # ------------------------------------------------------------------

    def test_01_stills_menu_tree_and_zero_collision(self) -> None:
        for ver, (gfx, composed) in self.targets.items():
            with self.subTest(version=ver):
                nm_info = composed["native_menu"]
                rf = nm_info["meta"]["rf_crop"]
                mu = self._create_cpu(gfx, composed)

                # Verify CACHED_MENU_INFO_CMPS bumped to #0xDE4 when rf_crop=True and #0xDE3 when False
                base_s4 = self.base_no_rf[ver]["native_menu"]["sec4_words"]
                for cmp_addr, _old_w, new_base in CACHED_MENU_INFO_CMPS:
                    self.assertEqual(base_s4[cmp_addr][1], new_base)
                for cmp_addr, _old_w, new_rf in CACHED_MENU_INFO_CMPS_RF_CROP:
                    self.assertEqual(struct.unpack("<I", mu.mem_read(cmp_addr, 4))[0], new_rf)

                # Walk Stills Root (0x01986AD8) -> tab 2 -> SHOOTING SETTING (0x01983930)
                root_ch_va = struct.unpack("<Q", mu.mem_read(VA_STILLS_ROOT_NODE + 0x20, 8))[0]
                tab_item, _pad, tab_ptr = struct.unpack("<IIQ", mu.mem_read(root_ch_va + 2 * 16, 16))
                self.assertEqual(tab_ptr, VA_SHOOTING_TAB_NODE)
                self.assertEqual(tab_item, 0x011B)  # stock SHOOTING SETTING tab menu item ID

                # Verify SHOOTING SETTING node header & 18 rows (0..16 untouched + row 17 RF Crop)
                kind, style, setp, ipp, _z, parent_va, sh_ch_va, sh_vis_va, nid, _z2 = struct.unpack(
                    "<IIIIQQQQII", mu.mem_read(VA_SHOOTING_TAB_NODE, 56)
                )
                self.assertEqual((kind, style, setp, ipp, parent_va, nid), (0x084, 0, 0x0A, 8, VA_STILLS_ROOT_NODE, 0x084))

                stock_ch_va, stock_vis_va = gfx.unpack("<2Q", VA_SHOOTING_TAB_NODE + 0x20)
                for i in range(17):
                    self.assertEqual(
                        bytes(mu.mem_read(sh_ch_va + i * 16, 16)),
                        gfx.read(stock_ch_va + i * 16, 16),
                        f"Stock SHOOTING row {i} child mutated",
                    )
                    self.assertEqual(
                        bytes(mu.mem_read(sh_vis_va + i * 0x60, 0x60)),
                        gfx.read(stock_vis_va + i * 0x60, 0x60),
                        f"Stock SHOOTING row {i} visual mutated",
                    )

                # Explicitly verify row 15 = 35mm FORMAT MODE & row 16 = COOLING FAN SETTING
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(sh_ch_va + 15 * 16, 16)), (0x1ED, 0, VA_35MM_NODE))
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(sh_ch_va + 16 * 16, 16)), (0x224, 0, VA_COOLING_FAN_NODE))

                # Row 17 = RF Crop + row 18 sentinel
                node_va = int(rf["node_va"], 16)
                self.assertEqual(
                    struct.unpack("<IIQ", mu.mem_read(sh_ch_va + 17 * 16, 16)),
                    (CUSTOM_ITEM_RF_CROP, 0, node_va),
                )
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(sh_ch_va + 18 * 16, 16)), (0x7FFFFFFE, 0, 0))
                row17_vis = struct.unpack("<4Q", mu.mem_read(sh_vis_va + 17 * 0x60, 32))
                self.assertEqual(row17_vis, (STOCK_MSG_SHOOTING_TAB_HDR, MSG_RF_CROP_TITLE, 0, MSG_RF_CROP_DISABLE))

                # Inspect RF Crop 4-option style=0 drawer MenuNode
                rk, rs, rsetp, ripp, _rz, rpar, rch, rvis, rnid, _rz2 = struct.unpack(
                    "<IIIIQQQQII", mu.mem_read(node_va, 56)
                )
                self.assertEqual(
                    (rk, rs, rsetp, ripp, rpar, rnid),
                    (STOCK_KIND_SHOOTING_TAB, 0, CUSTOM_SETP_RF_CROP, 8, VA_SHOOTING_TAB_NODE, CUSTOM_NODE_ID_RF_CROP),
                )
                for opt_i in range(4):
                    self.assertEqual(struct.unpack("<IIQ", mu.mem_read(rch + opt_i * 16, 16)), (opt_i, 0, 0))
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(rch + 4 * 16, 16)), (0x7FFFFFFE, 0, 0))
                want_opt_vis = (
                    (MSG_RF_CROP_TITLE, STOCK_MSG_OFF, STOCK_MSG_OFF, MSG_RF_CROP_HELP_OFF),
                    (MSG_RF_CROP_TITLE, MSG_RF_CROP_45, MSG_RF_CROP_45, MSG_RF_CROP_HELP_45),
                    (MSG_RF_CROP_TITLE, MSG_RF_CROP_63, MSG_RF_CROP_63, MSG_RF_CROP_HELP_63),
                    (MSG_RF_CROP_TITLE, MSG_RF_CROP_80, MSG_RF_CROP_80, MSG_RF_CROP_HELP_80),
                )
                for opt_i, wv in enumerate(want_opt_vis):
                    got_v = struct.unpack("<4Q", mu.mem_read(rvis + opt_i * 0x60, 32))
                    self.assertEqual(got_v, wv)

                # Verify MOVIE SETTING (0x018FE2D8) still preserves all Plan B entries
                mv_ch_va = struct.unpack("<Q", mu.mem_read(VA_MOVIE_TAB_NODE + 0x20, 8))[0]
                mv_items = []
                for idx in range(40):
                    iid, _p, _c = struct.unpack("<IIQ", mu.mem_read(mv_ch_va + idx * 16, 16))
                    if iid == 0x7FFFFFFE:
                        break
                    mv_items.append(iid)
                self.assertIn(CUSTOM_ITEM_RAW_A, mv_items)
                self.assertIn(CUSTOM_ITEM_SH180, mv_items)
                self.assertIn(CUSTOM_ITEM_FLOG2_SHARP, mv_items)
                self.assertNotIn(CUSTOM_ITEM_RF_CROP, mv_items)
                self.assertEqual(len(mv_items), 27)

                # Zero MSG_ID / Sec5 / Sec6 collisions
                plan_b_msg_ids = {int(x, 16) for x in nm_info["meta"]["custom_msg_ids"]}
                self.assertEqual(plan_b_msg_ids.intersection(RF_CUSTOM_MSG_IDS), set())
                s5_sites = [s for s, _, _ in nm_info["sec5_patches"]]
                s6_sites = [s for s, _, _ in nm_info["sec6_patches"]]
                self.assertEqual(len(s5_sites), len(set(s5_sites)))
                self.assertEqual(len(s6_sites), len(set(s6_sites)))

    # ------------------------------------------------------------------
    # Test 2: Atomic Install, Reverse Order & Fault-Injection Rollback
    # ------------------------------------------------------------------

    def test_02_atomic_install_and_fault_rollback(self) -> None:
        for ver, (gfx, composed) in self.targets.items():
            with self.subTest(version=ver):
                nm_info = composed["native_menu"]
                rf = nm_info["meta"]["rf_crop"]
                row17_va = int(rf["row17_va"], 16)
                node_va = int(rf["node_va"], 16)
                s5_sites = [int(x, 16) for x in rf["sec5_sites"]]
                s6_sites = [int(x, 16) for x in rf["sec6_sites"]]
                sec5_inst = nm_info["sec5_install_only"]
                sec6_entry = nm_info["sec6_entry"]

                mu = self._create_cpu(gfx, composed, install_sec5=False, install_sec6=False)
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(row17_va, 16)), (0x7FFFFFFE, 0, 0))
                self.assertEqual(struct.unpack("<I", mu.mem_read(RF_STATE_VA + 8, 4))[0], 0)

                # A. Fault-inject 1 Sec5 stills site -> 0 of 8 stills sites written, row 17 stays sentinel
                saved_s5 = [bytes(mu.mem_read(s, 4)) for s in s5_sites]
                mu.mem_write(s5_sites[3], struct.pack("<I", 0xD503201F))
                self._call(mu, sec5_inst)
                self._call(mu, sec6_entry)
                for idx, s in enumerate(s5_sites):
                    if idx != 3:
                        self.assertEqual(bytes(mu.mem_read(s, 4)), saved_s5[idx], f"Partial Sec5 write at {s:#x}")
                self.assertEqual(struct.unpack("<I", mu.mem_read(RF_STATE_VA + 8, 4))[0] & 0x14, 0)
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(row17_va, 16)), (0x7FFFFFFE, 0, 0))
                # Hidden gate before full install
                self.assertEqual(self._call(mu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 3)
                mu.mem_write(s5_sites[3], saved_s5[3])

                # B. Fault-inject 1 Sec6 LV site -> 0 of 4 LV sites written, row 17 stays sentinel
                for s in s6_sites:
                    mu.mem_write(s, gfx.read(s, 4))
                saved_s6 = [bytes(mu.mem_read(s, 4)) for s in s6_sites]
                mu.mem_write(s6_sites[2], struct.pack("<I", 0xD503201F))
                self._call(mu, sec5_inst)
                self._call(mu, sec6_entry)
                for idx, s in enumerate(s6_sites):
                    if idx != 2:
                        self.assertEqual(bytes(mu.mem_read(s, 4)), saved_s6[idx], f"Partial Sec6 write at {s:#x}")
                self.assertEqual(struct.unpack("<I", mu.mem_read(RF_STATE_VA + 8, 4))[0] & 0x18, 0)
                self.assertEqual(struct.unpack("<IIQ", mu.mem_read(row17_va, 16)), (0x7FFFFFFE, 0, 0))
                mu.mem_write(s6_sites[2], saved_s6[2])

                # C. Reverse boot order (Sec6 first, then Sec5) -> publishes ONLY when both succeed
                mu_rev = self._create_cpu(gfx, composed, install_sec5=False, install_sec6=True)
                self.assertEqual(struct.unpack("<I", mu_rev.mem_read(RF_STATE_VA + 8, 4))[0], 0x0A)
                self.assertEqual(struct.unpack("<IIQ", mu_rev.mem_read(row17_va, 16)), (0x7FFFFFFE, 0, 0))
                self._call(mu_rev, sec5_inst)
                self.assertEqual(struct.unpack("<I", mu_rev.mem_read(RF_STATE_VA + 8, 4))[0], 0x1F)
                self.assertEqual(
                    struct.unpack("<IIQ", mu_rev.mem_read(row17_va, 16)), (CUSTOM_ITEM_RF_CROP, 0, node_va)
                )

                # D. Early Sec5 loader-fail invalidation resets selected_idx, clears bits 0/2/4,
                #    reverts row 17 to sentinel, and forces VA_MENU_GET(0xDE4) -> 0 (fail-closed)
                self._set_cam_state(mu_rev)
                self._call(mu_rev, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)
                self.assertEqual(struct.unpack("<I", mu_rev.mem_read(RF_STATE_VA, 4))[0], 2)
                self.assertEqual(self._call(mu_rev, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 2)
                self._call(mu_rev, nm_info["symbols"]["nm_rf_invalidate_sec5"])
                self.assertEqual(struct.unpack("<I", mu_rev.mem_read(RF_STATE_VA, 4))[0], 0)
                self.assertEqual(struct.unpack("<I", mu_rev.mem_read(RF_STATE_VA + 8, 4))[0] & 0x15, 0)
                self.assertEqual(struct.unpack("<IIQ", mu_rev.mem_read(row17_va, 16)), (0x7FFFFFFE, 0, 0))
                self.assertEqual(self._call(mu_rev, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 0)

    # ------------------------------------------------------------------
    # Test 3: State Semantics, Browse/Cancel/Commit & Zero NVRAM Trap
    # ------------------------------------------------------------------

    def test_03_state_semantics_browse_cancel_commit_and_zero_nvram(self) -> None:
        from unicorn import UC_HOOK_CODE

        for ver, (gfx, composed) in self.targets.items():
            with self.subTest(version=ver):
                mu = self._create_cpu(gfx, composed)
                self._set_cam_state(mu, mode=0x21, drive=0, size=0, qual=1, asp=0, raw=0, heif=0, f35=0, lang=1)

                nvram_hits: List[int] = []

                def trap_nvram(uc, address, _sz, _u):
                    nvram_hits.append(address)
                    uc.emu_stop()

                mu.hook_add(UC_HOOK_CODE, trap_nvram, begin=VA_SET_SETTING, end=VA_SET_SETTING + 4)
                mu.hook_add(UC_HOOK_CODE, trap_nvram, begin=VA_SET_SETTING_IMPL, end=VA_SET_SETTING_IMPL + 4)

                # Cold boot = 0 (OFF), commit_seq = 0
                sel0, seq0, mask0, applied0 = struct.unpack("<4I", mu.mem_read(RF_STATE_VA, 16))
                self.assertEqual((sel0, seq0, mask0, applied0), (0, 0, 0x1F, 0))
                self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 0)

                # Browse & cancel: query gates, row simple, and help strings without committing -> zero mutation
                for opt in range(4):
                    self.assertEqual(self._call(mu, VA_MENU_GATE, CUSTOM_SETP_RF_CROP, opt)[1], 0)
                for mid in (MSG_RF_CROP_HELP_OFF, MSG_RF_CROP_HELP_45, MSG_RF_CROP_HELP_63, MSG_RF_CROP_HELP_80):
                    self._call(mu, VA_MSG_GET_ENTRY, mid)
                self.assertEqual(struct.unpack("<2I", mu.mem_read(RF_STATE_VA, 8)), (0, 0))

                # Forward, reverse, and direct jump commit transitions + real VA_GET_ROW_SIMPLE replay
                out_buf = 0x10040000
                expected_seq = 0
                for target_idx in (1, 2, 3, 2, 1, 0, 3, 1, 0, 2):
                    x0, _ = self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, target_idx)
                    expected_seq += 1
                    self.assertEqual(x0, 0xFFFFFFFFFFFFFFFF)
                    self.assertEqual(struct.unpack("<2I", mu.mem_read(RF_STATE_VA, 8)), (target_idx, expected_seq))
                    self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], target_idx)

                    # Full stock path: VA_GET_ROW_SIMPLE(0x84, 17, out) -> 0x0303FEA0 -> 0x0304022C -> VA_MENU_GET(0xDE4)
                    mu.mem_write(out_buf, bytes(32))
                    _, rc = self._call(mu, VA_GET_ROW_SIMPLE, STOCK_KIND_SHOOTING_TAB, 17, out_buf)
                    r_setp, r_item, r_val, r_gate = struct.unpack("<4I", mu.mem_read(out_buf + 4, 16))
                    self.assertEqual(
                        (rc, r_setp, r_item, r_val, r_gate),
                        (1, CUSTOM_SETP_RF_CROP, CUSTOM_ITEM_RF_CROP, target_idx, 0),
                    )

                # Invalid values rejected across VALUE_MAPPER, MENU_GATE, MENU_COMMIT without mutating state
                for valid_v in range(4):
                    _, rv = self._call(mu, VA_VALUE_MAPPER, CUSTOM_SETP_RF_CROP, valid_v)
                    err = struct.unpack("<I", mu.mem_read(VA_VALUE_MAPPER_ERR, 4))[0]
                    self.assertEqual((rv, err), (valid_v, 0))
                for bad_v in (4, 99, 0xFFFFFFFF):
                    _, rv = self._call(mu, VA_VALUE_MAPPER, CUSTOM_SETP_RF_CROP, bad_v)
                    err = struct.unpack("<I", mu.mem_read(VA_VALUE_MAPPER_ERR, 4))[0]
                    self.assertEqual((rv, err), (0, 1))
                    self.assertEqual(self._call(mu, VA_MENU_GATE, CUSTOM_SETP_RF_CROP, bad_v)[1], 3)
                    x0, _ = self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, bad_v)
                    self.assertEqual(x0, 0xFFFFFFFFFFFFFFFF)
                    self.assertEqual(struct.unpack("<2I", mu.mem_read(RF_STATE_VA, 8)), (2, expected_seq))

                # Existing Plan B items keep working without touching RF_STATE_VA
                self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_FLOG2_SHARP, 3)
                self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_FLOG2_SHARP)[1], 3)
                self.assertEqual(struct.unpack("<2I", mu.mem_read(RF_STATE_VA, 8)), (2, expected_seq))

                # Hard assertion: ZERO NVRAM calls across entire test!
                self.assertEqual(nvram_hits, [], f"Unexpected NVRAM call(s): {[hex(a) for a in nvram_hits]}")

    # ------------------------------------------------------------------
    # Test 4: Complete Disable Matrix, Footer Reason & Recovery
    # ------------------------------------------------------------------

    def test_04_disable_matrix_footer_reason_and_recovery(self) -> None:
        blockers = (
            ("Movie mode", dict(mode=0x2D), "Still P/S/A/M", "拍摄模式", "拍攝模式"),
            ("Multi-Exposure", dict(mode=0x1F), "Still P/S/A/M", "拍摄模式", "拍攝模式"),
            ("35mm active flag", dict(f35=1), "35mm Format Mode", "35mm格式模式", "35mm格式模式"),
            ("35mm forced size=4", dict(size=4), "35mm Format Mode", "35mm格式模式", "35mm格式模式"),
            ("Image Size M", dict(size=1), "Image Size to L", "图像尺寸", "影像尺寸"),
            ("Image Size S", dict(size=2), "Image Size to L", "图像尺寸", "影像尺寸"),
            ("Aspect out of range", dict(asp=7), "Image Size to L", "图像尺寸", "影像尺寸"),
            ("RAW-only", dict(raw=1), "JPEG or RAW+JPEG", "JPEG 或 RAW+JPEG", "JPEG 或 RAW+JPEG"),
            ("HEIF", dict(heif=1), "HEIF / TIFF", "HEIF / TIFF", "HEIF / TIFF"),
            ("TIFF live qual=5", dict(qual=5), "HEIF / TIFF", "HEIF / TIFF", "HEIF / TIFF"),
            ("TIFF snap qual=5", dict(snap_qual=5), "HEIF / TIFF", "HEIF / TIFF", "HEIF / TIFF"),
            ("AE Bracket drive=5", dict(drive=5), "CL/CH Drive", "CL/CH 连拍", "CL/CH 連拍"),
            ("Pixel Shift drive=12", dict(drive=12), "CL/CH Drive", "CL/CH 连拍", "CL/CH 連拍"),
            ("Live Multi-Exposure flag 0x0297C184", dict(multi_exp=1), "CL/CH Drive", "CL/CH 连拍", "CL/CH 連拍"),
        )

        for ver in ("2.50", "2.51"):
            gfx, composed = self.targets[ver]
            with self.subTest(version=ver):
                mu = self._create_cpu(gfx, composed)
                self._set_cam_state(mu)
                self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 2)  # arm RF 63
                self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 2)

                out_buf = 0x10040000
                for label, cam_kw, want_en, want_zhs, want_zht in blockers:
                    self._set_cam_state(mu, **cam_kw, lang=1)
                    # Parent row greyed out (gate == 1) + stock 0x02D61864 blocks opening drawer
                    self.assertEqual(self._call(mu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 1, label)
                    self.assertEqual(self._call(mu, VA_PARENT_CAN_ENTER, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 0, label)
                    # Badge reports OFF (0) & VA_GET_ROW_SIMPLE returns (val=0, gate=1)
                    self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 0, label)
                    mu.mem_write(out_buf, bytes(32))
                    _, rc = self._call(mu, VA_GET_ROW_SIMPLE, STOCK_KIND_SHOOTING_TAB, 17, out_buf)
                    _, _, r_val, r_gate = struct.unpack("<4I", mu.mem_read(out_buf + 4, 16))
                    self.assertEqual((rc, r_val, r_gate), (1, 0, 1), label)

                    # Inside drawer: OFF (0) allowed, RF 45/63/80 (1..3) skipped (gate == 2)
                    self.assertEqual(self._call(mu, VA_MENU_GATE, CUSTOM_SETP_RF_CROP, 0)[1], 0, label)
                    for opt in (1, 2, 3):
                        self.assertEqual(self._call(mu, VA_MENU_GATE, CUSTOM_SETP_RF_CROP, opt)[1], 2, label)

                    # Committing non-zero while disabled is rejected without mutating selected_idx (2)
                    seq_before = struct.unpack("<I", mu.mem_read(RF_STATE_VA + 4, 4))[0]
                    for bad_opt in (1, 3):
                        self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, bad_opt)
                        self.assertEqual(struct.unpack("<2I", mu.mem_read(RF_STATE_VA, 8)), (2, seq_before), label)

                    # Dynamic EN / ZH-Hans / ZH-Hant disable reasons (strictly 1-line for 36 px footer bar)
                    for lang_id, substr in ((1, want_en), (5, want_zhs), (6, want_zht)):
                        mu.mem_write(VA_UI_LANG, struct.pack("<I", lang_id))
                        e_va, _ = self._call(mu, VA_MSG_GET_ENTRY, MSG_RF_CROP_DISABLE)
                        nl, mw, lines = self._read_msg_entry(mu, e_va)
                        self.assertEqual((nl, mw), (1, 580), (label, lang_id))
                        self.assertIn(substr, lines[0], (label, lang_id, lines))

                    # Clear blocker -> immediate recovery to gate == 0 & RF 63 (2)
                    self._set_cam_state(mu)
                    self.assertEqual(self._call(mu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 0, label)
                    self.assertEqual(self._call(mu, VA_PARENT_CAN_ENTER, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 1, label)
                    self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 2, label)

                # Verify eligible Still P/S/A/M + CL/CH Continuous (drive=1) + RAW+JPEG (raw=2) + all 7 aspects
                for mode in (0x21, 0x22, 0x23, 0x24):
                    for drive in (0, 1):
                        for raw in (0, 2):
                            for qual in (0, 1, 2):
                                self._set_cam_state(mu, mode=mode, drive=drive, raw=raw, qual=qual, asp=(mode + drive) % 7)
                                self.assertEqual(self._call(mu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP)[1], 0)
                                self.assertEqual(self._call(mu, VA_MENU_GET, CUSTOM_SETP_RF_CROP)[1], 2)

                # Explicit commit OFF (0) while disabled IS allowed (safety escape hatch)
                self._set_cam_state(mu, f35=1)
                self._call(mu, VA_MENU_COMMIT, CUSTOM_SETP_RF_CROP, 0)
                self.assertEqual(struct.unpack("<I", mu.mem_read(RF_STATE_VA, 4))[0], 0)

    # ------------------------------------------------------------------
    # Test 5: Language Reload Immunity, 84-Case Help & DAT Glyph Audit
    # ------------------------------------------------------------------

    def test_05_language_reload_immunity_and_glyph_audit(self) -> None:
        from unicorn import UC_HOOK_MEM_READ

        for ver in ("2.50", "2.51"):
            gfx, composed = self.targets[ver]
            with self.subTest(version=ver):
                zh_s_chars = _extract_dat_bank_charset(gfx.dat_path, DAT_BANK_IDX_ZH_HANS, "拍摄设置")
                zh_t_chars = _extract_dat_bank_charset(gfx.dat_path, DAT_BANK_IDX_ZH_HANT, "拍攝設定")

                mu = self._create_cpu(gfx, composed, poison_lang_bank=True)
                self._set_cam_state(mu)

                # Trap ANY read inside [0x00F00000, 0x00F60000) to prove language-reload immunity
                lang_bank_reads: List[int] = []

                def on_lang_read(_uc, _access, address, _size, _value, _u):
                    lang_bank_reads.append(address)

                mu.hook_add(
                    UC_HOOK_MEM_READ,
                    on_lang_read,
                    begin=VA_LANG_BANK_BASE,
                    end=VA_LANG_BANK_BASE + VA_LANG_BANK_SIZE - 1,
                )

                # Language dispatch across EN, JA, DE, ZH-Hans, ZH-Hant, KO, AR, unknown
                for lang_id, want_title in (
                    (1, "DIGITAL CROP"),
                    (0, "DIGITAL CROP"),
                    (2, "DIGITAL CROP"),
                    (5, "数码裁切"),
                    (6, "數碼裁切"),
                    (12, "DIGITAL CROP"),
                    (22, "DIGITAL CROP"),
                    (99, "DIGITAL CROP"),
                ):
                    self._set_cam_state(mu, lang=lang_id)
                    e_va, _ = self._call(mu, VA_MSG_GET_ENTRY, MSG_RF_CROP_TITLE)
                    nl, mw, lines = self._read_msg_entry(mu, e_va)
                    self.assertEqual(lines, (want_title,))
                    self.assertEqual(self._call(mu, VA_MSG_NUM_LINES, MSG_RF_CROP_TITLE)[1], nl)
                    self.assertEqual(self._call(mu, VA_MSG_MAX_WIDTH, MSG_RF_CROP_TITLE)[1], mw)
                    # Stock VA_MSG_GET_LINE_UTF16 (0x063EFA40) reads line 0 directly through our hook!
                    str_ptr, _ = self._call(mu, VA_MSG_GET_LINE_UTF16, MSG_RF_CROP_TITLE, 0)
                    raw = bytes(mu.mem_read(str_ptr, 64))
                    got_line0 = raw[: raw.find(b"\x00\x00") + (raw.find(b"\x00\x00") & 1)].decode("utf-16le")
                    self.assertEqual(got_line0, want_title)

                    # Option labels always pure ASCII 1.3x / 1.8x / 2.3x
                    for mid, want_opt in (
                        (MSG_RF_CROP_45, "1.3x"),
                        (MSG_RF_CROP_63, "1.8x"),
                        (MSG_RF_CROP_80, "2.3x"),
                    ):
                        oe, _ = self._call(mu, VA_MSG_GET_ENTRY, mid)
                        onl, omw, olines = self._read_msg_entry(mu, oe)
                        self.assertEqual((onl, omw, olines), (1, 180, (want_opt,)))
                        self.assertEqual(self._call(mu, VA_MSG_NUM_LINES, mid)[1], 1)
                        self.assertEqual(self._call(mu, VA_MSG_MAX_WIDTH, mid)[1], 180)

                # Sweep ALL 7 aspects x 4 modes x 3 lang slots = 84 dynamic help queries
                help_ids = (MSG_RF_CROP_HELP_OFF, MSG_RF_CROP_HELP_45, MSG_RF_CROP_HELP_63, MSG_RF_CROP_HELP_80)
                for lang_id in (1, 5, 6):
                    for asp in range(7):
                        self._set_cam_state(mu, asp=asp, lang=lang_id)
                        for mi, mid in enumerate(help_ids):
                            w, h = self.dims[asp][mi]
                            e_va, _ = self._call(mu, VA_MSG_GET_ENTRY, mid)
                            nl, mw, lines = self._read_msg_entry(mu, e_va)
                            self.assertEqual((nl, mw), (1, 580))
                            self.assertEqual(self._call(mu, VA_MSG_NUM_LINES, mid)[1], 1)
                            self.assertEqual(self._call(mu, VA_MSG_MAX_WIDTH, mid)[1], 580)
                            self.assertIn(f"{w}x{h}", lines[0], (ver, lang_id, asp, mi, lines))
                            self.assertIn(f"{(w * h) / 1_000_000.0:.1f}MP", lines[0], (ver, lang_id, asp, mi, lines))
                            joined = "".join(lines)
                            if lang_id == 1:
                                self.assertTrue(all(0x20 <= ord(c) <= 0x7E for c in joined), lines)
                            elif lang_id == 5:
                                self.assertEqual({c for c in joined if ord(c) > 0x7E} - zh_s_chars, set(), lines)
                            else:
                                self.assertEqual({c for c in joined if ord(c) > 0x7E} - zh_t_chars, set(), lines)

                # Also verify existing Plan B custom MSG_IDs survive untouched (zero lang bank reads)
                for existing_mid, want_substr in (
                    (nm.MSG_RAW_A_TITLE, "INTERNAL RAW"),
                    (nm.MSG_SH180_TITLE, "180 DEG SHUTTER"),
                    (nm.MSG_FLOG2_SHARP_TITLE, "F-LOG2 SHARPNESS"),
                ):
                    e_va, _ = self._call(mu, VA_MSG_GET_ENTRY, existing_mid)
                    _, _, lines = self._read_msg_entry(mu, e_va)
                    self.assertIn(want_substr, lines[0])

                # Assert ZERO reads touched the poisoned [0x00F00000, 0x00F60000) language bank!
                self.assertEqual(lang_bank_reads, [], f"Read from poisoned lang bank: {lang_bank_reads[:5]}")

    # ------------------------------------------------------------------
    # Test 6: Real Section-6 UI Drawer & Footer Replay (0x060612DC / 0x06061414 / 0x060D8BE8)
    # ------------------------------------------------------------------

    def test_06_section6_ui_drawer_and_footer_replay(self) -> None:
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_CPACR_EL1,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X30,
        )

        for ver in ("2.50", "2.51"):
            gfx, composed = self.targets[ver]
            with self.subTest(version=ver):
                nm_info = composed["native_menu"]
                rf = nm_info["meta"]["rf_crop"]
                node_va = int(rf["node_va"], 16)

                mu = self._create_cpu(gfx, composed, poison_lang_bank=True, map_low_region=True)

                mu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
                mu.mem_write(0x025F4C28, struct.pack("<Q", VA_REC_MODE))
                mu.mem_write(0x029030D0, struct.pack("<Q", 0x02910000))
                mu.mem_write(0x02910000 + 0x74000 + 0x14CC, struct.pack("<I", 1))
                self._set_cam_state(mu, mode=0x21, drive=0, size=0, qual=1, asp=0, raw=0, heif=0, f35=0, lang=1)

                drawer_calls: List[Tuple[int, int]] = []
                back_calls: List[int] = []
                footer_msg_ids: List[int] = []

                def ui_hook(uc, addr, _sz, _u):
                    if addr < 0x00D00000 or addr in (
                        0x05FBA2A4,
                        0x05FBA140,
                        0x05FBA400,
                        0x05FF0C6C,
                        0x011F51C4,
                        0x011F51F0,
                        nm.VA_GET_SETTING,
                    ):
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x05FF358C:
                        uc.reg_write(UC_ARM64_REG_X0, 0x02750000)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x060EB490:
                        drawer_calls.append(
                            (uc.reg_read(UC_ARM64_REG_X0) & 0xFFFF, uc.reg_read(UC_ARM64_REG_X1) & 0xFFFF)
                        )
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x061468EC:
                        back_calls.append(addr)
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_FOOTER_SET_MSG:
                        footer_msg_ids.append(uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF)

                mu.hook_add(UC_HOOK_CODE, ui_hook)

                # A. Replay real enter_400 (0x060612DC) + style0_draw (0x06061414) on all 4 RF Crop drawer options
                want_helps = (MSG_RF_CROP_HELP_OFF, MSG_RF_CROP_HELP_45, MSG_RF_CROP_HELP_63, MSG_RF_CROP_HELP_80)
                for row_idx, want_help in enumerate(want_helps):
                    drawer_calls.clear()
                    back_calls.clear()
                    footer_msg_ids.clear()
                    mu.mem_write(0x025F26B8, struct.pack("<Q", node_va))
                    mu.mem_write(0x025F26B8 + 0x08, struct.pack("<H", CUSTOM_NODE_ID_RF_CROP))
                    mu.mem_write(0x025F26B8 + 0x0C, struct.pack("<I", row_idx))
                    mu.mem_write(0x025F26B8 + 0x10, struct.pack("<I", 0))
                    mu.mem_write(0x025F26B8 + 0x14, struct.pack("<I", 4))
                    mu.mem_write(0x025F26B8 + 0x18, struct.pack("<I", row_idx))
                    mu.mem_write(0x025F26B8 + 0x1AF0, struct.pack("<I", 1))
                    mu.mem_write(0x05ED7340 + 0x1C4, struct.pack("<I", 2))

                    self.assertEqual(self._call(mu, VA_ENTER_400, max_insns=5000000)[1], 1)
                    self.assertEqual(self._call(mu, 0x06017324)[1], 1)
                    self.assertEqual(self._call(mu, 0x06017624, 4)[1], 1)
                    self._call(mu, VA_STYLE0_DRAW, max_insns=5000000)

                    # Exact 4-option half-screen slide-over drawer at (235, 123), zero BACK pill, exact footer help
                    self.assertEqual(drawer_calls, [(235, 123)], (ver, row_idx))
                    self.assertEqual(back_calls, [], (ver, row_idx))
                    self.assertEqual(footer_msg_ids, [want_help], (ver, row_idx))

                # B. Replay SHOOTING SETTING (0x01983930) row 17 visual/footer lookup, grey-out check,
                #    and real Section-6 enter_400 + style0_draw + footer bar (0x060D81C8) replay
                for state_label, cam_kw, want_gate, want_grey, want_en_sub in (
                    ("enabled", dict(), 0, 0, "1.3x / 1.8x / 2.3x digital crop"),
                    ("disabled_35mm", dict(f35=1), 1, 1, "35mm Format Mode"),
                    ("disabled_size_m", dict(size=1), 1, 1, "Image Size to L"),
                ):
                    self._set_cam_state(mu, **cam_kw, lang=1)
                    got_gate = self._call(mu, VA_MENU_GATE, 0x0A, CUSTOM_ITEM_RF_CROP)[1]
                    self.assertEqual(got_gate, want_gate, state_label)
                    # Stock Section-6 row visual lookup (0x02D58D94(0x84, row=17, slot=3)) returns MSG_RF_CROP_DISABLE
                    got_vis3 = self._call(mu, VA_GET_ROW_VISUAL, STOCK_KIND_SHOOTING_TAB, 17, 3)[1]
                    self.assertEqual(got_vis3, MSG_RF_CROP_DISABLE, state_label)

                    # Replay real enter_400 (0x060612DC), 0x0601FE8C(2) grey-out check, 0x06019214(1, 2, 4)
                    # page-3 row-2 footer lookup, style0_draw (0x06061414), and footer bar (0x060D81C8)
                    footer_msg_ids.clear()
                    mu.mem_write(0x025F26B8, struct.pack("<Q", VA_SHOOTING_TAB_NODE))
                    mu.mem_write(0x025F26B8 + 0x08, struct.pack("<H", STOCK_KIND_SHOOTING_TAB))
                    mu.mem_write(0x025F26B8 + 0x0C, struct.pack("<I", 17))
                    mu.mem_write(0x025F26B8 + 0x10, struct.pack("<I", 16))
                    mu.mem_write(0x025F26B8 + 0x14, struct.pack("<I", 18))
                    mu.mem_write(0x025F26B8 + 0x18, struct.pack("<I", 17))
                    mu.mem_write(0x025F26B8 + 0x1AF0, struct.pack("<I", 0))
                    mu.mem_write(0x05ED7340 + 0x1C4, struct.pack("<I", 2))
                    self.assertEqual(self._call(mu, VA_ENTER_400, max_insns=5000000)[1], 1)
                    # Stock Section-6 grey-out check (0x0601FE8C(row=2) -> 0x0601FF20): 0=white, 1=greyed out
                    is_grey = self._call(mu, VA_GREY_ROW_CHECK, 2, max_insns=500000)[1]
                    self.assertEqual(is_grey, want_grey, (ver, state_label))
                    # Stock Section-6 row-slot visual resolver (called by footer 0x0601E324) resolves row 17 -> 0x0CE1
                    self.assertEqual(
                        self._call(mu, 0x06019214, 1, 2, 4, max_insns=500000)[1],
                        MSG_RF_CROP_DISABLE,
                        (ver, state_label),
                    )
                    # Verify resolved 0x0CE1 footer string matches live enabled/disabled camera state
                    e_va, _ = self._call(mu, VA_MSG_GET_ENTRY, MSG_RF_CROP_DISABLE)
                    nl, mw, lines = self._read_msg_entry(mu, e_va)
                    self.assertEqual((nl, mw), (1, 580))
                    self.assertIn(want_en_sub, lines[0], (ver, state_label, lines))
                    # Crash-free replay of full Section-6 style0_draw & footer bar
                    self._call(mu, VA_STYLE0_DRAW, max_insns=5000000)
                    self._call(mu, 0x060D81C8, 0, 0, max_insns=500000)


if __name__ == "__main__":
    unittest.main()
