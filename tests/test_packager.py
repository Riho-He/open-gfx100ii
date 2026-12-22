"""Offline checks for the packager installer and the documented #5 workflow."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build
from scripts import build_packager as tool


class TestInstaller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="packager tests ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "new folder"
        self.exe = self.out / tool.BINARY

    @staticmethod
    def fake_compile(work, source):
        binary = work / tool.BINARY
        binary.write_bytes(b"test executable")
        binary.chmod(0o755)
        return binary

    def install(self):
        with patch.object(tool, "check_tools"), patch.object(tool, "compile_packager", self.fake_compile):
            self.assertEqual(tool.build(self.out), self.exe)

    def test_verified_rerun_needs_no_network_or_toolchain(self):
        self.install()
        with patch.object(tool, "check_tools", side_effect=AssertionError):
            self.assertEqual(tool.build(self.out), self.exe)
        self.assertEqual(build._checked_packager(str(self.exe)), self.exe)

    def test_changed_or_unrecognized_files_are_never_replaced(self):
        self.install()
        receipt = self.out / "receipt.json"
        original = json.loads(receipt.read_text())
        for content in (
            "bad json",
            json.dumps({**original, "revision": "other"}),
            json.dumps({**original, "wrapper_sha256": "other"}),
        ):
            receipt.write_text(content)
            with self.assertRaisesRegex(FileExistsError, "--out-dir"):
                tool.build(self.out)
            self.assertEqual(receipt.read_text(), content)
        receipt.write_text(json.dumps(original))
        self.exe.write_bytes(b"user file")
        with self.assertRaises(FileExistsError):
            tool.build(self.out)
        self.assertEqual(self.exe.read_bytes(), b"user file")

    def test_failed_build_leaves_destination_free_for_retry(self):
        with patch.object(tool, "check_tools"), patch.object(
            tool, "compile_packager", side_effect=subprocess.CalledProcessError(1, ["cargo"])
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                tool.build(self.out)
        self.assertFalse(self.out.exists())
        self.install()

    def test_rejects_wrong_pin_before_checkout(self):
        with patch.object(subprocess, "run") as run, patch.object(
            subprocess, "check_output", return_value="wrong\n"
        ):
            with self.assertRaisesRegex(RuntimeError, "commit mismatch"):
                tool.compile_packager(self.root, b"")
        commands = [args.args[0] for args in run.call_args_list]
        self.assertIn(tool.REVISION, commands[-1])
        self.assertNotIn("checkout", [arg for cmd in commands for arg in cmd])

    def test_missing_and_old_toolchains(self):
        with patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Missing git"):
                tool.check_tools()
        with patch("shutil.which", return_value="found"), patch.object(
            subprocess, "check_output", return_value="rustc 1.87.0"
        ):
            with self.assertRaisesRegex(RuntimeError, "1.88"):
                tool.check_tools()

    def test_bad_paths_fail_before_loading_firmware_or_starting_server(self):
        for argv in (
            ["--sd-card"],
            ["--sd-card", "--packager", str(self.exe)],
            ["--ui", "--packager", str(self.exe)],
        ):
            with self.assertRaisesRegex(build.PackagerError, "scripts/build_packager.py"):
                build.run_build(build.build_arg_parser().parse_args(argv))

    @unittest.skipIf(os.name == "nt", "symlinks require additional privileges on Windows")
    def test_symlink_cannot_redirect_install(self):
        self.install()
        link = self.root / "linked"
        link.symlink_to(self.out, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            tool.build(link)
        self.assertTrue(link.is_symlink())

    def test_guides_use_the_same_entry_point_and_pin(self):
        for name in ("README.md", "README.en.md", "DEPLOY_PROMPT.md"):
            text = (tool.ROOT / name).read_text(encoding="utf-8")
            self.assertIn("python3 scripts/build_packager.py", text)
            self.assertIn("tools/gfx100ii-sd-card.rs", text)
            self.assertIn("build/packager/gfx100ii-sd-card", text)
            self.assertIn(tool.REVISION, text)
            self.assertNotIn("../fujimod/target/", text)
            self.assertNotIn("use fujimod_recovery", text)
