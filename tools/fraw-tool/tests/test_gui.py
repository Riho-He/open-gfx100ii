"""Standard-library tests for language switching, NR availability and output isolation."""
import importlib.util
import io
import json
import re
import subprocess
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
