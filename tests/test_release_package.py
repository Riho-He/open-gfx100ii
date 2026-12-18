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
        from src.fast_waveform.builder import CAVE_ADDR, WAVE_SITE_ADDR, assemble_wave_s

        for ver in ("2.50", "2.51"):
            code, branch, limit_va = assemble_wave_s(version=ver, wave_ms=30, tail_install=False)
            self.assertEqual(len(code), 176)
            self.assertEqual(limit_va, CAVE_ADDR + 0x70)
            self.assertEqual(decode_b_target(WAVE_SITE_ADDR, branch), limit_va)
            # Confirm exact 30 ms (`#0x1e`) clamp instructions at cave + 0x70..0x80
            clamp_words = struct.unpack_from("<4I", code, 0x70)
            self.assertEqual(clamp_words, (0x12003C01, 0x7100783F, 0x54000049, 0x528003C1))

            tail_code, tail_branch, tail_limit_va = assemble_wave_s(version=ver, wave_ms=30, tail_install=True)
            self.assertEqual(len(tail_code), 160)
            self.assertEqual(tail_limit_va, CAVE_ADDR + 0x60)
            self.assertEqual(decode_b_target(WAVE_SITE_ADDR, tail_branch), tail_limit_va)
            self.assertEqual(struct.unpack_from("<4I", tail_code, 0x60), clamp_words)


class TestReleaseAudit(unittest.TestCase):
    def test_release_tree_is_clean(self) -> None:
        findings = audit_repository(ROOT)
        self.assertEqual(findings, [], f"Release audit failed: {findings}")


class TestTargets(unittest.TestCase):
    def test_v030_targets_and_modular_flags(self):
        import build as cli
        from contextlib import redirect_stderr
        from io import StringIO
        from src.customizer.engine import LIVE_MODULE_IDS, compute_budget
        from src.raw_a.lzss import lzss_2bit_compress, lzss_2bit_verify_inplace

        parser = cli.build_arg_parser()
        self.assertEqual(parser.parse_args([]).target, "full")
        self.assertEqual(parser.parse_args(["--fw-version", "2.51"]).target, "full")
        self.assertEqual(
            set(cli.TARGETS),
            {"full", "r3", "opengate-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a"},
        )
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["--target", "r2"])

        # Verify 6-in-1 budget fits and reserved slots are blocked from direct build
        b_full = compute_budget(LIVE_MODULE_IDS)
        self.assertTrue(b_full["can_build_now"])
        self.assertTrue(b_full["fits_ffboot"])
        b_res = compute_budget(["shutter-180", "af-v7-serial"])
        self.assertFalse(b_res["can_build_now"])

        # Verify 2-bit LZSS roundtrip + in-place margin
        sample = (b"GFX100II-RAW-A-v1.0-OPEN-GATE-4K-" * 20) + bytes(range(256))
        comp = lzss_2bit_compress(sample)
        ip = lzss_2bit_verify_inplace(comp, sample, cave_cap=len(sample) + 64)
        self.assertTrue(ip["ok"])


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
                {"opengate-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a", "r3", "full"},
            )
            self.assertEqual(receipt_250["manifests"]["r3"]["total_words"], 908)
            self.assertEqual(receipt_250["manifests"]["r3"]["wave_ms"], 30)
            self.assertEqual(receipt_250["manifests"]["fast-waveform"]["words"], 45)
            self.assertEqual(receipt_250["manifests"]["fast-waveform"]["wave_ms"], 30)
            self.assertEqual(receipt_250["manifests"]["full"]["features"], [
                "og-24p", "oversampled-4k", "shutter-180", "fast-waveform", "hdmi-4x3", "raw-a",
            ])
            self.assertEqual(
                receipt_250["manifests"]["fast-waveform"]["sha256"],
                "6911932bd6242a64bb56cfe91c78cf92d095a7dbda6e907861e525e83f6c975b",
            )

            self.check_video_targets(receipt_250, (
                "a3f9525cbe9442ef1ebd96dc5f6ba2996addadcd8a9e1aa74ee12aec759e9dfa",
                "62d2736d60c9040c725cfbd357ecc423ee6b39bee627806a747a2bfebda729e7",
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
                    "ec6170dd75b9bc3e853d18190f34e92e2a37f0473f90924c3174aadbb1ea8441",
                )
                self.check_video_targets(receipt_251, (
                    "df2d3e3a64c187980833c77ea7bd9c7c49061e67dd36a8098174c47bc0ead887",
                    "ddb4281f0afcfacf6e98d440f22111093d646997721fc92dd229fc58d937fcfa",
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
