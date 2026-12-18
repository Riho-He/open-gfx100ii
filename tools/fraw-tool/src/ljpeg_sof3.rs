//! Zero-dependency ISO/IEC 10918-1 (ITU-T T.81) Lossless JPEG (SOF3) encoder for DNG Compression=7,
//! plus TIFF/DNG MSB-12 bit packer and optional Sony IMX461 8K CCD 303 inline PDAF vertical repair.
//!
//! Protocol matches DNG 1.4+ `Compression = 7` (2-component horizontal Bayer split, Predictor 1):
//!   SOI (FFD8) -> DHT (FFC4, Tc=0 Th=0, <=16-bit canonical codes, no all-1s codeword)
//!   -> SOF3 (FFC3, P=12, Y=height, X=width/2, Nf=2, H=1 V=1)
//!   -> SOS (FFDA, Ns=2, Ss=1, Se=0, Ah=0 Al=0) -> byte-stuffed scan -> EOI (FFD9)
//!
//! Bit-exact (`MaxAbsDiff = 0`) and cross-verified with DaVinci Resolve Studio 21.2.2+ and Adobe DNG.

use std::cmp::Reverse;
use std::collections::BinaryHeap;

#[derive(Clone, Copy)]
enum HuffNode {
    Leaf(u8),
    Branch(usize, usize),
}

fn walk_depths(nodes: &[HuffNode], idx: usize, depth: usize, out: &mut Vec<(u8, usize)>) {
    match nodes[idx] {
        HuffNode::Leaf(sym) => out.push((sym, depth.max(1))),
        HuffNode::Branch(l, r) => {
            walk_depths(nodes, l, depth + 1, out);
            walk_depths(nodes, r, depth + 1, out);
        }
    }
}

/// Build an ITU-T T.81 compliant canonical Huffman table (code length <= 16, never all-1s).
/// Returns `(bits_1_to_16, huffval, sym_to_code_len)`.
fn build_canonical_huffman(freqs: &[u64; 17]) -> ([u8; 16], Vec<u8>, [(u32, u8); 17]) {
    let mut active: Vec<(u64, u8)> = Vec::with_capacity(17);
    for (sym, &f) in freqs.iter().enumerate() {
        if f > 0 {
            active.push((f, sym as u8));
        }
    }
    if active.is_empty() {
        active.push((1, 0));
    }

    // Reserve one pseudo-symbol (255, weight 0) so the all-1s codeword is never assigned to a real symbol.
    let mut nodes: Vec<HuffNode> = Vec::with_capacity(40);
    let mut heap: BinaryHeap<Reverse<(u64, usize, usize)>> = BinaryHeap::with_capacity(20);
    let mut uid = 0usize;

    let pseudo_idx = nodes.len();
    nodes.push(HuffNode::Leaf(255));
    heap.push(Reverse((0u64, uid, pseudo_idx)));

    for &(f, sym) in &active {
        uid += 1;
        let ni = nodes.len();
        nodes.push(HuffNode::Leaf(sym));
        heap.push(Reverse((f, uid, ni)));
    }

    while heap.len() > 1 {
        let Reverse((f1, _, n1)) = heap.pop().unwrap();
        let Reverse((f2, _, n2)) = heap.pop().unwrap();
        uid += 1;
        let ni = nodes.len();
        nodes.push(HuffNode::Branch(n1, n2));
        heap.push(Reverse((f1.saturating_add(f2), uid, ni)));
    }

    let root = heap.pop().unwrap().0 .2;
    let mut sym_depths: Vec<(u8, usize)> = Vec::with_capacity(active.len() + 1);
    walk_depths(&nodes, root, 0, &mut sym_depths);

    let max_d = sym_depths.iter().map(|&(_, d)| d).max().unwrap_or(1);
    if max_d > 16 {
        // Standard ITU-T T.81 Figure K.3 Adjust_BITS (Kraft-preserving length limit to <= 16 bits).
        let mut counts = vec![0usize; max_d + 1];
        for &(_, d) in &sym_depths {
            counts[d] += 1;
        }
        let mut i = max_d;
        while i > 16 {
            while counts[i] > 0 {
                let mut j = i - 2;
                while counts[j] == 0 {
                    j -= 1;
                }
                counts[i] -= 2;
                counts[i - 1] += 1;
                counts[j + 1] += 2;
                counts[j] -= 1;
            }
            i -= 1;
        }
        // Assign shortest lengths to most frequent real symbols, longest slot to pseudo-symbol 255.
        sym_depths.sort_by(|&(sa, _), &(sb, _)| {
            let pa = u8::from(sa == 255);
            let pb = u8::from(sb == 255);
            let fa = if sa == 255 { 0 } else { freqs[sa as usize] };
            let fb = if sb == 255 { 0 } else { freqs[sb as usize] };
            pa.cmp(&pb).then_with(|| fb.cmp(&fa)).then_with(|| sa.cmp(&sb))
        });
        let mut idx = 0usize;
        for (len, &cnt) in counts.iter().enumerate().take(17).skip(1) {
            for _ in 0..cnt {
                sym_depths[idx].1 = len;
                idx += 1;
            }
        }
    }

    let mut by_len: [Vec<u8>; 17] = Default::default();
    for &(sym, len) in &sym_depths {
        if sym != 255 {
            by_len[len].push(sym);
        }
    }
    for bucket in &mut by_len {
        bucket.sort_unstable();
    }

    let mut bits = [0u8; 16];
    let mut huffval = Vec::with_capacity(active.len());
    let mut lut = [(0u32, 0u8); 17];
    let mut code = 0u32;
    for len in 1..=16usize {
        bits[len - 1] = by_len[len].len() as u8;
        for &sym in &by_len[len] {
            huffval.push(sym);
            lut[sym as usize] = (code, len as u8);
            code += 1;
        }
        code <<= 1;
    }
    (bits, huffval, lut)
}

