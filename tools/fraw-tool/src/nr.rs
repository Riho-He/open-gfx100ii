//! Adapted from markerchun’s GPL-3.0 contribution to open-gfx100ii issue #3.
//! Raw-domain noise reduction for GFX100 II RAW-A Bayer frames (zero dependencies).
//!
//! Works on the four CFA planes separately, before demosaic:
//!   1. Motion-adaptive temporal mean over +/-R frames. Differences are judged in a variance-stabilised
//!      domain so one threshold fits shadows and highlights. A neighbour pixel is dropped where a 5x5 block
//!      differs by more than `t` sigma; the dropped area is widened (dilated) so faint texture next to
//!      visible motion is never averaged, and a neighbour frame is skipped entirely when more than `gfrac`
//!      of the picture moved (pans, cuts).
//!   2. Overlapping 4x4 DCTs with a common attenuation per frequency across the four planes.
//!      Strong motion or an inflated noise estimate reduces the spatial strength.
//!
//! The noise model (variance = rn^2 + kg * signal, in container DN) is measured from the clip itself by
//! `estimate_noise`, so the strength follows ISO automatically.
//!
//! The result has sub-DN precision, so it is stored through `Encoding`: either 16-bit linear, or
//! noise-proportional code values with a DNG LinearizationTable (fine steps in shadows, coarse in highlights).

#[derive(Clone, Copy, Debug)]
pub struct NoiseModel {
    pub rn: f32,
    pub kg: f32,
}

impl NoiseModel {
    /// Measured on GFX100 II RAW-A open gate at ISO 800 (12-bit DN).
    pub const DEFAULT: NoiseModel = NoiseModel {
        rn: 0.63,
        kg: 0.0155,
    };
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum NrMode {
    Off,
    Standard,
    Strong,
}

#[derive(Clone, Copy, Debug)]
pub struct NrParams {
    pub radius: usize,
    pub k: f32,
    pub k2: f32,
    pub t: f32,
    pub dilate_radius: usize,
    pub gfrac: f32,
    pub spatial_strength: f32,
    /// Align each neighbour frame to the centre frame by a global sub-pixel shift before comparing.
    pub align: bool,
    /// Residual misalignment (plane pixels) that is tolerated at edges instead of being called motion.
    pub edge_tol: f32,
}

impl NrMode {
    pub fn parse(s: &str) -> Result<Self, String> {
        match s.to_ascii_lowercase().as_str() {
            "off" | "none" | "0" => Ok(NrMode::Off),
            "standard" | "std" | "on" | "1" => Ok(NrMode::Standard),
            "strong" | "high" | "2" => Ok(NrMode::Strong),
            other => Err(format!(
                "unknown --nr mode '{other}' (expected off|standard|strong)"
            )),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            NrMode::Off => "off",
            NrMode::Standard => "standard",
            NrMode::Strong => "strong",
        }
    }

    /// Code step for curve storage, in units of single-frame noise sigma. It has to stay well under
    /// the noise that is left after denoising, or the stored values would undo part of the gain.
    pub fn code_step(self) -> f32 {
        match self {
            NrMode::Strong => 0.085,
            _ => 0.125,
        }
    }

    pub fn params(self) -> Option<NrParams> {
        let base = NrParams {
            radius: 3,
            k: 3.0,
            k2: 3.5,
            t: 4.5,
            dilate_radius: 16,
            gfrac: 0.15,
            spatial_strength: 1.2,
            align: true,
            edge_tol: 0.1,
        };
        match self {
            NrMode::Off => None,
            NrMode::Standard => Some(base),
            NrMode::Strong => Some(NrParams {
                radius: 4,
                spatial_strength: 1.5,
                ..base
            }),
        }
    }
}

// Bound the image working set independently of the number of logical CPUs.
// Per pixel: 32 bytes of workspace, 4 for output, 2 for codes, 2 for crop,
// 8 for encoder scratch and two per cached frame. The input record is separate.
// Allow for tables and allocator overhead. This is not a process-wide RSS limit.
pub fn worker_limit(pixels: usize, rec_bytes: usize, radius: usize) -> Result<usize, String> {
    let per_worker =
        pixels as u64 * (48 + 2 * (2 * radius + 1)) as u64 + rec_bytes as u64 + (16 << 20);
    let workers = (3u64 << 30) / per_worker;
    if workers == 0 {
        return Err("NR image working set exceeds the 3 GiB budget".into());
    }
    Ok(workers as usize)
}

#[inline(always)]
fn px(buf: &[u8], idx: usize) -> u16 {
    u16::from_le_bytes([buf[idx * 2], buf[idx * 2 + 1]])
}

#[inline(always)]
fn reflect(i: isize, n: usize) -> usize {
    let n = n as isize;
    let mut j = i;
    if j < 0 {
        j = -j;
    }
    if j >= n {
        j = 2 * n - 2 - j;
    }
    j.clamp(0, n - 1) as usize
}

const EXP_STEPS: usize = 64;
const EXP_MAX: f32 = 20.0;

fn build_exp_table() -> Vec<f32> {
    let n = (EXP_MAX as usize) * EXP_STEPS + 2;
    (0..n)
        .map(|i| (-(i as f32) / EXP_STEPS as f32).exp())
        .collect()
}

#[inline(always)]
fn exp_neg(tab: &[f32], a: f32) -> f32 {
    if a >= EXP_MAX {
        return 0.0;
    }
    let f = a * EXP_STEPS as f32;
    let i = f as usize;
    let r = f - i as f32;
    tab[i] + (tab[i + 1] - tab[i]) * r
}

/// Per-thread scratch buffers (about 32 bytes per photosite).
pub struct Workspace {
    pw: usize,
    ph: usize,
    dv: [Vec<f32>; 4],
    m: [Vec<f32>; 4],
    num: [Vec<f32>; 4],
    den: [Vec<f32>; 4],
    vc: [Vec<f32>; 4],
    gt: [Vec<f32>; 4],
    wv: [Vec<f32>; 4],
    sc: Vec<f32>,
    sj: Vec<f32>,
    tmp: Vec<f32>,
    flag: Vec<u8>,
    gate: Vec<u8>,
    cnt: Vec<u16>,
    vlut: [Vec<f32>; 4],
    lut_key: (u32, u32, [u16; 4]),
    exp_tab: Vec<f32>,
}

impl Workspace {
    pub fn new(width: usize, height: usize) -> Self {
        let pw = width / 2;
        let ph = height / 2;
        let n = pw * ph;
        let f = || vec![0f32; n];
        Workspace {
            pw,
            ph,
            dv: [f(), f(), f(), f()],
            m: [f(), f(), f(), f()],
            num: [f(), f(), f(), f()],
            den: [f(), f(), f(), f()],
            vc: [f(), f(), f(), f()],
            gt: [f(), f(), f(), f()],
            wv: [f(), f(), f(), f()],
            sc: f(),
            sj: f(),
            tmp: f(),
            flag: vec![0u8; n],
            gate: vec![0u8; n],
            cnt: vec![0u16; n],
            vlut: [Vec::new(), Vec::new(), Vec::new(), Vec::new()],
            lut_key: (0, 0, [0; 4]),
            exp_tab: build_exp_table(),
        }
    }

