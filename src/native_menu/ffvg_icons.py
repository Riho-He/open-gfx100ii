"""Clean-room programmatic OpenVG (`FFVG`) vector icon & Sub-LCD bitmap generator for GFX100 II.

Generates compact, resolution-independent Fujifilm `FFVG` (`0x46465647`) vector icons and
monochrome 1bpp Top Sub-LCD bitmaps using pure geometric primitives with zero copied vendor bytes:
  - `build_og_4x3_short_icon()` -> `66x32` `MOVIE_PIXEL` menu item (`vis[2]`):
      Left 35mm filmstrip badge (4 edge sprocket cutouts per side) containing bold `OG`,
      paired with fuller wide-balanced `4:3` aspect ratio and round colon dots on the right.
  - `build_og_4x3_wide_icon()` -> `150x42` `MOVIE_PIXEL` summary badge (`vis[1]`):
      Left `55x38` 35mm filmstrip badge (4 edge sprocket cutouts per side) with stacked
      `OG` / widened `4:3` (round colon dots), leaving `x = 56..150` blank for framerate overlay.
  - `build_og_4x3_hud_icon()` -> `72x36` Live View HUD / Rear Info badge (`ICO_*_OL` & plain):
      Top half only (`x=14.5..57.5, y=3.0..18.0`) 35mm filmstrip `[OG]`, leaving `y=18..36`
      strictly blank so framerate (`29.97` / `23.98`) below never collides.
  - `build_og_4x3_rec_icon()` -> `28x36` Card-1/2 sub-label (`ICO_REC_*_OL`):
      Bottom quarter only (`x=0.8..27.2, y=26.4..35.4`) bold `OG`, leaving `y=0..25`
      strictly blank so `[1]`/`[2]` card icons above never collide.
  - `build_og_4x3_qmenu_icon()` -> `80x48` Q-menu `MOVIE MODE` tile:
      Top 35mm filmstrip `[OG]` (`x=8..72, y=4..26`) over wide-balanced `4:3` (`y=30..46`).
  - `build_og_sublcd_bitmap()` -> `60x24` 1bpp MSB-first Top Sub-LCD bitmap (`192 B`, stride `8`):
      `56x20` solid filmstrip (`x=2..58, y=2..22`), 5 `2x2` sprocket cutouts per side, knockout `OG`.

Paint color keys follow the GFX100 II Section-4 OpenVG remapper (`0x01574B58`):
  - `paint[0] = (1, 0, 0, 1)` (red key)   -> dynamic outline stroke (`VG_STROKE_PATH`, `0.75px`)
  - `paint[1] = (0, 0, 0, 1)` (black key) -> dynamic foreground fill (`VG_FILL_PATH`, white on dark / black on highlight)
  - `paint[2] = (1, 1, 1, 1)` (white key) -> transparent viewBox frame (`path[0]`)
"""

from __future__ import annotations

import math
import struct
from typing import List, Sequence, Tuple

FFVG_MAGIC = 0x46465647  # "GVFF" little-endian

# OpenVG 1.1 path segment commands
VG_CLOSE_PATH = 0x00
VG_MOVE_TO_ABS = 0x02
VG_LINE_TO_ABS = 0x04
VG_CUBIC_TO_ABS = 0x0C

# OpenVG 1.1 paint / path enums
VG_STROKE_PATH = 1 << 0
VG_FILL_PATH = 1 << 1
VG_PAINT_TYPE_COLOR = 0x1B00
VG_EVEN_ODD = 0x1900
VG_CAP_BUTT = 0x1700
VG_CAP_ROUND = 0x1701
VG_JOIN_MITER = 0x1800
VG_JOIN_ROUND = 0x1801
FFVG_NO_DASH = 0x029A

_KAPPA = 0.55228475