#[inline(always)]
fn wrap_diff16(val: i32, pred: i32) -> i32 {
    let mut d = (val - pred) & 0xFFFF;
    if d >= 0x8000 {
        d -= 0x10000;
    }
    d
}

#[inline(always)]
fn diff_category(diff: i32) -> usize {
    if diff == 0 {
        0
    } else if diff == -32768 {
        16
    } else {
        (32 - diff.unsigned_abs().leading_zeros()) as usize
    }
}

#[inline(always)]
fn diff_cat_and_extra(diff: i32) -> (usize, u32, u32) {
    if diff == 0 {
        (0, 0, 0)
    } else if diff == -32768 {
        (16, 0, 0)
    } else {
        let ssss = (32 - diff.unsigned_abs().leading_zeros()) as usize;
        let extra = if diff < 0 {
            (diff + ((1i32 << ssss) - 1)) as u32
        } else {
            diff as u32
        };
        (ssss, ssss as u32, extra)
    }
}

#[inline(always)]
fn emit_bits(out: &mut Vec<u8>, bit_buf: &mut u64, bit_cnt: &mut u32, bits: u32, nbits: u32) {
    *bit_buf = (*bit_buf << nbits) | u64::from(bits);
    *bit_cnt += nbits;
    while *bit_cnt >= 8 {
        *bit_cnt -= 8;
        let byte = ((*bit_buf >> *bit_cnt) & 0xFF) as u8;
        out.push(byte);
        if byte == 0xFF {
            out.push(0x00);
        }
    }
    if *bit_cnt == 0 {
        *bit_buf = 0;
    } else {
        *bit_buf &= (1u64 << *bit_cnt) - 1;
    }
}

#[inline(always)]
fn read_px_le16(buf: &[u8], idx: usize) -> i32 {
    let off = idx * 2;
    i32::from(u16::from_le_bytes([buf[off], buf[off + 1]]))
}