    fn ensure_lut(&mut self, nm: NoiseModel, black: [u16; 4]) {
        let key = (nm.rn.to_bits(), nm.kg.to_bits(), black);
        if key == self.lut_key && !self.vlut[0].is_empty() {
            return;
        }
        for p in 0..4 {
            let b = f32::from(black[p]);
            self.vlut[p] = (0..65536u32).map(|r| vst(r as f32 - b, nm)).collect();
        }
        self.lut_key = key;
    }
}

#[inline(always)]
fn vst(x: f32, nm: NoiseModel) -> f32 {
    (2.0 / nm.kg) * (nm.kg * x + nm.rn * nm.rn).max(1e-4).sqrt()
}

#[inline(always)]
fn ivst(f: f32, nm: NoiseModel) -> f32 {
    let s = f * nm.kg * 0.5;
    (s * s - nm.rn * nm.rn) / nm.kg
}

/// 5x5 box sum with reflect-101 borders: `src` -> `dst`, using `tmp`.
fn box5(src: &[f32], dst: &mut [f32], tmp: &mut [f32], w: usize, h: usize) {
    for y in 0..h {
        let row = &src[y * w..(y + 1) * w];
        let out = &mut tmp[y * w..(y + 1) * w];
        if w < 5 {
            for x in 0..w {
                let mut s = 0.0;
                for d in -2isize..=2 {
                    s += row[reflect(x as isize + d, w)];
                }
                out[x] = s;
            }
            continue;
        }
        for x in 0..2 {
            let mut s = 0.0;
            for d in -2isize..=2 {
                s += row[reflect(x as isize + d, w)];
            }
            out[x] = s;
        }
        for x in 2..w - 2 {
            out[x] = row[x - 2] + row[x - 1] + row[x] + row[x + 1] + row[x + 2];
        }
        for x in w - 2..w {
            let mut s = 0.0;
            for d in -2isize..=2 {
                s += row[reflect(x as isize + d, w)];
            }
            out[x] = s;
        }
    }
    for y in 0..h {
        let r: [usize; 5] = [
            reflect(y as isize - 2, h),
            reflect(y as isize - 1, h),
            y,
            reflect(y as isize + 1, h),
            reflect(y as isize + 2, h),
        ];
        let (a, b, c, d, e) = (r[0] * w, r[1] * w, r[2] * w, r[3] * w, r[4] * w);
        let out = &mut dst[y * w..(y + 1) * w];
        for x in 0..w {
            out[x] = tmp[a + x] + tmp[b + x] + tmp[c + x] + tmp[d + x] + tmp[e + x];
        }
    }
}

/// Binary dilation by a (2r+1)^2 square (windows are clipped at the borders).
fn dilate(flag: &[u8], gate: &mut [u8], cnt: &mut [u16], w: usize, h: usize, r: usize) {
    // horizontal: cnt = number of set flags in [x-r, x+r]
    for y in 0..h {
        let row = &flag[y * w..(y + 1) * w];
        let out = &mut cnt[y * w..(y + 1) * w];
        let mut s: u32 = 0;
        for x in 0..r.min(w) {
            s += u32::from(row[x]);
        }
        for x in 0..w {
            if x + r < w {
                s += u32::from(row[x + r]);
            }
            if x > r {
                s -= u32::from(row[x - r - 1]);
            }
            out[x] = (s > 0) as u16;
        }
    }
    // vertical
    let mut col = vec![0u32; w];
    for y in 0..r.min(h) {
        for x in 0..w {
            col[x] += u32::from(cnt[y * w + x]);
        }
    }
    for y in 0..h {
        if y + r < h {
            let o = (y + r) * w;
            for x in 0..w {
                col[x] += u32::from(cnt[o + x]);
            }
        }
        if y > r {
            let o = (y - r - 1) * w;
            for x in 0..w {
                col[x] -= u32::from(cnt[o + x]);
            }
        }
        let out = &mut gate[y * w..(y + 1) * w];
        for x in 0..w {
            out[x] = (col[x] > 0) as u8;
        }
    }
}

/// Bilinear sample with clamped borders.
#[inline(always)]
fn bilin(img: &[f32], w: usize, h: usize, x: f32, y: f32) -> f32 {
    let xc = x.clamp(0.0, (w - 1) as f32);
    let yc = y.clamp(0.0, (h - 1) as f32);
    let (x0, y0) = (xc as usize, yc as usize);
    let (x1, y1) = ((x0 + 1).min(w - 1), (y0 + 1).min(h - 1));
    let (fx, fy) = (xc - x0 as f32, yc - y0 as f32);
    let a = img[y0 * w + x0] * (1.0 - fx) + img[y0 * w + x1] * fx;
    let b = img[y1 * w + x0] * (1.0 - fx) + img[y1 * w + x1] * fx;
    a * (1.0 - fy) + b * fy
}

/// Global translation of `sj` relative to `sc` (both 5x5 block sums of a variance-stabilised plane):
/// returns (dx, dy) such that sj(x + dx, y + dy) ~ sc(x, y). Three Lucas-Kanade steps on every 2nd pixel.
fn estimate_shift(sc: &[f32], sj: &[f32], w: usize, h: usize) -> (f32, f32) {
    let (mut dx, mut dy) = (0f32, 0f32);
    for _ in 0..3 {
        let (mut a11, mut a12, mut a22, mut b1, mut b2) = (0f64, 0f64, 0f64, 0f64, 0f64);
        let mut y = 8;
        while y + 8 < h {
            let mut x = 8;
            while x + 8 < w {
                let i = y * w + x;
                let ix = (sc[i + 1] - sc[i - 1]) * 0.5;
                let iy = (sc[i + w] - sc[i - w]) * 0.5;
                let v = if dx == 0.0 && dy == 0.0 {
                    sj[i]
                } else {
                    bilin(sj, w, h, x as f32 + dx, y as f32 + dy)
                };
                let it = v - sc[i];
                a11 += f64::from(ix * ix);
                a12 += f64::from(ix * iy);
                a22 += f64::from(iy * iy);
                b1 += f64::from(ix * it);
                b2 += f64::from(iy * it);
                x += 2;
            }
            y += 2;
        }
        // In a featureless field a centred difference of two 5x5 sums
        // contains 20 unshared, unit-variance samples divided by two.
        // Its expected energy is 5 per axis. Do not align to noise.
        let samples = w.saturating_sub(16).div_ceil(2) * h.saturating_sub(16).div_ceil(2);
        if a11 + a22 <= 10.0 * samples as f64 {
            return (0.0, 0.0);
        }
        let det = a11 * a22 - a12 * a12;
        if det.abs() < 1e-6 * (a11 * a22).max(1e-12) {
            break;
        }
        // sj(x + d) - sc(x) = it  and  sj(x + d + e) ~ sj(x + d) + e . grad  =>  e = -A^-1 b
        let ex = -(a22 * b1 - a12 * b2) / det;
        let ey = -(a11 * b2 - a12 * b1) / det;
        dx += ex as f32;
        dy += ey as f32;
        if ex.abs() < 0.003 && ey.abs() < 0.003 {
            break;
        }
    }
    if !(dx.is_finite() && dy.is_finite()) || dx.abs() > 3.0 || dy.abs() > 3.0 {
        return (0.0, 0.0);
    }
    (dx, dy)
}

/// Lanczos-3 weights (6 taps at offsets -2..=3) for a fractional offset t in [0, 1), normalised to sum 1.
fn lanczos_weights(t: f32) -> [f32; 6] {
    let mut w = [0f32; 6];
    let mut sum = 0f32;
    for (k, wk) in w.iter_mut().enumerate() {
        let x = (k as f32 - 2.0) - t;
        let v = if x.abs() < 1e-6 {
            1.0
        } else if x.abs() >= 3.0 {
            0.0
        } else {
            let px = std::f32::consts::PI * x;
            3.0 * px.sin() * (px / 3.0).sin() / (px * px)
        };
        *wk = v;
        sum += v;
    }
    for wk in w.iter_mut() {
        *wk /= sum;
    }
    w
}

/// dst(x, y) = src(x + dx, y + dy), Lanczos-3 (separable, constant shift), clamped borders.
fn shift_plane(
    src: &[f32],
    dst: &mut [f32],
    tmp: &mut [f32],
    w: usize,
    h: usize,
    dx: f32,
    dy: f32,
) {
    let (ix, iy) = (dx.floor(), dy.floor());
    let (wx, wy) = (lanczos_weights(dx - ix), lanczos_weights(dy - iy));
    let (ix, iy) = (ix as isize, iy as isize);
    for y in 0..h {
        let row = &src[y * w..(y + 1) * w];
        let out = &mut tmp[y * w..(y + 1) * w];
        for x in 0..w {
            let b = x as isize + ix - 2;
            let mut s = 0.0;
            if b >= 0 && b + 5 < w as isize {
                let b = b as usize;
                for k in 0..6 {
                    s += row[b + k] * wx[k];
                }
            } else {
                for k in 0..6 {
                    s += row[(b + k as isize).clamp(0, w as isize - 1) as usize] * wx[k];
                }
            }
            out[x] = s;
        }
    }
    for y in 0..h {
        let b = y as isize + iy - 2;
        let mut r = [0usize; 6];
        for (k, rk) in r.iter_mut().enumerate() {
            *rk = (b + k as isize).clamp(0, h as isize - 1) as usize * w;
        }
        let out = &mut dst[y * w..(y + 1) * w];
        for x in 0..w {
            let mut s = 0.0;
            for k in 0..6 {
                s += tmp[r[k] + x] * wy[k];
            }
            out[x] = s;
        }
    }
}

/// Denoise frame `center` of `frames` (little-endian 16-bit Bayer buffers of identical geometry).
/// `out` receives black-subtracted linear values, full Bayer layout. Returns (neighbour frames skipped
/// by the whole-frame motion gate, plane pixels excluded by the local motion gate summed over neighbours).
#[allow(clippy::too_many_arguments)]
pub fn denoise(
    ws: &mut Workspace,
    frames: &[&[u8]],
    center: usize,
    width: usize,
    height: usize,
    black: [u16; 4],
    nm: NoiseModel,
    p: &NrParams,
    out: &mut [f32],
) -> (usize, usize) {
    let (pw, ph) = (ws.pw, ws.ph);
    let n = pw * ph;
    debug_assert!(width == pw * 2 && height == ph * 2 && out.len() >= width * height);
    ws.ensure_lut(nm, black);
    let fc = frames[center];
    let offs = [(0usize, 0usize), (0, 1), (1, 0), (1, 1)];

    for pi in 0..4 {
        let (oy, ox) = offs[pi];
        let b = f32::from(black[pi]);
        let num = &mut ws.num[pi];
        let den = &mut ws.den[pi];
        for y in 0..ph {
            let base = (2 * y + oy) * width + ox;
            for x in 0..pw {
                num[y * pw + x] = f32::from(px(fc, base + 2 * x)) - b;
            }
        }
        den[..n].fill(1.0);
        // centre plane in the variance-stabilised domain, and how much a small residual misalignment
        // may change a 5x5 block mean there (gradient of the block mean x tolerated shift)
        let lut = &ws.vlut[pi];
        let vc = &mut ws.vc[pi];
        for y in 0..ph {
            let base = (2 * y + oy) * width + ox;
            for x in 0..pw {
                vc[y * pw + x] = lut[px(fc, base + 2 * x) as usize];
            }
        }
        box5(&ws.vc[pi], &mut ws.sj, &mut ws.tmp, pw, ph);
        let gt = &mut ws.gt[pi];
        if p.edge_tol > 0.0 {
            for y in 0..ph {
                let (ym, yp) = (y.saturating_sub(1), (y + 1).min(ph - 1));
                for x in 0..pw {
                    let (xm, xp) = (x.saturating_sub(1), (x + 1).min(pw - 1));
                    let gx = (ws.sj[y * pw + xp] - ws.sj[y * pw + xm]) * 0.5;
                    let gy = (ws.sj[yp * pw + x] - ws.sj[ym * pw + x]) * 0.5;
                    gt[y * pw + x] = (gx * gx + gy * gy).sqrt() / 25.0 * p.edge_tol;
                }
            }
        } else {
            gt[..n].fill(0.0);
        }
        if pi == 1 {
            ws.sc[..n].copy_from_slice(&ws.sj[..n]);
        }
    }

    let m_scale = 1.0 / (5.0 * std::f32::consts::SQRT_2);
    let inv_k2 = 1.0 / (p.k * p.k);
    let inv_c2 = 1.0 / (2.0 * p.k2 * p.k2);
    let mut dropped = 0usize;
    let mut gated_px = 0usize;

    for (j, fj) in frames.iter().enumerate() {
        if j == center {
            continue;
        }
        ws.flag[..n].fill(0);
        // global sub-pixel shift of this neighbour, from the second (green) plane
        let (mut sdx, mut sdy) = (0f32, 0f32);
        if p.align {
            let (oy, ox) = offs[1];
            let lut = &ws.vlut[1];
            let dv = &mut ws.dv[1];
            for y in 0..ph {
                let base = (2 * y + oy) * width + ox;
                for x in 0..pw {
                    dv[y * pw + x] = lut[px(fj, base + 2 * x) as usize];
                }
            }
            box5(&ws.dv[1], &mut ws.sj, &mut ws.tmp, pw, ph);
            let (dx, dy) = estimate_shift(&ws.sc, &ws.sj, pw, ph);
            if dx.abs() > 0.02 || dy.abs() > 0.02 {
                sdx = dx;
                sdy = dy;
            }
        }
        let shifted = sdx != 0.0 || sdy != 0.0;
        for pi in 0..4 {
            let (oy, ox) = offs[pi];
            let lut = &ws.vlut[pi];
            if shifted {
                {
                    let dv = &mut ws.dv[pi];
                    for y in 0..ph {
                        let base = (2 * y + oy) * width + ox;
                        for x in 0..pw {
                            dv[y * pw + x] = lut[px(fj, base + 2 * x) as usize];
                        }
                    }
                }
                shift_plane(&ws.dv[pi], &mut ws.wv[pi], &mut ws.tmp, pw, ph, sdx, sdy);
                let (wv, vc) = (&ws.wv[pi], &ws.vc[pi]);
                let dv = &mut ws.dv[pi];
                for i in 0..n {
                    dv[i] = wv[i] - vc[i];
                }
            } else {
                let vc = &ws.vc[pi];
                let dv = &mut ws.dv[pi];
                for y in 0..ph {
                    let base = (2 * y + oy) * width + ox;
                    let row = &mut dv[y * pw..(y + 1) * pw];
                    for x in 0..pw {
                        row[x] = lut[px(fj, base + 2 * x) as usize] - vc[y * pw + x];
                    }
                }
            }
            box5(&ws.dv[pi], &mut ws.m[pi], &mut ws.tmp, pw, ph);
            let m = &mut ws.m[pi];
            let gt = &ws.gt[pi];
            let flag = &mut ws.flag;
            for i in 0..n {
                // block difference in sigma units, less what a small residual misalignment explains
                let v = (m[i].abs() - 25.0 * gt[i]).max(0.0) * m_scale;
                m[i] = v;
                if v > p.t {
                    flag[i] = 1;
                }
            }
        }
        let moving: usize = ws.flag[..n].iter().map(|&f| f as usize).sum();
        if (moving as f32) > p.gfrac * n as f32 {
            dropped += 1;
            continue;
        }
        if moving > 0 {
            dilate(&ws.flag, &mut ws.gate, &mut ws.cnt, pw, ph, p.dilate_radius);
            gated_px += ws.gate[..n].iter().map(|&g| g as usize).sum::<usize>();
        } else {
            ws.gate[..n].fill(0);
        }
        for pi in 0..4 {
            let (oy, ox) = offs[pi];
            let b = f32::from(black[pi]);
            let (dv, m, gate, tab, gt, wv) = (
                &ws.dv[pi],
                &ws.m[pi],
                &ws.gate,
                &ws.exp_tab,
                &ws.gt[pi],
                &ws.wv[pi],
            );
            let num = &mut ws.num[pi];
            let den = &mut ws.den[pi];
            for y in 0..ph {
                let base = (2 * y + oy) * width + ox;
                let o = y * pw;
                for x in 0..pw {
                    let i = o + x;
                    if gate[i] != 0 {
                        continue;
                    }
                    // a sharp edge moved by the tolerated amount changes one pixel by about 5x what it changes the block mean
                    let d = (dv[i].abs() - 5.0 * gt[i]).max(0.0);
                    let a = m[i] * m[i] * inv_k2 + d * d * inv_c2;
                    let wgt = exp_neg(tab, a);
                    let xj = if shifted {
                        ivst(wv[i], nm)
                    } else {
                        f32::from(px(fj, base + 2 * x)) - b
                    };
                    num[i] += wgt * xj;
                    den[i] += wgt;
                }
            }
        }
    }

    // Reuse temporal scratch after the last neighbour. m holds a noise
    // variance proxy from the sum of accepted weights, including the centre.
    let support = ((frames.len() - dropped) as f32 / frames.len() as f32).max(0.5);
    let strength = p.spatial_strength * support.min(spatial_noise_cap(&ws.vc, pw, ph));
    for pi in 0..4 {
        for i in 0..n {
            ws.dv[pi][i] = vst(ws.num[pi][i] / ws.den[pi][i], nm);
            ws.m[pi][i] = 1.0 / ws.den[pi][i];
        }
    }
    // The temporal sums are no longer needed. Reusing num leaves the warp
    // buffers untouched on a static shot.
    joint_dct(ws, strength);
    for (pi, (oy, ox)) in offs.into_iter().enumerate() {
        for y in 0..ph {
            for x in 0..pw {
                let i = y * pw + x;
                let value = ws.num[pi][i] / f32::from(ws.cnt[i]);
                out[(2 * y + oy) * width + 2 * x + ox] = ivst(value, nm);
            }
        }
    }
    (dropped, gated_px)
}

// In a fast pan, differences between consecutive frames can greatly overestimate
// sensor noise. On a VST plane the diagonal 2x2 Haar detail (unit norm) should
// have noise power near one. Clip edges and allow headroom for quantization.
// This check may only reduce spatial filtering. It never changes the encoder.
fn spatial_noise_cap(planes: &[Vec<f32>; 4], w: usize, h: usize) -> f32 {
    let mut power = 0.0f64;
    let mut count = 0usize;
    for plane in planes {
        for y in (0..h - 1).step_by(4) {
            for x in (0..w - 1).step_by(4) {
                let i = y * w + x;
                let d = (plane[i] - plane[i + 1]) - (plane[i + w] - plane[i + w + 1]);
                power += f64::from((0.25 * d * d).min(4.0));
                count += 1;
            }
        }
    }
    (1.5 * power / count as f64).min(1.0) as f32
}

// Orthonormal DCT-II and its transpose. C and S are cos(pi/8)/sqrt(2)
// and sin(pi/8)/sqrt(2). Unit normalization keeps noise power comparable.
#[inline(always)]
fn dct4<const INVERSE: bool>([a, b, c, d]: [f32; 4]) -> [f32; 4] {
    const C: f32 = 0.6532815;
    const S: f32 = 0.27059805;
    if INVERSE {
        let l = (a + c) * 0.5;
        let h = (a - c) * 0.5;
        let u = C * b + S * d;
        let v = S * b - C * d;
        [l + u, h + v, h - v, l - u]
    } else {
        let l = a + d;
        let h = b + c;
        let u = a - d;
        let v = b - c;
        [(l + h) * 0.5, C * u + S * v, (l - h) * 0.5, S * u - C * v]
    }
}

#[inline(always)]
fn dct_tile<const INVERSE: bool>(a: &mut [f32; 16]) {
    for i in [0, 4, 8, 12] {
        let row = dct4::<INVERSE>([a[i], a[i + 1], a[i + 2], a[i + 3]]);
        a[i..i + 4].copy_from_slice(&row);
    }
    for i in 0..4 {
        let col = dct4::<INVERSE>([a[i], a[i + 4], a[i + 8], a[i + 12]]);
        for j in 0..4 {
            a[i + 4 * j] = col[j];
        }
    }
}

// Overlap 4x4 tiles by half their width. At an odd plane edge, slide
// the last tile back one site and count the actual contributions.
// Only the shrinkage factor is shared. Never mix R, G1, G2 or B values.
fn joint_dct(ws: &mut Workspace, strength: f32) {
    let (w, h) = (ws.pw, ws.ph);
    debug_assert!(w >= 4 && h >= 4);
    for plane in &mut ws.num {
        plane.fill(0.0);
    }
    ws.cnt.fill(0);
    for y in (0..h - 2).step_by(2) {
        let y = y.min(h - 4);
        for x in (0..w - 2).step_by(2) {
            let x = x.min(w - 4);
            let mut tile = [[0.0f32; 16]; 4];
            let mut total = 0.0;
            for (pi, band) in tile.iter_mut().enumerate() {
                let mut noise = 0.0;
                for j in 0..4 {
                    let k = (y + j) * w + x;
                    band[4 * j..4 * j + 4].copy_from_slice(&ws.dv[pi][k..k + 4]);
                    for l in 0..4 {
                        noise += ws.m[pi][k + l];
                    }
                }
                total += noise * (strength / 16.0);
                dct_tile::<false>(band);
            }
            // Keep each plane's DC. Use all four measurements of each AC
            // frequency to distinguish repeatable structure from noise.
            for k in 1..16 {
                let power: f32 = tile.iter().map(|band| band[k] * band[k]).sum();
                let gain = (1.0 - total / power.max(1e-12)).max(0.0);
                for band in &mut tile {
                    band[k] *= gain;
                }
            }
            for (pi, band) in tile.iter_mut().enumerate() {
                dct_tile::<true>(band);
                for j in 0..4 {
                    let k = (y + j) * w + x;
                    for l in 0..4 {
                        ws.num[pi][k + l] += band[4 * j + l];
                        if pi == 0 {
                            ws.cnt[k + l] += 1;
                        }
                    }
                }
            }
        }
    }
}

/// Estimate the clip's noise model from pairs of consecutive frames.
///
/// For 16x16 tiles of each CFA plane, half the variance of the frame difference is the temporal noise
/// variance at the tile's mean signal. Motion only ever inflates that, so the lower quartile per signal
/// bin is used, and a line `variance = rn^2 + kg * signal` is fitted through the bins.
pub fn estimate_noise(
    pairs: &[(&[u8], &[u8])],
    width: usize,
    height: usize,
    black: [u16; 4],
    white: u32,
) -> Option<NoiseModel> {
    const T: usize = 16;
    let (pw, ph) = (width / 2, height / 2);
    let offs = [(0usize, 0usize), (0, 1), (1, 0), (1, 1)];
    let mut pts: Vec<(f32, f32)> = Vec::new();
    let sat = white as f32 * 0.92;
    for (a, b) in pairs {
        for pi in 0..4 {
            let (oy, ox) = offs[pi];
            let bl = f32::from(black[pi]);
            let mut ty = 0;
            while ty + T <= ph {
                let mut tx = 0;
                while tx + T <= pw {
                    let (mut sm, mut sd, mut sd2, mut mx) = (0f64, 0f64, 0f64, 0u16);
                    for y in ty..ty + T {
                        let base = (2 * y + oy) * width + ox;
                        for x in tx..tx + T {
                            let i = base + 2 * x;
                            let (va, vb) = (px(a, i), px(b, i));
                            mx = mx.max(va).max(vb);
                            let d = f64::from(va) - f64::from(vb);
                            sm += f64::from(va) + f64::from(vb);
                            sd += d;
                            sd2 += d * d;
                        }
                    }
                    let cnt = (T * T) as f64;
                    if f32::from(mx) < sat {
                        let mean = (sm / (2.0 * cnt)) as f32 - bl;
                        let var_d = (sd2 - sd * sd / cnt) / (cnt - 1.0);
                        pts.push((mean, (var_d * 0.5) as f32));
                    }
                    tx += T;
                }
                ty += T;
            }
        }
    }
    if pts.len() < 2000 {
        return None;
    }
    // signal bins: linear below 64 DN, then quarter-octaves
    let bin_of = |s: f32| -> usize {
        if s < 8.0 {
            0
        } else if s < 64.0 {
            1 + ((s - 8.0) / 8.0) as usize
        } else {
            8 + ((s / 64.0).log2() * 4.0) as usize
        }
    };
    let mut bins: Vec<Vec<(f32, f32)>> = vec![Vec::new(); 40];
    for &(s, v) in &pts {
        let b = bin_of(s).min(39);
        bins[b].push((s, v));
    }
    // lower quartile of a sample variance with 255 degrees of freedom sits ~6% under the true variance
    const Q25_CORR: f32 = 0.94;
    let mut fit: Vec<(f64, f64, f64)> = Vec::new(); // (signal, variance, weight)
    for b in bins.iter_mut() {
        if b.len() < 200 {
            continue;
        }
        let mut vs: Vec<f32> = b.iter().map(|p| p.1).collect();
        vs.sort_by(|x, y| x.partial_cmp(y).unwrap_or(std::cmp::Ordering::Equal));
        let v = vs[vs.len() / 4] / Q25_CORR;
        let mut ss: Vec<f32> = b.iter().map(|p| p.0).collect();
        ss.sort_by(|x, y| x.partial_cmp(y).unwrap_or(std::cmp::Ordering::Equal));
        let s = ss[ss.len() / 2];
        if v > 0.0 {
            fit.push((
                f64::from(s),
                f64::from(v),
                1.0 / (f64::from(v) * f64::from(v)),
            ));
        }
    }
    if fit.is_empty() {
        return None;
    }
    let smin = fit.iter().map(|f| f.0).fold(f64::MAX, f64::min);
    let smax = fit.iter().map(|f| f.0).fold(f64::MIN, f64::max);
    let d = NoiseModel::DEFAULT;
    let (rn2, kg) = if smax - smin < 48.0 {
        // not enough signal range to see the slope: keep the default slope, fit the floor
        let (mut sw, mut sv) = (0f64, 0f64);
        for &(s, v, w) in &fit {
            sw += w;
            sv += w * (v - f64::from(d.kg) * s);
        }
        (sv / sw, f64::from(d.kg))
    } else {
        let (mut sw, mut sx, mut sy, mut sxx, mut sxy) = (0f64, 0f64, 0f64, 0f64, 0f64);
        for &(s, v, w) in &fit {
            sw += w;
            sx += w * s;
            sy += w * v;
            sxx += w * s * s;
            sxy += w * s * v;
        }
        let det = sw * sxx - sx * sx;
        if det.abs() < 1e-12 {
            return None;
        }
        let kg = (sw * sxy - sx * sy) / det;
        ((sy - kg * sx) / sw, kg)
    };
    if !(rn2.is_finite() && kg.is_finite()) || kg <= 0.0 {
        return None;
    }
    let rn = rn2.max(0.01).sqrt();
    if !(0.1..=40.0).contains(&rn) || !(0.0005..=2.0).contains(&kg) {
        return None;
    }
    Some(NoiseModel {
        rn: rn as f32,
        kg: kg as f32,
    })
}

/// How denoised values are stored in the DNG.
pub struct Encoding {
    pub bits: u8,
    pub black: u32,
    pub white: u32,
    pub lut: Option<Vec<u16>>,
    nm: NoiseModel,
    b0: f32,
    white_u: f32,
    umin: f32,
    scale: f32,
    cmax: f32,
    ncode: u32,
}

impl Encoding {
    /// 16-bit linear: value = (signal + black) * scale.
    pub fn linear16(black0: u16, white: u32, nm: NoiseModel) -> Self {
        let scale = (65535 / white.max(1)).max(1) as f32;
        Encoding {
            bits: 16,
            black: (f32::from(black0) * scale).round() as u32,
            white: (white as f32 * scale).round() as u32,
            lut: None,
            nm,
            b0: f32::from(black0),
            white_u: white as f32,
            umin: 0.0,
            scale,
            cmax: 0.0,
            ncode: 65536,
        }
    }

