#!/usr/bin/env python3
"""Zero-dependency local desktop web GUI for GFX100 II `fraw-tool` batch CinemaDNG transcoding.

Runs on Python 3.10+ standard library only (no Pillow/Flask/FastAPI required):
  - Auto-detects mounted CFexpress/SD volumes and scans `.FRW` RAW clips via `fraw-tool inspect`
  - Auto-pairs companion `O5/N5/M5xxxx.BIN` metadata and `.MOV` audio/timecode files
  - Renders live sRGB gamma-corrected PNG thumbnails from `fraw-tool preview` (pure stdlib zlib)
  - Exports SOF3, RAW12 or RAW16 with optional pre-demosaic NR on RA5F clips
  - Tracks live per-clip frame progress, throughput, disk headroom, and supports power-loss `recover`

Usage:
  python3 tools/fraw-tool/gui.py [--port 8766] [--source /Volumes/CFEXPRESS] [--out ./raw_exports] [--open]
"""

from __future__ import annotations

from contextvars import ContextVar, copy_context
import argparse
import http.server
import json
import math
import os
import platform
import shutil
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
GUI_HTML = HERE / "gui.html"
# Four-language strings adapted from markerchun's contribution (issue #3).
LOCALES = HERE / "locales.json"
LANGS = ("zh", "en", "ko", "ja")
LANG = ContextVar("language", default="zh")
NR_MODES = ("off", "standard", "strong")
CARGO_TOML = HERE / "Cargo.toml"

def _L(zh: str, ko: str, en: str, ja: str) -> str:
    return {"zh": zh, "en": en, "ko": ko, "ja": ja}[LANG.get()]


def supports_nr(binary: Optional[Path]) -> bool:
    """Older converters have no capabilities command. Keep their normal exports usable."""
    if not binary:
        return False
    try:
        result = subprocess.run([str(binary), "capabilities"], text=True, capture_output=True, timeout=3)
        if result.returncode == 0:
            caps = json.loads(result.stdout)
            return isinstance(caps, dict) and caps.get("direct_export_nr") is True
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return False


