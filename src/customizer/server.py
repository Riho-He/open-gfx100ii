"""Local desktop HTTP server for the GFX100 II Modular Slot 2 Customizer UI."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import shlex
import socketserver
import tempfile
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..bundle_r3 import derive_slot2_recipe, package_slot2_sd_card
from ..firmware_dat import FirmwareImage, load_firmware_image, sha256_file
from ..raw_a.builder import compile_raw_a_recorder
from .engine import (
    MODULE_CATALOG,
    PRESETS,
    compose_custom_manifest,
    compute_budget,
    verify_custom_in_unicorn,
)

HERE = Path(__file__).resolve().parent
UI_HTML = HERE / "ui.html"
DEFAULT_RECIPE_V250 = HERE.parents[1] / "recipes" / "gfx100ii_v250_slot2.json"


def create_ui_handler(
    *,
    firmware_dir: Path,
    out_dir: Path,
    packager: Optional[Path] = None,
    recipe_path: Optional[Path] = None,
    eterna_dat: Optional[Path] = None,
) -> type[http.server.BaseHTTPRequestHandler]:
    """Create the HTTP handler bound to local firmware/build directories."""
    fw_dir = firmware_dir.resolve()
    work_out = out_dir.resolve()
    work_out.mkdir(parents=True, exist_ok=True)
    cache_dir = work_out / "cache"
    recipe_file = (recipe_path or DEFAULT_RECIPE_V250).resolve()
    packager_path = packager.resolve() if packager else None
    # Preserve relative paths and escape spaces/quotes for the command shown in the UI.
    packager_arg = ""
    if packager:
        if os.name == "nt":
            packager_arg = "'" + str(packager).replace("'", "''") + "'"
        else:
            packager_arg = shlex.quote(str(packager))

    state_lock = threading.Lock()
    fw_cache: Dict[str, FirmwareImage] = {}
    raw_cache: Dict[str, Dict[str, Any]] = {}
    eterna_cache: List[Optional[FirmwareImage]] = [None]
    downloads: Dict[str, Path] = {}

    def get_gfx(ver: str) -> FirmwareImage:
        if ver not in fw_cache:
            fw_cache[ver] = load_firmware_image(
                f"gfx100ii-{ver}", firmware_dir=fw_dir, cache_dir=cache_dir
            )
        return fw_cache[ver]

    def get_eterna() -> FirmwareImage:
        if eterna_cache[0] is None:
            eterna_cache[0] = load_firmware_image(
                "eterna55", explicit_path=eterna_dat, firmware_dir=fw_dir, cache_dir=cache_dir
            )
        return eterna_cache[0]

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

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                html = UI_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if parsed.path == "/api/catalog":
                self._send_json(
                    200,
                    {
                        "modules": list(MODULE_CATALOG),
                        "presets": list(PRESETS),
                        "packager_ready": bool(packager_path and packager_path.is_file()),
                        "packager_arg": packager_arg,
                        "firmware_dir": str(fw_dir),
                        "out_dir": str(work_out),
                        "default_budget": compute_budget(PRESETS[0]["features"]),
                    },
                )
                return
            if parsed.path.startswith("/api/download/"):
                fname = urllib.parse.unquote(parsed.path[len("/api/download/") :])
                with state_lock:
                    target = downloads.get(fname)
                if target is None or not target.is_file():
                    self._send_json(404, {"error": "File not found"})
                    return
                data = target.read_bytes()
                ctype = "application/zip" if fname.endswith(".zip") else "application/json; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return

            if parsed.path == "/api/budget":
                try:
                    res = compute_budget(
                        payload.get("features", []),
                        compact_raw_bss=bool(payload.get("compact_raw_bss", False)),
                    )
                    self._send_json(200, res)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if parsed.path == "/api/build":
                fw = str(payload.get("fw", "2.50"))
                feats = payload.get("features", [])
                if fw not in ("2.50", "2.51"):
                    self._send_json(400, {"error": f"Unsupported firmware version: {fw}"})
                    return
                try:
                    budget = compute_budget(feats)
                    if not budget["can_build_now"]:
                        self._send_json(400, {"error": "所选模块暂不可直接构建", "notes": budget["notes"]})
                        return
                    with state_lock:
                        gfx = get_gfx(fw)
                        et = get_eterna() if budget["needs_eterna"] else None
                        if "raw-a" in budget["live_selected"] and fw not in raw_cache:
                            raw_cache[fw] = compile_raw_a_recorder(gfx, version=fw)
                        composed = compose_custom_manifest(
                            gfx, et, fw, budget["live_selected"], cached_raw=raw_cache.get(fw)
                        )
                        try:
                            uni = verify_custom_in_unicorn(composed)
                        except ImportError:
                            uni = {"ok": True, "skipped": "unicorn not installed"}

                        tag = "v" + fw.replace(".", "")
                        slug = "_".join(budget["live_selected"])
                        stem = f"gfx100ii_custom_{slug}_{tag}"
                        build_dir = work_out
                        if composed.get("payload_blobs"):
                            # Keep the payload, manifest and pair together. Repeat
                            # builds must leave previous files and download URLs valid.
                            build_dir = Path(tempfile.mkdtemp(prefix="menu-", dir=work_out))
                            stem = f"{stem}_{build_dir.name}"
                        manifest_path = build_dir / f"{stem}.ram_patches.json"
                        manifest_doc: Dict[str, Any] = {"words": composed["words"]}
                        if composed.get("payload_blobs"):
                            p_entries: List[Dict[str, Any]] = []
                            for idx, p in enumerate(composed["payload_blobs"]):
                                bin_name = p.get("filename") or f"{stem}_payload{idx}.bin"
                                (build_dir / bin_name).write_bytes(p["bytes"])
                                p_entries.append(
                                    {
                                        "address": int(p["address"]),
                                        "file": bin_name,
                                        "sha256": p["sha256"],
                                        "replaces": p["replaces"],
                                    }
                                )
                            manifest_doc["payloads"] = p_entries
                        manifest_bytes = (json.dumps(manifest_doc, indent=2) + "\n").encode("utf-8")
                        manifest_path.write_bytes(manifest_bytes)
                        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
                        downloads[manifest_path.name] = manifest_path

                        receipt: Dict[str, Any] = {
                            "firmware": f"v{fw}",
                            "features": composed["features"],
                            "leaf_chain": composed["leaf_chain"],
                            "sec4_words": len(composed["words"]),
                            "manifest_path": str(manifest_path),
                            "manifest_sha256": manifest_sha,
                            "manifest_download_url": f"/api/download/{urllib.parse.quote(manifest_path.name)}",
                            "unicorn": uni,
                            "budget": composed["budget"],
                            "sd_packaged": False,
                        }

                        if packager_path is not None and packager_path.is_file():
                            sd_dir = build_dir / f"sd-card-{stem}"
                            zip_name = f"{stem}_slot2.zip"
                            recipe_bytes = derive_slot2_recipe(recipe_file, gfx, fw)
                            sd_rec = package_slot2_sd_card(
                                packager=packager_path,
                                recipe=recipe_file,
                                carrier_dat=gfx.dat_path,
                                patch_json=manifest_path,
                                out_dir=sd_dir,
                                zip_name=zip_name,
                                recipe_bytes=recipe_bytes,
                            )
                            zip_path = build_dir / zip_name
                            downloads[zip_name] = zip_path
                            file_shas = {f["file"]: f["sha256"] for f in sd_rec["files"]}
                            receipt["sd_packaged"] = True
                            receipt["zip_path"] = str(zip_path)
                            receipt["zip_sha256"] = sha256_file(zip_path)
                            receipt["ffboot_sha256"] = file_shas.get("ffboot.bin")
                            receipt["marble_init_sha256"] = file_shas.get("marble_init.bin")
                            receipt["unapproved_ffboot_bytes"] = sd_rec["unapproved_ffboot_bytes"]
                            receipt["download_url"] = f"/api/download/{urllib.parse.quote(zip_name)}"
                        else:
                            receipt["download_url"] = receipt["manifest_download_url"]

                    self._send_json(200, receipt)
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            self._send_json(404, {"error": "Not found"})

    return Handler


def run_ui_server(
    *,
    port: int = 8765,
    firmware_dir: Path,
    out_dir: Path,
    packager: Optional[Path] = None,
    recipe_path: Optional[Path] = None,
    eterna_dat: Optional[Path] = None,
) -> None:
    """Start the local desktop web customizer on `127.0.0.1:<port>`."""
    handler_cls = create_ui_handler(
        firmware_dir=firmware_dir,
        out_dir=out_dir,
        packager=packager,
        recipe_path=recipe_path,
        eterna_dat=eterna_dat,
    )

    class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableThreadingTCPServer(("127.0.0.1", port), handler_cls) as httpd:
        mode = "Slot 2 SD ZIP + 清单" if (packager and packager.is_file()) else "仅补丁清单（传入 --packager 可直接出 Slot 2 ZIP）"
        print(f"GFX100 II 模块化定制打包器已启动 -> http://127.0.0.1:{port}/", flush=True)
        print(f"  固件目录: {firmware_dir.resolve()}", flush=True)
        print(f"  输出目录: {out_dir.resolve()} ({mode})", flush=True)
        print("  按 Ctrl+C 停止服务。", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