    /// Noise-proportional codes + LinearizationTable. One code step is `step` times the single-frame
    /// noise sigma everywhere on the curve (capped by `max_bits`); the sample depth is the smallest
    /// that holds the resulting number of codes, never below `min_bits`.
    pub fn curve(
        black0: u16,
        white: u32,
        nm: NoiseModel,
        step: f32,
        min_bits: u8,
        max_bits: u8,
    ) -> Self {
        let scale = (65535 / white.max(1)).max(1) as f32;
        let b0 = f32::from(black0);
        let umin = (b0 - 25.0 * nm.rn).max(0.0);
        let mut e = Encoding {
            bits: min_bits,
            black: (b0 * scale).round() as u32,
            white: (white as f32 * scale).round() as u32,
            lut: None,
            nm,
            b0,
            white_u: white as f32,
            umin,
            scale,
            cmax: 0.0,
            ncode: 1 << min_bits,
        };
        e.cmax = e.fwd(white as f32);
        let want = (e.cmax / step.max(0.01)).ceil() as u32 + 1;
        let mut bits = min_bits;
        while bits < max_bits && (1u32 << bits) < want {
            // DaVinci Resolve 21 does not open 13-bit lossless JPEG; 12, 14 and 16 are fine.
            bits += if bits % 2 == 0 { 2 } else { 1 };
        }
        bits = bits.min(max_bits);
        e.bits = bits;
        e.ncode = want.min(1u32 << bits).max(2);
        let c0 = (e.b0 - e.umin) / nm.rn;
        let lut: Vec<u16> = (0..e.ncode)
            .map(|c| {
                let cu = f64::from(c) * f64::from(e.cmax) / f64::from(e.ncode - 1);
                let u = if cu < f64::from(c0) {
                    f64::from(e.umin) + cu * f64::from(nm.rn)
                } else {
                    let s = (cu - f64::from(c0)) * f64::from(nm.kg) * 0.5 + f64::from(nm.rn);
                    f64::from(e.b0)
                        + (s * s - f64::from(nm.rn) * f64::from(nm.rn)) / f64::from(nm.kg)
                };
                (u * f64::from(scale)).round().clamp(0.0, 65535.0) as u16
            })
            .collect();
        e.lut = Some(lut);
        e
    }