/// Encode little-endian 16-bit Bayer pixels into a 2-component Predictor-1 Lossless JPEG (SOF3) stream.
///
/// Reuses `out` capacity across frames for zero per-frame heap allocations inside worker threads.
pub fn encode_bayer_le16_to_sof3(
    le16_bytes: &[u8],
    width: usize,
    height: usize,
    precision: u8,
    out: &mut Vec<u8>,
) -> Result<(), String> {
    if width < 2 || (width & 1) != 0 {
        return Err(format!("SOF3 2-component Bayer encoder requires even width >= 2, got {width}"));
    }
    if height == 0 || height > 65535 || (width / 2) > 65535 {
        return Err(format!("SOF3 dimensions out of 16-bit JPEG bounds: {width}x{height}"));
    }
    if !(8..=16).contains(&precision) {
        return Err(format!("Unsupported SOF3 sample precision {precision} (expected 8..=16)"));
    }
    let need = width * height * 2;
    if le16_bytes.len() < need {
        return Err(format!("SOF3 input buffer too short: {} < {need}", le16_bytes.len()));
    }

    let jpeg_w = width / 2;
    let init_pred = 1i32 << (precision - 1);

    // Pass 1: exact residual category histogram (zero heap allocation).
    let mut freqs = [0u64; 17];
    for y in 0..height {
        let row_base = y * width;
        let (p0_init, p1_init) = if y == 0 {
            (init_pred, init_pred)
        } else {
            let prev_base = (y - 1) * width;
            (read_px_le16(le16_bytes, prev_base), read_px_le16(le16_bytes, prev_base + 1))
        };
        let mut prev0 = read_px_le16(le16_bytes, row_base);
        let mut prev1 = read_px_le16(le16_bytes, row_base + 1);
        freqs[diff_category(wrap_diff16(prev0, p0_init))] += 1;
        freqs[diff_category(wrap_diff16(prev1, p1_init))] += 1;
        for j in 1..jpeg_w {
            let px = row_base + j * 2;
            let v0 = read_px_le16(le16_bytes, px);
            let v1 = read_px_le16(le16_bytes, px + 1);
            freqs[diff_category(wrap_diff16(v0, prev0))] += 1;
            freqs[diff_category(wrap_diff16(v1, prev1))] += 1;
            prev0 = v0;
            prev1 = v1;
        }
    }

    let (bits, huffval, lut) = build_canonical_huffman(&freqs);

    out.clear();
    let est = (width * height * 11) / 10 + 128;
    if out.capacity() < est {
        out.reserve(est - out.capacity());
    }

    // SOI
    out.extend_from_slice(&[0xFF, 0xD8]);

    // DHT (Class 0, ID 0)
    let dht_len = (2 + 1 + 16 + huffval.len()) as u16;
    out.extend_from_slice(&[0xFF, 0xC4]);
    out.extend_from_slice(&dht_len.to_be_bytes());
    out.push(0x00);
    out.extend_from_slice(&bits);
    out.extend_from_slice(&huffval);

    // SOF3 (P, Y, X, Nf=2, C1=1 HV=0x11 Tq=0, C2=2 HV=0x11 Tq=0)
    let sof_len = (2 + 6 + 2 * 3) as u16;
    out.extend_from_slice(&[0xFF, 0xC3]);
    out.extend_from_slice(&sof_len.to_be_bytes());
    out.push(precision);
    out.extend_from_slice(&(height as u16).to_be_bytes());
    out.extend_from_slice(&(jpeg_w as u16).to_be_bytes());
    out.push(2);
    out.extend_from_slice(&[1, 0x11, 0x00, 2, 0x11, 0x00]);

    // SOS (Ns=2, C1 TdTa=0, C2 TdTa=0, Ss=1 Predictor 1, Se=0, AhAl=0)
    let sos_len = (2 + 1 + 2 * 2 + 3) as u16;
    out.extend_from_slice(&[0xFF, 0xDA]);
    out.extend_from_slice(&sos_len.to_be_bytes());
    out.push(2);
    out.extend_from_slice(&[1, 0x00, 2, 0x00]);
    out.extend_from_slice(&[1, 0x00, 0x00]);

    // Pass 2: entropy-coded scan with JPEG 0xFF -> 0xFF 0x00 byte stuffing.
    let mut bit_buf = 0u64;
    let mut bit_cnt = 0u32;

    for y in 0..height {
        let row_base = y * width;
        let (p0_init, p1_init) = if y == 0 {
            (init_pred, init_pred)
        } else {
            let prev_base = (y - 1) * width;
            (read_px_le16(le16_bytes, prev_base), read_px_le16(le16_bytes, prev_base + 1))
        };

        let mut prev0 = read_px_le16(le16_bytes, row_base);
        let mut prev1 = read_px_le16(le16_bytes, row_base + 1);

        let (c0, eb0, ev0) = diff_cat_and_extra(wrap_diff16(prev0, p0_init));
        let (hc0, hl0) = lut[c0];
        emit_bits(out, &mut bit_buf, &mut bit_cnt, (hc0 << eb0) | ev0, u32::from(hl0) + eb0);

        let (c1, eb1, ev1) = diff_cat_and_extra(wrap_diff16(prev1, p1_init));
        let (hc1, hl1) = lut[c1];
        emit_bits(out, &mut bit_buf, &mut bit_cnt, (hc1 << eb1) | ev1, u32::from(hl1) + eb1);

        for j in 1..jpeg_w {
            let px = row_base + j * 2;
            let v0 = read_px_le16(le16_bytes, px);
            let v1 = read_px_le16(le16_bytes, px + 1);

            let (c0, eb0, ev0) = diff_cat_and_extra(wrap_diff16(v0, prev0));
            let (hc0, hl0) = lut[c0];
            emit_bits(out, &mut bit_buf, &mut bit_cnt, (hc0 << eb0) | ev0, u32::from(hl0) + eb0);

            let (c1, eb1, ev1) = diff_cat_and_extra(wrap_diff16(v1, prev1));
            let (hc1, hl1) = lut[c1];
            emit_bits(out, &mut bit_buf, &mut bit_cnt, (hc1 << eb1) | ev1, u32::from(hl1) + eb1);

            prev0 = v0;
            prev1 = v1;
        }
    }

    if bit_cnt > 0 {
        let pad = 8 - bit_cnt;
        let byte = (((bit_buf << pad) | ((1u64 << pad) - 1)) & 0xFF) as u8;
        out.push(byte);
        if byte == 0xFF {
            out.push(0x00);
        }
    }

    // EOI
    out.extend_from_slice(&[0xFF, 0xD9]);
    Ok(())
}

