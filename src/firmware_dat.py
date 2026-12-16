"""Pure-Python Fujifilm XP5 `.DAT` parser, SHA-256 verifier, and Method-4 LZSS unpacker.

Users supply their own official Fujifilm `.DAT` firmware update files locally; this package
never distributes vendor firmware binaries or extracted firmware tables.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

_INVERT_TABLE = bytes(b ^ 0xFF for b in range(256))


@dataclass(frozen=True)
class StreamSpec:
    name: str
    dat_offset: int
    base_va: int
    init_bytes: int
    expected_sha256: str


@dataclass(frozen=True)
class FirmwareSpec:
    model: str
    version: str
    default_filenames: Tuple[str, ...]
    expected_size: int
    expected_sha256: str
    streams: Tuple[StreamSpec, ...]


SUPPORTED_FIRMWARES: Dict[str, FirmwareSpec] = {
    "gfx100ii-2.50": FirmwareSpec(
        model="FUJIFILM GFX100 II (GXUP0006)",
        version="2.50",
        default_filenames=("GFX100II_v2.50_GXUP0006.DAT", "GXUP0006.DAT"),
        expected_size=163_184_655,
        expected_sha256="b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1",
        streams=(
            StreamSpec(
                name="stream_00",
                dat_offset=0x004A02BC,
                base_va=0x011C1000,
                init_bytes=0x00C35000,
                expected_sha256="7e508c3131df4f3751edd3204a8a8e4fabbb7d082b41c9149fb20a06efb903fa",
            ),
            StreamSpec(
                name="stream_01",
                dat_offset=0x00C202BC,
                base_va=0x02D13000,
                init_bytes=0x0158C000,
                expected_sha256="e24ab1925328fd70830dc91229fb1eee22ed2b1a8e2f8caf63bb9e0bdd320c8e",
            ),
            StreamSpec(
                name="stream_02",
                dat_offset=0x015802BC,
                base_va=0x05FB7000,
                init_bytes=0x00EB6000,
                expected_sha256="f0b1d799db0a64723599753e48b5fb7f836b487f354cf533bd813eeaa5c1f9ec",
            ),
        ),
    ),
    "gfx100ii-2.51": FirmwareSpec(
        model="FUJIFILM GFX100 II (GXUP0006)",
        version="2.51",
        default_filenames=("GFX100II_v2.51_GXUP0006.DAT", "GXUP0006.DAT"),
        expected_size=163_184_655,
        expected_sha256="cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59",
        streams=(
            StreamSpec(
                name="stream_00",
                dat_offset=0x004A02BC,
                base_va=0x011C1000,
                init_bytes=0x00C35000,
                expected_sha256="01647f755674e78699139237054efe1e44ad8ddcba23dfe9f5506694e6bb7232",
            ),
            StreamSpec(
                name="stream_01",
                dat_offset=0x00C202BC,
                base_va=0x02D13000,
                init_bytes=0x0158C000,
                expected_sha256="7a2f7ad88cfa90c6ed5f0cd4ba00d5f86d32d84abaa1734d7efbea6ed1963789",
            ),
            StreamSpec(
                name="stream_02",
                dat_offset=0x015802BC,
                base_va=0x05FB7000,
                init_bytes=0x00EB6000,
                expected_sha256="526ea7349ab7b3fa401e205c8c5b72df8bb39aa6dd155479ee01c530bc3c4146",
            ),
        ),
    ),
    "eterna55-1.20": FirmwareSpec(
        model="FUJIFILM GFX ETERNA 55 (GXUP0009)",
        version="1.20",
        default_filenames=("ETERNA55_v1.20_GXUP0009.DAT", "GXUP0009.DAT", "ETERNA_GXUP0009.DAT"),
        expected_size=194_928_305,
        expected_sha256="342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3",
        streams=(
            StreamSpec(
                name="stream_01",
                dat_offset=0x00FE02BC,
                base_va=0x03069000,
                init_bytes=0x01B45000,
                expected_sha256="b30135ef71f9ca76b954d94514b7c0fb4957da0b0e02d232199c16e31795b436",
            ),
        ),
    ),
    "eterna55-1.10": FirmwareSpec(
        model="FUJIFILM GFX ETERNA 55 (GXUP0009)",
        version="1.10",
        default_filenames=("ETERNA_GXUP0009.DAT", "GXUP0009.DAT", "ETERNA55_v1.10_GXUP0009.DAT"),
        expected_size=194_720_500,
        expected_sha256="d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193",
        streams=(
            StreamSpec(
                name="stream_01",
                dat_offset=0x00FC02BC,
                base_va=0x02F78000,
                init_bytes=0x01B12000,
                expected_sha256="909ac06d962a709d07a7422d9214782f28a3c70ae6199be22151934c5a48d974",
            ),
        ),
    ),
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_method4_stream(raw_slice: bytes, inverted: bool = True) -> bytes:
    """Decompress a Fujifilm XP5 Method-4 LZSS stream.

    Header (20 bytes, `<5I`, bitwise inverted when stored in `.DAT`):
      `(unpacked_size, packed_size, page_count, page_size=0x4000, method=4)`.
    Command stream starts at byte 20:
      - `cmd < 0x80`: copy `cmd` literal bytes.
      - `cmd >= 0x80`: 2-byte backreference (`distance = ((cmd & 0x7F) << 4) | (second >> 4)`,
        `length = second & 0x0F`).
    """
    if len(raw_slice) < 20:
        raise ValueError(f"Method-4 slice too short: {len(raw_slice)} bytes")

    header_bytes = raw_slice[:20].translate(_INVERT_TABLE) if inverted else raw_slice[:20]
    unpacked_size, packed_size, _pages, page_size, method = struct.unpack("<5I", header_bytes)
    if method != 4 or page_size != 0x4000:
        raise ValueError(f"Unexpected Method-4 header: method={method}, page_size={page_size:#x}")
    if packed_size < 20 or packed_size > len(raw_slice):
        raise ValueError(f"Invalid packed_size={packed_size} for slice len={len(raw_slice)}")

    data = raw_slice[20:packed_size].translate(_INVERT_TABLE) if inverted else raw_slice[20:packed_size]
    out = bytearray(unpacked_size)
    pos = 0
    end = len(data)
    out_pos = 0

    while pos < end and out_pos < unpacked_size:
        cmd = data[pos]
        pos += 1
        if cmd < 0x80:
            if cmd == 0:
                continue
            if pos + cmd > end or out_pos + cmd > unpacked_size:
                raise ValueError(
                    f"Method-4 literal overflow at pos={pos}, cmd={cmd}, out_pos={out_pos}/{unpacked_size}"
                )
            out[out_pos : out_pos + cmd] = data[pos : pos + cmd]
            pos += cmd
            out_pos += cmd
        else:
            if pos >= end:
                raise ValueError(f"Truncated Method-4 backreference at pos={pos}")
            second = data[pos]
            pos += 1
            distance = ((cmd & 0x7F) << 4) | (second >> 4)
            length = second & 0x0F
            if distance == 0 or distance > out_pos or out_pos + length > unpacked_size:
                raise ValueError(
                    f"Invalid Method-4 backreference dist={distance} len={length} at out_pos={out_pos}"
                )
            if length == 0:
                continue
            if distance >= length:
                src_start = out_pos - distance
                out[out_pos : out_pos + length] = out[src_start : src_start + length]
            elif distance == 1:
                out[out_pos : out_pos + length] = bytes((out[out_pos - 1],)) * length
            else:
                pat = bytes(out[out_pos - distance : out_pos])
                out[out_pos : out_pos + length] = (pat * (length // distance + 1))[:length]
            out_pos += length

    if out_pos != unpacked_size:
        raise ValueError(f"Method-4 decoded {out_pos} bytes, expected {unpacked_size}")
    return bytes(out)


def encode_method4_literal_stream(payload: bytes, inverted: bool = True) -> bytes:
    """Encode arbitrary bytes into a valid Method-4 stream (used by self-tests)."""
    body = bytearray()
    for off in range(0, len(payload), 0x7F):
        chunk = payload[off : off + 0x7F]
        body.append(len(chunk))
        body.extend(chunk)
    packed_size = 20 + len(body)
    pages = (len(payload) + 0x3FFF) // 0x4000
    header = struct.pack("<5I", len(payload), packed_size, pages, 0x4000, 4)
    raw = header + bytes(body)
    return raw.translate(_INVERT_TABLE) if inverted else raw


class FirmwareImage:
    """Read-only virtual-address view over verified unpacked firmware streams."""

    def __init__(self, spec: FirmwareSpec, dat_path: Path, regions: Sequence[Tuple[int, bytes]]):
        self.spec = spec
        self.dat_path = dat_path
        self.regions: List[Tuple[int, bytes]] = list(regions)

    def read(self, addr: int, n: int) -> bytes:
        for base, data in self.regions:
            if base <= addr and addr + n <= base + len(data):
                off = addr - base
                return data[off : off + n]
        raise KeyError(f"[{self.spec.model} {self.spec.version}] Unmapped VA {addr:#x} (+{n})")

    def unpack(self, fmt: str, addr: int):
        return struct.unpack(fmt, self.read(addr, struct.calcsize(fmt)))


def locate_firmware_dat(
    firmware_key: str,
    explicit_path: Optional[Path] = None,
    firmware_dir: Optional[Path] = None,
) -> Path:
    """Locate and SHA-256 verify a user-supplied official Fujifilm `.DAT` file."""
    return _resolve_dat(firmware_key, explicit_path, firmware_dir)[1]


def _resolve_dat(
    firmware_key: str, explicit_path: Optional[Path], firmware_dir: Optional[Path]
) -> Tuple[str, Path]:
    """Resolve the ETERNA alias to an exact key before selecting streams or cache."""
    keys = ("eterna55-1.20", "eterna55-1.10") if firmware_key == "eterna55" else (firmware_key,)
    specs = [SUPPORTED_FIRMWARES[key] for key in keys]
    candidates: List[Path] = []
    if explicit_path is not None:
        candidates.append(explicit_path)
    elif firmware_dir is not None and firmware_dir.is_dir():
        for name in dict.fromkeys(name for spec in specs for name in spec.default_filenames):
            p = firmware_dir / name
            if p.is_file():
                candidates.append(p)
        for p in sorted(firmware_dir.glob("*.DAT")) + sorted(firmware_dir.glob("*.dat")):
            if p not in candidates and p.is_file():
                candidates.append(p)

    seen_hashes: List[str] = []
    sizes = {path: path.stat().st_size for path in candidates if path.is_file()}
    for key, spec in zip(keys, specs):
        for path, size in sizes.items():
            if size != spec.expected_size:
                continue
            digest = sha256_file(path)
            if digest == spec.expected_sha256:
                return key, path
            seen_hashes.append(f"{path.name} (sha256={digest[:16]}...)")

    for path, size in sizes.items():
        if all(size != spec.expected_size for spec in specs):
            seen_hashes.append(f"{path.name} (size={size})")

    detail = f" Checked: {', '.join(seen_hashes)}." if seen_hashes else ""
    expected = " or ".join(
        f"v{s.version} (size={s.expected_size}, sha256={s.expected_sha256})" for s in specs
    )
    raise FileNotFoundError(
        f"Could not find official {specs[0].model} `.DAT`: {expected}.{detail} "
        f"Download the official updater from Fujifilm and place it in your local `firmware/` directory."
    )


def load_firmware_image(
    firmware_key: str,
    explicit_path: Optional[Path] = None,
    firmware_dir: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
) -> FirmwareImage:
    """Verify `.DAT` SHA-256, unpack required Method-4 streams (with optional cache), and return `FirmwareImage`."""
    firmware_key, dat_path = _resolve_dat(firmware_key, explicit_path, firmware_dir)
    spec = SUPPORTED_FIRMWARES[firmware_key]

    stream_cache_root = (cache_dir / f"{firmware_key}_{spec.expected_sha256[:12]}") if cache_dir else None
    if stream_cache_root is not None:
        stream_cache_root.mkdir(parents=True, exist_ok=True)

    regions: List[Tuple[int, bytes]] = []
    raw_dat: Optional[bytes] = None

    for st in spec.streams:
        cache_file = (stream_cache_root / f"{st.name}.bin") if stream_cache_root else None
        decoded: Optional[bytes] = None
        if cache_file is not None and cache_file.is_file():
            cached = cache_file.read_bytes()
            if hashlib.sha256(cached).hexdigest() == st.expected_sha256:
                decoded = cached

        if decoded is None:
            if raw_dat is None:
                raw_dat = dat_path.read_bytes()
            hdr = raw_dat[st.dat_offset : st.dat_offset + 20].translate(_INVERT_TABLE)
            _unpacked, packed, _pages, _pgsz, _method = struct.unpack("<5I", hdr)
            decoded = decode_method4_stream(raw_dat[st.dat_offset : st.dat_offset + packed], inverted=True)
            got_hash = hashlib.sha256(decoded).hexdigest()
            if got_hash != st.expected_sha256:
                raise ValueError(
                    f"{firmware_key} {st.name} SHA-256 mismatch: got {got_hash}, want {st.expected_sha256}"
                )
            if cache_file is not None:
                cache_file.write_bytes(decoded)

        if len(decoded) < st.init_bytes:
            raise ValueError(
                f"{firmware_key} {st.name} decoded length {len(decoded)} < init_bytes {st.init_bytes}"
            )
        regions.append((st.base_va, decoded[: st.init_bytes]))

    return FirmwareImage(spec=spec, dat_path=dat_path, regions=regions)