    /// Position on the curve, in units of single-frame noise sigma.
    #[inline(always)]
    fn fwd(&self, u: f32) -> f32 {
        let u = u.clamp(self.umin, self.white_u);
        let lo = (u.min(self.b0) - self.umin) / self.nm.rn;
        let hi = (2.0 / self.nm.kg)
            * ((self.nm.rn * self.nm.rn + self.nm.kg * (u - self.b0).max(0.0)).sqrt() - self.nm.rn);
        lo + hi
    }

    /// `x`: black-subtracted linear values (full Bayer). Writes little-endian 16-bit code values.
    pub fn encode(&self, x: &[f32], out_le16: &mut [u8]) {
        if self.lut.is_none() {
            let maxv = self.white as f32;
            for (i, &v) in x.iter().enumerate() {
                let c = ((v + self.b0) * self.scale).round().clamp(0.0, maxv) as u16;
                out_le16[2 * i..2 * i + 2].copy_from_slice(&c.to_le_bytes());
            }
        } else {
            let k = (self.ncode - 1) as f32 / self.cmax;
            let maxc = (self.ncode - 1) as f32;
            for (i, &v) in x.iter().enumerate() {
                let c = (self.fwd(v + self.b0) * k).round().clamp(0.0, maxc) as u16;
                out_le16[2 * i..2 * i + 2].copy_from_slice(&c.to_le_bytes());
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dct_roundtrips_each_basis_and_preserves_energy() {
        for pos in 0..16 {
            let mut a = [0.0f32; 16];
            a[pos] = 1.0;
            let input = a;
            dct_tile::<false>(&mut a);
            assert!((a.iter().map(|v| v * v).sum::<f32>() - 1.0).abs() < 1e-5);
            dct_tile::<true>(&mut a);
            for (x, y) in a.iter().zip(input) {
                assert!((x - y).abs() < 1e-5);
            }
        }
    }

    #[test]
    fn tile_overlap_covers_odd_planes_and_keeps_colours_separate() {
        for (w, h) in [(4, 4), (5, 7), (8, 9), (9, 6), (17, 19)] {
            let mut ws = Workspace::new(2 * w, 2 * h);
            for pi in 0..4 {
                ws.dv[pi].fill(50.0 * (pi + 1) as f32);
                ws.m[pi].fill(1.0);
            }
            for i in 0..w * h {
                ws.dv[0][i] += (i % 13) as f32;
            }
            for strength in [1.5, 0.0, 1.2] {
                joint_dct(&mut ws, strength);
                for i in 0..w * h {
                    assert!((1..=9).contains(&ws.cnt[i]));
                    for pi in 0..4 {
                        let result = ws.num[pi][i] / f32::from(ws.cnt[i]);
                        assert!(result.is_finite());
                        if pi != 0 || strength == 0.0 {
                            assert!((result - ws.dv[pi][i]).abs() < 0.0001);
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn spatial_cap_ignores_a_smooth_gradient_and_never_amplifies_noise() {
        let mut ws = Workspace::new(30, 34);
        for plane in &mut ws.vc {
            for (i, v) in plane.iter_mut().enumerate() {
                *v = i as f32 * 0.5;
            }
        }
        assert_eq!(spatial_noise_cap(&ws.vc, 15, 17), 0.0);
        for plane in &mut ws.vc {
            for (i, v) in plane.iter_mut().enumerate() {
                *v += (i % 2) as f32 * 2.0;
            }
        }
        assert_eq!(spatial_noise_cap(&ws.vc, 15, 17), 1.0);
    }

    #[test]
    fn standard_denoises_without_erasing_a_weak_periodic_signal() {
        let (w, h) = (128, 96);
        let mut state = 1567u32;
        let frames: Vec<Vec<u8>> = (0..7)
            .map(|_| {
                let mut raw = Vec::with_capacity(w * h * 2);
                for i in 0..w * h {
                    state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                    let noise = [-1i16, 0, 0, 1][(state >> 30) as usize];
                    let value = 288 + ((i % 4) / 2) as i16 + noise;
                    raw.extend_from_slice(&value.to_le_bytes());
                }
                raw
            })
            .collect();
        let views: Vec<_> = frames.iter().map(Vec::as_slice).collect();
        let mut ws = Workspace::new(w, h);
        let mut out = vec![0.0; w * h];
        denoise(
            &mut ws,
            &views,
            3,
            w,
            h,
            [256; 4],
            NoiseModel::DEFAULT,
            &NrMode::Standard.params().unwrap(),
            &mut out,
        );
        let mut error = 0.0;
        let mut contrast = 0.0;
        for (i, &v) in out.iter().enumerate() {
            let bit = ((i % 4) / 2) as f32;
            error += (v - 32.0 - bit).powi(2);
            contrast += (v - 32.0) * (2.0 * bit - 1.0);
        }
        assert!((error / out.len() as f32).sqrt() < 0.35);
        assert!(2.0 * contrast / out.len() as f32 > 0.75);
    }

    #[test]
    fn working_set_scales_with_image_size() {
        assert_eq!(worker_limit(3920 * 2916, 17_636_160, 4).unwrap(), 4);
        assert_eq!(worker_limit(8384 * 4576, 60_000_000, 4).unwrap(), 1);
        assert!(worker_limit(100_000_000, 150_000_000, 4).is_err());
    }

    #[test]
    fn curve_codes_have_valid_monotonic_tables_and_levels() {
        for mode in [NrMode::Standard, NrMode::Strong] {
            for limit in [12, 14] {
                let e =
                    Encoding::curve(256, 4095, NoiseModel::DEFAULT, mode.code_step(), 12, limit);
                let table = e.lut.as_ref().unwrap();
                assert!(matches!(e.bits, 12 | 14) && e.bits <= limit);
                assert!(table.len() <= 1 << e.bits);
                assert!(table.windows(2).all(|w| w[1] >= w[0]));
                assert_eq!((e.black, e.white), (4096, 65520));
                let mut bytes = [0; 6];
                e.encode(&[-256.0, 0.0, 3839.0], &mut bytes);
                assert_eq!(table[px(&bytes, 0) as usize], table[0]);
                assert!(table[px(&bytes, 1) as usize].abs_diff(4096) <= 2);
                assert_eq!(table[px(&bytes, 2) as usize], 65520);
            }
        }
    }
}