class _VGPathBuilder:
    """Builds a single OpenVG 1.1 path in top-down pixel coordinates (converted to Y-up)."""

    def __init__(self, height: float) -> None:
        self._h = float(height)
        self.segs = bytearray()
        self.coords: List[float] = []

    def _y(self, y: float) -> float:
        return self._h - float(y)

    def move(self, x: float, y: float) -> None:
        self.segs.append(VG_MOVE_TO_ABS)
        self.coords.extend((float(x), self._y(y)))

    def line(self, x: float, y: float) -> None:
        self.segs.append(VG_LINE_TO_ABS)
        self.coords.extend((float(x), self._y(y)))

    def cubic(self, x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> None:
        self.segs.append(VG_CUBIC_TO_ABS)
        self.coords.extend(
            (float(x1), self._y(y1), float(x2), self._y(y2), float(x3), self._y(y3))
        )

    def close(self) -> None:
        self.segs.append(VG_CLOSE_PATH)

    def rect(self, x: float, y: float, w: float, h: float) -> None:
        self.move(x, y)
        self.line(x + w, y)
        self.line(x + w, y + h)
        self.line(x, y + h)
        self.close()

    def round_rect(self, x: float, y: float, w: float, h: float, r: float) -> None:
        r = max(0.0, min(r, w * 0.5, h * 0.5))
        if r < 0.05:
            self.rect(x, y, w, h)
            return
        k = _KAPPA * r
        self.move(x + r, y)
        self.line(x + w - r, y)
        self.cubic(x + w - r + k, y, x + w, y + r - k, x + w, y + r)
        self.line(x + w, y + h - r)
        self.cubic(x + w, y + h - r + k, x + w - r + k, y + h, x + w - r, y + h)
        self.line(x + r, y + h)
        self.cubic(x + r - k, y + h, x, y + h - r + k, x, y + h - r)
        self.line(x, y + r)
        self.cubic(x, y + r - k, x + r - k, y, x + r, y)
        self.close()

    def poly(self, pts: Sequence[Tuple[float, float]]) -> None:
        self.move(pts[0][0], pts[0][1])
        for px, py in pts[1:]:
            self.line(px, py)
        self.close()

    def add_filmstrip(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        pad_x: float,
        hole_w: float,
        hole_h: float,
        top_margin: float,
        holes_per_side: int = 4,
    ) -> None:
        """Sharp-cornered 35mm filmstrip frame with evenly spaced edge sprocket cutouts."""
        self.rect(x, y, w, h)
        inner_h = h - 2.0 * top_margin
        gap = (inner_h - holes_per_side * hole_h) / max(1, holes_per_side - 1)
        for sx in (x + pad_x, x + w - pad_x - hole_w):
            for idx in range(holes_per_side):
                hy = y + top_margin + idx * (hole_h + gap)
                self.rect(sx, hy, hole_w, hole_h)

    def add_letter_O(self, x: float, y: float, w: float, h: float, t: float) -> None:
        """Condensed geometric sans-serif 'O' with straight vertical sides (even-odd hole)."""
        rx = min(w * 0.44, h * 0.25)
        self.round_rect(x, y, w, h, rx)
        irx = max(0.5, rx - t * 0.85)
        self.round_rect(x + t, y + t, w - 2.0 * t, h - 2.0 * t, irx)

    def add_letter_G(self, x: float, y: float, w: float, h: float, t: float) -> None:
        """Condensed geometric sans-serif 'G' with straight sides and crisp right spur."""
        r = min(w * 0.44, h * 0.25)
        ri = max(0.5, r - t * 0.85)
        k = _KAPPA
        x0, x1 = x, x + w
        y0, y1 = y, y + h
        ix0, ix1 = x0 + t, x1 - t
        iy0, iy1 = y0 + t, y1 - t
        gap_top = y0 + h * 0.30
        bar_top = y0 + h * 0.47
        bar_bot = bar_top + t * 0.90
        bar_x = x0 + w * 0.47

        self.move(x1, gap_top)
        self.line(x1, y0 + r)
        self.cubic(x1, y0 + r - k * r, x1 - r + k * r, y0, x1 - r, y0)
        self.line(x0 + r, y0)
        self.cubic(x0 + r - k * r, y0, x0, y0 + r - k * r, x0, y0 + r)
        self.line(x0, y1 - r)
        self.cubic(x0, y1 - r + k * r, x0 + r - k * r, y1, x0 + r, y1)
        self.line(x1, y1)
        self.line(x1, bar_top)
        self.line(bar_x, bar_top)
        self.line(bar_x, bar_bot)
        self.line(ix1, bar_bot)
        self.line(ix1, iy1)
        self.line(ix0 + ri, iy1)
        self.cubic(ix0 + ri - k * ri, iy1, ix0, iy1 - ri + k * ri, ix0, iy1 - ri)
        self.line(ix0, iy0 + ri)
        self.cubic(ix0, iy0 + ri - k * ri, ix0 + ri - k * ri, iy0, ix0 + ri, iy0)
        self.line(ix1 - ri, iy0)
        self.cubic(ix1 - ri + k * ri, iy0, ix1, iy0 + ri - k * ri, ix1, iy0 + ri)
        self.line(ix1, gap_top)
        self.close()

    def add_digit_4(self, x: float, y: float, w: float, h: float, t: float) -> None:
        """Clean geometric sans-serif '4' with balanced overhang and uniform diagonal counter."""
        stem_r = x + w * 0.84
        stem_x = stem_r - t
        bar_y = y + h * 0.65
        bar_b = bar_y + t * 0.92
        apex_l = stem_x - t * 0.08
        bar_l_top = bar_y - t * 0.08

        self.poly(
            [
                (apex_l, y),
                (stem_r, y),
                (stem_r, bar_y),
                (x + w, bar_y),
                (x + w, bar_b),
                (stem_r, bar_b),
                (stem_r, y + h),
                (stem_x, y + h),
                (stem_x, bar_b),
                (x, bar_b),
                (x, bar_l_top),
            ]
        )
        dx = apex_l - x
        dy = bar_l_top - y
        diag_shift_x = (t * 0.96) * math.hypot(dx, dy) / dy
        x_bot = x + diag_shift_x - (bar_y - bar_l_top) * dx / dy
        yy_top = bar_l_top - (stem_x - (x + diag_shift_x)) * dy / dx
        if yy_top < bar_y - 1.0 and x_bot < stem_x - 0.8:
            self.poly([(stem_x, yy_top), (stem_x, bar_y), (x_bot, bar_y)])

    def add_colon(self, cx: float, y: float, h: float, dot_w: float, dot_h: float) -> None:
        """Smooth round/oval colon dots matching Fujifilm native aspect-ratio icons."""
        y1 = y + h * 0.37 - dot_h * 0.5
        y2 = y + h * 0.72 - dot_h * 0.5
        r = min(dot_w, dot_h) * 0.49
        self.round_rect(cx - dot_w * 0.5, y1, dot_w, dot_h, r)
        self.round_rect(cx - dot_w * 0.5, y2, dot_w, dot_h, r)

    def add_digit_3(self, x: float, y: float, w: float, h: float, t: float) -> None:
        """Balanced geometric sans-serif '3' with even stroke weight at wide aspect proportions."""
        x0, x1 = x, x + w
        y0, y1 = y, y + h
        tx = t
        ty = t * 0.92
        ym = y0 + h * 0.475
        mid_half = ty * 0.48
        top_r = x1 - w * 0.045
        cx = x0 + w * 0.49
        top_in = x0 + w * 0.055
        mid_x = x0 + w * 0.355
        r_top = h * 0.23
        r_bot = h * 0.255
        waist_x = x1 - tx * 0.72

        self.move(top_in, y0 + h * 0.245)
        self.cubic(top_in, y0 + h * 0.075, x0 + w * 0.20, y0, cx, y0)
        self.cubic(top_r - w * 0.14, y0, top_r, y0 + h * 0.08, top_r, y0 + r_top)
        self.cubic(top_r, ym - h * 0.075, top_r - w * 0.12, ym - mid_half * 0.35, waist_x, ym)
        self.cubic(x1 - w * 0.09, ym + mid_half * 0.35, x1, ym + h * 0.09, x1, y1 - r_bot)
        self.cubic(x1, y1 - h * 0.08, x1 - w * 0.15, y1, cx, y1)
        self.cubic(x0 + w * 0.18, y1, x0, y1 - h * 0.08, x0, y1 - h * 0.26)
        self.line(x0 + tx * 0.98, y1 - h * 0.26)
        self.cubic(x0 + tx * 0.98, y1 - ty - h * 0.02, x0 + w * 0.24, y1 - ty, cx, y1 - ty)
        self.cubic(x1 - tx - w * 0.06, y1 - ty, x1 - tx, y1 - ty - h * 0.045, x1 - tx, y1 - r_bot)
        self.cubic(x1 - tx, ym + mid_half + h * 0.045, x1 - tx - w * 0.11, ym + mid_half, mid_x, ym + mid_half)
        self.line(mid_x, ym - mid_half)
        self.cubic(
            top_r - tx - w * 0.11,
            ym - mid_half,
            top_r - tx,
            ym - mid_half - h * 0.045,
            top_r - tx,
            y0 + r_top,
        )
        self.cubic(top_r - tx, y0 + ty + h * 0.045, top_r - tx - w * 0.06, y0 + ty, cx, y0 + ty)
        self.cubic(x0 + w * 0.24, y0 + ty, top_in + tx * 0.96, y0 + ty + h * 0.02, top_in + tx * 0.96, y0 + h * 0.245)
        self.close()


def _pack_ffvg(width: int, height: int, builder: _VGPathBuilder, stroke_w: float = 0.75) -> bytes:
    """Serialize header + 3 solid paints + viewBox path + icon path in exact `FFVG` format."""
    hdr = struct.pack(
        "<10I4f",
        FFVG_MAGIC,
        0,
        0x00010002,
        0,
        0x38,
        2,  # num_paths
        3,  # num_paints
        0,  # num_grad_stops
        0,  # num_dashes
        0xFFFFFFFE,
        0.0,
        float(height),
        float(width),
        0.0,
    )
    paints = b"".join(
        (
            struct.pack("<II4f3I", 0, VG_PAINT_TYPE_COLOR, 1.0, 0.0, 0.0, 1.0, 0, 0, 0),  # 0: stroke outline
            struct.pack("<II4f3I", 0, VG_PAINT_TYPE_COLOR, 0.0, 0.0, 0.0, 1.0, 0, 0, 0),  # 1: foreground fill
            struct.pack("<II4f3I", 0, VG_PAINT_TYPE_COLOR, 1.0, 1.0, 1.0, 1.0, 0, 0, 0),  # 2: transparent frame
        )
    )

    # path[0]: viewBox transparent bounding box (VG_FILL_PATH with paint[2])
    p0_segs = bytes((VG_MOVE_TO_ABS, VG_LINE_TO_ABS, VG_LINE_TO_ABS, VG_LINE_TO_ABS, VG_CLOSE_PATH))
    p0_pad = ((len(p0_segs) & ~3) + 4) - len(p0_segs)
    p0_coords = struct.pack("<8f", float(width), 0.0, 0.0, 0.0, 0.0, float(height), float(width), float(height))
    p0_hdr = struct.pack(
        "<9I2f2I",
        VG_FILL_PATH,
        0,
        1,
        0,
        2,
        FFVG_NO_DASH,
        VG_EVEN_ODD,
        VG_JOIN_MITER,
        VG_CAP_BUTT,
        1.0,
        10.0,
        len(p0_segs),
        len(p0_coords),
    )
    path0 = p0_hdr + p0_segs + bytes(p0_pad) + p0_coords

    # path[1]: foreground vector icon (VG_STROKE_PATH | VG_FILL_PATH, stroke=paint[0], fill=paint[1])
    p1_segs = bytes(builder.segs)
    p1_pad = ((len(p1_segs) & ~3) + 4) - len(p1_segs)
    p1_coords = struct.pack(f"<{len(builder.coords)}f", *builder.coords)
    p1_hdr = struct.pack(
        "<9I2f2I",
        VG_STROKE_PATH | VG_FILL_PATH,
        0,
        1,
        0,
        1,
        FFVG_NO_DASH,
        VG_EVEN_ODD,
        VG_JOIN_ROUND,
        VG_CAP_ROUND,
        float(stroke_w),
        10.0,
        len(p1_segs),
        len(p1_coords),
    )
    path1 = p1_hdr + p1_segs + bytes(p1_pad) + p1_coords
    return hdr + paints + path0 + path1


def build_og_4x3_short_icon() -> bytes:
    """Build `66x32` `MOVIE_PIXEL` menu icon (`vis[2]`): `[OG]` 35mm filmstrip + fuller wide `4:3`."""
    pb = _VGPathBuilder(32.0)
    # Match stock 66x32 filmstrip shell: x=1.3..30.4 (29.1px), y=2.5..29.5 (27.0px), 4 edge sprockets/side
    pb.add_filmstrip(x=1.3, y=2.5, w=29.1, h=27.0, pad_x=0.63, hole_w=1.27, hole_h=3.38, top_margin=1.69, holes_per_side=4)
    # Bold condensed "OG" centered inside filmstrip (matching stock 4K cap height 17.6px)
    pb.add_letter_O(x=5.6, y=7.2, w=8.8, h=17.6, t=2.05)
    pb.add_letter_G(x=16.0, y=7.2, w=9.0, h=17.6, t=2.05)
    # Right side "4:3" (Option B): stock cap height (20.4px), wide balanced digits spanning x=33.4..64.6
    pb.add_digit_4(x=33.4, y=5.8, w=11.4, h=20.4, t=2.50)
    pb.add_colon(cx=49.1, y=5.8, h=20.4, dot_w=3.0, dot_h=3.3)
    pb.add_digit_3(x=53.5, y=5.8, w=11.1, h=20.4, t=2.50)
    return _pack_ffvg(66, 32, pb, stroke_w=0.75)


def build_og_4x3_wide_icon() -> bytes:
    """Build `150x42` `MOVIE_PIXEL` summary icon (`vis[1]`): stacked `[OG / 4:3]` 35mm filmstrip (W1)."""
    pb = _VGPathBuilder(42.0)
    # Match stock 150x42 filmstrip shell: x=1.0..55.6 (54.6px), y=2.0..40.0 (38.0px), 4 edge sprockets/side
    pb.add_filmstrip(x=1.0, y=2.0, w=54.6, h=38.0, pad_x=1.19, hole_w=2.38, hole_h=4.75, top_margin=2.38, holes_per_side=4)
    # Balanced two-line badge: "OG" on top, widened "4:3" with round colon dots below
    pb.add_letter_O(x=12.6, y=5.2, w=13.8, h=14.4, t=2.85)
    pb.add_letter_G(x=29.6, y=5.2, w=14.0, h=14.4, t=2.85)
    pb.add_digit_4(x=12.2, y=22.4, w=11.8, h=14.2, t=2.35)
    pb.add_colon(cx=28.3, y=22.4, h=14.2, dot_w=2.5, dot_h=2.7)
    pb.add_digit_3(x=32.4, y=22.4, w=11.6, h=14.2, t=2.35)
    return _pack_ffvg(150, 42, pb, stroke_w=0.75)


def build_og_4x3_hud_icon() -> bytes:
    """Build `72x36` Live View HUD / Rear Info icon: top-half `[OG]` filmstrip (`y=18..36` blank)."""
    pb = _VGPathBuilder(36.0)
    # TOP HALF ONLY: x=[14.5..57.5] (43.0px), y=[3.0..18.0] (15.0px); y=18..36 strictly blank for FPS
    pb.add_filmstrip(
        x=14.5,
        y=3.0,
        w=43.0,
        h=15.0,
        pad_x=1.1,
        hole_w=2.0,
        hole_h=2.0,
        top_margin=1.2,
        holes_per_side=4,
    )
    # Bold symmetric knockout "OG" centered at x=36.0, y=10.5 inside filmstrip
    pb.add_letter_O(x=23.3, y=5.2, w=11.4, h=10.6, t=2.25)
    pb.add_letter_G(x=37.3, y=5.2, w=11.4, h=10.6, t=2.25)
    return _pack_ffvg(72, 36, pb, stroke_w=0.75)


def build_og_4x3_rec_icon() -> bytes:
    """Build `28x36` Card-1/2 sub-label icon: bottom-quarter bold `OG` (`y=0..25` blank)."""
    pb = _VGPathBuilder(36.0)
    # BOTTOM QUARTER ONLY: x=[1.2..26.8] (inside 0.8..27.2), y=[26.4..35.4] (9.0px); y=0..25 strictly blank
    pb.add_letter_O(x=1.2, y=26.4, w=11.6, h=9.0, t=1.90)
    pb.add_letter_G(x=15.0, y=26.4, w=11.8, h=9.0, t=1.90)
    return _pack_ffvg(28, 36, pb, stroke_w=0.75)


def build_og_4x3_qmenu_icon() -> bytes:
    """Build `80x48` Q-menu `MOVIE MODE` icon: top `[OG]` filmstrip + bottom wide-balanced `4:3`."""
    pb = _VGPathBuilder(48.0)
    # Top 35mm filmstrip [OG]: x=[8..72] (64px), y=[4..26] (22px), 4 sprockets/side
    pb.add_filmstrip(
        x=8.0,
        y=4.0,
        w=64.0,
        h=22.0,
        pad_x=1.5,
        hole_w=2.8,
        hole_h=3.0,
        top_margin=1.8,
        holes_per_side=4,
    )
    pb.add_letter_O(x=23.0, y=7.2, w=15.0, h=15.6, t=3.10)
    pb.add_letter_G(x=41.6, y=7.2, w=15.4, h=15.6, t=3.10)
    # Bottom wide-balanced 4:3 (Option B style with round colon dots): y=[30..46] (16px)
    pb.add_digit_4(x=17.0, y=30.0, w=16.0, h=16.0, t=3.00)
    pb.add_colon(cx=40.0, y=30.0, h=16.0, dot_w=3.4, dot_h=3.4)
    pb.add_digit_3(x=47.0, y=30.0, w=16.0, h=16.0, t=3.00)
    return _pack_ffvg(80, 48, pb, stroke_w=0.75)


def build_og_sublcd_bitmap() -> bytes:
    """Build `60x24` 1bpp MSB-first Top Sub-LCD bitmap (`stride=8`, exact `192 B`).

    Geometry:
      - Solid `56x20` 35mm filmstrip shell: `x = 2..57` (`56 px`), `y = 2..21` (`20 px`)
      - 5 clean `2x2` edge sprocket cutouts per side at `y = 3, 7, 11, 15, 19` (`x = 4..5`, `54..55`)
      - Bold symmetric `14 px` tall knockout `OG` centered at `x = 13..27` (`O`) & `x = 32..46` (`G`),
        `y = 5..18`, with `3 px` stroke weight and beveled outer corners for crisp memory-LCD legibility.
    """
    width, height, stride = 60, 24, 8
    grid = [[0] * width for _ in range(height)]

    # 1. Solid 56x20 filmstrip body: x in [2, 58), y in [2, 22)
    for y in range(2, 22):
        for x in range(2, 58):
            grid[y][x] = 1

    # 2. Five symmetric 2x2 edge sprocket cutouts per side (y = 3, 7, 11, 15, 19)
    for sy in (3, 7, 11, 15, 19):
        for dy in (0, 1):
            for sx in (4, 5, 54, 55):
                grid[sy + dy][sx] = 0

    def carve(x0: int, y0: int, dx: int, dy: int) -> None:
        grid[y0 + dy][x0 + dx] = 0

    # 3. Bold knockout 'O' at x=13..27 (w=15), y=5..18 (h=14), stroke=3, beveled outer corners
    ox, oy, ow, oh, ot = 13, 5, 15, 14, 3
    for dy in range(oh):
        for dx in range(ow):
            is_outer_corner = (dx in (0, ow - 1)) and (dy in (0, oh - 1))
            in_counter = (ot <= dx < ow - ot) and (ot <= dy < oh - ot)
            if not is_outer_corner and not in_counter:
                carve(ox, oy, dx, dy)

    # 4. Bold knockout 'G' at x=32..46 (w=15), y=5..18 (h=14), stroke=3, open upper-right & crisp spur
    gx, gy, gw, gh, gt = 32, 5, 15, 14, 3
    for dy in range(gh):
        for dx in range(gw):
            is_outer_corner = (dx in (0, gw - 1)) and (dy in (0, gh - 1))
            if is_outer_corner:
                continue
            on_left = dx < gt
            on_top = dy < gt
            on_bot = dy >= gh - gt
            on_upper_right = (dx >= gw - gt) and (dy <= 3)
            on_lower_right = (dx >= gw - gt) and (dy >= 7)
            on_spur = (dx >= 7) and (7 <= dy <= 8)
            if on_left or on_top or on_bot or on_upper_right or on_lower_right or on_spur:
                carve(gx, gy, dx, dy)

    # Pack 60x24 into 1bpp MSB-first bytes (stride=8 -> 192 B, trailing 4 bits per row strictly 0)
    out = bytearray(height * stride)
    for y in range(height):
        row_off = y * stride
        for x in range(width):
            if grid[y][x]:
                out[row_off + (x >> 3)] |= 0x80 >> (x & 7)
    return bytes(out)
