"""Standalone unit & integration test suite for the GFX100 II Video Quartet release package."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.release_audit import audit_repository  # noqa: E402
from src.aarch64 import (  # noqa: E402
    build_compact_trampoline_words,
    build_trampoline_words,
    decode_b_target,
    decode_bl_target,
    disasm_one,
    enc_adr,
    enc_adrp,
    enc_b,
    enc_bcond,
    enc_bl,
    enc_cmp_w_imm,
    enc_csel_w,
    enc_ldr_w_uimm,
    enc_mov_w,
    enc_mov_x,
    enc_movn_w,
    enc_movz_w,
    enc_nop,
    enc_str_w_uimm,
    enc_sub_w_imm,
    enc_ubfiz_x,
    find_range_overlaps,
    validate_cave_instructions,
)
from src.firmware_dat import (  # noqa: E402
    SUPPORTED_FIRMWARES,
    _INVERT_TABLE,
    decode_method4_stream,
    encode_method4_literal_stream,
)


class TestAArch64Helpers(unittest.TestCase):
    def test_encoders_roundtrip_via_capstone(self) -> None:
        checks = [
            (0x016F5400, enc_nop(), "nop"),
            (0x016F5400, enc_movz_w(20, 0x11), "mov w20, #0x11"),
            (0x016F5400, enc_movn_w(0, -10), "mov w0, #-0xa"),
            (0x016F5400, enc_mov_w(21, 5), "mov w21, w5"),
            (0x016F5400, enc_mov_x(19, 1), "mov x19, x1"),
            (0x016F5400, enc_sub_w_imm(1, 1, 1), "sub w1, w1, #1"),
            (0x016F5400, enc_cmp_w_imm(21, 348), "cmp w21, #0x15c"),
            (0x016F5400, enc_csel_w(20, 2, 20, 0), "csel w20, w2, w20, eq"),
            (0x016F5400, enc_ldr_w_uimm(3, 2, 0x13C), "ldr w3, [x2, #0x13c]"),
            (0x016F5400, enc_str_w_uimm(0, 19, 0x24), "str w0, [x19, #0x24]"),
            (0x016F5400, enc_adr(0x016F5400, 0, 0x016F5450), "adr x0, #0x16f5450"),
            (0x016F5400, enc_adrp(0x016F5400, 2, 0x0297C000), "adrp x2, #0x297c000"),
            (0x016F5400, enc_ubfiz_x(21, 21, 4, 32), "ubfiz x21, x21, #4, #0x20"),
            (0x016F5400, enc_b(0x016F5400, 0x015EA114), "b #0x15ea114"),
            (0x016F5400, enc_bl(0x016F5400, 0x0158F288), "bl #0x158f288"),
            (0x016F5400, enc_bcond(0x016F5400, 0x016F5420, 1), "b.ne #0x16f5420"),
        ]
        for pc, word, expected in checks:
            self.assertEqual(disasm_one(pc, word), expected)
        self.assertEqual(decode_b_target(0x016F5400, enc_b(0x016F5400, 0x015EA114)), 0x015EA114)
        self.assertEqual(decode_bl_target(0x016F5400, enc_bl(0x016F5400, 0x0158F288)), 0x0158F288)

    def test_trampoline_and_zero_fp_guard(self) -> None:
        tramp = build_trampoline_words(0x016F5400, 0x0158F288, 0x016F5450)
        self.assertEqual(len(tramp), 20)
        blob = b"".join(struct.pack("<I", w) for w, _ in tramp)
        self.assertEqual(validate_cave_instructions(0x016F5400, blob, require_no_fp=True), [])
        for idx, (w, expected) in enumerate(tramp):
            self.assertEqual(disasm_one(0x016F5400 + idx * 4, w), expected)

        compact = build_compact_trampoline_words(0x016F59B8, 0x0158F478, 0x016F59F0)
        self.assertEqual(len(compact), 14)
        cblob = b"".join(struct.pack("<I", w) for w, _ in compact)
        self.assertEqual(validate_cave_instructions(0x016F59B8, cblob, require_no_fp=True), [])
        for idx, (w, expected) in enumerate(compact):
            self.assertEqual(disasm_one(0x016F59B8 + idx * 4, w), expected)

        # Inject a scalar FP instruction (`fadd s0, s1, s2` = 0x1E222820) and ensure rejection
        fp_blob = struct.pack("<I", 0x1E222820)
        self.assertTrue(validate_cave_instructions(0x016F5400, fp_blob, require_no_fp=True))

    def test_range_overlap_detection(self) -> None:
        self.assertEqual(find_range_overlaps([(0x100, 0x110)], [(0x110, 0x120)]), [])
        self.assertEqual(find_range_overlaps([(0x100, 0x120)], [(0x110, 0x130)]), [(0x110, 0x120)])


class TestMethod4LZSS(unittest.TestCase):
    def test_literal_roundtrip_inverted_and_plain(self) -> None:
        payload = bytes(range(256)) * 3 + b"GFX100II-VIDEO-QUARTET"
        for inv in (True, False):
            enc = encode_method4_literal_stream(payload, inverted=inv)
            dec = decode_method4_stream(enc, inverted=inv)
            self.assertEqual(dec, payload)

    def test_backref_non_overlapping_rle_and_overlapping(self) -> None:
        # Build a synthetic Method-4 stream exercising:
        #   1) literal "ABCD" (4 B)
        #   2) non-overlapping backref dist=4, len=4 -> "ABCDABCD"
        #   3) RLE backref dist=1, len=5 -> "ABCDABCDDDDDD"
        #   4) overlapping pattern dist=2, len=7 (repeating "CD" or "DD"? Let's append "XY" first!)
        body = bytearray()
        body.extend([4, *b"ABCD"])                       # "ABCD"
        body.extend([0x80 | (4 >> 4), ((4 & 0xF) << 4) | 4])  # -> "ABCDABCD"
        body.extend([0x80 | 0, (1 << 4) | 5])            # -> + "DDDDD"
        body.extend([2, *b"XY"])                         # -> + "XY"
        body.extend([0x80 | 0, (2 << 4) | 7])            # -> + "XYXYXYX" (overlapping dist=2 < len=7)

        expected = b"ABCDABCDDDDDDXYXYXYXYX"
        header = struct.pack("<5I", len(expected), 20 + len(body), 1, 0x4000, 4)
        stream = (header + bytes(body)).translate(_INVERT_TABLE)
        self.assertEqual(decode_method4_stream(stream, inverted=True), expected)

    def test_invalid_method_rejected(self) -> None:
        bad = struct.pack("<5I", 10, 20, 1, 0x4000, 9).translate(_INVERT_TABLE)
        with self.assertRaises(ValueError):
            decode_method4_stream(bad, inverted=True)


class TestFastWaveform(unittest.TestCase):
    def test_assemble_wave_s_30ms(self) -> None:
        from src.fast_waveform.builder import (
            CAVE_ADDR,
            LAST_TICK_PAGE_ADDR,
            WAVE_CONTINUE_ADDR,
            WAVE_SITE_ADDR,
            assemble_wave_s,
        )

        self.assertEqual(WAVE_SITE_ADDR, 0x034DC9B0)
        self.assertEqual(WAVE_CONTINUE_ADDR, 0x034DC9B4)
        for ver in ("2.50", "2.51"):
            code, branch, limit_va = assemble_wave_s(version=ver, wave_ms=30, tail_install=False)
            self.assertEqual(len(code), 176)
            self.assertEqual(limit_va, CAVE_ADDR + 0x70)
            self.assertEqual(struct.unpack_from("<I", code, 0x40)[0], 0x91004021)  # add x1, x1, #16
            self.assertEqual(decode_b_target(WAVE_SITE_ADDR, branch), limit_va)
            # Confirm exact 30 ms (`#0x1e`) all-scopes clamp + cave-relocated ADRP at cave + 0x70..0x84
            clamp_words = struct.unpack_from("<4I", code, 0x70)
            self.assertEqual(
                clamp_words,
                (0x7100783F, 0x54000049, 0x528003C1, enc_adrp(CAVE_ADDR + 0x7C, 0, LAST_TICK_PAGE_ADDR)),
            )
            self.assertEqual(decode_b_target(CAVE_ADDR + 0x80, struct.unpack_from("<I", code, 0x80)[0]), WAVE_CONTINUE_ADDR)

            tail_code, tail_branch, tail_limit_va = assemble_wave_s(version=ver, wave_ms=30, tail_install=True)
            self.assertEqual(len(tail_code), 160)
            self.assertEqual(struct.unpack_from("<I", tail_code, 0x34)[0], 0x91004021)  # add x1, x1, #16
            self.assertEqual(struct.unpack_from("<I", tail_code, 0x5C)[0], 0xD65F03C0)  # ret @ 0x016F5F5C
            self.assertEqual(tail_limit_va, CAVE_ADDR + 0x60)
            self.assertEqual(decode_b_target(WAVE_SITE_ADDR, tail_branch), tail_limit_va)
            self.assertEqual(
                struct.unpack_from("<4I", tail_code, 0x60),
                (0x7100783F, 0x54000049, 0x528003C1, enc_adrp(CAVE_ADDR + 0x6C, 0, LAST_TICK_PAGE_ADDR)),
            )
            self.assertEqual(
                decode_b_target(CAVE_ADDR + 0x70, struct.unpack_from("<I", tail_code, 0x70)[0]),
                WAVE_CONTINUE_ADDR,
            )


class TestReleaseAudit(unittest.TestCase):
    def test_release_tree_is_clean(self) -> None:
        findings = audit_repository(ROOT)
        self.assertEqual(findings, [], f"Release audit failed: {findings}")


class TestTargets(unittest.TestCase):
    def test_existing_menu_pair_cannot_be_partially_replaced(self):
        import build as cli

        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "menu.ram_patches.json"
            payload = dest.with_name("native_menu_v250.bin")
            spec = dict(filename=payload.name, address=0xDB1000, bytes=b"test", sha256="test", replaces="zero")
            dest.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                cli._write_manifest(dest, [], [spec])
            self.assertFalse(payload.exists())
            self.assertEqual(dest.read_bytes(), b"existing")
            fresh = dest.with_name("new.ram_patches.json")
            first = cli._write_manifest(fresh, [], [spec])
            self.assertEqual(cli._write_manifest(fresh, [], [spec]), first)
            with self.assertRaises(FileExistsError):
                cli._write_manifest(fresh, [], [dict(spec, bytes=b"changed")])
            self.assertEqual(payload.read_bytes(), b"test")

    def test_desktop_menu_builds_keep_separate_payloads(self):
        from io import BytesIO
        from unittest.mock import patch
        import json
        from src.customizer import server

        with tempfile.TemporaryDirectory() as folder, patch.object(server, "load_firmware_image"), \
                patch.object(server, "verify_custom_in_unicorn", return_value={"ok": True}), \
                patch.object(server, "compose_custom_manifest") as compose:
            handler = server.create_ui_handler(firmware_dir=Path(folder), out_dir=Path(folder))
            req = object.__new__(handler)
            req.path = "/api/build"
            body = json.dumps({"features": ["native-menu", "shutter-180"]}).encode()
            req.headers = {"Content-Length": str(len(body))}
            results = []
            req._send_json = lambda code, data: results.append((code, data))
            for blob in (b"first", b"second"):
                compose.return_value = dict(words=[], features=[], leaf_chain=[], budget={}, payload_blobs=[
                    dict(filename="menu.bin", address=0xDB1000, sha256="", replaces="", bytes=blob)
                ])
                req.rfile = BytesIO(body)
                req.do_POST()
                self.assertEqual(results[-1][0], 200, results[-1])
            self.assertNotEqual(results[0][1]["download_url"], results[1][1]["download_url"])
            for (_, record), expected in zip(results, (b"first", b"second")):
                manifest = Path(record["manifest_path"])
                payload = json.loads(manifest.read_bytes())["payloads"][0]
                self.assertEqual((manifest.parent / payload["file"]).read_bytes(), expected)

    def test_plan_b_rejects_experimental_overlays(self):
        import build as cli
        from unittest.mock import patch

        parser = cli.build_arg_parser()
        self.assertTrue(set(cli.TARGETS).isdisjoint(cli.EXPERIMENTAL_TARGETS))
        for flags in (
            ["--og48-fps", "48.00"],
            ["--flog2c-cinema"],
            ["--ui-turbo-mode", "instant"],
            ["--ui-turbo-60fps"],
            ["--rf-crop", "--budget"],
            ["--rf-crop", "--features", "og-24p"],
            ["--ui-turbo", "--features", "og-24p"],
        ):
            with self.subTest(flags=flags), patch.object(cli, "load_firmware_image") as loader:
                with self.assertRaises(ValueError):
                    cli.run_build(parser.parse_args(["--target", "plan-b", *flags]))
                loader.assert_not_called()

    def test_v030_targets_and_modular_flags(self):
        import build as cli
        from contextlib import redirect_stderr
        from io import StringIO
        from src.customizer.engine import ALL_9IN1_IDS, LIVE_MODULE_IDS, compute_budget
        from src.raw_a.lzss import lzss_2bit_compress, lzss_2bit_verify_inplace

        parser = cli.build_arg_parser()
        self.assertEqual(parser.parse_args([]).target, "full")
        self.assertEqual(parser.parse_args(["--fw-version", "2.51"]).target, "full")
        self.assertEqual(
            set(cli.TARGETS),
            {
                "full",
                "plan-b",
                "ui-turbo",
                "r3",
                "opengate-24p",
                "oversampled-4k",
                "shutter-180",
                "fast-waveform",
                "hdmi-4x3",
                "raw-a",
            },
        )
        self.assertEqual(set(cli.EXPERIMENTAL_TARGETS), {"opengate-48p", "flog2c-cinema"})
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--target", "r2"])
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--target", "lut-3d"])

        # Verify all 9 live modules (9-in-1) fit without RX spill and reserved AF slots stay blocked
        self.assertEqual(set(LIVE_MODULE_IDS), set(ALL_9IN1_IDS))
        b_full = compute_budget(LIVE_MODULE_IDS)
        self.assertTrue(b_full["can_build_now"])
        self.assertTrue(b_full["fits_ffboot"])
        self.assertEqual(b_full["sec4_data"]["spill_to_rx"], 0)
        self.assertGreaterEqual(b_full["sec4_rx"]["free"], 64)
        self.assertGreaterEqual(b_full["sec4_data"]["free"], 8)
        self.assertGreater(b_full["cavity"]["free"], 1_000_000)

        # Standalone ui-turbo builds without ETERNA and requires 0 Section-4 RX cave bytes
        b_ui = compute_budget(["ui-turbo"])
        self.assertTrue(b_ui["can_build_now"])
        self.assertFalse(b_ui["needs_eterna"])
        self.assertEqual(b_ui["sec4_rx"]["used"], 0)

        # rf-crop without Plan B native-menu is cleanly rejected by budget validation
        b_rf_alone = compute_budget(["rf-crop"])
        self.assertFalse(b_rf_alone["can_build_now"])

        b_res = compute_budget(["shutter-180", "af-v7-serial"])
        self.assertFalse(b_res["can_build_now"])

        # Verify 2-bit LZSS roundtrip + in-place margin
        sample = (b"GFX100II-RAW-A-v1.0-OPEN-GATE-4K-" * 20) + bytes(range(256))
        comp = lzss_2bit_compress(sample)
        ip = lzss_2bit_verify_inplace(comp, sample, cave_cap=len(sample) + 64)
        self.assertTrue(ip["ok"])

    def test_raw_a_codegen_headroom_and_no_rodata(self):
        """Regression test: RAW-A C codegen must emit zero .rodata and keep wide cave headroom across toolchains."""
        import subprocess
        from elftools.elf.elffile import ELFFile
        from src.raw_a.builder import (
            CAVE_BASE,
            CAVE_SIZE_RA_ONLY,
            CAVE_SIZE_WITH_HDMI,
            FW_PROFILES,
            make_raw_a_v10_c,
        )
        from src.raw_a.compiler import compile_and_link_c
        from src.raw_a.lzss import lzss_2bit_compress, lzss_2bit_verify_inplace

        for ver, prof in FW_PROFILES.items():
            c_src = make_raw_a_v10_c(fw_ver_num=prof["fw_ver_num"])
            linked = compile_and_link_c(
                c_src,
                extern_syms=prof["external_calls"],
                cave_va=CAVE_BASE,
                cave_cap=CAVE_SIZE_RA_ONLY,
            )
            ro_secs = [sec["name"] for sec in linked["layout"] if not sec["is_exec"]]
            self.assertEqual(ro_secs, [], f"v{ver} emitted unexpected non-exec sections: {ro_secs}")
            self.assertLessEqual(
                linked["size"],
                CAVE_SIZE_RA_ONLY - 160,
                f"v{ver} RAW-A cave headroom too tight: {linked['size']} / {CAVE_SIZE_RA_ONLY} B",
            )
            self.assertLessEqual(linked["size"] + 168 + 32, CAVE_SIZE_WITH_HDMI)

            comp = lzss_2bit_compress(linked["bytes"])
            pad = (4 - (len(comp) % 4)) % 4
            self.assertLessEqual(len(comp) + pad, 3040)
            ip = lzss_2bit_verify_inplace(comp, linked["bytes"], cave_cap=CAVE_SIZE_RA_ONLY - pad)
            self.assertTrue(ip["ok"])
            self.assertGreaterEqual(ip["min_gap_bytes"], 128)

        # Simulate stricter cross-toolchain codegen variants (-mno-outline, -mcpu=cortex-a53)
        c_src = make_raw_a_v10_c(fw_ver_num=250)
        base_cmd = [
            "clang", "--target=aarch64-none-elf", "-Oz", "-mgeneral-regs-only",
            "-fomit-frame-pointer", "-ffreestanding", "-fno-builtin",
            "-fno-stack-protector", "-fno-jump-tables", "-fno-unwind-tables",
            "-fno-asynchronous-unwind-tables", "-ffunction-sections", "-fdata-sections",
            "-Wall", "-Wextra", "-Werror", "-c",
        ]
        for extra in (["-mno-outline"], ["-mcpu=cortex-a53"]):
            with tempfile.TemporaryDirectory(prefix="ogfx_raw_a_var_") as td:
                sp = Path(td) / "payload.c"
                op = Path(td) / "payload.o"
                sp.write_text(c_src, encoding="utf-8")
                subprocess.run(base_cmd + extra + [str(sp), "-o", str(op)], check=True)
                with op.open("rb") as f:
                    elf = ELFFile(f)
                    total = 0
                    for sec in elf.iter_sections():
                        if (sec.header.sh_flags & 0x2) and sec.data_size > 0:
                            align = max(4, sec.header.sh_addralign)
                            total = (total + align - 1) & ~(align - 1)
                            total += sec.data_size
                    total = (total + 3) & ~3
                self.assertLessEqual(
                    total,
                    CAVE_SIZE_RA_ONLY - 128,
                    f"Variant {extra} headroom too tight: {total} / {CAVE_SIZE_RA_ONLY} B",
                )

    def test_compiler_extra_relocations_and_audit(self):
        """Ensure ADR/CONDBR19/TSTBR14 cross-section relocations resolve accurately and stay audited."""
        from src.raw_a.compiler import compile_and_link_c

        c_src = """
        #include <stdint.h>
        __attribute__((naked)) void target_fn(void) {
            __asm__ volatile("ret");
        }
        __attribute__((naked)) void entry_fn(void) {
            __asm__ volatile(
                "adr x0, target_fn\\n"
                "cbz w1, target_fn\\n"
                "tbz w2, #0, target_fn\\n"
                "ret\\n"
            );
        }
        """
        linked = compile_and_link_c(c_src, extern_syms={}, cave_va=0x02D13060, cave_cap=128)
        target_va = linked["symbols"]["target_fn"]
        entry_va = linked["symbols"]["entry_fn"]
        self.assertEqual(disasm_one(entry_va, struct.unpack_from("<I", linked["bytes"], entry_va - 0x02D13060)[0]),
                         f"adr x0, #{target_va:#x}")
        self.assertEqual(disasm_one(entry_va + 4, struct.unpack_from("<I", linked["bytes"], entry_va + 4 - 0x02D13060)[0]),
                         f"cbz w1, #{target_va:#x}")
        self.assertEqual(disasm_one(entry_va + 8, struct.unpack_from("<I", linked["bytes"], entry_va + 8 - 0x02D13060)[0]),
                         f"tbz w2, #0, #{target_va:#x}")


class TestOptionalEndToEndBuild(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("GFX_FIRMWARE_DIR"),
        "Set GFX_FIRMWARE_DIR=/path/to/official/DATs to run end-to-end local firmware synthesis test.",
    )
    def test_end_to_end_synthesis(self) -> None:
        import build as cli

        fw_dir = Path(os.environ["GFX_FIRMWARE_DIR"]).resolve()
        with tempfile.TemporaryDirectory(prefix="gfx_quartet_test_") as tmp:
            out_dir = Path(tmp)
            receipt_250 = cli.run_build(
                cli.build_arg_parser().parse_args(
                    ["--target", "all", "--fw-version", "2.50", "--firmware-dir", str(fw_dir), "--out-dir", str(out_dir)]
                )
            )
            self.assertEqual(
                set(receipt_250["manifests"].keys()),
                {
                    "opengate-24p",
                    "oversampled-4k",
                    "shutter-180",
                    "fast-waveform",
                    "hdmi-4x3",
                    "raw-a",
                    "ui-turbo",
                    "r3",
                    "full",
                    "plan-b",
                },
            )
            self.assertEqual(receipt_250["manifests"]["r3"]["total_words"], 917)
            self.assertEqual(receipt_250["manifests"]["r3"]["wave_ms"], 30)
            self.assertEqual(receipt_250["manifests"]["fast-waveform"]["words"], 45)
            self.assertEqual(receipt_250["manifests"]["fast-waveform"]["wave_ms"], 30)
            self.assertEqual(receipt_250["manifests"]["full"]["features"], [
                "og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a",
            ])
            self.assertEqual(receipt_250["manifests"]["plan-b"]["features"], [
                "og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a", "native-menu",
            ])
            self.assertEqual(receipt_250["manifests"]["plan-b"]["native_menu"]["tab_total_rows"], 27)
            self.assertEqual(receipt_250["manifests"]["plan-b"]["native_menu"]["pixel_total_rows"], 14)
            self.assertTrue((out_dir / "native_menu_v250.bin").is_file())
            self.assertEqual(
                receipt_250["manifests"]["fast-waveform"]["sha256"],
                "8fbeb92113792fb7d317273affbf7385d1eb3494fe854c5c5702e1c1b7e2416f",
            )

            self.check_video_targets(receipt_250, (
                "fa8938c8c48915adb46105e0aa64df490e6fc96fb6ffce9652331d10b424a7f6",
                "0d3e2431141e1495f54195bcf8a32d25d0f4c5ef6d572661c49b3bd6fd12c5c8",
            ))

            # Also verify `--features` modular customizer without ETERNA (4K RAW + 180° Shutter)
            custom_rec = cli.run_build(
                cli.build_arg_parser().parse_args(
                    [
                        "--features",
                        "shutter-180,raw-a",
                        "--fw-version",
                        "2.50",
                        "--firmware-dir",
                        str(fw_dir),
                        "--out-dir",
                        str(out_dir / "custom_4k_raw"),
                    ]
                )
            )
            self.assertEqual(custom_rec["custom_features"], ["shutter-180", "raw-a"])
            self.assertIsNone(custom_rec["eterna_dat"])

            if (fw_dir / "GFX100II_v2.51_GXUP0006.DAT").is_file():
                receipt_251 = cli.run_build(
                    cli.build_arg_parser().parse_args(
                        [
                            "--target",
                            "all",
                            "--fw-version",
                            "2.51",
                            "--firmware-dir",
                            str(fw_dir),
                            "--out-dir",
                            str(out_dir / "v251"),
                        ]
                    )
                )
                self.assertEqual(
                    set(receipt_251["manifests"].keys()),
                    set(receipt_250["manifests"]),
                )
                self.assertEqual(receipt_251["manifests"]["fast-waveform"]["words"], 45)
                self.assertEqual(
                    receipt_251["manifests"]["fast-waveform"]["sha256"],
                    "2e1e5bb427039377ba2cf24d6841e5e3df51e971ce58cf3900f7487262def02b",
                )
                self.check_video_targets(receipt_251, (
                    "9112aee0e40ed6d585fda2d7ec367e17a368280993c87263386d25cabbf8ea59",
                    "14bf317fafe1fc4a08f1df8765d2058bcaa2c79d1666ec3adb97b478452a8bf5",
                ))

    def check_video_targets(self, receipt, digests):
        self.assertIsNotNone(receipt["eterna_dat"])
        spec = SUPPORTED_FIRMWARES[f"eterna55-{receipt['eterna_version']}"]
        self.assertEqual(receipt["eterna_sha256"], spec.expected_sha256)
        for key, digest in zip(("opengate-24p", "r3"), digests, strict=True):
            item = receipt["manifests"][key]
            self.assertEqual(item["version"], receipt["firmware_version"])
            self.assertEqual(item["sha256"], digest, key)


if __name__ == "__main__":
    unittest.main()