def reserve_output(root: Path, stem: str, nr: str) -> Path:
    """Claim a fresh directory even for repeated exports and simultaneous jobs."""
    name = stem if nr == "off" else f"{stem}_NR_{nr}"
    for i in range(1, 10001):
        path = root / (name if i == 1 else f"{name}_{i}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError(f"No unused output directory for {name}")


# Precompute sRGB gamma LUT (0..255 linear -> 0..255 sRGB) with approximate GFX100 II daylight gains
def _build_channel_lut(gain: float) -> bytes:
    table = bytearray(256)
    for i in range(256):
        lin = min(1.0, (i / 255.0) * gain)
        if lin <= 0.0031308:
            srgb = 12.92 * lin
        else:
            srgb = 1.055 * (lin ** (1.0 / 2.4)) - 0.055
        table[i] = max(0, min(255, int(round(srgb * 255.0))))
    return bytes(table)


_LUT_R = _build_channel_lut(1.92)
_LUT_G = _build_channel_lut(1.05)
_LUT_B = _build_channel_lut(1.70)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def ppm16_to_png_bytes(ppm_bytes: bytes, max_width: int = 560, *,
                       neutral_q16: Optional[List[int]] = None) -> bytes:
    """Convert 16-bit big-endian P6 PPM from `fraw-tool preview` into a downscaled sRGB PNG (stdlib only)."""
    if not ppm_bytes.startswith(b"P6"):
        raise ValueError("Not a P6 PPM image")
    # Parse whitespace-separated P6 header: magic, width, height, maxval
    pos = 2
    n = len(ppm_bytes)
    tokens: List[bytes] = []
    while len(tokens) < 3 and pos < n:
        while pos < n and ppm_bytes[pos] in b" \t\r\n":
            pos += 1
        if pos < n and ppm_bytes[pos] == ord("#"):
            while pos < n and ppm_bytes[pos] != ord("\n"):
                pos += 1
            continue
        start = pos
        while pos < n and ppm_bytes[pos] not in b" \t\r\n":
            pos += 1
        if pos > start:
            tokens.append(ppm_bytes[start:pos])
    if len(tokens) != 3:
        raise ValueError("Incomplete PPM header")
    w = int(tokens[0])
    h = int(tokens[1])
    maxval = int(tokens[2])
    # Skip single whitespace byte separating header from raster
    if pos < n and ppm_bytes[pos] in b" \t\r\n":
        pos += 1
    pix = memoryview(ppm_bytes)[pos:]
    bytes_per_sample = 2 if maxval > 255 else 1
    row_stride = w * 3 * bytes_per_sample
    if len(pix) < row_stride * h:
        raise ValueError("Truncated PPM pixel payload")

    step = max(1, int(math.ceil(w / max(64, max_width))))
    out_w = (w + step - 1) // step
    out_h = (h + step - 1) // step

    if neutral_q16 is None:
        # Older converters do not report white balance.
        lut_r, lut_g, lut_b = _LUT_R, _LUT_G, _LUT_B
    else:
        if len(neutral_q16) != 3 or any(v <= 0 for v in neutral_q16):
            raise ValueError("Invalid preview white balance")
        # DNG AsShotNeutral is the neutral colour, not a multiplier.
        lut_r, lut_g, lut_b = (_build_channel_lut(neutral_q16[1] / v) for v in neutral_q16)
    raw_rows = bytearray(out_h * (1 + out_w * 3))
    out_pos = 0
    pix_step = step * 3 * bytes_per_sample

    for y in range(0, h, step):
        raw_rows[out_pos] = 0  # PNG filter type 0 (None)
        out_pos += 1
        row_off = y * row_stride
        row_end = row_off + w * 3 * bytes_per_sample
        off = row_off
        if bytes_per_sample == 2:
            # Take high byte of each 16-bit big-endian channel -> fast 8-bit linear approximation
            while off < row_end:
                raw_rows[out_pos] = lut_r[pix[off]]
                raw_rows[out_pos + 1] = lut_g[pix[off + 2]]
                raw_rows[out_pos + 2] = lut_b[pix[off + 4]]
                out_pos += 3
                off += pix_step
        else:
            while off < row_end:
                raw_rows[out_pos] = lut_r[pix[off]]
                raw_rows[out_pos + 1] = lut_g[pix[off + 1]]
                raw_rows[out_pos + 2] = lut_b[pix[off + 2]]
                out_pos += 3
                off += pix_step

    ihdr = struct.pack(">IIBBBBB", out_w, out_h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=3)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def find_fraw_tool_binary(explicit: Optional[Path] = None) -> Optional[Path]:
    """Locate compiled `fraw-tool` executable across local target dirs or PATH."""
    exe = "fraw-tool.exe" if platform.system() == "Windows" else "fraw-tool"
    candidates: List[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser().resolve())
    candidates.extend(
        [
            HERE / "target" / "release" / exe,
            HERE / "target" / "debug" / exe,
            HERE / exe,
        ]
    )
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    found = shutil.which(exe)
    return Path(found).resolve() if found else None


def detect_mounted_volumes() -> List[Dict[str, Any]]:
    """Discover mounted removable disks/volumes and flag those containing RAW `.FRW` clips."""
    roots: List[Path] = []
    sys_name = platform.system()
    if sys_name == "Darwin":
        vol_root = Path("/Volumes")
        try:
            if vol_root.is_dir():
                for p in sorted(vol_root.iterdir()):
                    if p.is_dir() and not p.is_symlink() and p.name != "Macintosh HD":
                        roots.append(p)
        except OSError:
            pass
    elif sys_name == "Linux":
        for base in (Path("/media"), Path("/run/media"), Path("/mnt")):
            try:
                if base.is_dir():
                    for sub in sorted(base.iterdir()):
                        if sub.is_dir():
                            children = [c for c in sub.iterdir() if c.is_dir()]
                            if children and base.name in ("media",):
                                roots.extend(children)
                            else:
                                roots.append(sub)
            except OSError:
                pass
    elif sys_name == "Windows":
        for ch in "DEFGHIJKLMNOPQRSTUVWXYZ":
            p = Path(f"{ch}:\\")
            try:
                if p.exists():
                    roots.append(p)
            except OSError:
                continue

    results: List[Dict[str, Any]] = []
    for p in roots:
        try:
            frw_count = sum(1 for f in p.iterdir() if f.is_file() and f.suffix.upper() == ".FRW")
            usage = shutil.disk_usage(p)
            results.append(
                {
                    "name": p.name or str(p),
                    "path": str(p),
                    "frw_count": frw_count,
                    "free_gb": round(usage.free / 1e9, 1),
                    "total_gb": round(usage.total / 1e9, 1),
                }
            )
        except OSError:
            continue
    results.sort(key=lambda x: (-x["frw_count"], x["name"].lower()))
    return results


def _find_companion_meta(frw_path: Path) -> Optional[Path]:
    stem = frw_path.stem.upper()
    prefix_map = {"G5": "O5", "S5": "N5", "R5": "M5"}
    if len(stem) >= 3 and stem[:2] in prefix_map and stem[2:].isdigit():
        mname = f"{prefix_map[stem[:2]]}{stem[2:]}.BIN"
        for cand in (frw_path.parent / "DCIM" / "101_FUJI" / mname, frw_path.parent / mname):
            if cand.is_file():
                return cand
    return None


def _collect_mov_candidates(source_dir: Path) -> List[Dict[str, Any]]:
    movs: List[Path] = []
    seen = set()
    search_dirs = [source_dir]
    dcim = source_dir / "DCIM"
    if dcim.is_dir():
        try:
            for sub in sorted(dcim.iterdir()):
                if sub.is_dir():
                    search_dirs.append(sub)
        except OSError:
            pass
    for d in search_dirs:
        try:
            for p in sorted(d.iterdir()):
                if p.is_file() and p.suffix.upper() == ".MOV" and not p.name.startswith("._"):
                    key = str(p.resolve())
                    if key not in seen:
                        seen.add(key)
                        movs.append(p)
        except OSError:
            continue

    out: List[Dict[str, Any]] = []
    for p in movs:
        try:
            st = p.stat()
            out.append(
                {
                    "name": p.name,
                    "rel": str(p.relative_to(source_dir)),
                    "path": str(p),
                    "bytes": st.st_size,
                    "mtime": st.st_mtime,
                }
            )
        except OSError:
            continue
    out.sort(key=lambda x: (x["mtime"], x["name"]))
    return out


def _auto_pair_mov(frw_mtime: float, movs: List[Dict[str, Any]], used_paths: set) -> Optional[str]:
    """Pair a `.FRW` clip with the closest companion `.MOV` recorded within +-120 s."""
    best_path: Optional[str] = None
    best_dt = 120.0
    for m in movs:
        if m["path"] in used_paths:
            continue
        dt = abs(m["mtime"] - frw_mtime)
        if dt <= best_dt:
            best_dt = dt
            best_path = m["path"]
    if best_path is not None:
        used_paths.add(best_path)
    return best_path


def scan_source_directory(source_dir: Path, fraw_bin: Optional[Path]) -> Dict[str, Any]:
    """Scan a card or folder for `.FRW` clips, inspect them via `fraw-tool`, and auto-pair `.MOV`."""
    src = source_dir.expanduser().resolve()
    if not src.is_dir():
        raise ValueError(_L(f"目录不存在: {src}", f"폴더가 없어요: {src}", f"Folder not found: {src}", f"フォルダがありません: {src}"))

    frw_files: List[Path] = []
    try:
        for p in sorted(src.iterdir()):
            if p.is_file() and p.suffix.upper() == ".FRW" and not p.name.startswith("._"):
                frw_files.append(p)
        # Also inspect 1-level subfolders if root has no .FRW files
        if not frw_files:
            for sub in sorted(src.iterdir()):
                if sub.is_dir() and not sub.name.startswith("."):
                    for p in sorted(sub.iterdir()):
                        if p.is_file() and p.suffix.upper() == ".FRW" and not p.name.startswith("._"):
                            frw_files.append(p)
    except OSError as exc:
        raise ValueError(_L(f"无法读取目录 {src}: {exc}", f"폴더를 읽을 수 없어요 {src}: {exc}", f"Cannot read folder {src}: {exc}", f"フォルダを読めません {src}: {exc}")) from exc

    movs = _collect_mov_candidates(src)
    used_movs: set = set()
    clips: List[Dict[str, Any]] = []

    for fp in frw_files:
        st = fp.stat()
        meta_p = _find_companion_meta(fp)
        paired_mov = _auto_pair_mov(st.st_mtime, movs, used_movs)
        inspect_data: Dict[str, Any] = {}
        inspect_err: Optional[str] = None
        if fraw_bin is not None and fraw_bin.is_file():
            try:
                proc = subprocess.run(
                    [str(fraw_bin), "inspect", str(fp)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    inspect_data = json.loads(proc.stdout.strip().splitlines()[-1])
                else:
                    inspect_err = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
            except Exception as exc:
                inspect_err = str(exc)

        w = int(inspect_data.get("dma_width", 0))
        h = int(inspect_data.get("dma_height", 0))
        frames = int(inspect_data.get("frames", 0))
        fmt = str(inspect_data.get("format", "FRAW_V1" if inspect_data else "UNKNOWN"))
        mode_label = (
            "8K 16:9" if w >= 7800 else
            "Open Gate 4:3" if w >= 3900 and h >= 2880 else
            "4K 16:9" if w >= 3840 and h >= 2160 else
            f"{w}x{h}" if w else _L("未解析", "해석 안 됨", "Unknown", "未解析")
        )
        clips.append(
            {
                "name": fp.name,
                "stem": fp.stem,
                "path": str(fp),
                "bytes": st.st_size,
                "gb": round(st.st_size / 1e9, 3),
                "mtime": st.st_mtime,
                "format": fmt,
                "mode_label": mode_label,
                "dma_width": w,
                "dma_height": h,
                "frames": frames,
                "duration_sec": round(frames / 23.976, 1) if frames > 0 else 0.0,
                "rm6e_frames": int(inspect_data.get("rm6e_frames", 0)),
                "iso_f0": int(inspect_data.get("iso_f0", 0)),
                "aperture_f100_f0": int(inspect_data.get("aperture_f100_f0", 0)),
                "warnings": int(inspect_data.get("warnings", 0)),
                "crc_bad_frames": int(inspect_data.get("crc_bad_frames", 0)),
                "trailing_bytes": int(inspect_data.get("trailing_uncommitted_bytes", 0)),
                "meta_path": str(meta_p) if meta_p else None,
                "paired_mov": paired_mov,
                "inspect_error": inspect_err,
            }
        )

    return {
        "source_dir": str(src),
        "clips": clips,
        "mov_candidates": movs,
        "fraw_tool_ready": bool(fraw_bin and fraw_bin.is_file()),
    }


def pick_folder_dialog(prompt_title: str) -> Optional[str]:
    """Open a native desktop folder chooser (macOS AppleScript / Linux zenity)."""
    sys_name = platform.system()
    try:
        if sys_name == "Darwin":
            script = f'POSIX path of (choose folder with prompt "{prompt_title}")'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip().rstrip("/") or "/"
        elif sys_name == "Linux" and shutil.which("zenity"):
            proc = subprocess.run(
                ["zenity", "--file-selection", "--directory", f"--title={prompt_title}"],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
    except Exception:
        return None
    return None


def reveal_in_file_manager(path: Path) -> bool:
    target = path.expanduser().resolve()
    if not target.exists():
        return False
    try:
        sys_name = platform.system()
        if sys_name == "Darwin":
            subprocess.Popen(["open", str(target)])
            return True
        if sys_name == "Linux" and shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", str(target)])
            return True
        if sys_name == "Windows":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return True
    except Exception:
        return False
    return False


def create_gui_handler(
    *,
    default_source: Optional[Path] = None,
    default_out: Optional[Path] = None,
    explicit_bin: Optional[Path] = None,
) -> type[http.server.BaseHTTPRequestHandler]:
    """Create the thread-safe HTTP request handler for the `fraw-tool` batch GUI."""
    bin_box: List[Optional[Path]] = [find_fraw_tool_binary(explicit_bin)]
    state_lock = threading.Lock()
    jobs: Dict[str, Dict[str, Any]] = {}
    job_procs: Dict[str, Optional[subprocess.Popen[str]]] = {}
    preview_cache: Dict[Tuple[str, int, str, int, int, int, int], bytes] = {}
    compile_state: Dict[str, Any] = {"running": False, "ok": None, "log": ""}

    def _run_batch_job(job_id: str) -> None:
        try:
            _export_clips(job_id)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            with state_lock:
                job = jobs[job_id]
                job.update(status="failed", error=str(exc))
                job["logs"].append(f"[ERR] {exc}")
                for item in job["items"]:
                    if item["status"] == "running":
                        item.update(status="failed", error=str(exc))
                    elif item["status"] == "queued":
                        item["status"] = "cancelled"

    def _export_clips(job_id: str) -> None:
        with state_lock:
            job = jobs[job_id]
            items = list(job["items"])
            opts = dict(job["options"])
            out_root = Path(job["out_dir"]).expanduser().resolve()
            fraw_bin = bin_box[0]

        if fraw_bin is None or not fraw_bin.is_file():
            with state_lock:
                job["status"] = "failed"
                job["error"] = _L("未找到已编译的 fraw-tool，请先点击左侧「一键编译 fraw-tool」", "컴파일된 fraw-tool을 찾을 수 없어요. 왼쪽의 'fraw-tool 컴파일'을 먼저 누르세요", "Compiled fraw-tool not found. Click 'Compile fraw-tool' on the left first", "コンパイル済みの fraw-tool がありません。先に左の「fraw-tool をコンパイル」を押してください")
            return

        out_root.mkdir(parents=True, exist_ok=True)
        with state_lock:
            job["status"] = "running"
            job["started_at"] = time.time()

        any_err = False
        for idx, item in enumerate(items):
            with state_lock:
                if job.get("cancel_requested"):
                    job["status"] = "cancelled"
                    for rem in job["items"][idx:]:
                        if rem["status"] == "queued":
                            rem["status"] = "cancelled"
                    return
                item_state = job["items"][idx]
                item_state["status"] = "running"
                item_state["started_at"] = time.time()

            src_p = Path(item["path"])
            clip_out = reserve_output(out_root, src_p.stem, opts["nr"])
            is_fraw_v1 = item.get("format") == "FRAW_V1"

            cmd: List[str]
            if is_fraw_v1:
                cmd = [
                    str(fraw_bin),
                    "export-cdng",
                    str(src_p),
                    "--out",
                    str(clip_out),
                    "--compression",
                    str(opts["compression"]),
                    "--pdaf-repair",
                    str(opts["pdaf_repair"]),
                    "--baseline-ev",
                    str(opts["baseline_ev"]),
                    "--threads",
                    str(opts["threads"]),
                ]
                if opts.get("crop_active"):
                    cmd.append("--crop-active")
            else:
                cmd = [
                    str(fraw_bin),
                    "direct-export",
                    str(src_p),
                    "--out",
                    str(clip_out),
                    "--compression",
                    str(opts["compression"]),
                    "--pdaf-repair",
                    str(opts["pdaf_repair"]),
                    "--wb",
                    str(opts["wb"]),
                    "--baseline-ev",
                    str(opts["baseline_ev"]),
                    "--threads",
                    str(opts["threads"]),
                    "--prefix",
                    src_p.stem,
                ]
                if opts.get("crop_active"):
                    cmd.append("--crop-active")
                if opts["nr"] != "off":
                    cmd.extend(["--nr", opts["nr"]])
                if item.get("paired_mov"):
                    cmd.extend(["--mov", str(item["paired_mov"])])
                if item.get("meta_path"):
                    cmd.extend(["--meta", str(item["meta_path"])])
                start_f = int(opts.get("start_frame") or 0)
                if start_f > 0:
                    cmd.extend(["--start-frame", str(start_f)])
                max_f = opts.get("max_frames")
                if max_f is not None and int(max_f) > 0:
                    cmd.extend(["--max-frames", str(int(max_f))])

            expected_frames = int(item.get("frames") or 0)
            start_f_val = int(opts.get("start_frame") or 0)
            if expected_frames > 0:
                rem_f = max(0, expected_frames - start_f_val)
                if opts.get("max_frames") is not None and int(opts["max_frames"]) > 0:
                    expected_frames = min(rem_f, int(opts["max_frames"]))
                else:
                    expected_frames = rem_f

            with state_lock:
                item_state["out_dir"] = str(clip_out)
                item_state["command"] = " ".join(cmd)
                item_state["expected_frames"] = expected_frames

            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            with state_lock:
                job_procs[job_id] = proc

            # Poll live exported .dng frame count until subprocess exits
            while proc.poll() is None:
                with state_lock:
                    if job.get("cancel_requested"):
                        proc.terminate()
                        break
                try:
                    cur_dngs = sum(1 for p in clip_out.iterdir() if p.suffix.lower() == ".dng")
                    with state_lock:
                        item_state["done_frames"] = min(expected_frames, cur_dngs) if expected_frames else cur_dngs
                except OSError:
                    pass
                time.sleep(0.25)

            stdout_txt, stderr_txt = proc.communicate()
            with state_lock:
                job_procs[job_id] = None
                if job.get("cancel_requested"):
                    item_state["status"] = "cancelled"
                    job["status"] = "cancelled"
                    for rem in job["items"][idx + 1 :]:
                        if rem["status"] == "queued":
                            rem["status"] = "cancelled"
                    return

                item_state["finished_at"] = time.time()
                item_state["elapsed_sec"] = round(item_state["finished_at"] - item_state["started_at"], 2)
                if proc.returncode == 0:
                    result_json: Dict[str, Any] = {}
                    lines = [ln for ln in stdout_txt.strip().splitlines() if ln.strip()]
                    if lines:
                        try:
                            result_json = json.loads(lines[-1])
                        except json.JSONDecodeError:
                            result_json = {"raw_stdout": stdout_txt.strip()}
                    item_state["status"] = "done"
                    item_state["result"] = result_json
                    item_state["done_frames"] = int(
                        result_json.get("frames_exported") or result_json.get("frames") or expected_frames
                    )
                    item_state["output_bytes"] = int(result_json.get("output_bytes", 0))
                    job["total_output_bytes"] += item_state["output_bytes"]
                    job["completed_clips"] += 1
                    job["logs"].append(
                        f"[OK] {src_p.name} -> {clip_out} ({item_state['done_frames']}{_L(' 帧', '프레임', ' frames', 'フレーム')}, "
                        f"{item_state['output_bytes'] / 1e6:.1f} MB, {item_state['elapsed_sec']} s)"
                    )
                else:
                    any_err = True
                    err_msg = (stderr_txt or stdout_txt).strip() or f"exit code {proc.returncode}"
                    item_state["status"] = "failed"
                    item_state["error"] = err_msg
                    job["failed_clips"] += 1
                    job["logs"].append(f"[ERR] {src_p.name}: {err_msg}")

        with state_lock:
            job["finished_at"] = time.time()
            job["elapsed_sec"] = round(job["finished_at"] - job["started_at"], 2)
            job["status"] = "done_with_errors" if any_err else "done"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

        def _send_json(self, code: int, obj: Any) -> None:
            raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, code: int, data: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _select_language(self) -> None:
            lang = self.headers.get("X-Fraw-Language", "zh")
            LANG.set(lang if lang in LANGS else "zh")

        def do_GET(self) -> None:
            self._select_language()
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/locales.json":
                self._send_bytes(200, LOCALES.read_bytes(), "application/json; charset=utf-8")
                return
            if parsed.path in ("/", "/index.html"):
                self._send_bytes(200, GUI_HTML.read_bytes(), "text/html; charset=utf-8")
                return

            if parsed.path == "/api/status":
                with state_lock:
                    if bin_box[0] is None or not bin_box[0].is_file():
                        bin_box[0] = find_fraw_tool_binary(explicit_bin)
                    fbin = bin_box[0]
                    cstate = dict(compile_state)
                self._send_json(
                    200,
                    {
                        "fraw_tool_ready": bool(fbin and fbin.is_file()),
                        "fraw_tool_path": str(fbin) if fbin else None,
                        "cargo_available": bool(shutil.which("cargo")),
                        "cpu_threads": min(8, os.cpu_count() or 4),
                        "supports_nr": supports_nr(fbin),
                        "default_source": str(default_source.resolve()) if default_source else "",
                        "default_out": str(default_out.resolve()) if default_out else str((Path.cwd() / "raw_exports").resolve()),
                        "volumes": detect_mounted_volumes(),
                        "compile": cstate,
                    },
                )
                return

            if parsed.path == "/api/disk":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_path = (qs.get("path") or [""])[0].strip()
                if not raw_path:
                    self._send_json(400, {"error": "Missing path"})
                    return
                p = Path(raw_path).expanduser()
                probe = p
                while not probe.exists() and probe.parent != probe:
                    probe = probe.parent
                try:
                    u = shutil.disk_usage(probe)
                    self._send_json(
                        200,
                        {
                            "path": str(p),
                            "probe": str(probe),
                            "free_bytes": u.free,
                            "free_gb": round(u.free / 1e9, 2),
                            "total_gb": round(u.total / 1e9, 2),
                        },
                    )
                except OSError as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/preview":
                qs = urllib.parse.parse_qs(parsed.query)
                clip_s = (qs.get("path") or [""])[0].strip()
                wb = (qs.get("wb") or ["camera"])[0]
                try:
                    frame_idx = int((qs.get("frame") or ["0"])[0])
                    start = int((qs.get("start_frame") or ["0"])[0])
                    if min(frame_idx, start) < 0 or wb not in ("camera", "auto", "daylight", "d65", "tungsten"):
                        raise ValueError
                except ValueError:
                    self._send_json(400, {"error": "Invalid preview frame or white balance"})
                    return
                if not clip_s:
                    self._send_json(400, {"error": "Missing clip path"})
                    return
                with state_lock:
                    fbin = bin_box[0]
                if fbin is None or not fbin.is_file():
                    self._send_json(400, {"error": "fraw-tool not compiled"})
                    return
                clip_p = Path(clip_s)
                if not clip_p.is_file():
                    self._send_json(404, {"error": "Clip not found"})
                    return
                try:
                    stat = clip_p.stat()
                    key = (clip_s, frame_idx, wb, start, stat.st_size, stat.st_mtime_ns, fbin.stat().st_mtime_ns)
                    with state_lock:
                        cached = preview_cache.get(key)
                    if cached is not None:
                        self._send_bytes(200, cached, "image/png")
                        return
                    with tempfile.TemporaryDirectory(prefix="fraw_prev_") as td:
                        ppm_p = Path(td) / "prev.ppm"
                        proc = subprocess.run(
                            [str(fbin), "preview", str(clip_p), "--frame", str(frame_idx),
                             "--wb-info", wb, "--start-frame", str(start), "-o", str(ppm_p)],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        if proc.returncode != 0 or not ppm_p.is_file():
                            self._send_json(400, {"error": (proc.stderr or proc.stdout).strip() or "preview failed"})
                            return
                        neutral = json.loads(proc.stdout).get("wb_neutral_q16")
                        png = ppm16_to_png_bytes(ppm_p.read_bytes(), max_width=560, neutral_q16=neutral)
                    with state_lock:
                        if len(preview_cache) > 48:
                            preview_cache.clear()
                        preview_cache[key] = png
                    self._send_bytes(200, png, "image/png")
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if parsed.path.startswith("/api/jobs/"):
                job_id = parsed.path[len("/api/jobs/") :]
                with state_lock:
                    job = jobs.get(job_id)
                    snap = json.loads(json.dumps(job)) if job is not None else None
                if snap is None:
                    self._send_json(404, {"error": "Job not found"})
                    return
                self._send_json(200, snap)
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            self._select_language()
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            if parsed.path == "/api/compile":
                if not shutil.which("cargo"):
                    self._send_json(400, {"error": _L("未检测到 Rust cargo，请先安装 Rust 工具链", "Rust cargo가 없어요. Rust를 먼저 설치하세요", "Rust cargo not found. Install Rust first", "Rust cargo がありません。先に Rust をインストールしてください")})
                    return
                with state_lock:
                    if compile_state["running"]:
                        self._send_json(200, dict(compile_state))
                        return
                    compile_state["running"] = True
                    compile_state["ok"] = None
                    compile_state["log"] = _L("正在编译 fraw-tool (--release)...", "fraw-tool 컴파일 중 (--release)...", "Compiling fraw-tool (--release)...", "fraw-tool をコンパイル中 (--release)...")

                def _do_compile() -> None:
                    proc = subprocess.run(
                        ["cargo", "build", "--release", "--manifest-path", str(CARGO_TOML)],
                        capture_output=True,
                        text=True,
                    )
                    with state_lock:
                        compile_state["running"] = False
                        compile_state["ok"] = proc.returncode == 0
                        compile_state["log"] = (proc.stderr or proc.stdout).strip()[-2000:]
                        if proc.returncode == 0:
                            bin_box[0] = find_fraw_tool_binary(explicit_bin)

                threading.Thread(target=_do_compile, daemon=True).start()
                self._send_json(200, {"started": True})
                return

            if parsed.path == "/api/pick-folder":
                title = str(payload.get("title") or _L("选择文件夹", "폴더 선택", "Choose folder", "フォルダを選択"))
                picked = pick_folder_dialog(title)
                self._send_json(200, {"path": picked})
                return

            if parsed.path == "/api/reveal":
                raw_p = str(payload.get("path") or "").strip()
                ok = reveal_in_file_manager(Path(raw_p)) if raw_p else False
                self._send_json(200 if ok else 400, {"ok": ok})
                return

            if parsed.path == "/api/scan":
                raw_src = str(payload.get("source_dir") or "").strip()
                if not raw_src:
                    self._send_json(400, {"error": _L("请先选择或输入素材目录", "소스 폴더를 먼저 선택하거나 입력하세요", "Choose or type a source folder first", "先にソースフォルダを選択または入力してください")})
                    return
                try:
                    with state_lock:
                        fbin = bin_box[0] or find_fraw_tool_binary(explicit_bin)
                        bin_box[0] = fbin
                    res = scan_source_directory(Path(raw_src), fbin)
                    self._send_json(200, res)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/recover":
                raw_in = str(payload.get("path") or "").strip()
                raw_out = str(payload.get("out_dir") or "").strip()
                if not raw_in or not raw_out:
                    self._send_json(400, {"error": _L("缺少输入或输出路径", "입력 또는 출력 경로가 없어요", "Input or output path is missing", "入力または出力パスがありません")})
                    return
                with state_lock:
                    fbin = bin_box[0]
                if fbin is None or not fbin.is_file():
                    self._send_json(400, {"error": _L("fraw-tool 尚未编译", "fraw-tool이 아직 컴파일되지 않았어요", "fraw-tool is not compiled yet", "fraw-tool がまだコンパイルされていません")})
                    return
                src_p = Path(raw_in)
                out_dir = Path(raw_out).expanduser().resolve()
                out_dir.mkdir(parents=True, exist_ok=True)
                clean_p = out_dir / f"{src_p.stem}_recovered.FRW"
                if os.path.lexists(clean_p):
                    self._send_json(400, {"error": _L("恢复文件已存在，请换一个输出目录", "복구 파일이 이미 있습니다. 다른 폴더를 선택하세요.", "Recovered file already exists. Choose another folder.", "復元ファイルが既にあります。別のフォルダを選んでください。")})
                    return
                proc = subprocess.run(
                    [str(fbin), "recover", str(src_p), "-o", str(clean_p)],
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    self._send_json(400, {"error": (proc.stderr or proc.stdout).strip()})
                    return
                self._send_json(200, json.loads(proc.stdout.strip().splitlines()[-1]))
                return

            if parsed.path == "/api/export":
                clips = payload.get("clips") or []
                out_dir = str(payload.get("out_dir") or "").strip()
                if not clips:
                    self._send_json(400, {"error": _L("请至少勾选一个 .FRW 素材", ".FRW 소스를 하나 이상 선택하세요", "Select at least one .FRW source", ".FRW ソースを1つ以上選択してください")})
                    return
                if not out_dir:
                    self._send_json(400, {"error": _L("请指定输出目录", "출력 폴더를 지정하세요", "Choose an output folder", "出力フォルダを指定してください")})
                    return
                comp = str(payload.get("compression", "sof3"))
                if comp not in ("sof3", "raw12", "raw16"):
                    self._send_json(400, {"error": _L(f"不支持的压缩模式: {comp}", f"지원하지 않는 압축 모드: {comp}", f"Unsupported compression mode: {comp}", f"対応していない圧縮モード: {comp}")})
                    return
                pdaf = str(payload.get("pdaf_repair", "auto"))
                if pdaf not in ("auto", "force", "off"):
                    self._send_json(400, {"error": _L(f"不支持的 PDAF 模式: {pdaf}", f"지원하지 않는 PDAF 모드: {pdaf}", f"Unsupported PDAF mode: {pdaf}", f"対応していない PDAF モード: {pdaf}")})
                    return

                nr = payload.get("nr", "off")
                if nr not in NR_MODES:
                    self._send_json(400, {"error": "Invalid NR mode"})
                    return
                if nr != "off":
                    if any(c.get("format") != "RA5F" for c in clips):
                        self._send_json(400, {"error": _L("降噪仅支持 RA5F 素材", "RA5F만 노이즈 제거를 지원합니다", "NR requires RA5F clips", "ノイズ低減は RA5F のみ対応です")})
                        return
                    if not supports_nr(bin_box[0]):
                        self._send_json(400, {"error": _L("请重新编译以启用降噪", "다시 컴파일하여 노이즈 제거를 켜세요", "Rebuild fraw-tool to enable NR", "ノイズ低減には再ビルドが必要です")})
                        return
                job_id = uuid.uuid4().hex[:12]
                items_state = []
                for c in clips:
                    items_state.append(
                        {
                            "name": str(c.get("name") or Path(str(c["path"])).name),
                            "path": str(c["path"]),
                            "format": str(c.get("format", "RA5F")),
                            "frames": int(c.get("frames", 0)),
                            "paired_mov": c.get("paired_mov") or None,
                            "meta_path": c.get("meta_path") or None,
                            "status": "queued",
                            "done_frames": 0,
                            "expected_frames": int(c.get("frames", 0)),
                            "output_bytes": 0,
                            "elapsed_sec": 0.0,
                            "error": None,
                        }
                    )

                job_rec: Dict[str, Any] = {
                    "id": job_id,
                    "status": "queued",
                    "out_dir": out_dir,
                    "options": {
                        "compression": comp,
                        "nr": nr,
                        "wb": str(payload.get("wb", "camera")),
                        "crop_active": bool(payload.get("crop_active", False)),
                        "pdaf_repair": pdaf,
                        "baseline_ev": float(payload.get("baseline_ev", 0.0)),
                        "threads": max(1, min(32, int(payload.get("threads", min(8, os.cpu_count() or 4))))),
                        "start_frame": max(0, int(payload.get("start_frame") or 0)),
                        "max_frames": int(payload["max_frames"]) if payload.get("max_frames") else None,
                    },
                    "items": items_state,
                    "completed_clips": 0,
                    "failed_clips": 0,
                    "total_output_bytes": 0,
                    "elapsed_sec": 0.0,
                    "cancel_requested": False,
                    "logs": [_L(f"队列已建立：共 {len(items_state)} 段素材，压缩模式 {comp.upper()}", f"대기열 생성: 소스 {len(items_state)}개, 압축 모드 {comp.upper()}", f"Queue created: {len(items_state)} sources, compression {comp.upper()}", f"キューを作成: ソース {len(items_state)}件、圧縮モード {comp.upper()}")],
                }
                with state_lock:
                    jobs[job_id] = job_rec
                threading.Thread(target=copy_context().run, args=(_run_batch_job, job_id), daemon=True).start()
                self._send_json(200, {"job_id": job_id})
                return

            if parsed.path.startswith("/api/jobs/") and parsed.path.endswith("/cancel"):
                job_id = parsed.path[len("/api/jobs/") : -len("/cancel")]
                with state_lock:
                    job = jobs.get(job_id)
                    if job is None:
                        self._send_json(404, {"error": "Job not found"})
                        return
                    job["cancel_requested"] = True
                    proc = job_procs.get(job_id)
                    if proc is not None and proc.poll() is None:
                        proc.terminate()
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": "Not found"})

    return Handler


def run_gui_server(
    *,
    port: int = 8766,
    source_dir: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    fraw_bin: Optional[Path] = None,
    open_browser: bool = False,
) -> None:
    """Launch the local desktop `fraw-tool` batch transcode web GUI on `127.0.0.1:<port>`."""
    handler_cls = create_gui_handler(
        default_source=source_dir,
        default_out=out_dir,
        explicit_bin=fraw_bin,
    )

    class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    url = f"http://127.0.0.1:{port}/"
    with ReusableThreadingTCPServer(("127.0.0.1", port), handler_cls) as httpd:
        print(f"GFX100 II fraw-tool batch converter started -> {url}", flush=True)
        print("  Press Ctrl+C to stop.", flush=True)
        if open_browser:
            threading.Timer(0.4, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nBatch converter stopped.")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="GFX100 II fraw-tool local desktop batch CinemaDNG GUI")
    parser.add_argument("--port", type=int, default=8766, help="Local port (default: 8766)")
    parser.add_argument("--source", type=Path, default=None, help="Initial CFexpress or clip folder")
    parser.add_argument("--out", type=Path, default=None, help="Initial output folder")
    parser.add_argument("--bin", type=Path, default=None, help="Explicit path to compiled fraw-tool binary")
    parser.add_argument("--open", action="store_true", help="Open browser automatically on startup")
    args = parser.parse_args(argv)
    run_gui_server(
        port=args.port,
        source_dir=args.source,
        out_dir=args.out,
        fraw_bin=args.bin,
        open_browser=args.open,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