/// Pack little-endian 16-bit Bayer pixels (0..=4095) into TIFF/DNG standard MSB-first 12-bit bytes.
pub fn pack_le16_to_dng_raw12_msb(
    le16_bytes: &[u8],
    width: usize,
    height: usize,
    out: &mut Vec<u8>,
) -> Result<(), String> {
    if (width & 1) != 0 {
        return Err(format!("RAW12 MSB packer requires even width, got {width}"));
    }
    let need = width * height * 2;
    if le16_bytes.len() < need {
        return Err(format!("RAW12 input buffer too short: {} < {need}", le16_bytes.len()));
    }
    let out_len = (width * height * 3) / 2;
    out.clear();
    out.resize(out_len, 0);
    let pairs = (width * height) / 2;
    for i in 0..pairs {
        let s = i * 4;
        let p0 = u16::from_le_bytes([le16_bytes[s], le16_bytes[s + 1]]) & 0x0FFF;
        let p1 = u16::from_le_bytes([le16_bytes[s + 2], le16_bytes[s + 3]]) & 0x0FFF;
        let d = i * 3;
        out[d] = (p0 >> 4) as u8;
        out[d + 1] = (((p0 & 0x0F) << 4) | (p1 >> 8)) as u8;
        out[d + 2] = (p1 & 0xFF) as u8;
    }
    Ok(())
}

