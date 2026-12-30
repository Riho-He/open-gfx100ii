"""Standard-library tests for language switching, NR availability and output isolation."""
import importlib.util
import io
import json
import re
import struct
import subprocess
import zlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fraw_gui", ROOT / "gui.py")
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)


class ConverterGuiTests(unittest.TestCase):
    @staticmethod
    def pixels(ppm, **kwargs):
        png = gui.ppm16_to_png_bytes(ppm, **kwargs)
        w, h = struct.unpack_from(">II", png, 16)
        start = png.index(b"IDAT")
        size = struct.unpack_from(">I", png, start - 4)[0]
        raw = zlib.decompress(png[start + 4:start + 4 + size])
        return [raw[i + 1:i + 1 + 3*w] for i in range(0, len(raw), 1 + 3*w)]

    def test_preview_white_balance_is_applied_before_gamma(self):
        ppm = b"P6\n1 1\n65535\n" + struct.pack(">3H", 8192, 8192, 8192)
        neutral = self.pixels(ppm, neutral_q16=[65536, 65536, 65536])[0]
        warm = self.pixels(ppm, neutral_q16=[32768, 65536, 65536])[0]
        self.assertEqual(neutral, bytes([99, 99, 99]))
        self.assertEqual(warm, bytes([137, 99, 99]))
        self.assertEqual(self.pixels(ppm), self.pixels(ppm, neutral_q16=None))

    def test_preview_cache_respects_wb_and_start_frame(self):
        with tempfile.TemporaryDirectory() as td:
            clip = Path(td) / "input.frw"
            clip.write_bytes(b"fixture")
            cls = gui.create_gui_handler(explicit_bin=Path(__file__))

            def convert(args, **kwargs):
                Path(args[args.index("-o") + 1]).write_bytes(b"P6\n1 1\n65535\n" + b"\x20\x00" * 3)
                wb = args[args.index("--wb-info") + 1]
                start = args[args.index("--start-frame") + 1]
                red = 32768 if wb == "camera" else 49152 if start == "0" else 65536
                info = json.dumps({"wb_neutral_q16": [red, 65536, 65536]})
                return subprocess.CompletedProcess(args, 0, info)

            def preview(wb, start):
                h = cls.__new__(cls)
                query = gui.urllib.parse.urlencode(dict(path=str(clip), frame=2, wb=wb, start_frame=start))
                h.path = "/api/preview?" + query
                h.headers = {}
                images = []
                h._send_bytes = lambda code, data, mime: images.append(data)
                h._send_json = lambda code, data: self.fail(str(data))
                h.do_GET()
                return images[0]

            with patch.object(gui.subprocess, "run", side_effect=convert) as run:
                camera = preview("camera", 0)
                auto = preview("auto", 0)
                self.assertNotEqual(camera, auto)
                self.assertNotEqual(auto, preview("auto", 1))
                self.assertEqual(camera, preview("camera", 0))
                self.assertEqual(run.call_count, 3)

    def test_locales_have_matching_placeholders(self):
        catalog = json.loads(gui.LOCALES.read_text(encoding="utf8"))
        self.assertEqual(set(catalog), set(gui.LANGS))
        page = gui.GUI_HTML.read_text(encoding="utf8")
        keys = set(re.findall(r'(?:data-(?:i18n|placeholder)=|\bt\()"([A-Za-z]+)"', page))
        self.assertFalse(keys - catalog["en"].keys())
        for lang, labels in catalog.items():
            self.assertEqual(labels.keys(), catalog["en"].keys())
            for key, text in labels.items():
                self.assertTrue(text.strip(), (lang, key))
                self.assertCountEqual(re.findall(r"\{\d+\}", text),
                                      re.findall(r"\{\d+\}", catalog["en"][key]), (lang, key))

    def test_directories_are_exclusive_across_jobs_and_presets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = gui.reserve_output(root, "G50000", "off")
            marker = original / "frame.dng"
            marker.write_bytes(b"prior")
            self.assertEqual(gui.reserve_output(root, "G50000", "off").name, "G50000_2")
            self.assertEqual(gui.reserve_output(root, "G50000", "standard").name, "G50000_NR_standard")
            with ThreadPoolExecutor(max_workers=4) as pool:
                dirs = list(pool.map(lambda _: gui.reserve_output(root, "G50000", "strong"), range(8)))
            self.assertEqual(len(set(dirs)), 8)
            self.assertEqual(marker.read_bytes(), b"prior")

    def test_capabilities_probe(self):
        for code, stdout, expected in [(1, "", False), (0, "{}", False), (0, "broken", False),
                                        (0, '{"direct_export_nr":true}', True)]:
            with patch.object(gui.subprocess, "run", return_value=subprocess.CompletedProcess([], code, stdout)):
                self.assertEqual(gui.supports_nr(Path("fraw-tool")), expected)

    def test_invalid_or_unsupported_nr_is_rejected_before_job_creation(self):
        with patch.object(gui, "supports_nr", return_value=False):
            cls = gui.create_gui_handler()
            for mode, fmt in [("invalid", "RA5F"), ("standard", "FRAW_V1"), ("strong", "RA5F")]:
                h = cls.__new__(cls)
                h.path = "/api/export"
                raw = json.dumps(dict(clips=[dict(path="test.frw", format=fmt)],
                                      out_dir="out", nr=mode)).encode()
                h.headers = {"Content-Length": str(len(raw)), "X-Fraw-Language": "en"}
                h.rfile = io.BytesIO(raw)
                response = []
                h._send_json = lambda code, data: response.append((code, data))
                h.do_POST()
                self.assertEqual(response[0][0], 400)
                self.assertIn("error", response[0][1])
