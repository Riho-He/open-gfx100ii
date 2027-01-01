"""Exhaustive offline Unicorn ARM64 E2 tests for Plan B Native Menu & In-Camera Switches.

Exercises the real compiled AArch64 hooks, zero-clobber table selector stubs, runtime guards,
stock Section-4/5 menu traversal engine, and Section-6 UTF-16LE message engine on decoded
official GFX100 II v2.50 and v2.51 firmware. Zero camera I/O; zero NVRAM writes.
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.aarch64 import decode_bl_target
from src.customizer.engine import PLAN_B_IDS, compose_custom_manifest, verify_custom_in_unicorn
from src.firmware_dat import load_firmware_image
from src.flog2c_cinema import extract_eterna_flog2_sharpness, load_iq_tuning_db
from src.hdmi_monitor.builder import HDMI_SITE
from src.native_menu.builder import (
    CACHED_MENU_INFO_CMPS,
    CAVITY_BASE,
    CAVITY_END,
    CUSTOM_ITEM_FLOG2_SHARP,
    CUSTOM_ITEM_RAW_A,
    CUSTOM_ITEM_SH180,
    CUSTOM_NODE_ID_FLOG2_SHARP,
    CUSTOM_NODE_ID_RAW_A,
    CUSTOM_NODE_ID_SH180,
    STOCK_KIND_MOVIE_TAB,
    CUSTOM_PIXEL_OG43,
    CUSTOM_SETP_FLOG2_SHARP,
    CUSTOM_SETP_RAW_A,
    CUSTOM_SETP_SH180,
    ICON_OG_HUD_OL,
    ICON_OG_HUD_PLAIN,
    ICON_OG_QMENU,
    ICON_OG_REC_OL,
    ICON_OG_SHORT,
    ICON_OG_WIDE,
    MOVIE_CCD_PAIRS_SITES,
    MSG_FLOG2_SHARP_ETRN_OPT,
    MSG_FLOG2_SHARP_ETRN_SHORT,
    MSG_FLOG2_SHARP_HALF_OPT,
    MSG_FLOG2_SHARP_HALF_SHORT,
    MSG_FLOG2_SHARP_HELP,
    MSG_FLOG2_SHARP_TITLE,
    MSG_FLOG2_SHARP_ZERO_OPT,
    MSG_FLOG2_SHARP_ZERO_SHORT,
    MSG_OG_OPT,
    MSG_OG_RES,
    MSG_OG_SHORT,
    MSG_RAW_A_HELP,
    MSG_RAW_A_TITLE,
    MSG_SH180_HELP,
    MSG_SH180_TITLE,
    NATIVE_MENU_MAGIC,
    OFF_COMMIT_CNT,
    OFF_FLOG2_SHARP,
    OFF_OG_4X3_ACT,
    OFF_RAW_A_EN,
    OFF_SEC5_INST,
    OFF_SEC6_INST,
    OFF_SH180_EN,
    OG_SEC4_TABLES,
    OG_SEC6_WIDGET_ICON_PATCHES,
    STATE_VA,
    STOCK_ICON_48K_OL,
    STOCK_ICON_48K_PLAIN,
    STOCK_ICON_REC_48K_OL,
    STOCK_MSG_OFF_OPT,
    STOCK_MSG_OFF_SHORT,
    STOCK_MSG_ON_OPT,
    STOCK_MSG_ON_SHORT,
    STOCK_MSG_QMENU_MOVIE_MODE_HDR,
    STOCK_WORD_IS_MODE15_CMP,
    STOCK_WORD_SUBLCD_BMP_LDR,
    SUBLCD_GLYPH_48K,
    VA_GET_SETTING,
    VA_ICON_GET_DATA,
    VA_ICON_GET_HEIGHT,
    VA_ICON_GET_TYPE,
    VA_ICON_GET_WIDTH,
    VA_IS_MODE15_CMP,
    VA_LIVE_HS_MOVIE,
    VA_LIVE_MOVIE_FMT,
    VA_LIVE_MOVIE_FPS,
    VA_MENU_COMMIT,
    VA_MENU_GATE,
    VA_MENU_GET,
    VA_MOVIE_CCD_PAIRS,
    VA_MOVIE_PIXEL_NODE,
    VA_MOVIE_TAB_NODE,
    VA_MSG_GET_ENTRY,
    VA_MSG_MAX_WIDTH,
    VA_MSG_NUM_LINES,
    VA_OG_MOVIE_CTX_FMT_V250,
    VA_OG_RECMV_SAC_FMT,
    VA_OG_RULE_1418EC0_FMT,
    VA_OG_SENSOR_FMT_V250,
    VA_PIXEL_FROM_SIZE_ASP,
    VA_QMENU_MOVIE_MODE_NODE,
    VA_RAW_CLOSE,
    VA_RULE_ENGINE,
    VA_SH180_B_SELECT,
    VA_SH180_SELECT,
    VA_SH180_SUBMIT,
    VA_SUBLCD_BMP_LDR,
    VA_VALUE_MAPPER,
    VA_VALUE_MAPPER_ERR,
    VA_WRITE_MOVIE_ASPECT,
    VA_WRITE_MOVIE_ASPECT2,
    VA_WRITE_MOVIE_SIZE,
)
from src.native_menu.ffvg_icons import build_og_sublcd_bitmap
from src.raw_a.builder import (
    BSS_BASE as RAW_BSS_BASE,
    FW_PROFILES as RAW_FW_PROFILES,
    RA5A_MAGIC,
    RA10_SD_FAIL_LIMIT,
    VA_CCD_ID,
    VA_MOVIE_CTX_PTR,
    VA_RECMR_POOL_TBL,
    VA_RECMR_PROFILE,
    VA_RECMR_RING_PTRS,
    VA_UI_MOVIE_FPS,
    compile_raw_a_recorder,
)
from src.video_layout import video_layout

# Real stock firmware entry points (all delta = 0 between v2.50 and v2.51)
VA_IS_CAT1_NODE = 0x011F3BE8
VA_GET_MENU_NODE = 0x013CFE38
STOCK_WORD_IS_CAT1 = 0x2A0003E6
VA_SET_SETTING = 0x011F35DC
VA_SET_SETTING_IMPL = 0x01392F30
VA_COUNT_CHILDREN = 0x02D655E8
VA_GET_ROW_SIMPLE = 0x02D5867C
VA_MSG_GET_LINE_UTF16 = 0x063EFA40
VA_LANG_BANK_PTR = 0x068B2060
VA_LANG_BANK_BASE = 0x00F00000
VA_LIVE_MOVIE_SIZE = 0x0297C13C
VA_LIVE_MOVIE_ASPECT = 0x0297C144
VA_LIVE_MOVIE_ASPECT2 = 0x0297C5FC
VA_ICON_GET_CLASS = 0x063EF99C
VA_FFVG_PARSE = 0x01574B58

RET_TRAP = 0x02701000
STACK_TOP = 0x02800000


def _read_utf16le_z(uc, ptr: int, max_chars: int = 128) -> str:
    raw = bytes(uc.mem_read(ptr, max_chars * 2))
    chars = []
    for i in range(0, len(raw), 2):
        cu = struct.unpack_from("<H", raw, i)[0]
        if cu == 0:
            break
        chars.append(chr(cu))
    return "".join(chars)


@unittest.skipUnless(
    os.getenv("GFX_FIRMWARE_DIR") and importlib.util.find_spec("unicorn"),
    "Set GFX_FIRMWARE_DIR and install Unicorn for offline Plan B ARM64 E2 replay",
)
class TestNativeMenuPlanB(unittest.TestCase):
    """End-to-end Unicorn ARM64 E2 verification across GFX100 II v2.50 and v2.51."""

    @classmethod
    def setUpClass(cls) -> None:
        folder = Path(os.environ["GFX_FIRMWARE_DIR"])
        cls.et = load_firmware_image("eterna55", firmware_dir=folder)
        cls.targets = []
        for version in ("2.50", "2.51"):
            dat_name = f"GFX100II_v{version}_GXUP0006.DAT"
            if version == "2.51" and not (folder / dat_name).is_file():
                continue
            gfx = load_firmware_image(f"gfx100ii-{version}", firmware_dir=folder)
            raw_compiled = compile_raw_a_recorder(gfx, version=version)
            composed = compose_custom_manifest(gfx, cls.et, version, list(PLAN_B_IDS), cached_raw=raw_compiled)
            cls.targets.append((version, gfx, raw_compiled, composed))
        assert cls.targets, "No GFX100 II firmware images found in GFX_FIRMWARE_DIR"

    def _boot_plan_b_cpu(self, gfx, composed):
        """Map decoded firmware + Plan B payload + run real Section-5 & Section-6 boot installers."""
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X19, UC_ARM64_REG_X30

        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0x00D00000, 0x06300000)  # 0x00D00000..0x07000000 (cavity + lang bank + s4/s5/s6)
        for addr, blob in gfx.regions:
            cpu.mem_write(addr, blob)

        # Apply Section-4 patch words + [0x00DB1000, ...) RAM payload
        for w in composed["words"]:
            got = struct.unpack("<I", cpu.mem_read(w["address"], 4))[0]
            self.assertEqual(got, w["old"], f"Stock mismatch @ {w['address']:#x}")
            cpu.mem_write(w["address"], struct.pack("<I", w["new"]))
        for p in composed["payload_blobs"]:
            addr = int(p["address"])
            blob = p["bytes"]
            self.assertGreaterEqual(addr, CAVITY_BASE)
            self.assertLessEqual(addr + len(blob), CAVITY_END)
            cpu.mem_write(addr, blob)

        # Stub only the two firmware decompression loaders to return 0 (success)
        layout = video_layout(gfx, composed["version"])
        for loader in (composed["original_target"], layout.sec6_loader_target):
            cpu.mem_write(loader, struct.pack("<II", 0x52800000, 0xD65F03C0))  # mov w0, #0; ret

        # Run real Section-5 boot hook site and real Section-6 boot hook site
        for site in (composed["boot_site"], layout.sec6_hook_addr):
            cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
            cpu.reg_write(UC_ARM64_REG_X19, 0x13572468)
            cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
            cpu.emu_start(site, site + 4, count=200000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), site + 4)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19), 0x13572468)

        # Verify boot install status & restored stock pair54/55
        st = struct.unpack("<8I", cpu.mem_read(STATE_VA, 32))
        self.assertEqual(st[0], NATIVE_MENU_MAGIC)
        self.assertEqual(st[6], 1, "sec5_installed must be 1 after boot")
        self.assertEqual(st[7], 1, "sec6_installed must be 1 after boot")
        pair54_55 = struct.unpack("<4I", cpu.mem_read(VA_MOVIE_CCD_PAIRS + 54 * 8, 16))
        self.assertEqual(pair54_55, (356, 356, 355, 355), "Stock 35mm 4.8K 3:2 CCD pair54/55 must stay stock")
        return cpu

    def _call(self, cpu, pc: int, *args: int, max_insns: int = 50000) -> int:
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X30,
        )

        regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3)
        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
        cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
        for r, v in zip(regs, args):
            cpu.reg_write(r, v)
        cpu.emu_start(pc, RET_TRAP, count=max_insns)
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), RET_TRAP, f"Call to {pc:#x} did not return cleanly")
        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP, f"SP imbalance after {pc:#x}")
        return cpu.reg_read(UC_ARM64_REG_X0)

    def test_1_boot_install_fail_closed_and_partial_subsets(self) -> None:
        for version, gfx, raw_compiled, composed in self.targets:
            with self.subTest(version=version, subset="plan-b-7in1"):
                rep = verify_custom_in_unicorn(composed)
                self.assertTrue(rep["ok"], rep)
            for partial in (
                ["native-menu", "raw-a"],
                ["native-menu", "og-24p"],
                ["native-menu", "og-24p", "shutter-180"],
                ["native-menu", "oversampled-4k"],
                ["native-menu", "shutter-180"],
                ["native-menu"],
            ):
                with self.subTest(version=version, subset="+".join(partial)):
                    sub_comp = compose_custom_manifest(gfx, self.et, version, partial, cached_raw=raw_compiled)
                    rep = verify_custom_in_unicorn(sub_comp)
                    self.assertTrue(rep["ok"], rep)

    def test_loader_errors_never_write_either_overlay(self):
        from unicorn import UC_HOOK_MEM_WRITE
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                layout = video_layout(gfx, version)
                stores = []
                for start, blob in gfx.regions[1:3]:
                    cpu.hook_add(UC_HOOK_MEM_WRITE, lambda _u, _kind, a, *_: stores.append(a),
                                 begin=start, end=start + len(blob) - 1)
                for site, target in ((composed["boot_site"], composed["original_target"]),
                                     (layout.sec6_hook_addr, layout.sec6_loader_target)):
                    for rc, insn in ((1, 0x52800020), (0xFFFFFFFF, 0x12800000)):
                        # Replace the success stub's MOV. Invalidate the translated
                        # block so that reloads cannot reuse the first return code.
                        cpu.mem_write(target, struct.pack("<I", insn))
                        cpu.ctl_remove_cache(target, target + 8)
                        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                        cpu.emu_start(site, site + 4, count=300000)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), site + 4)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF, rc)
                        self.assertEqual(stores, [], (version, site, rc))

    def test_2_native_menu_engine_traversal(self) -> None:
        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                nm = composed["native_menu"]
                node_raw_a_va = int(nm["meta"]["node_raw_a_va"], 16)
                node_sh180_va = int(nm["meta"]["node_sh180_va"], 16)
                node_sharp_va = int(nm["meta"]["node_flog2_sharp_va"], 16)

                # 1. get_menu_node (0x013CFE38) resolves custom nodes & stock MOVIE_TAB_MOVIE
                children = struct.unpack("<Q", cpu.mem_read(VA_MOVIE_TAB_NODE + 32, 8))[0]
                for row, node, setp, tag in (
                    (24, node_raw_a_va, CUSTOM_SETP_RAW_A, CUSTOM_NODE_ID_RAW_A),
                    (25, node_sh180_va, CUSTOM_SETP_SH180, CUSTOM_NODE_ID_SH180),
                    (26, node_sharp_va, CUSTOM_SETP_FLOG2_SHARP, CUSTOM_NODE_ID_FLOG2_SHARP),
                ):
                    self.assertEqual(struct.unpack("<Q", cpu.mem_read(children + row * 16 + 8, 8))[0], node)
                    fmt = struct.unpack("<4I4Q2I", cpu.mem_read(node, 56))
                    self.assertEqual(fmt[:4], (STOCK_KIND_MOVIE_TAB, 0, setp, 8))
                    self.assertEqual((fmt[5], fmt[8]), (VA_MOVIE_TAB_NODE, tag))
                self.assertEqual(gfx.read(VA_GET_MENU_NODE, 4), bytes(cpu.mem_read(VA_GET_MENU_NODE, 4)))
                self.assertEqual(self._call(cpu, VA_GET_MENU_NODE, 0x08A), VA_MOVIE_TAB_NODE)

                # 2. value_mapper (0x013CFB60) identity-maps custom SETP IDs and clears error flag
                for setp, val in ((CUSTOM_SETP_RAW_A, 1), (CUSTOM_SETP_SH180, 0), (CUSTOM_SETP_FLOG2_SHARP, 3)):
                    cpu.mem_write(VA_VALUE_MAPPER_ERR, struct.pack("<I", 1))
                    self.assertEqual(self._call(cpu, VA_VALUE_MAPPER, setp, val), val)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_VALUE_MAPPER_ERR, 4))[0], 0)

                # 3. count_children (0x02D655E8) sees 27 MOVIE_TAB rows, 14 MOVIE_PIXEL rows, 2/2/4 switch rows
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, VA_MOVIE_TAB_NODE, 0), 27)
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, VA_MOVIE_PIXEL_NODE, 0), 14)
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, node_raw_a_va, 0), 2)
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, node_sh180_va, 0), 2)
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, node_sharp_va, 0), 4)

                # 4. get_row_simple (0x02D5867C) walks real MOVIE_TAB_MOVIE -> GATE -> child -> GET
                out_buf = 0x02700400
                for row_idx, want_setp, want_item, state_off, vals in (
                    (24, CUSTOM_SETP_RAW_A, CUSTOM_ITEM_RAW_A, OFF_RAW_A_EN, (1, 0, 1)),
                    (25, CUSTOM_SETP_SH180, CUSTOM_ITEM_SH180, OFF_SH180_EN, (1, 0, 1)),
                    (26, CUSTOM_SETP_FLOG2_SHARP, CUSTOM_ITEM_FLOG2_SHARP, OFF_FLOG2_SHARP, (1, 0, 2, 3, 1)),
                ):
                    for live_val in vals:
                        cpu.mem_write(STATE_VA + state_off, struct.pack("<I", live_val))
                        cpu.mem_write(out_buf, bytes(0x40))
                        rc = self._call(cpu, VA_GET_ROW_SIMPLE, 0x08A, row_idx, out_buf)
                        self.assertEqual(rc, 1)
                        fields = struct.unpack("<7I", cpu.mem_read(out_buf, 28))
                        self.assertEqual(fields[1], want_setp)
                        self.assertEqual(fields[2], want_item)
                        self.assertEqual(fields[3], live_val)
                        self.assertEqual(fields[4], 0)  # gate_status == 0 (visible & selectable)
                        self.assertEqual(fields[6], 1)  # has_children == 1

                # 5. Inspect visual entries of custom nodes & MOVIE_PIXEL row 13 (4:3 OPEN GATE)
                raw_vis_va = struct.unpack("<Q", cpu.mem_read(node_raw_a_va + 0x28, 8))[0]
                v_on = struct.unpack("<4Q", cpu.mem_read(raw_vis_va, 32))
                v_off = struct.unpack("<4Q", cpu.mem_read(raw_vis_va + 0x60, 32))
                self.assertEqual(v_on, (MSG_RAW_A_TITLE, STOCK_MSG_ON_SHORT, STOCK_MSG_ON_OPT, MSG_RAW_A_HELP))
                self.assertEqual(v_off, (MSG_RAW_A_TITLE, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT, MSG_RAW_A_HELP))

                pix_ch_va, pix_vis_va = struct.unpack("<2Q", cpu.mem_read(VA_MOVIE_PIXEL_NODE + 0x20, 16))
                pix13_id = struct.unpack("<I", cpu.mem_read(pix_ch_va + 13 * 16, 4))[0]
                pix13_vis = struct.unpack("<4Q", cpu.mem_read(pix_vis_va + 13 * 0x60, 32))
                self.assertEqual(pix13_id, CUSTOM_PIXEL_OG43)
                self.assertEqual(pix13_vis[1:], (ICON_OG_WIDE, ICON_OG_SHORT, MSG_OG_RES))

    def test_3_section6_string_engine_and_language_reload_immunity(self) -> None:
        expected_texts = {
            MSG_RAW_A_TITLE: (400, ("INTERNAL RAW (RAW-A)",)),
            MSG_RAW_A_HELP: (580, ("12-bit Internal RAW to CFexpress",)),
            MSG_OG_OPT: (340, ("4:3 OPEN GATE",)),
            MSG_OG_RES: (580, ("3840 x 2880",)),
            MSG_OG_SHORT: (120, ("4:3 OG",)),
            MSG_SH180_TITLE: (400, ("180 DEG SHUTTER",)),
            MSG_SH180_HELP: (580, ("Auto 180-deg shutter in Movie S/M",)),
            MSG_FLOG2_SHARP_TITLE: (400, ("F-LOG2 SHARPNESS",)),
            MSG_FLOG2_SHARP_HELP: (580, ("F-Log2 / F-Log2 C base sharpness",)),
            MSG_FLOG2_SHARP_ETRN_SHORT: (120, ("ETRN",)),
            MSG_FLOG2_SHARP_ETRN_OPT: (340, ("ETERNA",)),
            MSG_FLOG2_SHARP_HALF_SHORT: (120, ("HALF",)),
            MSG_FLOG2_SHARP_HALF_OPT: (340, ("HALF",)),
            MSG_FLOG2_SHARP_ZERO_SHORT: (120, ("ZERO",)),
            MSG_FLOG2_SHARP_ZERO_OPT: (340, ("ZERO",)),
        }
        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.mem_write(VA_LANG_BANK_PTR, struct.pack("<Q", VA_LANG_BANK_BASE))

                # Seed stock language bank entries (including IDs sharing custom high bytes
                # 0x03/0x0A/0x13 to prove the high-byte bitmap never false-matches stock!)
                stock_entries = (
                    (0x04DF, 180, "MOVIE MODE"),
                    (0x031E, 220, "STOCK 031E"),
                    (0x0A85, 240, "STOCK 0A85"),
                    (0x1336, 260, "STOCK 1336"),
                )
                for idx, (sid, maxw_s, text_s) in enumerate(stock_entries):
                    stock_entry_va = VA_LANG_BANK_BASE + sid * 16
                    stock_desc_va = VA_LANG_BANK_BASE + 0x20000 + idx * 32
                    stock_str_va = VA_LANG_BANK_BASE + 0x21000 + idx * 64
                    cpu.mem_write(stock_str_va, (text_s + "\x00").encode("utf-16le"))
                    cpu.mem_write(stock_desc_va, struct.pack("<QHHI", stock_str_va, 100, 100, 0))
                    cpu.mem_write(stock_entry_va, struct.pack("<HBB4xQ", maxw_s, 1, 0, stock_desc_va))

                def verify_all_custom_strings() -> None:
                    for mid, (want_maxw, want_lines) in expected_texts.items():
                        nlines = self._call(cpu, VA_MSG_NUM_LINES, mid) & 0xFFFFFFFF
                        maxw = self._call(cpu, VA_MSG_MAX_WIDTH, mid) & 0xFFFFFFFF
                        entry_va = self._call(cpu, VA_MSG_GET_ENTRY, mid)
                        self.assertEqual(nlines, len(want_lines), (version, hex(mid)))
                        self.assertEqual(maxw, want_maxw, (version, hex(mid)))
                        self.assertNotEqual(entry_va, 0, (version, hex(mid)))
                        for idx, want_s in enumerate(want_lines):
                            # Execute real stock 0x063EFA40 -> 0x063F4DD8 -> 0x063F4DB4 chain!
                            u16_ptr = self._call(cpu, VA_MSG_GET_LINE_UTF16, mid, idx)
                            self.assertNotEqual(u16_ptr, 0, (version, hex(mid), idx))
                            got_s = _read_utf16le_z(cpu, u16_ptr)
                            self.assertEqual(got_s, want_s)
                            self.assertNotIn("ram", got_s.lower(), (version, hex(mid), got_s))
                            self.assertNotIn("nvram", got_s.lower(), (version, hex(mid), got_s))

                # Pass 1: initial language bank
                verify_all_custom_strings()
                for sid, maxw_s, text_s in stock_entries:
                    self.assertEqual(self._call(cpu, VA_MSG_NUM_LINES, sid) & 0xFFFFFFFF, 1)
                    self.assertEqual(self._call(cpu, VA_MSG_MAX_WIDTH, sid) & 0xFFFFFFFF, maxw_s)
                    self.assertEqual(
                        _read_utf16le_z(cpu, self._call(cpu, VA_MSG_GET_LINE_UTF16, sid, 0)),
                        text_s,
                    )
                # 64-bit safety: upper bits set must NOT match low-16-bit custom MSG_IDs
                self.assertEqual(self._call(cpu, VA_MSG_GET_ENTRY, (1 << 32) | MSG_RAW_A_TITLE), 0)
                self.assertEqual(self._call(cpu, VA_MSG_GET_ENTRY, 0xFF00031D), 0)

                # Pass 2: clobber ENTIRE [0x00F00000, 0x00F60000) language bank (simulating runtime language switch)
                cpu.mem_write(VA_LANG_BANK_BASE, b"\xAA" * 0x60000)
                verify_all_custom_strings()

    def test_4_ram_only_switches_zero_nvram_and_runtime_bypass(self) -> None:
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X30,
        )

        for version, gfx, raw_compiled, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.mem_map(0x40000000, 0x00100000)
                cpu.mem_map(0x08000000, 0x00020000)

                nvram_hits = []
                opened_paths = []
                closed_fds = []
                post_close_args = []
                dump_result = 0
                ext_calls = RAW_FW_PROFILES[version]["external_calls"]

                def hook_code(uc, addr, _sz, _u):
                    if addr in (VA_SET_SETTING, VA_SET_SETTING_IMPL):
                        nvram_hits.append(addr)
                        uc.emu_stop()
                    elif addr == ext_calls["fw_recmvf_dmac_copy"]:
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_recmvf_post_close"]:
                        post_close_args.append(uc.reg_read(UC_ARM64_REG_X0))
                        uc.reg_write(UC_ARM64_REG_X0, 0x1234)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_fs_close_nondcf"]:
                        closed_fds.append(uc.reg_read(UC_ARM64_REG_X0))
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_sd_dump_buf"]:
                        uc.reg_write(UC_ARM64_REG_X0, dump_result)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_tick_ms"]:
                        uc.reg_write(UC_ARM64_REG_X0, 2000)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == ext_calls["fw_fs_open_nondcf"]:
                        mode_arg = uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                        if mode_arg == 0:
                            uc.reg_write(UC_ARM64_REG_X0, 1)
                        else:
                            path_ptr = uc.reg_read(UC_ARM64_REG_X0)
                            opened_paths.append(bytes(uc.mem_read(path_ptr, 13)).decode("ascii", "replace"))
                            uc.mem_write(uc.reg_read(UC_ARM64_REG_X3), struct.pack("<I", 99))
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

                cpu.hook_add(UC_HOOK_CODE, hook_code)

                # Seed idle RAW-A BSS & recorder metadata
                def seed_raw_bss(stopped: int = 0, stream_state: int = 0) -> None:
                    cpu.mem_write(RAW_BSS_BASE, bytes(0x80))
                    cpu.mem_write(RAW_BSS_BASE + 0x00, struct.pack("<I", RA5A_MAGIC))
                    cpu.mem_write(RAW_BSS_BASE + 0x14, struct.pack("<I", 3))  # stale sd_failures
                    cpu.mem_write(RAW_BSS_BASE + 0x18, struct.pack("<I", stopped))
                    cpu.mem_write(RAW_BSS_BASE + 0x20, struct.pack("<I", stream_state))
                    cpu.mem_write(RAW_BSS_BASE + 0x30, struct.pack("<I", 348))
                    cpu.mem_write(RAW_BSS_BASE + 0x34, struct.pack("<I", 1))
                    cpu.mem_write(RAW_BSS_BASE + 0x5C, struct.pack("<I", 17_635_968))
                    pool_ptr = 0x03800000
                    ent_va = VA_RECMR_POOL_TBL + (10 * 26 + 0x0F) * 32
                    cpu.mem_write(VA_RECMR_PROFILE, struct.pack("<I", 10))
                    cpu.mem_write(VA_CCD_ID, struct.pack("<I", 348))
                    cpu.mem_write(ent_va, struct.pack("<IIQ", 7, 0, pool_ptr))
                    cpu.mem_write(pool_ptr + 24, struct.pack("<I", 225 * 1024 * 1024))
                    for si in range(7):
                        cpu.mem_write(pool_ptr + si * 48 + 8, struct.pack("<Q", 0x1_0000_0000 + si * 0x10000000))
                    aav_hdr = 0x40010000
                    cpu.mem_write(VA_RECMR_RING_PTRS + 0x0F * 8, struct.pack("<Q", aav_hdr))
                    cpu.mem_write(aav_hdr, struct.pack("<4I", 0, 0, 0, 7))
                    cpu.mem_write(VA_MOVIE_CTX_PTR, struct.pack("<Q", 0x08000000))
                    cpu.mem_write(0x08000000 + 0x3FA0, struct.pack("<I", 2))
                    cpu.mem_write(VA_UI_MOVIE_FPS, struct.pack("<I", 2))

                raw_syms = raw_compiled["linked"]["symbols"]
                seed_raw_bss(stopped=0, stream_state=0)

                # Turn RAW-A OFF via real MENU_COMMIT -> ZERO NVRAM writes, st->stopped == 1, recorder bypassed
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 0)
                self.assertEqual(nvram_hits, [])
                self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RAW_A), 0)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x18, 4))[0], 1)
                self._call(cpu, raw_syms["ra10_hook_recmvf_dmac_copy"], 0)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x20, 4))[0], 0)
                self.assertEqual(opened_paths, [])

                # Turn RAW-A ON via real MENU_COMMIT -> ZERO NVRAM writes, st->stopped == 0, sd_failures cleared, arms cleanly
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 1)
                self.assertEqual(nvram_hits, [])
                self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RAW_A), 1)
                sd_fail, stopped = struct.unpack("<2I", cpu.mem_read(RAW_BSS_BASE + 0x14, 8))
                self.assertEqual((sd_fail, stopped), (0, 0))
                self._call(cpu, raw_syms["ra10_hook_recmvf_dmac_copy"], 0)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x20, 4))[0], 1)
                self.assertEqual(len(opened_paths), 1)

                # Active-clip safety: turning OFF while stream_state != 0 must NOT disrupt st->stopped mid-clip
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 0)
                self.assertEqual(nvram_hits, [])
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_RAW_A_EN, 4))[0], 0)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x18, 4))[0], 0)

                # Shutter-180 switch via real MENU_COMMIT -> ZERO NVRAM writes + dynamic gate at 0x016EBCBC
                for en, want_target in ((0, VA_SH180_SUBMIT), (1, VA_SH180_SELECT), (0, VA_SH180_SUBMIT)):
                    self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_SH180, en)
                    self.assertEqual(nvram_hits, [])
                    self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_SH180), en)
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.emu_start(VA_SH180_B_SELECT, want_target, count=20)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), want_target, (version, en))

                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_COMMIT_CNT, 4))[0], 6)

                # Use the actual final BL after both installers, including RAW's
                # own drain, metadata finalization, close return and idle publish.
                close = decode_bl_target(VA_RAW_CLOSE, struct.unpack("<I", cpu.mem_read(VA_RAW_CLOSE, 4))[0])
                self.assertIsNotNone(close)
                arm = raw_syms["ra10_hook_recmvf_dmac_copy"]

                def finish(expected_stop):
                    self.assertEqual(self._call(cpu, close, 0x08000000, max_insns=500000), 0x1234)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x20, 4))[0], 0)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x18, 4))[0], expected_stop)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(0x4001000C, 4))[0], 7)
                    self.assertEqual(closed_fds, [99] * len(opened_paths))
                    self.assertEqual(post_close_args, [0x08000000] * len(opened_paths))

                finish(1)
                self._call(cpu, arm, 0)
                self.assertEqual(len(opened_paths), 1, "OFF must persist to the next capture")
                self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_RAW_A), 0)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 1)
                self._call(cpu, arm, 0)
                self.assertEqual(len(opened_paths), 2)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 0)
                self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_RAW_A, 1)
                finish(0)  # OFF then ON while busy cancels the pending stop.
                self._call(cpu, arm, 0)
                self.assertEqual(len(opened_paths), 3)
                cpu.mem_write(RAW_BSS_BASE + 0x14, struct.pack("<I", RA10_SD_FAIL_LIMIT - 1))
                dump_result = 1
                finish(1)  # Menu still ON. A failed metadata write must latch the recorder stop.
                self._call(cpu, arm, 0)
                self.assertEqual(len(opened_paths), 3)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(RAW_BSS_BASE + 0x14, 4))[0], RA10_SD_FAIL_LIMIT)
                self.assertEqual(nvram_hits, [])

    def test_5_independent_open_gate_nvram_isolation_and_all_26_stubs(self) -> None:
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_NZCV,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X5,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X21,
            UC_ARM64_REG_X22,
            UC_ARM64_REG_X30,
        )

        all_gprs = [getattr(__import__("unicorn.arm64_const", fromlist=[f"UC_ARM64_REG_X{i}"]), f"UC_ARM64_REG_X{i}") for i in range(29)]

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                shift = 8 if version == "2.51" else 0
                layout = video_layout(gfx, version)
                nm = composed["native_menu"]

                movie_format_box = [0]  # 0=GF, 1=Premista, 2=35mm, 3=Anamorphic
                stock_commits = []
                nvram_sets = []

                def env_hook(uc, addr, _sz, _u):
                    if addr == VA_GET_SETTING:
                        setp = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        val = movie_format_box[0] if setp == 0x8D4 else 0
                        uc.reg_write(UC_ARM64_REG_X0, val)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_SET_SETTING:
                        setp = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        val = uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                        nvram_sets.append((setp, val))
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_MENU_COMMIT + 4:
                        # Record every (setp_id, val) that reaches stock NVRAM commit!
                        # Note nm_hook_commit already ran `stp x29, x30, [sp, #-0x90]!`
                        setp = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        val = uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                        stock_commits.append((setp, val))
                        sp = uc.reg_read(UC_ARM64_REG_SP)
                        x29, x30 = struct.unpack("<2Q", uc.mem_read(sp, 16))
                        uc.reg_write(UC_ARM64_REG_SP, sp + 0x90)
                        uc.reg_write(UC_ARM64_REG_X30, x30)
                        uc.reg_write(UC_ARM64_REG_PC, x30)
                    elif addr == VA_WRITE_MOVIE_SIZE + 4:
                        val = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        uc.mem_write(VA_LIVE_MOVIE_SIZE, struct.pack("<I", val))
                        sp = uc.reg_read(UC_ARM64_REG_SP)
                        _, x30 = struct.unpack("<2Q", uc.mem_read(sp, 16))
                        uc.reg_write(UC_ARM64_REG_SP, sp + 0x20)
                        uc.reg_write(UC_ARM64_REG_PC, x30)
                    elif addr == VA_WRITE_MOVIE_ASPECT + 4:
                        val = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        uc.mem_write(VA_LIVE_MOVIE_ASPECT, struct.pack("<I", val))
                        sp = uc.reg_read(UC_ARM64_REG_SP)
                        _, x30 = struct.unpack("<2Q", uc.mem_read(sp, 16))
                        uc.reg_write(UC_ARM64_REG_SP, sp + 0x20)
                        uc.reg_write(UC_ARM64_REG_PC, x30)
                    elif addr == VA_WRITE_MOVIE_ASPECT2 + 4:
                        val = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        uc.mem_write(VA_LIVE_MOVIE_ASPECT2, struct.pack("<I", val))
                        sp = uc.reg_read(UC_ARM64_REG_SP)
                        _, x30 = struct.unpack("<2Q", uc.mem_read(sp, 16))
                        uc.reg_write(UC_ARM64_REG_SP, sp + 0x20)
                        uc.reg_write(UC_ARM64_REG_PC, x30)

                cpu.hook_add(UC_HOOK_CODE, env_hook)

                # 1. GATE(0x66C, 0x16): visible ONLY in GF (0), hidden (3) in Premista/35mm/Anamorphic
                #    And stock 4.8K 3:2 rows (0x0D/0x0E) stay hidden (3) under GF!
                cpu.mem_write(VA_LIVE_HS_MOVIE, struct.pack("<I", 1))
                for fmt, want_gate in ((0, 0), (1, 3), (2, 3), (3, 3)):
                    movie_format_box[0] = fmt
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x66C, CUSTOM_PIXEL_OG43), want_gate)
                movie_format_box[0] = 0
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x66C, 0x0D), 3)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x66C, 0x0E), 3)

                # 2. COMMIT(0x66C, 0x16) with live FPS = 50P (5):
                #    - Non-reentrant FPS clamp writes GF NVRAM FPS 0x67B/0x67F -> 1 (24P)
                #    - Forwards ONLY valid stock GF 4K 16:9 (0x66C, 0) to NVRAM (NEVER 0x16, NEVER recursive COMMIT!)
                movie_format_box[0] = 0
                cpu.mem_write(VA_LIVE_MOVIE_FMT, struct.pack("<I", 1))  # live GF
                cpu.mem_write(VA_LIVE_MOVIE_FPS, struct.pack("<I", 5))  # 50P
                self._call(cpu, VA_MENU_COMMIT, 0x66C, CUSTOM_PIXEL_OG43)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 1)
                self.assertEqual(nvram_sets, [(0x67B, 1), (0x67F, 1)])
                self.assertEqual(stock_commits, [(0x66C, 0)])
                self.assertEqual(self._call(cpu, VA_MENU_GET, 0x66C), CUSTOM_PIXEL_OG43)

                # 3. write_movie_size / write_movie_aspect / write_movie_aspect2 / pixel_from_size_asp
                #    remap 8/7->15, 2->1, (15,2)/(8,2)/(7,2)->0x0D ONLY when og_4x3_active == 1 & GF!
                self._call(cpu, VA_WRITE_MOVIE_SIZE, 8)
                self._call(cpu, VA_WRITE_MOVIE_ASPECT, 2)
                self._call(cpu, VA_WRITE_MOVIE_ASPECT2, 2)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_SIZE, 4))[0], 15)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT, 4))[0], 1)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT2, 4))[0], 1)
                self.assertEqual(self._call(cpu, VA_PIXEL_FROM_SIZE_ASP, 15, 2) & 0xFFFFFFFF, 0x0D)
                self.assertEqual(self._call(cpu, VA_PIXEL_FROM_SIZE_ASP, 8, 2) & 0xFFFFFFFF, 0x0D)
                self.assertEqual(self._call(cpu, VA_PIXEL_FROM_SIZE_ASP, 7, 2) & 0xFFFFFFFF, 0x0D)
                # Stock non-GF format (live=3 = 35mm) passes through untouched
                cpu.mem_write(VA_LIVE_MOVIE_FMT, struct.pack("<I", 3))
                self.assertEqual(self._call(cpu, VA_PIXEL_FROM_SIZE_ASP, 15, 2) & 0xFFFFFFFF, 0x11)
                cpu.mem_write(VA_LIVE_MOVIE_FMT, struct.pack("<I", 1))

                # 5. Execute ALL 26 zero-clobber table selector stubs (17 Sec4 + 9 Sec5)
                #    Verify exact shadow vs stock VA AND 100% preservation of all other GPRs, LR, SP, NZCV!
                stock_by_name = {name: base for name, base, _sz, _sites in OG_SEC4_TABLES}
                stock_by_name["movie_ccd_pairs"] = VA_MOVIE_CCD_PAIRS
                all_selectors = nm["selector_stubs"]["sec4"] + nm["selector_stubs"]["sec5"]
                self.assertEqual(len(nm["selector_stubs"]["sec4"]), 17)
                self.assertEqual(len(nm["selector_stubs"]["sec5"]), 9)
                self.assertEqual(len(all_selectors), 26)
                shadow_bases = {}
                for entry in all_selectors:
                    site_va = entry["site"]
                    rd = entry["rd"]
                    stock_va = stock_by_name[entry["table"]]
                    shadow_va = entry["shadow_va"]
                    shadow_bases[stock_va] = shadow_va
                    for og_active, want_va in ((1, shadow_va), (0, stock_va)):
                        cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", og_active))
                        sentinels = {}
                        for idx, reg in enumerate(all_gprs):
                            val = 0xCAFE000000000000 | (idx << 8) | og_active
                            cpu.reg_write(reg, val)
                            sentinels[idx] = val
                        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                        cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                        nzcv_in = 0xA0000000
                        cpu.reg_write(UC_ARM64_REG_NZCV, nzcv_in)

                        cpu.emu_start(site_va, site_va + 8, count=30)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), site_va + 8, (version, hex(site_va)))
                        self.assertEqual(cpu.reg_read(all_gprs[rd]), want_va, (version, hex(site_va), og_active))
                        for idx, reg in enumerate(all_gprs):
                            if idx != rd:
                                self.assertEqual(cpu.reg_read(reg), sentinels[idx], f"Clobbered X{idx} @ {site_va:#x}")
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X30), RET_TRAP)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_NZCV), nzcv_in, f"Clobbered NZCV @ {site_va:#x}")

                # Verify shadow vs stock table data: shadow has 3840x2880 & CCD 348, stock stays 4776x3184 & CCD 356/355!
                dim_w_stock = OG_SEC4_TABLES[1][1]
                dim_h_stock = OG_SEC4_TABLES[2][1]
                # slot 15, aspect 1 -> offset (15 * 9 + 1) * 4? No, dim tables are 18 slots * 19? Let's check diff directly!
                dim_w_sh = shadow_bases[dim_w_stock]
                dim_h_sh = shadow_bases[dim_h_stock]
                stock_w = list(struct.unpack(f"<{1368 // 2}H", cpu.mem_read(dim_w_stock, 1368)))
                shadow_w = list(struct.unpack(f"<{1368 // 2}H", cpu.mem_read(dim_w_sh, 1368)))
                stock_h = list(struct.unpack(f"<{1368 // 2}H", cpu.mem_read(dim_h_stock, 1368)))
                shadow_h = list(struct.unpack(f"<{1368 // 2}H", cpu.mem_read(dim_h_sh, 1368)))
                w_diffs = [(stock_w[i], shadow_w[i]) for i in range(len(stock_w)) if stock_w[i] != shadow_w[i]]
                h_diffs = [(stock_h[i], shadow_h[i]) for i in range(len(stock_h)) if stock_h[i] != shadow_h[i]]
                self.assertIn((4776, 3840), w_diffs)
                self.assertIn((3184, 2880), h_diffs)
                self.assertNotIn(3840, [stock_w[i] for i in range(len(stock_w)) if stock_w[i] != shadow_w[i]])

                ccd_sh = shadow_bases[VA_MOVIE_CCD_PAIRS]
                self.assertEqual(struct.unpack("<4I", cpu.mem_read(VA_MOVIE_CCD_PAIRS + 54 * 8, 16)), (356, 356, 355, 355))
                self.assertEqual(struct.unpack("<4I", cpu.mem_read(ccd_sh + 54 * 8, 16)), (348, 348, 348, 348))

                # 6. Verify ALL Open Gate & HDMI runtime guards switch cleanly between OG (1) and stock/OS4K (0)
                #    6a. Live-view aspect ratio (`og_asp_guard`) + AF-box Section 4 & Section 5:
                #        - slot 15, aspect 1: (3, 4) & box=0 when og_4x3_active==1; stock (2, 3) & box=1 when og_4x3_active==0!
                #        - slot 16, aspect 7 (oversampled-4k Premista): (9, 16) & box=2 ALWAYS (even when og_4x3_active==0)!
                cpu.mem_write(0x0297C028, struct.pack("<I", 0x2D))  # Movie mode
                for og_active in (1, 0):
                    cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", og_active))
                    for slot, aspect, asp_entry, want_ratio, want_box in (
                        (15, 1, layout.og_asp_hook, (3, 4) if og_active else (2, 3), 0 if og_active else 1),
                        (16, 7, layout.asp_hook_addr, (9, 16), 2),
                    ):
                        cpu.mem_write(VA_LIVE_MOVIE_SIZE, struct.pack("<I", slot))
                        cpu.mem_write(0x02700000, bytes(8))
                        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                        cpu.reg_write(UC_ARM64_REG_X0, 0x02700000)
                        cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                        cpu.emu_start(asp_entry, RET_TRAP, count=200)
                        self.assertEqual(
                            struct.unpack("<HH", cpu.mem_read(0x02700000, 4)),
                            want_ratio,
                            (version, "asp", og_active, slot, aspect),
                        )

                        cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                        cpu.reg_write(UC_ARM64_REG_X5, aspect)
                        cpu.emu_start(0x0313F1A0, 0x0313F1A4, count=100)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X21), want_box, (version, "s5_af", og_active, slot, aspect))

                        cpu.reg_write(UC_ARM64_REG_X21, aspect)
                        cpu.emu_start(layout.af_box_sec4_hook, layout.af_box_sec4_hook + 4, count=100)
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X21), want_box << 4, (version, "s4_af", og_active, slot, aspect))

                #    6b. og_fov_guard (0x03302C24) and og_ccd_pair_guard (0x0340A4A8)
                #        Verify og_4x3_active == 0 executes stock fallback (100% stock 35mm 4.8K 3:2) and == 1 enters OG stub!
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 0))
                cpu.reg_write(UC_ARM64_REG_X19, 0x13)
                cpu.reg_write(UC_ARM64_REG_NZCV, 0)
                cpu.emu_start(0x03302C24, 0x03302C28, count=20)
                self.assertEqual((cpu.reg_read(UC_ARM64_REG_NZCV) >> 30) & 1, 1)  # Z=1 from stock `cmp w19, #0x13`

                tmp_ptr = 0x02700600
                cpu.mem_write(tmp_ptr + 0xC, struct.pack("<I", 0xCAFEBABE))
                cpu.reg_write(all_gprs[2], tmp_ptr)
                cpu.reg_write(all_gprs[3], 0)
                cpu.emu_start(0x0340A4A8, 0x0340A4AC, count=20)
                self.assertEqual(cpu.reg_read(all_gprs[3]) & 0xFFFFFFFF, 0xCAFEBABE)  # stock `ldr w3, [x2, #0xc]`

                #        When og_4x3_active == 1, og_fov_guard routes through og-24p's stub
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 1))
                cpu.mem_write(0x0297C13C, struct.pack("<I", 15))
                cpu.mem_write(0x0297C144, struct.pack("<I", 1))
                cpu.reg_write(UC_ARM64_REG_X20, 0x99)
                cpu.reg_write(UC_ARM64_REG_X19, 0x13)
                cpu.emu_start(0x03302C24, 0x03302C28, count=40)
                self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x03302C28)

                #    6c. HDMI 4:3 pillarbox guard: active ONLY when og_4x3_active == 1
                sp = STACK_TOP
                cpu.mem_write(0x0297C028, struct.pack("<I", 0x2D))
                cpu.mem_write(0x0297C13C, struct.pack("<I", 15))
                cpu.mem_write(0x0297C144, struct.pack("<I", 1))
                cpu.mem_write(0x0297C690, struct.pack("<I", 2))  # 24P
                cpu.mem_write(0x0297C6E4, struct.pack("<I", 0))
                cpu.mem_write(sp + 0x6C, struct.pack("<I", 2))
                cpu.mem_write(sp + 0x8C, struct.pack("<I", 0))
                cpu.mem_write(sp + 0x90, struct.pack("<I", 0))
                for og_active in (1, 0):
                    cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", og_active))
                    cpu.reg_write(UC_ARM64_REG_SP, sp)
                    cpu.reg_write(UC_ARM64_REG_X1, 0x11110000)
                    cpu.reg_write(UC_ARM64_REG_X19, 7)
                    cpu.emu_start(HDMI_SITE, HDMI_SITE + 4, count=200)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), HDMI_SITE + 4)
                    if og_active:
                        self.assertEqual(cpu.reg_read(UC_ARM64_REG_X19) & 0xFFFFFFFF, 0)
                        win = struct.unpack("<4I", cpu.mem_read(cpu.reg_read(UC_ARM64_REG_X1), 16))
                        self.assertEqual(win, (240, 0, 1440, 1080))
                    else:
                        self.assertEqual((cpu.reg_read(UC_ARM64_REG_X1), cpu.reg_read(UC_ARM64_REG_X19)), (0x11110000, 7))

                # 7. Disarming: switching to 35mm (0x8D4 -> 2) OR GF 4K 16:9 (0x66C -> 2) clears og_4x3_active = 0
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 1))
                self._call(cpu, VA_MENU_COMMIT, 0x8D4, 2)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 0)
                self._call(cpu, VA_WRITE_MOVIE_SIZE, 7)
                self._call(cpu, VA_WRITE_MOVIE_ASPECT, 2)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_SIZE, 4))[0], 7)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT, 4))[0], 2)

                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 1))
                self._call(cpu, VA_MENU_COMMIT, 0x66C, 2)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 0)

    def test_6_ffvg_icon_hooks_and_real_section4_parser(self) -> None:
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_CPACR_EL1,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X30,
        )

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
                nm = composed["native_menu"]
                want_wide_va = int(nm["meta"]["icon_wide_va"], 16)
                want_short_va = int(nm["meta"]["icon_short_va"], 16)

                # 1. Verify all 4 Section-6 icon getters + icon class (0x063EF99C -> 5 = FFVG) + data ptr (0x063EFA40)
                for iid, ww, wh, wptr in (
                    (ICON_OG_WIDE, 150, 42, want_wide_va),
                    (ICON_OG_SHORT, 66, 32, want_short_va),
                ):
                    self.assertEqual(self._call(cpu, VA_ICON_GET_WIDTH, iid) & 0xFFFF, ww)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_HEIGHT, iid) & 0xFFFF, wh)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_TYPE, iid) & 0xFFFFFFFF, 1)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_DATA, iid), wptr)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_CLASS, iid) & 0xFFFFFFFF, 5)
                    self.assertEqual(self._call(cpu, VA_MSG_GET_LINE_UTF16, iid, 0), wptr)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(wptr, 4))[0], 0x46465647)

                # 2. Run REAL Section-4 FFVG parser (0x01574B58 v2.50 / +8 v2.51) on BOTH custom icons!
                sec4_d = 0 if version == "2.50" else 8
                obj_va = 0x02710000
                desc_va = 0x02711000
                vtbl_va = 0x02712000
                dummy_ret = 0x02702000
                cpu.mem_write(dummy_ret, struct.pack("<II", 0x52800000, 0xD65F03C0))
                for off in range(0, 0x150, 8):
                    cpu.mem_write(vtbl_va + off, struct.pack("<Q", dummy_ret))

                heap_ptr = [0x02720000]
                paint_id = [100]
                path_id = [200]
                vg_calls = []

                def vg_hook(uc, addr, _sz, _u):
                    if addr == 0x01572D34 + sec4_d:
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x01576334 + sec4_d:
                        n = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        p = heap_ptr[0]
                        heap_ptr[0] = (p + max(16, n) + 15) & ~15
                        uc.reg_write(UC_ARM64_REG_X0, p)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x016E9D40 + sec4_d:
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif 0x0167F000 <= addr < 0x01684000:
                        if addr == 0x0167FC94 + sec4_d:
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        elif addr == 0x016812F0 + sec4_d:
                            path_id[0] += 1
                            vg_calls.append("vgCreatePath")
                            uc.reg_write(UC_ARM64_REG_X0, path_id[0])
                        elif addr == 0x01681570 + sec4_d:
                            vg_calls.append("vgAppendPathData")
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        elif addr == 0x016806E0 + sec4_d:
                            vg_calls.append("vgSetParamfv")
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        else:
                            vg_calls.append(f"vg_{addr:#x}")
                            paint_id[0] += 1
                            uc.reg_write(UC_ARM64_REG_X0, paint_id[0])
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

                cpu.hook_add(UC_HOOK_CODE, vg_hook)
                for icon_va in (want_wide_va, want_short_va):
                    vg_calls.clear()
                    cpu.mem_write(obj_va, bytes(0x200))
                    cpu.mem_write(obj_va + 0xC0, struct.pack("<Q", vtbl_va))
                    cpu.mem_write(desc_va, bytes(0x40))
                    cpu.mem_write(desc_va + 0x08, struct.pack("<Q", icon_va))
                    rc = self._call(cpu, VA_FFVG_PARSE + sec4_d, obj_va, desc_va, max_insns=200000) & 0xFFFFFFFF
                    self.assertEqual(rc, 0, (version, hex(icon_va), rc))
                    self.assertEqual(struct.unpack("<2I", cpu.mem_read(obj_va + 0x100, 8)), (2, 3))
                    self.assertEqual(len(vg_calls), 16)

    def test_7_rule_engine_and_zero_diff_commit_parity(self) -> None:
        """Verify MENU_COMMIT(0x66C, 0x16) + MENU_COMMIT(0x67A, 0) + RULE_ENGINE parity with Classic og-24p."""
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_CPACR_EL1,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X30,
        )

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
                cpu.mem_map(0x00000000, 0x00D00000)  # stub low RTOS calls

                settings = {
                    0x8D4: 0,  # GF
                    0x66D: 8, 0x676: 2, 0x67B: 0,  # GF 4K 16:9 23.98P
                    0x67F: 0, 0x681: 5, 0x688: 0, 0x892: 2,
                }
                cpu.mem_write(0x0297C028, struct.pack("<I", 0x2D))  # MOVIE mode
                cpu.mem_write(VA_LIVE_MOVIE_FMT, struct.pack("<I", 1))  # GF
                cpu.mem_write(VA_LIVE_MOVIE_SIZE, struct.pack("<I", 8))
                cpu.mem_write(VA_LIVE_MOVIE_ASPECT, struct.pack("<I", 2))
                cpu.mem_write(VA_LIVE_MOVIE_ASPECT2, struct.pack("<I", 2))
                cpu.mem_write(VA_LIVE_MOVIE_FPS, struct.pack("<I", 1))
                cpu.mem_write(VA_LIVE_HS_MOVIE, struct.pack("<I", 1))
                cpu.mem_write(0x0297C694, struct.pack("<I", 1))
                cpu.mem_write(0x0297C6C8, struct.pack("<I", 5))

                stubs = {0x011F516C: 0, 0x011F4A84: 0, 0x013FC7B0: 0, 0x013D1EF8: 0, 0x02FEA094: 0, 0x02FEB008: 0}

                def rt_hook(uc, addr, _sz, _u):
                    if addr < 0x00D00000:
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_GET_SETTING:
                        sid = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        uc.reg_write(UC_ARM64_REG_X0, settings.get(sid, 0))
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_SET_SETTING:
                        sid = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        val = uc.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                        settings[sid] = val
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr in stubs:
                        uc.reg_write(UC_ARM64_REG_X0, stubs[addr])
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

                cpu.hook_add(UC_HOOK_CODE, rt_hook)

                # Full real MENU_COMMIT(0x66C, 0x16) + MENU_COMMIT(0x67A, 0) (runs real APPLY_MOVIE_MODE!)
                self._call(cpu, VA_MENU_COMMIT, 0x66C, CUSTOM_PIXEL_OG43, max_insns=5000000)
                self._call(cpu, VA_MENU_COMMIT, 0x67A, 0, max_insns=5000000)

                # Live RAM must match Classic og-24p cleanly (size=15, asp=1, asp2=1, 0x297C6B4=1, 0x297C6C0=1)!
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_SIZE, 4))[0], 15)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT, 4))[0], 1)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT2, 4))[0], 1)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(0x0297C6B4, 4))[0], 1)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(0x0297C6C0, 4))[0], 1)
                # NVRAM must contain ONLY valid stock GF 4K 16:9 (NEVER 0x16)!
                self.assertNotIn(CUSTOM_PIXEL_OG43, settings.values())
                # MENU_GATE(0x67A, 0x0F) must NOT return 3 (HIDDEN), and 50P/59.94P must return 2 (DISABLED), not 3!
                self.assertNotEqual(self._call(cpu, VA_MENU_GATE, 0x67A, 0x0F, max_insns=5000000) & 0xFFFFFFFF, 3)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x67A, 0, max_insns=5000000) & 0xFFFFFFFF, 0)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x67A, 4, max_insns=5000000) & 0xFFFFFFFF, 2)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x67A, 5, max_insns=5000000) & 0xFFFFFFFF, 2)

    def _prores_camera(self, gfx, composed, option):
        """Replay real in-RAM setting services. Only stub backup and peripheral calls."""
        from unicorn import UC_HOOK_CODE, UC_PROT_READ, UC_PROT_EXEC
        from unicorn.arm64_const import UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_PC, UC_ARM64_REG_X0, UC_ARM64_REG_X30

        cpu = self._boot_plan_b_cpu(gfx, composed)
        cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
        # Both verified DATs have identical boot and parameter offsets.
        with gfx.dat_path.open("rb") as dat:
            for off, addr, size, perms in ((0x802BC, 0x40000, 123584, UC_PROT_EXEC | UC_PROT_READ),
                                            (0xE02BC, 0x3AC08000, 65536, UC_PROT_READ)):
                dat.seek(off)
                cpu.mem_map(addr, (size + 4095) & ~4095, perms)
                cpu.mem_write(addr, bytes(b ^ 255 for b in dat.read(size)))
        cpu.mem_write(0x022661D8, struct.pack("<Q", 0x3AC08000))

        def external(uc, _addr, _size, _data):
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

        for pc in (0x012BF9EC, 0x012BF85C, 0x01515288, 0x014FA604):
            cpu.hook_add(UC_HOOK_CODE, external, begin=pc, end=pc)

        def write(addr, value):
            cpu.mem_write(addr, struct.pack("<I", value))

        # Movie S/M, GF, normal speed, 29.97P, manual REC 45 (1/60).
        for addr, value in ((0x0297C028, 45), (0x0297C02C, option), (VA_LIVE_MOVIE_FPS, 4),
                            (0x0297C18C, 45), (0x0297C190, 300), (0x02A16180, 1),
                            (0x02A161B0, 1), (0x029C21D0, 1)):
            write(addr, value)
        for off, value in ((0x5C7, 2), (0x5BD, 3), (0x72E, 1), (0x72D, 1),
                           (0x724, 45), (0x725, 45), (0x722, 45), (0x723, 45)):
            cpu.mem_write(0x02912C28 + off, bytes([value]))
        code = 0x300E if option == 3 else 0x300B
        dial = 0x029A3EC8 + 0x1B748 + 4 * self._call(cpu, 0x013D1EC4, code)
        write(dial, self._call(cpu, 0x013D1EDC, code))
        self.assertEqual(self._call(cpu, 0x0140CA58), code)
        for key, value in ((0x8D4, 0), (0x683, 4)):
            self._call(cpu, VA_MENU_COMMIT, key, value, max_insns=3000000)
        return cpu

    def test_8_high_fps_pixel_commit_shutter_snapshot(self):
        from unicorn import UC_HOOK_CODE

        for version, gfx, _raw, composed in self.targets:
            for option in (2, 3):
                cpu = self._prores_camera(gfx, composed, option)
                visits = []

                def trace(_uc, pc, _size, _data):
                    visits.append(pc)

                for pc in (VA_MENU_COMMIT, VA_SH180_SELECT):
                    cpu.hook_add(UC_HOOK_CODE, trace, begin=pc, end=pc)

                def commit(key, value):
                    visits.clear()
                    self._call(cpu, VA_MENU_COMMIT, key, value, max_insns=3000000)
                    self.assertEqual(visits.count(VA_MENU_COMMIT), 1)

                def check(fps, rec, follow):
                    self.assertEqual(visits.count(VA_SH180_SELECT), follow)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_FPS, 4))[0], fps)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(0x0297C18C, 4))[0], rec)
                    for getter in (0x014117D8, 0x01422828):
                        self.assertEqual(self._call(cpu, getter), rec)

                for old in (5, 6):
                    with self.subTest(version=version, option=option, old=old):
                        commit(CUSTOM_SETP_SH180, 1)
                        commit(0x67A, old - 1)
                        check(old, 48 if old == 5 else 49, 1)
                        commit(0x66C, CUSTOM_PIXEL_OG43)
                        check(2, 43, 1)
                        for sid in (0x67B, 0x67F):
                            self.assertEqual(self._call(cpu, VA_GET_SETTING, sid, 0), 1)
                        for key, val in ((0x66C, CUSTOM_PIXEL_OG43), (0x67A, 1)):
                            commit(key, val)
                            check(2, 43, 0)
                        commit(0x66C, 0)
                        commit(CUSTOM_SETP_SH180, 0)
                        commit(0x67A, old - 1)
                        check(old, 45, 0)
                        commit(0x66C, CUSTOM_PIXEL_OG43)
                        check(2, 45, 0)
                        commit(0x66C, 0)


    def test_og_and_hs_movie_reject_stale_cross_commits(self):
        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._prores_camera(gfx, composed, 3)

                def commit(key, value):
                    self._call(cpu, VA_MENU_COMMIT, key, value, max_insns=3000000)

                def snapshot():
                    settings = tuple(self._call(cpu, VA_GET_SETTING, sid, 0)
                                     for sid in (0x688, 0x66D, 0x676, 0x67B, 0x67F))
                    return settings, cpu.mem_read(STATE_VA, 44), cpu.mem_read(0x297C000, 4096)

                commit(0x688, 0)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x66C, CUSTOM_PIXEL_OG43), 2)
                before = snapshot()
                self.assertEqual(before[0][0], 1)
                commit(0x66C, CUSTOM_PIXEL_OG43)
                self.assertEqual(snapshot(), before)
                commit(0x688, 1)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x66C, CUSTOM_PIXEL_OG43), 0)
                commit(0x66C, CUSTOM_PIXEL_OG43)
                commit(0x67A, 0)
                for val in (0, 1, 2, 15):
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x688, val), 2)
                before = snapshot()
                self.assertEqual(before[0][0], 0)
                commit(0x688, 0)
                self.assertEqual(snapshot(), before)
                self.assertEqual(self._call(cpu, 0x01422828), 43)
                commit(0x66C, 0)
                self.assertEqual(self._call(cpu, VA_MENU_GATE, 0x688, 0), 0)

    def test_9_playback_file_dimensions_independent_of_live_mode(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_X3, UC_ARM64_REG_X4, UC_ARM64_REG_X19

        def lookup(cpu, width, height):
            out = STACK_TOP - 0x1000
            cpu.mem_write(out + 0x398, b"\xAA" * 8)
            for reg, val in ((UC_ARM64_REG_X19, out), (UC_ARM64_REG_X3, width), (UC_ARM64_REG_X4, height)):
                cpu.reg_write(reg, val)
            cpu.emu_start(0x068F6C74, 0x068F6D6C, count=500)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x068F6D6C)
            kind, aspect = struct.unpack("<ii", cpu.mem_read(out + 0x398, 8))
            ident = self._call(cpu, 0x06904878, width, height)
            return kind, aspect, ident

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                stock = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                base, section = gfx.regions[2]
                stock.mem_map(base, len(section))
                stock.mem_write(base, section)
                stock.mem_map(STACK_TOP - 0x1000, 0x1000)
                stock.mem_map(RET_TRAP, 0x1000)
                sizes = {(3840, 2879), (3840, 2881), (3839, 2880), (2880, 3840), (0, 0), (65535, 65535)}
                for start, size, stride in ((0x069F6028, 19, 12), (0x069F70B8, 16, 8)):
                    self.assertEqual(cpu.mem_read(start, size * stride), stock.mem_read(start, size * stride))
                    for i in range(size - 1):
                        sizes.add(gfx.unpack("<HH", start + i * stride))
                expected = {dims: lookup(stock, *dims) for dims in sorted(sizes)}
                self.assertEqual(expected[4776, 3184], (12, 1, 18))
                expected[3840, 2880] = (12, 0, 18)
                for active in (0, 1, 0):
                    cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", active))
                    for dims, want in expected.items():
                        self.assertEqual(lookup(cpu, *dims), want, (active, dims))

    def test_10_is_cat1_cached_menu_info_value_mapper_and_fast_paths(self) -> None:
        """Verify is_cat1_node (x4==0 vs x4!=0 badges), get_cached_menu_info, VALUE_MAPPER, and zero-stack fast paths."""
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X30,
        )

        va_get_cached_menu_info = 0x011F452C
        va_value_mapper_valid = 0x011F59E8
        va_badge_lookup = 0x02D59670
        cat_tables = ((0, 0x02990D18), (1, 0x0260CDA0), (2, 0x028B4818))

        def call5(cpu, pc: int, a0: int, a1: int, a2: int, a3: int, a4: int) -> int:
            cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
            cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
            for reg, val in (
                (UC_ARM64_REG_X0, a0),
                (UC_ARM64_REG_X1, a1),
                (UC_ARM64_REG_X2, a2),
                (UC_ARM64_REG_X3, a3),
                (UC_ARM64_REG_X4, a4),
            ):
                cpu.reg_write(reg, val)
            cpu.emu_start(pc, RET_TRAP, count=50000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), RET_TRAP)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
            return cpu.reg_read(UC_ARM64_REG_X0)

        for version, gfx, raw_compiled, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                nm = composed["native_menu"]
                node_raw_a_va = int(nm["meta"]["node_raw_a_va"], 16)
                node_sh180_va = int(nm["meta"]["node_sh180_va"], 16)
                node_sharp_va = int(nm["meta"]["node_flog2_sharp_va"], 16)

                # Native style 0 drawers must leave the original category logic intact.
                self.assertEqual(gfx.read(VA_IS_CAT1_NODE, 4), bytes(cpu.mem_read(VA_IS_CAT1_NODE, 4)))
                for setp, node in (
                    (CUSTOM_SETP_RAW_A, node_raw_a_va),
                    (CUSTOM_SETP_SH180, node_sh180_va),
                    (CUSTOM_SETP_FLOG2_SHARP, node_sharp_va),
                ):
                    for parent in (0, VA_MOVIE_TAB_NODE):
                        self.assertEqual(call5(cpu, VA_IS_CAT1_NODE, STOCK_KIND_MOVIE_TAB, setp,
                                               0, node, parent) & 0xFFFFFFFF, 0)
                # Real 0x02D59670 badge-suppression predicate + 0x02D58E1C visual badge resolver:
                va_badge_visual = 0x02D58E1C
                for kind, setp in (
                    (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_RAW_A),
                    (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_SH180),
                ):
                    for val, want_short, want_opt in (
                        (1, STOCK_MSG_ON_SHORT, STOCK_MSG_ON_OPT),
                        (0, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT),
                    ):
                        self.assertEqual(
                            self._call(cpu, va_badge_lookup, 0x08A, setp, val) & 0xFFFFFFFF,
                            0,
                            (version, hex(setp), val, "badge must NOT be suppressed"),
                        )
                        self.assertEqual(
                            self._call(cpu, va_badge_visual, 0x08A, setp, val, 1) & 0xFFFFFFFF,
                            want_short,
                            (version, hex(setp), val, "ON/OFF short badge MSG_ID"),
                        )
                        self.assertEqual(
                            self._call(cpu, va_badge_visual, 0x08A, setp, val, 2) & 0xFFFFFFFF,
                            want_opt,
                            (version, hex(setp), val, "ON/OFF option label MSG_ID"),
                        )
                for val, want_short, want_opt in (
                    (0, STOCK_MSG_OFF_SHORT, STOCK_MSG_OFF_OPT),
                    (1, MSG_FLOG2_SHARP_ETRN_SHORT, MSG_FLOG2_SHARP_ETRN_OPT),
                    (2, MSG_FLOG2_SHARP_HALF_SHORT, MSG_FLOG2_SHARP_HALF_OPT),
                    (3, MSG_FLOG2_SHARP_ZERO_SHORT, MSG_FLOG2_SHARP_ZERO_OPT),
                ):
                    self.assertEqual(
                        self._call(cpu, va_badge_lookup, 0x08A, CUSTOM_SETP_FLOG2_SHARP, val) & 0xFFFFFFFF, 0
                    )
                    self.assertEqual(
                        self._call(cpu, va_badge_visual, 0x08A, CUSTOM_SETP_FLOG2_SHARP, val, 1) & 0xFFFFFFFF, want_short
                    )
                    self.assertEqual(
                        self._call(cpu, va_badge_visual, 0x08A, CUSTOM_SETP_FLOG2_SHARP, val, 2) & 0xFFFFFFFF, want_opt
                    )
                    self.assertEqual(
                        self._call(cpu, va_badge_visual, 0x08A, CUSTOM_SETP_FLOG2_SHARP, val, 3) & 0xFFFFFFFF,
                        MSG_FLOG2_SHARP_HELP,
                    )

                # 2. get_cached_menu_info (0x011F452C): all 3 cmp words patched to #0xde3; accepts
                #    0xDE0..0xDE3 across cat=0, cat=1, cat=2 and still rejects 0xDE4!
                for cmp_addr, _old_w, new_w in CACHED_MENU_INFO_CMPS:
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(cmp_addr, 4))[0], new_w)
                out_info = 0x02700800
                for cat, tbl_base in cat_tables:
                    for kind, setp, want_ok in (
                        (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_RAW_A, 1),
                        (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_SH180, 1),
                        (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_SH180 + 1, 1),        # 0xDE2 (unused reserved gap)
                        (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_FLOG2_SHARP, 1),      # 0xDE3 (F-LOG2 SHARPNESS)
                        (STOCK_KIND_MOVIE_TAB, CUSTOM_SETP_FLOG2_SHARP + 1, 0),  # 0xDE4 must still be rejected
                    ):
                        # cat==0 indexes 0x02990D18 via 0x011F3B94(kind); cat==1/2 index directly by kind.
                        slot_idx = (self._call(cpu, 0x011F3B94, kind) & 0xFFFFFFFF) if cat == 0 else kind
                        ent = bytearray(0x34)
                        struct.pack_into("<I", ent, 0x04, kind)
                        struct.pack_into("<I", ent, 0x10, 0)
                        struct.pack_into("<I", ent, 0x14, setp)
                        cpu.mem_write(tbl_base + slot_idx * 0x34, bytes(ent))
                        cpu.mem_write(out_info, bytes(0x34))
                        rc = self._call(cpu, va_get_cached_menu_info, kind, cat, out_info) & 0xFFFFFFFF
                        self.assertEqual(rc, want_ok, (version, cat, hex(setp)))
                        if want_ok:
                            got_kind, got_style, got_setp = (
                                struct.unpack("<I", cpu.mem_read(out_info + 0x04, 4))[0],
                                struct.unpack("<I", cpu.mem_read(out_info + 0x10, 4))[0],
                                struct.unpack("<I", cpu.mem_read(out_info + 0x14, 4))[0],
                            )
                            self.assertEqual((got_kind, got_style, got_setp), (kind, 0, setp))

                # 3. VALUE_MAPPER (0x013CFB60) & VALUE_MAPPER_VALID (0x011F59E8):
                #    RAW-A/SH180 accept 0..1, reject >=2; F-LOG2 SHARPNESS accepts 0..3, rejects >=4
                for setp, max_val in ((CUSTOM_SETP_RAW_A, 1), (CUSTOM_SETP_SH180, 1), (CUSTOM_SETP_FLOG2_SHARP, 3)):
                    for val in range(max_val + 1):
                        cpu.mem_write(VA_VALUE_MAPPER_ERR, struct.pack("<I", 1))
                        self.assertEqual(self._call(cpu, VA_VALUE_MAPPER, setp, val), val)
                        self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_VALUE_MAPPER_ERR, 4))[0], 0)
                        self.assertEqual(self._call(cpu, va_value_mapper_valid, setp, val) & 0xFFFFFFFF, 1)
                    for bad_val in (max_val + 1, max_val + 2, 0x7FFFFFFE, 0xFFFFFFFF):
                        cpu.mem_write(VA_VALUE_MAPPER_ERR, struct.pack("<I", 0))
                        self.assertEqual(self._call(cpu, VA_VALUE_MAPPER, setp, bad_val), 0)
                        self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_VALUE_MAPPER_ERR, 4))[0], 1)
                        self.assertEqual(self._call(cpu, va_value_mapper_valid, setp, bad_val) & 0xFFFFFFFF, 0)

                # 4. Zero-stack fast-path check: hot leaf hooks must touch ZERO stack bytes below SP
                cpu.mem_write(VA_LANG_BANK_PTR, struct.pack("<Q", VA_LANG_BANK_BASE))
                canary = b"\xDD" * 0x80
                for fn, args in (
                    (VA_VALUE_MAPPER, (0x8D4, 0)),
                    (VA_GET_MENU_NODE, (0x08A,)),
                    (VA_MSG_NUM_LINES, (0x04DF,)),
                    (VA_MSG_MAX_WIDTH, (0x04DF,)),
                    (VA_MSG_GET_ENTRY, (0x04DF,)),
                    (VA_ICON_GET_WIDTH, (0xFF0011C5,)),
                    (VA_ICON_GET_HEIGHT, (0xFF0011C5,)),
                    (VA_ICON_GET_TYPE, (0xFF0011C5,)),
                    (VA_ICON_GET_DATA, (0xFF0011C5,)),
                ):
                    cpu.mem_write(STACK_TOP - 0x80, canary)
                    self._call(cpu, fn, *args)
                    self.assertEqual(
                        bytes(cpu.mem_read(STACK_TOP - 0x80, 0x80)),
                        canary,
                        f"Unexpected stack write in fast path {fn:#x}",
                    )
                # For non-leaf hooked functions, verify the fast-path wrapper itself reaches `site+4`
                # with zero extra stack frame and exact input preservation (og_4x3_active == 0).
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 0))
                for fn, a0, a1, want_sp_delta in (
                    (VA_PIXEL_FROM_SIZE_ASP, 8, 2, 0),
                    (VA_RULE_ENGINE, 0x02700D00, 0x02700E00, -0x340),
                    (VA_MENU_GATE, 0x100, 0, -0x490),
                    (VA_MENU_GET, 0x100, 0, -0x100),
                    (VA_MENU_COMMIT, 0x100, 1, -0x90),
                    (VA_WRITE_MOVIE_SIZE, 8, 0, -0x20),
                    (VA_WRITE_MOVIE_ASPECT, 2, 0, -0x20),
                    (VA_WRITE_MOVIE_ASPECT2, 2, 0, -0x20),
                ):
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X0, a0)
                    cpu.reg_write(UC_ARM64_REG_X1, a1)
                    cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                    cpu.emu_start(fn, fn + 4, count=25)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), fn + 4, hex(fn))
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP + want_sp_delta, hex(fn))
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X0), a0, hex(fn))
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_X1), a1, hex(fn))

                # 5. Partial-subset isolation for is_cat1_node & get_cached_menu_info patches
                for partial, exp_patched in (
                    (["native-menu", "raw-a"], True),
                    (["native-menu", "shutter-180"], True),
                    (["native-menu", "og-24p"], False),
                    (["native-menu"], False),
                ):
                    sub_comp = compose_custom_manifest(gfx, self.et, version, partial, cached_raw=raw_compiled)
                    sub_cpu = self._boot_plan_b_cpu(gfx, sub_comp)
                    got_w = struct.unpack("<I", sub_cpu.mem_read(VA_IS_CAT1_NODE, 4))[0]
                    self.assertEqual(got_w, STOCK_WORD_IS_CAT1, partial)
                    for cmp_addr, old_w, new_w in CACHED_MENU_INFO_CMPS:
                        self.assertEqual(struct.unpack("<I", sub_cpu.mem_read(cmp_addr, 4))[0],
                                         new_w if exp_patched else old_w, partial)

                # 6. Full real enter_400 (0x060612DC) + style0_draw (0x06061414) replay for BOTH RAW-A & SH180:
                #    proves w27==1, items==2==1, native half-screen right drawer 0x060EB490(235, 171) invoked,
                #    0x061468EC (BACK pill) NEVER called, and 0x0652D050 footer draws vis[3] cleanly!
                from unicorn import UC_HOOK_CODE
                from unicorn.arm64_const import UC_ARM64_REG_CPACR_EL1

                ui_cpu = self._boot_plan_b_cpu(gfx, composed)
                ui_cpu.mem_map(0x00000000, 0x00D00000)
                ui_cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
                ui_cpu.mem_write(0x025F4C28, struct.pack("<Q", 0x0297C028))
                ui_cpu.mem_write(0x0297C028, struct.pack("<I", 0x2D))
                ui_cpu.mem_write(0x029030D0, struct.pack("<Q", 0x02910000))
                ui_cpu.mem_write(0x02910000 + 0x74000 + 0x14CC, struct.pack("<I", 1))
                ui_cpu.mem_write(VA_LANG_BANK_PTR, struct.pack("<Q", VA_LANG_BANK_BASE))

                drawer_calls = []
                back_calls = []
                footer_msg_ids = []

                def ui_hook(uc, addr, _sz, _u):
                    if addr < 0x00D00000 or addr in (
                        0x05FBA2A4,
                        0x05FBA140,
                        0x05FBA400,
                        0x05FF0C6C,
                        0x011F51C4,
                        0x011F51F0,
                        VA_GET_SETTING,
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
                    elif addr == 0x060D8BE8:
                        footer_msg_ids.append(uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF)

                ui_cpu.hook_add(UC_HOOK_CODE, ui_hook)
                for node_va, nid, count_rows, want_help in (
                    (node_raw_a_va, CUSTOM_NODE_ID_RAW_A, 2, MSG_RAW_A_HELP),
                    (node_sh180_va, CUSTOM_NODE_ID_SH180, 2, MSG_SH180_HELP),
                    (node_sharp_va, CUSTOM_NODE_ID_FLOG2_SHARP, 4, MSG_FLOG2_SHARP_HELP),
                ):
                    for row_idx in range(count_rows):
                        drawer_calls.clear()
                        back_calls.clear()
                        footer_msg_ids.clear()
                        ui_cpu.mem_write(0x025F26B8, struct.pack("<Q", node_va))
                        ui_cpu.mem_write(0x025F26B8 + 0x08, struct.pack("<H", nid))
                        ui_cpu.mem_write(0x025F26B8 + 0x0C, struct.pack("<I", row_idx))
                        ui_cpu.mem_write(0x025F26B8 + 0x10, struct.pack("<I", 0))
                        ui_cpu.mem_write(0x025F26B8 + 0x14, struct.pack("<I", count_rows))
                        ui_cpu.mem_write(0x025F26B8 + 0x18, struct.pack("<I", row_idx))
                        ui_cpu.mem_write(0x025F26B8 + 0x1AF0, struct.pack("<I", 1))
                        ui_cpu.mem_write(0x05ED7340 + 0x1C4, struct.pack("<I", 2))
                        self.assertEqual(self._call(ui_cpu, 0x060612DC, max_insns=5000000) & 0xFFFFFFFF, 1)
                        self.assertEqual(self._call(ui_cpu, 0x06017324) & 0xFFFFFFFF, 1)
                        self.assertEqual(self._call(ui_cpu, 0x06017624, count_rows) & 0xFFFFFFFF, 1)
                        self._call(ui_cpu, 0x06061414, max_insns=5000000)
                        want_y = {2: 171, 4: 123, 5: 75}[count_rows]
                        self.assertEqual(drawer_calls, [(235, want_y)], (version, hex(nid), row_idx))
                        self.assertEqual(back_calls, [], (version, hex(nid), row_idx))
                        self.assertEqual(footer_msg_ids, [want_help], (version, hex(nid), row_idx))

    def test_11_og_4x3_sensor_sac_ctx_rule_pipeline_and_transitions(self) -> None:
        """Exhaustive E2 replay of all 4 OG 4:3 pipeline fixes across 23.98P..59.94P and OG <-> GF 4K transitions."""
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X30,
        )

        va_ccd_resolve = 0x034440CC
        va_ccd_pair_lookup = 0x0340A44C
        va_eep_param = 0x0158E4FC
        va_ccdrw_get_dst_mode = 0x03094140
        va_ccdrw_err_log = 0x03084F3C
        va_recmv_sac_raw = 0x03210114
        va_recmv_sac_err_log = 0x031FCBA4
        va_recmv_trans_detect = 0x031A5580
        va_rule_1418ec0 = 0x01418EC0
        va_movie_ccd_pairs_site = 0x0340B338

        # Table index (0x034440CC output) and row indices in 0x0396AE18 for OG 4:3 (23.98P..29.97P)
        fps_pipeline_specs = (
            # (live_fps, ui_67a, want_tv, sensor_fps_idx, want_tbl_idx, row_idx)
            (4, 3, 45, 3, 3793, 74070),  # 29.97P
            (3, 2, 44, 2, 3792, 74068),  # 25P
            (2, 1, 43, 1, 3791, 74066),  # 24P
            (1, 0, 43, 0, 3790, 74064),  # 23.98P
            (4, 3, 45, 3, 3793, 74070),  # back to 29.97P
        )

        for version, gfx, _raw, composed in self.targets:
            with self.subTest(version=version):
                shift = 8 if version == "2.51" else 0
                sensor_fmt_va = VA_OG_SENSOR_FMT_V250 + shift
                movie_ctx_fmt_va = VA_OG_MOVIE_CTX_FMT_V250 + shift
                eep_param_va = va_eep_param + shift
                cpu = self._prores_camera(gfx, composed, 3)
                # Map the upper 64 KiB of the official EEPROM param table (0xE02BC + 0x10000 -> 0x3AC18000)
                # so real `0x0158E4FC` resolves sensor/CCD EEPROM keys `0x15EA6..0x15EE6` verbatim.
                from unicorn import UC_PROT_READ

                with gfx.dat_path.open("rb") as dat:
                    dat.seek(0xE02BC + 0x10000)
                    cpu.mem_map(0x3AC18000, 0x10000, UC_PROT_READ)
                    cpu.mem_write(0x3AC18000, bytes(b ^ 255 for b in dat.read(0x10000)))

                err_logs = []

                def err_watch(uc, addr, _sz, _u):
                    err_logs.append(addr)
                    uc.reg_write(UC_ARM64_REG_X0, 0)
                    uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

                for err_pc in (va_ccdrw_err_log, va_recmv_sac_err_log):
                    cpu.hook_add(UC_HOOK_CODE, err_watch, begin=err_pc, end=err_pc)

                def call_sac(fmt: int, sz: int) -> tuple[int, int]:
                    param = 0x02700A00
                    p_ccd = 0x02700A40
                    p_cnt = 0x02700A44
                    cpu.mem_write(param, bytes(0x20))
                    cpu.mem_write(param + 0x04, struct.pack("<I", fmt))
                    cpu.mem_write(param + 0x08, struct.pack("<I", sz))
                    cpu.mem_write(param + 0x10, struct.pack("<I", 0))
                    cpu.mem_write(p_ccd, struct.pack("<2I", 0, 0))
                    self._call(cpu, va_recmv_sac_raw, param, p_ccd, p_cnt)
                    ccd, cnt = struct.unpack("<2I", cpu.mem_read(p_ccd, 8))
                    return ccd, cnt

                def call_trans(old_fmt: int, old_sz: int, new_fmt: int, new_sz: int) -> int:
                    c_old = 0x02700B00
                    c_new = 0x02700B80
                    for base, f, s in ((c_old, old_fmt, old_sz), (c_new, new_fmt, new_sz)):
                        cpu.mem_write(base, bytes(0x40))
                        cpu.mem_write(base + 0x00, struct.pack("<I", 0x2D))
                        cpu.mem_write(base + 0x04, struct.pack("<I", f))
                        cpu.mem_write(base + 0x08, struct.pack("<I", s))
                        cpu.mem_write(base + 0x10, struct.pack("<I", 0))
                    return self._call(cpu, va_recmv_trans_detect, c_old, c_new) & 0xFFFFFFFF

                def call_movie_ctx_fmt(src_fmt: int) -> int:
                    src_obj = 0x02700C00
                    dst_obj = 0x02701400
                    cpu.mem_write(src_obj + 0x6E8, struct.pack("<I", src_fmt))
                    cpu.mem_write(dst_obj + 0x78, struct.pack("<I", 0xDEADBEEF))
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.reg_write(UC_ARM64_REG_X19, src_obj)
                    cpu.reg_write(UC_ARM64_REG_X20, dst_obj)
                    cpu.emu_start(movie_ctx_fmt_va, movie_ctx_fmt_va + 8, count=40)
                    self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), movie_ctx_fmt_va + 8)
                    return struct.unpack("<I", cpu.mem_read(dst_obj + 0x78, 4))[0]

                def call_rule_1418ec0(sz: int, asp: int, fps: int, br: int = 5) -> tuple[int, int, int, int]:
                    buf = 0x02700D00
                    cpu.mem_write(buf, struct.pack("<4I", sz, asp, fps, br))
                    rc = self._call(cpu, va_rule_1418ec0, buf, buf + 4, buf + 8, buf + 12, max_insns=500000) & 0xFFFFFFFF
                    out_sz, out_asp, out_fps, _out_br = struct.unpack("<4I", cpu.mem_read(buf, 16))
                    return rc, out_sz, out_asp, out_fps

                def verify_sensor_to_dstmode(sensor_fps_idx: int, want_mode_id: int, row_idx: int) -> None:
                    # 1. sensor_fmt (0x015ED35C / +8) remaps GF(1) -> 35mm(3)
                    s_fmt = self._call(cpu, sensor_fmt_va, 1) & 0xFFFFFFFF
                    self.assertEqual(s_fmt, 3, (version, sensor_fps_idx))

                    # 2. 0x034440CC selects 35mm OG 4:3 mode IDs 4340..4343 (tbl_idx 3790..3793)
                    req = 0x02700E00
                    out_flag = 0x02700E80
                    out_mode = 0x02700E84
                    cpu.mem_write(req, bytes(0x80))
                    cpu.mem_write(req + 0x00, struct.pack("<I", 1))               # movie
                    cpu.mem_write(req + 0x18, struct.pack("<I", sensor_fps_idx))  # 0..3
                    cpu.mem_write(req + 0x20, struct.pack("<I", 0x13))            # size=15 -> 0x13
                    cpu.mem_write(req + 0x70, struct.pack("<I", s_fmt))           # 3 (35mm)
                    self._call(cpu, va_ccd_resolve, req, out_flag, out_mode)
                    mode_id = struct.unpack("<I", cpu.mem_read(out_mode, 4))[0]
                    self.assertEqual(mode_id, want_mode_id, (version, sensor_fps_idx))

                    # 3. 0x0340A44C (hits 0x0340A4A8 guard) -> ek (0x15EE3..6 remapped) -> EEPROM -> pair 54/55
                    self._call(cpu, va_ccd_pair_lookup, row_idx, 0)
                    ek = cpu.reg_read(UC_ARM64_REG_X1) & 0xFFFFFFFF
                    pair_idx = self._call(cpu, eep_param_va, ek) & 0xFF
                    self.assertIn(pair_idx, (54, 55), (version, row_idx, hex(ek), pair_idx))

                    # 4. Real patched 0x0340B338 selector stub reads shadow MOVIE_CCD_PAIRS -> CCD (348, 348)
                    cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
                    cpu.emu_start(va_movie_ccd_pairs_site, va_movie_ccd_pairs_site + 8, count=30)
                    pairs_va = cpu.reg_read(UC_ARM64_REG_X0)
                    ccd_pair = struct.unpack("<2I", cpu.mem_read(pairs_va + pair_idx * 8, 8))
                    self.assertEqual(ccd_pair, (348, 348), (version, row_idx, pair_idx, ccd_pair))

                    # 5. Real ccdrwGetDstMode (0x03094140) on crct=0x29 (CCD 348) + fmt=2 (35mm), pix=8 -> 0x0E!
                    info = 0x02700EC0
                    cpu.mem_write(info, struct.pack("<6I", 0, 8, 2, 0, 0, 0))
                    dst_mode = self._call(cpu, va_ccdrw_get_dst_mode, 0x29, info, 0) & 0xFFFFFFFF
                    self.assertEqual(dst_mode, 0x0E, (version, sensor_fps_idx))

                # A. Verify 50P & 59.94P -> OG 4:3 clamp cleanly to 24P and arm all 4 fixes
                for hi_fps_ui in (4, 5):  # 50P (live 5), 59.94P (live 6)
                    self._call(cpu, VA_MENU_COMMIT, 0x67A, hi_fps_ui, max_insns=3000000)
                    self._call(cpu, VA_MENU_COMMIT, 0x66C, CUSTOM_PIXEL_OG43, max_insns=3000000)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 1)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_FPS, 4))[0], 2)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_SIZE, 4))[0], 15)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT, 4))[0], 1)
                    self._call(cpu, VA_MENU_COMMIT, 0x66C, 0, max_insns=3000000)

                # B. Enter OG 4:3 from 29.97P and cycle 29.97P -> 25P -> 24P -> 23.98P -> 29.97P
                self._call(cpu, VA_MENU_COMMIT, 0x67A, 3, max_insns=3000000)  # 29.97P
                self._call(cpu, VA_MENU_COMMIT, 0x66C, CUSTOM_PIXEL_OG43, max_insns=3000000)

                for live_fps, ui_67a, want_tv, s_fps_idx, want_mode_id, row_idx in fps_pipeline_specs:
                    self._call(cpu, VA_MENU_COMMIT, 0x67A, ui_67a, max_insns=3000000)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_SIZE, 4))[0], 15)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT, 4))[0], 1)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_ASPECT2, 4))[0], 1)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(VA_LIVE_MOVIE_FPS, 4))[0], live_fps)
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(0x0297C18C, 4))[0], want_tv)

                    # Fix #1: sensor_fmt -> 0x034440CC -> 0x0340A44C -> CCD (348, 348) -> ccdrwGetDstMode=0x0E
                    verify_sensor_to_dstmode(s_fps_idx, want_mode_id, row_idx)

                    # Fix #2: recmvGetSacRawParmForMemAdr returns 0x161 (CCD 353) for OG 4:3 and 0x133 for GF 4K
                    self.assertEqual(call_sac(1, 15), (0x161, 1))
                    self.assertEqual(call_sac(1, 8), (0x133, 1))

                    # Fix #3: movie_ctx_fmt writes 3 (35mm) to movie_ctx+0x3FC0
                    self.assertEqual(call_movie_ctx_fmt(1), 3)

                    # Fix #4: direct rule engine 0x01418EC0 returns rc=0 preserving (15,1) & (8,2)
                    self.assertEqual(call_rule_1418ec0(15, 1, live_fps), (0, 15, 1, live_fps))
                    self.assertEqual(call_rule_1418ec0(8, 2, live_fps), (0, 8, 2, live_fps))

                # C. Exit OG 4:3 -> GF 4K (clears og_4x3_active=0): verify clean rollback AND unconditional Fix #2!
                self._call(cpu, VA_MENU_COMMIT, 0x66C, 0, max_insns=3000000)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 0)
                self.assertEqual(self._call(cpu, sensor_fmt_va, 1) & 0xFFFFFFFF, 1)
                self.assertEqual(call_movie_ctx_fmt(1), 1)
                self.assertEqual(call_rule_1418ec0(8, 2, 4), (0, 8, 2, 4))

                # CRITICAL: Fix #2 MUST remain active even after og_4x3_active==0 so 0x031A5580
                # returns 1 (reallocate) in BOTH GF 4K -> OG 4:3 and OG 4:3 -> GF 4K directions!
                self.assertEqual(call_sac(1, 15), (0x161, 1))
                self.assertEqual(call_sac(1, 8), (0x133, 1))
                self.assertEqual(call_trans(1, 8, 1, 15), 1, "GF 4K -> OG 4:3 must trigger SAC-RAW realloc")
                self.assertEqual(call_trans(1, 15, 1, 8), 1, "OG 4:3 -> GF 4K must trigger SAC-RAW realloc")
                self.assertEqual(call_trans(1, 15, 1, 15), 0, "OG 4:3 -> OG 4:3 must not trigger realloc")

                # D. Re-enter OG 4:3 cleanly from GF 4K
                self._call(cpu, VA_MENU_COMMIT, 0x66C, CUSTOM_PIXEL_OG43, max_insns=3000000)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_OG_4X3_ACT, 4))[0], 1)
                self.assertEqual(self._call(cpu, sensor_fmt_va, 1) & 0xFFFFFFFF, 3)
                self.assertEqual(call_movie_ctx_fmt(1), 3)
                self.assertEqual(err_logs, [], f"Unexpected firmware error logs during OG pipeline: {err_logs}")

    def test_12_og_hud_rec_sublcd_qmenu_indicators(self) -> None:
        """Exhaustive E2 Unicorn replay of Live View HUD, Card-1/2, Top Sub-LCD, Q-menu, and 6 FFVG icons."""
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_CPACR_EL1,
            UC_ARM64_REG_PC,
            UC_ARM64_REG_SP,
            UC_ARM64_REG_X0,
            UC_ARM64_REG_X1,
            UC_ARM64_REG_X2,
            UC_ARM64_REG_X3,
            UC_ARM64_REG_X4,
            UC_ARM64_REG_X30,
        )

        va_is_movie_mode_active = 0x0601026C
        va_card_rec_icon_idx = 0x06012048
        va_crop_badge = 0x060063C4
        va_sublcd_blit = 0x0150E218
        va_sublcd_fb = 0x021FE240 + 0x1D4
        va_playback_48k_widget = 0x064A7E60

        def call5(cpu, pc: int, *args: int, max_insns: int = 200000) -> int:
            regs = (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3, UC_ARM64_REG_X4)
            cpu.reg_write(UC_ARM64_REG_SP, STACK_TOP)
            cpu.reg_write(UC_ARM64_REG_X30, RET_TRAP)
            for r, v in zip(regs, args):
                cpu.reg_write(r, v)
            cpu.emu_start(pc, RET_TRAP, count=max_insns)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), RET_TRAP)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_SP), STACK_TOP)
            return cpu.reg_read(UC_ARM64_REG_X0)

        def ffvg_path1_bounds(blob: bytes, exp_w: int, exp_h: int) -> tuple[float, float, float, float]:
            hdr = struct.unpack_from("<10I4f", blob, 0)
            self.assertEqual(hdr[0], 0x46465647)
            self.assertEqual((hdr[5], hdr[6]), (2, 3))
            self.assertEqual((hdr[12], hdr[11]), (float(exp_w), float(exp_h)))
            off = 0x38 + 3 * 0x24
            p0_segs, p0_cbytes = struct.unpack_from("<2I", blob, off + 11 * 4)
            p0_pad = ((p0_segs & ~3) + 4) - p0_segs
            off += 13 * 4 + p0_segs + p0_pad + p0_cbytes
            p1_segs, p1_cbytes = struct.unpack_from("<2I", blob, off + 11 * 4)
            p1_pad = ((p1_segs & ~3) + 4) - p1_segs
            coords = struct.unpack_from(f"<{p1_cbytes // 4}f", blob, off + 13 * 4 + p1_segs + p1_pad)
            xs = coords[0::2]
            ys_top = [exp_h - y for y in coords[1::2]]
            return min(xs), max(xs), min(ys_top), max(ys_top)

        want_sublcd_bmp = build_og_sublcd_bitmap()
        self.assertEqual(len(want_sublcd_bmp), 192)
        want_sublcd_px = sum(bin(b).count("1") for b in want_sublcd_bmp)
        self.assertGreater(want_sublcd_px, 600)

        for version, gfx, raw_compiled, composed in self.targets:
            with self.subTest(version=version):
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
                nm = composed["native_menu"]
                meta = nm["meta"]
                icon_vas = {
                    ICON_OG_WIDE: int(meta["icon_wide_va"], 16),
                    ICON_OG_SHORT: int(meta["icon_short_va"], 16),
                    ICON_OG_HUD_OL: int(meta["icon_hud_va"], 16),
                    ICON_OG_HUD_PLAIN: int(meta["icon_hud_va"], 16),
                    ICON_OG_REC_OL: int(meta["icon_rec_va"], 16),
                    ICON_OG_QMENU: int(meta["icon_qmenu_va"], 16),
                }

                # 1. All 6 FFVG icons via ICON_GET_WIDTH/HEIGHT/TYPE/DATA + ICON_GET_CLASS + stock fallback
                # Stock Section-2 icon table lives at 0x0064CC28 + (id & 0xFFFF) * 16 (<HHIQ: w, h, type, ptr)
                cpu.mem_map(0x00640000, 0x30000)
                va_stock_icon_tbl = 0x0064CC28
                stock_ptrs = {
                    STOCK_ICON_48K_OL: 0x00660010,
                    STOCK_ICON_48K_PLAIN: 0x00660020,
                    STOCK_ICON_REC_48K_OL: 0x00660030,
                }
                for sid, ww, wh in (
                    (STOCK_ICON_48K_OL, 72, 36),
                    (STOCK_ICON_48K_PLAIN, 72, 36),
                    (STOCK_ICON_REC_48K_OL, 28, 36),
                ):
                    cpu.mem_write(
                        va_stock_icon_tbl + (sid & 0xFFFF) * 16,
                        struct.pack("<HHIQ", ww, wh, 1, stock_ptrs[sid]),
                    )
                    self.assertEqual(self._call(cpu, VA_ICON_GET_WIDTH, sid) & 0xFFFF, ww)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_HEIGHT, sid) & 0xFFFF, wh)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_TYPE, sid) & 0xFFFFFFFF, 1)
                    self.assertEqual(self._call(cpu, VA_ICON_GET_DATA, sid), stock_ptrs[sid])

                icon_specs = (
                    (ICON_OG_WIDE, 150, 42, None),
                    (ICON_OG_SHORT, 66, 32, None),
                    (ICON_OG_HUD_OL, 72, 36, STOCK_ICON_48K_OL),
                    (ICON_OG_HUD_PLAIN, 72, 36, STOCK_ICON_48K_PLAIN),
                    (ICON_OG_REC_OL, 28, 36, STOCK_ICON_REC_48K_OL),
                    (ICON_OG_QMENU, 80, 48, None),
                )
                for og_active in (1, 0):
                    cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", og_active))
                    for iid, ww, wh, fallback_sid in icon_specs:
                        self.assertEqual(self._call(cpu, VA_ICON_GET_WIDTH, iid) & 0xFFFF, ww)
                        self.assertEqual(self._call(cpu, VA_ICON_GET_HEIGHT, iid) & 0xFFFF, wh)
                        self.assertEqual(self._call(cpu, VA_ICON_GET_TYPE, iid) & 0xFFFFFFFF, 1)
                        self.assertEqual(self._call(cpu, VA_ICON_GET_CLASS, iid) & 0xFFFFFFFF, 5)
                        want_ptr = icon_vas[iid] if (og_active or fallback_sid is None) else stock_ptrs[fallback_sid]
                        self.assertEqual(self._call(cpu, VA_ICON_GET_DATA, iid), want_ptr, (version, hex(iid), og_active))
                        self.assertEqual(self._call(cpu, VA_MSG_GET_LINE_UTF16, iid, 0), want_ptr)
                    # Playback icon 0xFF00020C MUST stay stock regardless of og_4x3_active!
                    self.assertEqual(self._call(cpu, VA_ICON_GET_DATA, STOCK_ICON_48K_OL), stock_ptrs[STOCK_ICON_48K_OL])

                # 2. Verify compiled FFVG geometry safe zones (HUD y<=18, REC y>=26, QMENU balanced)
                x0, x1, y0, y1 = ffvg_path1_bounds(bytes(cpu.mem_read(icon_vas[ICON_OG_HUD_OL], 2048)), 72, 36)
                self.assertGreaterEqual(x0, 14.0)
                self.assertLessEqual(x1, 58.0)
                self.assertGreaterEqual(y0, 2.5)
                self.assertLessEqual(y1, 18.5)
                x0, x1, y0, y1 = ffvg_path1_bounds(bytes(cpu.mem_read(icon_vas[ICON_OG_REC_OL], 2048)), 28, 36)
                self.assertGreaterEqual(x0, 0.8)
                self.assertLessEqual(x1, 27.2)
                self.assertGreaterEqual(y0, 26.0)
                self.assertLessEqual(y1, 35.6)
                x0, x1, y0, y1 = ffvg_path1_bounds(bytes(cpu.mem_read(icon_vas[ICON_OG_QMENU], 3072)), 80, 48)
                self.assertGreaterEqual(x0, 7.5)
                self.assertLessEqual(x1, 72.5)
                self.assertGreaterEqual(y0, 3.5)
                self.assertLessEqual(y1, 46.5)

                # 3. Parse ALL 5 distinct custom FFVG blobs through REAL Section-4 parser (0x01574B58/+8)
                sec4_d = 0 if version == "2.50" else 8
                obj_va, desc_va, vtbl_va, dummy_ret = 0x02710000, 0x02711000, 0x02712000, 0x02702000
                cpu.mem_write(dummy_ret, struct.pack("<II", 0x52800000, 0xD65F03C0))
                for off in range(0, 0x150, 8):
                    cpu.mem_write(vtbl_va + off, struct.pack("<Q", dummy_ret))
                heap_ptr = [0x02720000]
                paint_id = [100]
                path_id = [200]
                vg_calls = []

                def vg_hook(uc, addr, _sz, _u):
                    if addr == 0x01572D34 + sec4_d:
                        uc.reg_write(UC_ARM64_REG_X0, 0)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x01576334 + sec4_d:
                        n = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        p = heap_ptr[0]
                        heap_ptr[0] = (p + max(16, n) + 15) & ~15
                        uc.reg_write(UC_ARM64_REG_X0, p)
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == 0x016E9D40 + sec4_d:
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif 0x0167F000 <= addr < 0x01684000:
                        if addr == 0x0167FC94 + sec4_d:
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        elif addr == 0x016812F0 + sec4_d:
                            path_id[0] += 1
                            vg_calls.append("vgCreatePath")
                            uc.reg_write(UC_ARM64_REG_X0, path_id[0])
                        elif addr == 0x01681570 + sec4_d:
                            vg_calls.append("vgAppendPathData")
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        elif addr == 0x016806E0 + sec4_d:
                            vg_calls.append("vgSetParamfv")
                            uc.reg_write(UC_ARM64_REG_X0, 0)
                        else:
                            vg_calls.append(f"vg_{addr:#x}")
                            paint_id[0] += 1
                            uc.reg_write(UC_ARM64_REG_X0, paint_id[0])
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

                h_vg = cpu.hook_add(UC_HOOK_CODE, vg_hook)
                for icon_va in (
                    icon_vas[ICON_OG_WIDE],
                    icon_vas[ICON_OG_SHORT],
                    icon_vas[ICON_OG_HUD_OL],
                    icon_vas[ICON_OG_REC_OL],
                    icon_vas[ICON_OG_QMENU],
                ):
                    vg_calls.clear()
                    cpu.mem_write(obj_va, bytes(0x200))
                    cpu.mem_write(obj_va + 0xC0, struct.pack("<Q", vtbl_va))
                    cpu.mem_write(desc_va, bytes(0x40))
                    cpu.mem_write(desc_va + 0x08, struct.pack("<Q", icon_va))
                    rc = self._call(cpu, VA_FFVG_PARSE + sec4_d, obj_va, desc_va, max_insns=200000) & 0xFFFFFFFF
                    self.assertEqual(rc, 0, (version, hex(icon_va), rc))
                    self.assertEqual(struct.unpack("<2I", cpu.mem_read(obj_va + 0x100, 8)), (2, 3))
                    self.assertEqual(len(vg_calls), 16, (version, hex(icon_va), vg_calls))
                cpu.hook_del(h_vg)

                # 4. 12 Section-6 guarded widget patches applied; Playback 0x064A7E60 untouched!
                for widget_va, _old_id, new_id in OG_SEC6_WIDGET_ICON_PATCHES:
                    self.assertEqual(struct.unpack("<I", cpu.mem_read(widget_va, 4))[0], new_id, hex(widget_va))
                self.assertEqual(
                    struct.unpack("<I", cpu.mem_read(va_playback_48k_widget, 4))[0],
                    STOCK_ICON_48K_OL,
                )

                # 5. Q-menu MOVIE MODE (0x01929BC8) extended to 14 rows with val=0x16 & vis[4]=ICON_OG_QMENU
                self.assertEqual(self._call(cpu, VA_COUNT_CHILDREN, 0x44, VA_QMENU_MOVIE_MODE_NODE, 0), 14)
                q_ch_va, q_vis_va = struct.unpack("<2Q", cpu.mem_read(VA_QMENU_MOVIE_MODE_NODE + 0x20, 16))
                q13_val, q13_pad, q13_cptr = struct.unpack("<IIQ", cpu.mem_read(q_ch_va + 13 * 16, 16))
                q13_vis = struct.unpack("<6Q", cpu.mem_read(q_vis_va + 13 * 0x60, 48))
                self.assertEqual((q13_val, q13_pad, q13_cptr), (CUSTOM_PIXEL_OG43, 0, 0))
                self.assertEqual(
                    q13_vis,
                    (STOCK_MSG_QMENU_MOVIE_MODE_HDR, 0, MSG_OG_SHORT, 0, ICON_OG_QMENU, 0),
                )

                # 6. Real Section-4 Top Sub-LCD blitter (0x0150E218): OG 60x24 vs stock 4.8K vs untouched 4K
                def blit_and_extract(gid: int) -> bytes:
                    cpu.mem_write(va_sublcd_fb, bytes(9600))
                    rc = call5(cpu, va_sublcd_blit, gid, 0, 0, 0, 1, max_insns=500000) & 0xFFFFFFFF
                    self.assertEqual(rc, 0, (version, hex(gid)))
                    fb = bytes(cpu.mem_read(va_sublcd_fb, 9600))
                    out = bytearray(192)
                    for py in range(24):
                        fb_y = 239 - py
                        for px in range(60):
                            fb_x = 319 - px
                            bit = (fb[fb_y * 40 + (fb_x >> 3)] >> (px & 7)) & 1
                            if bit:
                                out[py * 8 + (px >> 3)] |= 0x80 >> (px & 7)
                    return bytes(out)

                stock_16de_ptr = gfx.unpack("<Q", 0x01A62700 + SUBLCD_GLYPH_48K * 16 + 8)[0]
                stock_16df_ptr = gfx.unpack("<Q", 0x01A62700 + 0x16DF * 16 + 8)[0]
                stock_16de_bmp = gfx.read(stock_16de_ptr, 192)
                stock_16df_bmp = gfx.read(stock_16df_ptr, 192)

                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 1))
                self.assertEqual(blit_and_extract(SUBLCD_GLYPH_48K), want_sublcd_bmp)
                self.assertEqual(blit_and_extract(0x16DF), stock_16df_bmp)
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 0))
                self.assertEqual(blit_and_extract(SUBLCD_GLYPH_48K), stock_16de_bmp)

                # 7. Real Section-6 HUD predicates: is_movie_mode_active (0x0601026C), 0x06012048, 0x060063C4
                # Note: MENU_GET(0x688) == 1 (HS Rec OFF), MENU_GET(0x892) == 2 (HDMI RAW OFF, normal movie).
                mock_settings = {0x8D4: 0, 0x5F3: 0x20, 0x688: 1, 0x892: 2, 0x66C: 0}
                live_struct = 0x0297C028
                cpu.mem_write(0x025F4C28, struct.pack("<Q", live_struct))
                cpu.mem_write(live_struct + 0x114, struct.pack("<I", 15))
                cpu.mem_write(live_struct + 0x678, struct.pack("<I", 0))

                def pred_hook(uc, addr, _sz, _u):
                    if addr == VA_GET_SETTING:
                        sid = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        uc.reg_write(UC_ARM64_REG_X0, mock_settings.get(sid, 0))
                        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
                    elif addr == VA_MENU_GET + 4:
                        # Stock fallback after nm_hook_get already ran `stp x29, x30, [sp, #-0x100]!`
                        sid = uc.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
                        sp = uc.reg_read(UC_ARM64_REG_SP)
                        _, x30 = struct.unpack("<2Q", uc.mem_read(sp, 16))
                        uc.reg_write(UC_ARM64_REG_SP, sp + 0x100)
                        uc.reg_write(UC_ARM64_REG_X0, mock_settings.get(sid, 0))
                        uc.reg_write(UC_ARM64_REG_PC, x30)

                h_pred = cpu.hook_add(UC_HOOK_CODE, pred_hook)
                # 7a. OG 4:3 active (0x8D4=0 GF, og_4x3_active=1 -> MENU_GET(0x66C)==0x16):
                #     0x0601026C(4..0x15) matches ONLY 0x15; 0x06012048() == 0x0E; 0x060063C4() == 0 (no 35mm crop!)
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 1))
                mock_settings.update({0x8D4: 0, 0x5F3: 0x20, 0x688: 1, 0x892: 2, 0x66C: 0})
                for enum_id in range(4, 0x16):
                    want = 1 if enum_id == 0x15 else 0
                    self.assertEqual(
                        self._call(cpu, va_is_movie_mode_active, enum_id) & 0xFFFFFFFF,
                        want,
                        (version, "og", hex(enum_id)),
                    )
                self.assertEqual(self._call(cpu, va_card_rec_icon_idx) & 0xFFFFFFFF, 0x0E)
                self.assertEqual(self._call(cpu, va_crop_badge) & 0xFFFFFFFF, 0)

                # 7b. Stock 35mm 4.8K 3:2 (0x8D4=2, og_4x3_active=0, 0x66C=0x0D):
                #     0x0601026C(0x15) == 1; 0x06012048() == 0x0E; 0x060063C4() == 7 (stock 35mm crop badge!)
                cpu.mem_write(STATE_VA + OFF_OG_4X3_ACT, struct.pack("<I", 0))
                mock_settings.update({0x8D4: 2, 0x5F3: 0x20, 0x688: 1, 0x892: 2, 0x66C: 0x0D})
                self.assertEqual(self._call(cpu, va_is_movie_mode_active, 0x15) & 0xFFFFFFFF, 1)
                self.assertEqual(self._call(cpu, va_card_rec_icon_idx) & 0xFFFFFFFF, 0x0E)
                self.assertEqual(self._call(cpu, va_crop_badge) & 0xFFFFFFFF, 7)

                # 7c. Stock GF 4K 16:9 (0x8D4=0, og_4x3_active=0, 0x66C=0x00, live_size=8):
                #     0x0601026C(0x15) == 0; 0x06012048() == 4
                mock_settings.update({0x8D4: 0, 0x688: 1, 0x66C: 0})
                cpu.mem_write(live_struct + 0x114, struct.pack("<I", 8))
                self.assertEqual(self._call(cpu, va_is_movie_mode_active, 0x15) & 0xFFFFFFFF, 0)
                self.assertEqual(self._call(cpu, va_card_rec_icon_idx) & 0xFFFFFFFF, 4)
                cpu.hook_del(h_pred)

                # 8. Partial-subset isolation: without og-24p, HUD/Sub-LCD/Q-menu sites stay 100% stock!
                sub_comp = compose_custom_manifest(
                    gfx, self.et, version, ["native-menu", "raw-a"], cached_raw=raw_compiled
                )
                sub_cpu = self._boot_plan_b_cpu(gfx, sub_comp)
                self.assertEqual(
                    struct.unpack("<I", sub_cpu.mem_read(VA_IS_MODE15_CMP, 4))[0],
                    STOCK_WORD_IS_MODE15_CMP,
                )
                self.assertEqual(
                    struct.unpack("<I", sub_cpu.mem_read(VA_SUBLCD_BMP_LDR, 4))[0],
                    STOCK_WORD_SUBLCD_BMP_LDR,
                )
                self.assertEqual(self._call(sub_cpu, VA_COUNT_CHILDREN, 0x44, VA_QMENU_MOVIE_MODE_NODE, 0), 13)
                for widget_va, old_id, _new_id in OG_SEC6_WIDGET_ICON_PATCHES:
                    self.assertEqual(struct.unpack("<I", sub_cpu.mem_read(widget_va, 4))[0], old_id)

    def test_13_flog2_sharpness_live_isp_and_zero_nvram(self) -> None:
        """Replay real Section-5 0x032CFD84..0x032CFDC8 live across all 4 F-LOG2 SHARPNESS modes on v2.50 & v2.51."""
        from unicorn import UC_HOOK_CODE
        from unicorn.arm64_const import (
            UC_ARM64_REG_SP,
            UC_ARM64_REG_W21,
            UC_ARM64_REG_W23,
            UC_ARM64_REG_X19,
            UC_ARM64_REG_X20,
            UC_ARM64_REG_X22,
            UC_ARM64_REG_X24,
            UC_ARM64_REG_X29,
            UC_ARM64_REG_X30,
        )

        et_curve = list(extract_eterna_flog2_sharpness(self.et))
        self.assertEqual(et_curve[0], 5)
        self.assertEqual(et_curve[-1], 0)

        for version, gfx, raw_compiled, composed in self.targets:
            with self.subTest(version=version):
                gfx_iq = load_iq_tuning_db(gfx.dat_path)
                iq_base = 0x3AC08000
                iq_sz = (len(gfx_iq) + 0xFFF) & ~0xFFF

                # Reference stock CPU (unpatched Section-5 sharpness branch)
                from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc

                stock_cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                for base, data in gfx.regions[:2]:
                    stock_cpu.mem_map(base, (len(data) + 0xFFF) & ~0xFFF)
                    stock_cpu.mem_write(base, data)
                stock_cpu.mem_map(0x02266000, 0x2000)
                stock_cpu.mem_write(0x022661D8, struct.pack("<Q", iq_base))
                stock_cpu.mem_map(iq_base, iq_sz)
                stock_cpu.mem_write(iq_base, gfx_iq)
                stock_cpu.mem_map(0x08000000, 0x40000)

                def run_sharp(uc_inst, *, log_mode: int, iso_idx: int, mode_f4: int = 0) -> int:
                    in_va = 0x08020000
                    out_va = 0x08022000
                    uc_inst.mem_write(in_va, bytes(0x400))
                    uc_inst.mem_write(out_va, bytes(0x100))
                    uc_inst.mem_write(in_va + 0x2A0, struct.pack("<I", log_mode))
                    uc_inst.mem_write(in_va + 0xF4, struct.pack("<I", mode_f4))
                    uc_inst.reg_write(UC_ARM64_REG_SP, 0x08018000)
                    uc_inst.reg_write(UC_ARM64_REG_X19, in_va)
                    uc_inst.reg_write(UC_ARM64_REG_X20, out_va)
                    uc_inst.reg_write(UC_ARM64_REG_W21, iso_idx)
                    uc_inst.reg_write(UC_ARM64_REG_X22, 0x22222222)
                    uc_inst.reg_write(UC_ARM64_REG_W23, 0xDEAD)
                    uc_inst.reg_write(UC_ARM64_REG_X24, 0x24242424)
                    uc_inst.reg_write(UC_ARM64_REG_X29, 0x29292929)
                    uc_inst.reg_write(UC_ARM64_REG_X30, RET_TRAP)
                    uc_inst.emu_start(0x032CFD84, 0x032CFDC8, count=300)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_SP), 0x08018000)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_X19), in_va)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_X20), out_va)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_W21) & 0xFFFFFFFF, iso_idx & 0xFFFFFFFF)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_X22), 0x22222222)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_X24), 0x24242424)
                    self.assertEqual(uc_inst.reg_read(UC_ARM64_REG_X29), 0x29292929)
                    return uc_inst.reg_read(UC_ARM64_REG_W23) & 0xFFFFFFFF

                stock_by_f4 = {
                    mf4: [run_sharp(stock_cpu, log_mode=2, iso_idx=i, mode_f4=mf4) for i in range(16)]
                    for mf4 in (0, 2, 6)
                }
                stock_fsim = [run_sharp(stock_cpu, log_mode=0, iso_idx=i, mode_f4=0) for i in range(16)]
                stock_hlg = [run_sharp(stock_cpu, log_mode=3, iso_idx=i, mode_f4=0) for i in range(16)]
                self.assertEqual(stock_by_f4[0][0], 11)

                # Boot Plan B CPU and mount real IQ DB + NVRAM trap
                cpu = self._boot_plan_b_cpu(gfx, composed)
                cpu.mem_write(0x022661D8, struct.pack("<Q", iq_base))
                cpu.mem_map(iq_base, iq_sz)
                cpu.mem_write(iq_base, gfx_iq)
                cpu.mem_map(0x08000000, 0x40000)

                nvram_hits = []
                cpu.hook_add(
                    UC_HOOK_CODE,
                    lambda uc, addr, *_: (nvram_hits.append(addr), uc.emu_stop()),
                    begin=VA_SET_SETTING,
                    end=VA_SET_SETTING,
                )
                cpu.hook_add(
                    UC_HOOK_CODE,
                    lambda uc, addr, *_: (nvram_hits.append(addr), uc.emu_stop()),
                    begin=VA_SET_SETTING_IMPL,
                    end=VA_SET_SETTING_IMPL,
                )

                # Cold-boot default MUST be 1 (ETERNA)
                self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_FLOG2_SHARP), 1)
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_FLOG2_SHARP, 4))[0], 1)

                # Live switching through ALL 4 modes on the SAME booted CPU without reboot!
                for mode in (1, 0, 2, 3, 1):
                    rc = self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_FLOG2_SHARP, mode)
                    self.assertEqual(rc, 0xFFFFFFFFFFFFFFFF)
                    self.assertEqual(nvram_hits, [])
                    self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_FLOG2_SHARP), mode)
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, CUSTOM_SETP_FLOG2_SHARP, mode), 0)

                    # Exercise ALL 3 mode_f4 paths (0, 2, 6 -> all 3 SHARP_HALF_SITES) across all 16 ISO indices
                    for mf4 in (0, 2, 6):
                        got = [run_sharp(cpu, log_mode=2, iso_idx=i, mode_f4=mf4) for i in range(16)]
                        if mode == 0:
                            self.assertEqual(got, stock_by_f4[mf4], (version, mode, mf4))
                        elif mode == 1:
                            self.assertEqual(got, et_curve, (version, mode, mf4))
                            # Out-of-range ISO clamp check (w21=16, 20, 0xFFFFFFFF -> curve[15] == 0)
                            for bad_iso in (16, 20, 0xFFFFFFFF):
                                self.assertEqual(
                                    run_sharp(cpu, log_mode=2, iso_idx=bad_iso, mode_f4=mf4),
                                    et_curve[-1],
                                    (version, bad_iso, mf4),
                                )
                        elif mode == 2:
                            self.assertEqual(got, [v >> 1 for v in stock_by_f4[mf4]], (version, mode, mf4))
                        elif mode == 3:
                            self.assertEqual(got, [0] * 16, (version, mode, mf4))

                    # Non-F-Log modes (Film Simulation & HLG) stay 100% untouched in every mode!
                    self.assertEqual(
                        [run_sharp(cpu, log_mode=0, iso_idx=i) for i in range(16)], stock_fsim, (version, mode)
                    )
                    self.assertEqual(
                        [run_sharp(cpu, log_mode=3, iso_idx=i) for i in range(16)], stock_hlg, (version, mode)
                    )

                # Invalid commits (> 3) must be rejected without modifying live mode or calling NVRAM
                for bad_mode in (4, 5, 0x7FFFFFFE, 0xFFFFFFFF):
                    self.assertEqual(self._call(cpu, VA_MENU_GATE, CUSTOM_SETP_FLOG2_SHARP, bad_mode), 3)
                    self.assertEqual(
                        self._call(cpu, VA_MENU_COMMIT, CUSTOM_SETP_FLOG2_SHARP, bad_mode), 0xFFFFFFFFFFFFFFFF
                    )
                    self.assertEqual(self._call(cpu, VA_MENU_GET, CUSTOM_SETP_FLOG2_SHARP), 1)
                self.assertEqual(nvram_hits, [])
                self.assertEqual(struct.unpack("<I", cpu.mem_read(STATE_VA + OFF_COMMIT_CNT, 4))[0], 5)

                # Verify configurable cold-boot default=0 (OFF) and opt-out (flog2_sharp=False)
                comp_off = compose_custom_manifest(
                    gfx, self.et, version, list(PLAN_B_IDS), cached_raw=raw_compiled, flog2_sharp_default=0
                )
                cpu_off = self._boot_plan_b_cpu(gfx, comp_off)
                self.assertEqual(self._call(cpu_off, VA_MENU_GET, CUSTOM_SETP_FLOG2_SHARP), 0)

                comp_no = compose_custom_manifest(
                    gfx, self.et, version, list(PLAN_B_IDS), cached_raw=raw_compiled, flog2_sharp=False
                )
                self.assertEqual(comp_no["native_menu"]["meta"]["tab_total_rows"], 26)
                self.assertIsNone(comp_no["native_menu"]["meta"]["node_flog2_sharp_va"])


if __name__ == "__main__":
    unittest.main()