/// Detect and optionally repair Sony IMX461 8K CCD 303 inline PDAF sites (`row % 18 == 9, col % 6 in {0, 2}`).
///
/// Must run on full sensor DMA coordinates BEFORE active-area crop. Leaves all non-PDAF pixels bit-exact untouched.
/// Returns `true` if PDAF interpolation was applied.
pub fn repair_inline_pdaf_8k_le16(
    le16_bytes: &mut [u8],
    width: usize,
    height: usize,
    active_rect: [u32; 4],
    force: bool,
) -> bool {
    if height < 24 || width < 24 || le16_bytes.len() < width * height * 2 {
        return false;
    }
    if !force {
        let ax = active_rect[0] as usize;
        let ay = active_rect[1] as usize;
        let aw = active_rect[2] as usize;
        let ah = active_rect[3] as usize;
        let y_lo = (ay + 16).max(height / 8) & !1;
        let y_hi = (ay + ah).saturating_sub(16).min((7 * height) / 8) & !1;
        let x_lo = (ax + 16).max(width / 8) & !1;
        let x_hi = (ax + aw).saturating_sub(16).min((7 * width) / 8) & !1;
        if y_hi <= y_lo + 20 || x_hi <= x_lo + 20 {
            return false;
        }
        let mut sum_all = 0.0f64;
        let mut cnt_all = 0u64;
        let mut sum_m = [0.0f64; 6];
        let mut cnt_m = [0u64; 6];
        for y in (y_lo + 2)..(y_hi - 2) {
            if y % 18 != 9 {
                continue;
            }
            for x in x_lo..x_hi {
                let cur = read_px_le16(le16_bytes, y * width + x) as f64;
                let up = read_px_le16(le16_bytes, (y - 2) * width + x) as f64;
                let dn = read_px_le16(le16_bytes, (y + 2) * width + x) as f64;
                let diff = cur - 0.5 * (up + dn);
                sum_all += diff;
                cnt_all += 1;
                let m = x % 6;
                sum_m[m] += diff;
                cnt_m[m] += 1;
            }
        }
        if cnt_all == 0 || cnt_m[0] == 0 || cnt_m[2] == 0 {
            return false;
        }
        let mean_all = sum_all / (cnt_all as f64);
        let mean_c0 = sum_m[0] / (cnt_m[0] as f64);
        let mean_c2 = sum_m[2] / (cnt_m[2] as f64);
        if !(mean_all < -5.0 && mean_c0 < -15.0 && mean_c2 < -15.0) {
            return false;
        }
    }

    let mut y = 9usize;
    while y + 2 < height {
        for &c0 in &[0usize, 2usize] {
            let mut x = c0;
            while x < width {
                let up = read_px_le16(le16_bytes, (y - 2) * width + x) as u32;
                let dn = read_px_le16(le16_bytes, (y + 2) * width + x) as u32;
                let avg = ((up + dn + 1) >> 1) as u16;
                let off = (y * width + x) * 2;
                le16_bytes[off..off + 2].copy_from_slice(&avg.to_le_bytes());
                x += 6;
            }
        }
        y += 18;
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    fn decode_sof3_for_test(stream: &[u8]) -> Result<(usize, usize, Vec<u16>), String> {
        if stream.len() < 4 || stream[0] != 0xFF || stream[1] != 0xD8 {
            return Err("missing SOI".into());
        }
        let mut pos = 2usize;
        let mut bits = [0u8; 16];
        let mut vals = Vec::new();
        let mut precision = 0u8;
        let mut jpeg_h = 0usize;
        let mut jpeg_w = 0usize;
        let mut comps = 0usize;
        let mut scan_start = 0usize;

        while pos < stream.len() {
            if stream[pos] != 0xFF {
                return Err(format!("expected marker at {pos}"));
            }
            while pos < stream.len() && stream[pos] == 0xFF {
                pos += 1;
            }
            let marker = stream[pos];
            pos += 1;
            if marker == 0xD9 {
                break;
            }
            let seg_len = u16::from_be_bytes([stream[pos], stream[pos + 1]]) as usize;
            let body = &stream[pos + 2..pos + seg_len];
            pos += seg_len;
            match marker {
                0xC4 => {
                    bits.copy_from_slice(&body[1..17]);
                    let total: usize = bits.iter().map(|&b| b as usize).sum();
                    vals = body[17..17 + total].to_vec();
                }
                0xC3 => {
                    precision = body[0];
                    jpeg_h = u16::from_be_bytes([body[1], body[2]]) as usize;
                    jpeg_w = u16::from_be_bytes([body[3], body[4]]) as usize;
                    comps = body[5] as usize;
                }
                0xDA => {
                    scan_start = pos;
                    break;
                }
                _ => {}
            }
        }

        assert_eq!(comps, 2);
        let mut code_map = Vec::new();
        let mut code = 0u32;
        let mut vi = 0usize;
        for len in 1..=16u32 {
            for _ in 0..bits[(len - 1) as usize] {
                code_map.push((len, code, vals[vi]));
                vi += 1;
                code += 1;
            }
            code <<= 1;
        }

        let mut raw_scan = Vec::new();
        let mut p = scan_start;
        while p < stream.len() {
            let b = stream[p];
            p += 1;
            if b == 0xFF {
                if p < stream.len() && stream[p] == 0x00 {
                    raw_scan.push(0xFF);
                    p += 1;
                } else {
                    break;
                }
            } else {
                raw_scan.push(b);
            }
        }

        let mut bp = 0usize;
        let mut bbuf = 0u64;
        let mut bcnt = 0u32;
        let read_bit = |bp: &mut usize, bbuf: &mut u64, bcnt: &mut u32| -> u32 {
            if *bcnt == 0 {
                *bbuf = u64::from(raw_scan[*bp]);
                *bp += 1;
                *bcnt = 8;
            }
            *bcnt -= 1;
            ((*bbuf >> *bcnt) & 1) as u32
        };

        let width = jpeg_w * 2;
        let mut out = vec![0u16; width * jpeg_h];
        let init_pred = 1i32 << (precision - 1);

        for y in 0..jpeg_h {
            for j in 0..jpeg_w {
                for c in 0..2 {
                    let mut cur_code = 0u32;
                    let mut ssss = None;
                    for len in 1..=16u32 {
                        cur_code = (cur_code << 1) | read_bit(&mut bp, &mut bbuf, &mut bcnt);
                        if let Some(&(_, _, sym)) = code_map.iter().find(|&&(l, cd, _)| l == len && cd == cur_code) {
                            ssss = Some(sym);
                            break;
                        }
                    }
                    let s = ssss.expect("valid huffman symbol");
                    let diff = if s == 0 {
                        0i32
                    } else if s == 16 {
                        -32768i32
                    } else {
                        let mut v = 0i32;
                        for _ in 0..s {
                            v = (v << 1) | (read_bit(&mut bp, &mut bbuf, &mut bcnt) as i32);
                        }
                        if v < (1 << (s - 1)) {
                            v - ((1 << s) - 1)
                        } else {
                            v
                        }
                    };
                    let pred = if j == 0 {
                        if y == 0 { init_pred } else { i32::from(out[(y - 1) * width + c]) }
                    } else {
                        i32::from(out[y * width + (j - 1) * 2 + c])
                    };
                    out[y * width + j * 2 + c] = ((pred + diff) & 0xFFFF) as u16;
                }
            }
        }
        Ok((width, jpeg_h, out))
    }

    #[test]
    fn roundtrip_natural_constant_and_white_noise() {
        let (w, h) = (96, 64);
        let mut cases: Vec<(&str, Vec<u16>)> = Vec::new();
        cases.push(("constant_ob256", vec![256u16; w * h]));
        cases.push((
            "gradient_and_checker",
            (0..w * h)
                .map(|i| {
                    let y = i / w;
                    let x = i % w;
                    let base = 256 + ((x * 29 + y * 17) % 3400);
                    let edge = if (x / 8 + y / 8) % 2 == 0 { 400 } else { 0 };
                    ((base + edge) & 0x0FFF) as u16
                })
                .collect(),
        ));
        // Deterministic LCG white noise covering full 0..=4095 range (including ±4095 jumps)
        let mut state = 0x1234_5678_9ABC_DEF0u64;
        cases.push((
            "white_noise_12bit",
            (0..w * h)
                .map(|_| {
                    state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                    ((state >> 32) & 0x0FFF) as u16
                })
                .collect(),
        ));
        cases.push((
            "extreme_0_4095_alternating",
            (0..w * h).map(|i| if (i / 2) % 2 == 0 { 0 } else { 4095 }).collect(),
        ));

        let mut encoded = Vec::new();
        for (name, pixels) in cases {
            let le16: Vec<u8> = pixels.iter().flat_map(|v| v.to_le_bytes()).collect();
            encode_bayer_le16_to_sof3(&le16, w, h, 12, &mut encoded).expect(name);
            let (dw, dh, dec) = decode_sof3_for_test(&encoded).expect(name);
            assert_eq!((dw, dh), (w, h), "{name}");
            assert_eq!(dec, pixels, "bit-exact mismatch on {name}");
        }
    }

    #[test]
    fn canonical_huffman_length_limit_adjust_bits() {
        // Fibonacci-like skewed frequencies force raw tree depth = 17 > 16!
        let mut freqs = [0u64; 17];
        let mut a = 1u64;
        let mut b = 1u64;
        for f in &mut freqs {
            *f = a;
            let next = a + b;
            a = b;
            b = next;
        }
        let (bits, huffval, lut) = build_canonical_huffman(&freqs);
        assert_eq!(huffval.len(), 17);
        assert_eq!(bits.iter().map(|&x| x as usize).sum::<usize>(), 17);
        for &(code, len) in &lut {
            assert!((1..=16).contains(&len));
            assert_ne!(code, (1u32 << len) - 1, "all-1s codeword must be reserved");
        }
    }
}
