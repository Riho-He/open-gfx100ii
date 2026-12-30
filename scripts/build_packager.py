#!/usr/bin/env python3
"""Build the host-side Slot 2 packager (`GPL-2.0-only`) in a private, pinned checkout of
`openfugaku/openfugaku-tools` (`fujimod-recovery`, formerly `justjake/fujimod`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = "https://github.com/openfugaku/openfugaku-tools.git"
REVISION = "98e18fef3ba438b17f2c9bde06bc032f284059a9"
TARGET = "gfx100ii-sd-card"
BINARY = TARGET + (".exe" if os.name == "nt" else "")
WRAPPER = ROOT / "tools" / (TARGET + ".rs")
DEFAULT_DIR = ROOT / "build" / "packager"


def check_tools() -> None:
    for name in ("git", "cargo", "rustc"):
        if not shutil.which(name):
            raise RuntimeError(f"Missing {name}. Install Git and Rust 1.88+ with Cargo and retry.")
    version = subprocess.check_output(["rustc", "--version"], text=True).strip()
    match = re.match(r"rustc (\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (1, 88):
        raise RuntimeError(f"Rust 1.88+ required. Found {version}")


def compile_packager(work: Path, source: bytes) -> Path:
    # Do not let Git variables from a parent checkout redirect operations to it.
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        env.pop(key, None)

    def run(*args: str) -> None:
        subprocess.run(args, cwd=work, env=env, check=True)

    print(f"Fetching {UPSTREAM} at {REVISION}", flush=True)
    run("git", "init", "--quiet", "--template=")
    run("git", "config", "--local", "core.fsmonitor", "false")
    run("git", "fetch", "--no-tags", "--depth=1", UPSTREAM, REVISION)
    head = subprocess.check_output(["git", "rev-parse", "FETCH_HEAD"], cwd=work, env=env, text=True)
    if head.strip() != REVISION:
        raise RuntimeError("Upstream commit mismatch. Aborting before checkout.")
    # The upstream emulator's LFS artwork is unrelated to the packager.
    run(
        "git",
        "-c",
        "filter.lfs.process=",
        "-c",
        "filter.lfs.smudge=",
        "-c",
        "filter.lfs.required=false",
        "checkout",
        "--quiet",
        "--detach",
        REVISION,
    )
    with (work / "crates/recovery/src/bin" / WRAPPER.name).open("xb") as dst:
        dst.write(source)
    run(
        "cargo",
        "build",
        "--locked",
        "--release",
        "--target-dir",
        "target",
        "-p",
        "fujimod-recovery",
        "--bin",
        TARGET,
    )
    binary = work / "target" / "release" / BINARY
    help_text = subprocess.check_output([str(binary), "--help"], cwd=work, text=True)
    if not help_text.startswith(f"Usage: {TARGET} sd-boot-v1-startup "):
        raise RuntimeError("The built packager failed its startup check.")
    return binary


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(out: Path) -> Path:
    source = WRAPPER.read_bytes()
    identity = {
        "upstream": UPSTREAM,
        "revision": REVISION,
        "wrapper_sha256": hashlib.sha256(source).hexdigest(),
        "host": f"{sys.platform}-{platform.machine()}",
    }
    binary = out / BINARY
    receipt = out / "receipt.json"
    if out.exists() or out.is_symlink():
        if (
            not out.is_symlink()
            and binary.is_file()
            and not binary.is_symlink()
            and os.access(binary, os.X_OK)
            and receipt.is_file()
            and not receipt.is_symlink()
        ):
            try:
                record = json.loads(receipt.read_text(encoding="utf-8"))
            except ValueError:
                record = None
            if record == {**identity, "binary_sha256": sha256(binary)}:
                print("Reusing verified local build.")
                return binary
        raise FileExistsError(f"Refusing to replace {out}. Use --out-dir with a new directory.")

    check_tools()
    out.parent.mkdir(parents=True, exist_ok=True)
    # Stage both files on the destination volume. Failed fetches/builds leave no partial install.
    with tempfile.TemporaryDirectory(prefix="gfx-packager-") as tmp:
        built = compile_packager(Path(tmp), source)
        with tempfile.TemporaryDirectory(dir=out.parent, prefix=".packager-") as stage:
            ready = Path(stage) / "ready"
            ready.mkdir()
            shutil.copy2(built, ready / BINARY)
            record = {**identity, "binary_sha256": sha256(ready / BINARY)}
            (ready / receipt.name).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            ready.rename(out)
    return binary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_DIR,
        help="New directory for the binary and receipt (default: build/packager)",
    )
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        print("Python 3.10+ is required.", file=sys.stderr)
        return 1
    try:
        binary = build(args.out_dir.expanduser().absolute())
    except subprocess.CalledProcessError as exc:
        print(f"Build failed ({exc.returncode}): {exc.cmd[0]}. See the output above.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    print(f"[PASS] Packager ready: {binary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
