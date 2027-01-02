//! Zero-dependency native CLI for GFX100 II Project RAW-A (`FRAW v1` & direct `RA5F` streams).
//!
//! Subcommands:
//!   - `inspect <clip.frw...>`            (auto-detects `FRAW v1` or raw `RA5F` `G5/S5/R5xxxx.FRW`)
//!   - `verify <clip.frw...>`             (strict integrity check for `FRAW v1` or raw `RA5F`)
//!   - `recover <broken.frw> -o <clean.frw>`
//!   - `preview <clip.frw> --frame <N> -o <out.ppm> [--wb-info MODE] [--start-frame N]`
//!   - `export-cdng <clip.frw...> -o <out_dir> [--compression raw16|raw12|sof3] [--pdaf-repair auto|force|off]`
//!       `[--crop-active] [--baseline-ev F] [--threads N]`
//!   - `direct-export <ra5f.frw> -o|--out <out_dir> [--compression raw16|raw12|sof3] [--pdaf-repair auto|force|off]`
//!       `[--meta O5xxxx.BIN] [--no-auto-meta] [--mov DSCFxxxx.MOV] [--audio-offset-frames N]`
//!       `[--wb camera|daylight|d65|tungsten|auto|R,G,B] [--baseline-ev F] [--crop-active]`
//!       `[--nr off|standard|strong]` (RA5F only, default off)
//!       `[--start-frame N] [--max-frames N] [--prefix NAME] [--threads N]`

mod ljpeg_sof3;
mod nr;

use std::env;
use std::fs::{self, File};
use std::io::{BufWriter, Read, Seek, SeekFrom, Write};
#[cfg(unix)]
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Instant;

const FRAW_MAGIC: &[u8; 8] = b"FRAW\x00\x00\x01\x00";
const FRMH_MAGIC: &[u8; 4] = b"FRMH";
const FRME_MAGIC: &[u8; 4] = b"FRME";
const AUDI_MAGIC: &[u8; 4] = b"AUDI";
const RA5F_MAGIC: u32 = 0x4635_4152; // "RA5F"
const RA5A_MAGIC: u32 = 0x4135_4152; // "RA5A"
const RM6E_MAGIC: u32 = 0x4536_4D52; // "RM6E" (RAW-A v1.0 64-byte per-frame live metadata)
const RA5A_META_BYTES: usize = 1792;
const BLOCK_ALIGN: usize = 4096;

const PACKING_XP5_RAW12_LE: u16 = 1;
const PACKING_MIPI_RAW12: u16 = 2;
const PACKING_RAW14_LE16: u16 = 3;
const PACKING_RAW16_LE16: u16 = 4;

// Authentic FUJIFILM GFX100 II Dual-Illuminant DNG 1.4+ Color Matrices
// Official Adobe Standard DCP for Fujifilm GFX 100 II, cross-verified against real
// GFX100 II DSCF1616.RAF (SubIFD 0xF00C), Stage 4B B40000.BIN, and Stage 5C G50000.FRW vs DSCF1632.MOV.
const GFX100II_CM1_STDA_RATIONAL: [(i32, i32); 9] = [
    (15656, 10000), (-10088, 10000), (1263, 10000),
    (-2871, 10000), (10498, 10000), (2752, 10000),
    (65, 10000), (436, 10000), (6714, 10000),
];
const GFX100II_CM2_D65_RATIONAL: [(i32, i32); 9] = [
    (12806, 10000), (-5779, 10000), (-1110, 10000),
    (-3546, 10000), (11507, 10000), (2318, 10000),
    (-177, 10000), (996, 10000), (5715, 10000),
];
const GFX100II_FM1_STDA_RATIONAL: [(i32, i32); 9] = [
    (3869, 10000), (4655, 10000), (1119, 10000),
    (1393, 10000), (8246, 10000), (361, 10000),
    (382, 10000), (11, 10000), (7858, 10000),
];
const GFX100II_FM2_D65_RATIONAL: [(i32, i32); 9] = [
    (4091, 10000), (3985, 10000), (1567, 10000),
    (2202, 10000), (7327, 10000), (471, 10000),
    (999, 10000), (37, 10000), (7215, 10000),
];
const GFX100II_STDA_CM1_Q16: [i32; 9] = [
    102603, -66113, 8277, -18815, 68800, 18036, 426, 2857, 44001,
];
const GFX100II_D65_CM2_Q16: [i32; 9] = [
    83925, -37873, -7274, -23239, 75412, 15191, -1160, 6527, 37454,
];

// Factory GFX100 II WB AsShotNeutral presets (Q16)
const GFX100II_WB_DAYLIGHT_Q16: [u32; 3] = [33432, 65536, 36720]; // RAF 0xF00C ~5500K (302/592, 1, 302/539)
const GFX100II_WB_D65_Q16: [u32; 3] = [31870, 65536, 43343];      // CM2 @ D65 (0.4863, 1, 0.6614)
const GFX100II_WB_TUNGSTEN_Q16: [u32; 3] = [57038, 65536, 21489]; // RAF 0xF00C 2856K (302/347, 1, 302/921)

const fn build_crc32_table() -> [u32; 256] {
    let mut t = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut c = i as u32;
        let mut k = 0;
        while k < 8 {
            if (c & 1) != 0 {
                c = (c >> 1) ^ 0xEDB8_8320;
            } else {
                c >>= 1;
            }
            k += 1;
        }
        t[i] = c;
        i += 1;
    }
    t
}

const CRC32_TABLE: [u32; 256] = build_crc32_table();

fn align_up(n: usize, a: usize) -> usize {
    (n + a - 1) & !(a - 1)
}

fn crc32(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &b in data {
        let idx = ((crc ^ u32::from(b)) & 0xFF) as usize;
        crc = (crc >> 8) ^ CRC32_TABLE[idx];
    }
    !crc
}

fn r_u16(b: &[u8], off: usize) -> u16 {
    u16::from_le_bytes([b[off], b[off + 1]])
}
fn r_u32(b: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}
fn r_i32(b: &[u8], off: usize) -> i32 {
    i32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}
fn r_u64(b: &[u8], off: usize) -> u64 {
    u64::from_le_bytes(b[off..off + 8].try_into().unwrap())
}
fn r_be_u16(b: &[u8], off: usize) -> u16 {
    u16::from_be_bytes([b[off], b[off + 1]])
}
fn r_be_u32(b: &[u8], off: usize) -> u32 {
    u32::from_be_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}
fn r_be_u64(b: &[u8], off: usize) -> u64 {
    u64::from_be_bytes(b[off..off + 8].try_into().unwrap())
}
fn r_be_f64(b: &[u8], off: usize) -> f64 {
    f64::from_be_bytes(b[off..off + 8].try_into().unwrap())
}

#[cfg(unix)]
fn read_exact_at(file: &File, mut buf: &mut [u8], mut offset: u64) -> Result<(), String> {
    while !buf.is_empty() {
        let n = file
            .read_at(buf, offset)
            .map_err(|e| format!("read_at {offset:#x}: {e}"))?;
        if n == 0 {
            return Err(format!("unexpected EOF at {offset:#x}"));
        }
        buf = &mut buf[n..];
        offset += n as u64;
    }
    Ok(())
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c => out.push(c),
        }
    }
    out
}

fn sample_anchors(payload: &[u8]) -> (u64, u64, u64) {
    let n = payload.len();
    if n < 8 {
        return (0, 0, 0);
    }
    let mid = (n / 2) & !7;
    let end = (n - 8) & !7;
    (r_u64(payload, 0), r_u64(payload, mid), r_u64(payload, end))
}

#[derive(Clone, Debug)]
#[allow(dead_code)]
struct FileHeader {
    raw: [u8; BLOCK_ALIGN],
    session_uuid: [u8; 16],
    segment_index: u32,
    camera_fw_id: u32,
    source_tap: u32,
    fw_format_word: u32,
    dma_width: u32,
    dma_height: u32,
    dma_stride: u32,
    frame_payload_bytes: u32,
    active_rect: [u32; 4],
    default_crop_rect: [u32; 4],
    ob_rect: [u32; 4],
    container_bits: u16,
    valid_bits: u16,
    packing_enum: u16,
    cfa_enum: u16,
    fps_num: u32,
    fps_den: u32,
    color_matrix1_q16: [i32; 9],
    color_matrix2_q16: [i32; 9],
}

impl FileHeader {
    fn parse(buf: &[u8]) -> Result<Self, String> {
        if buf.len() < BLOCK_ALIGN {
            return Err("file smaller than 4096-byte header".into());
        }
        if &buf[0..8] != FRAW_MAGIC {
            return Err("invalid FRAW magic".into());
        }
        let stored = r_u32(buf, BLOCK_ALIGN - 4);
        let calc = crc32(&buf[..BLOCK_ALIGN - 4]);
        if stored != calc {
            return Err(format!("file header CRC32 mismatch: {stored:#x} != {calc:#x}"));
        }
        let mut raw = [0u8; BLOCK_ALIGN];
        raw.copy_from_slice(&buf[..BLOCK_ALIGN]);
        let mut uuid = [0u8; 16];
        uuid.copy_from_slice(&buf[0x10..0x20]);
        let mut cm1 = [0i32; 9];
        let mut cm2 = [0i32; 9];
        for i in 0..9 {
            cm1[i] = r_i32(buf, 0x9C + i * 4);
            cm2[i] = r_i32(buf, 0xC0 + i * 4);
        }
        Ok(Self {
            raw,
            session_uuid: uuid,
            segment_index: r_u32(buf, 0x20),
            camera_fw_id: r_u32(buf, 0x24),
            source_tap: r_u32(buf, 0x28),
            fw_format_word: r_u32(buf, 0x2C),
            dma_width: r_u32(buf, 0x30),
            dma_height: r_u32(buf, 0x34),
            dma_stride: r_u32(buf, 0x38),
            frame_payload_bytes: r_u32(buf, 0x3C),
            active_rect: [r_u32(buf, 0x40), r_u32(buf, 0x44), r_u32(buf, 0x48), r_u32(buf, 0x4C)],
            default_crop_rect: [r_u32(buf, 0x50), r_u32(buf, 0x54), r_u32(buf, 0x58), r_u32(buf, 0x5C)],
            ob_rect: [r_u32(buf, 0x60), r_u32(buf, 0x64), r_u32(buf, 0x68), r_u32(buf, 0x6C)],
            container_bits: r_u16(buf, 0x70),
            valid_bits: r_u16(buf, 0x72),
            packing_enum: r_u16(buf, 0x74),
            cfa_enum: r_u16(buf, 0x76),
            fps_num: r_u32(buf, 0x78),
            fps_den: r_u32(buf, 0x7C),
            color_matrix1_q16: cm1,
            color_matrix2_q16: cm2,
        })
    }

    fn for_ra5f(ft: &Ra5fFooter, fps_num: u32, fps_den: u32) -> Self {
        let w = u32::from(ft.width_px);
        let h = u32::from(ft.height_rows);
        let (active_rect, default_crop_rect, ob_rect) = if (w >= 8000 && h >= 4440) || (w, h) == (7888, 4440) {
            ([48, 92, 7792, 4348], [104, 106, 7680, 4320], [0, 0, w, 92])
        } else if w >= 3920 && h >= 2900 {
            ([16, 18, 3888, 2880], [24, 0, 3840, 2880], [0, 0, w, 18])
        } else if w >= 3920 && h >= 2214 {
            ([16, 26, 3888, 2172], [24, 6, 3840, 2160], [0, 0, w, 26])
        } else {
            ([0, 0, w, h], [0, 0, w, h], [0, 0, w, 0])
        };
        let mut uuid = *b"GFX100II_RAW5C_0";
        uuid[15] = b'0' + (ft.clip_index % 10) as u8;
        Self {
            raw: [0u8; BLOCK_ALIGN],
            session_uuid: uuid,
            segment_index: ft.clip_index,
            camera_fw_id: 0x0250,
            source_tap: 1,
            fw_format_word: ft.ccd_id,
            dma_width: w,
            dma_height: h,
            dma_stride: ft.stride_bytes,
            frame_payload_bytes: ft.copy_len,
            active_rect,
            default_crop_rect,
            ob_rect,
            container_bits: 12,
            valid_bits: 12,
            packing_enum: PACKING_XP5_RAW12_LE,
            cfa_enum: 0, // RGGB
            fps_num,
            fps_den,
            color_matrix1_q16: GFX100II_STDA_CM1_Q16,
            color_matrix2_q16: GFX100II_D65_CM2_Q16,
        }
    }
}

#[derive(Clone, Debug)]
struct FrameHeader {
    flags: u32,
    frame_seq: u64,
    capture_tick_us: u64,
    dropped_since_prev: u32,
    payload_bytes: u32,
    payload_padded_bytes: u32,
    commit_block_bytes: u32,
    frame_tag: u64,
    black_rggb: [u16; 4],
    white_level: u32,
    wb_gains_q16: [u32; 3],
    timecode_bcd: u32,
    pool_free_slots: u32,
}

impl FrameHeader {
    fn parse(buf: &[u8]) -> Result<Self, String> {
        if buf.len() < BLOCK_ALIGN || &buf[0..4] != FRMH_MAGIC {
            return Err("invalid FRMH magic".into());
        }
        let stored = r_u32(buf, BLOCK_ALIGN - 4);
        let calc = crc32(&buf[..BLOCK_ALIGN - 4]);
        if stored != calc {
            return Err(format!("FRMH CRC32 mismatch: {stored:#x} != {calc:#x}"));
        }
        Ok(Self {
            flags: r_u32(buf, 0x04),
            frame_seq: r_u64(buf, 0x08),
            capture_tick_us: r_u64(buf, 0x10),
            dropped_since_prev: r_u32(buf, 0x18),
            payload_bytes: r_u32(buf, 0x1C),
            payload_padded_bytes: r_u32(buf, 0x20),
            commit_block_bytes: r_u32(buf, 0x24),
            frame_tag: r_u64(buf, 0x28),
            black_rggb: [r_u16(buf, 0x30), r_u16(buf, 0x32), r_u16(buf, 0x34), r_u16(buf, 0x36)],
            white_level: r_u32(buf, 0x38),
            wb_gains_q16: [r_u32(buf, 0x48), r_u32(buf, 0x4C), r_u32(buf, 0x50)],
            timecode_bcd: r_u32(buf, 0x54),
            pool_free_slots: r_u32(buf, 0x6C),
        })
    }

    fn from_ra5f(ft: &Ra5fFooter, wb_q16: [u32; 3], tc_bcd: u32) -> Self {
        Self {
            flags: ((ft.src_lead & 0xFF) << 16) | 2,
            frame_seq: u64::from(ft.frame_seq),
            capture_tick_us: u64::from(ft.tick10) * 10_000,
            dropped_since_prev: 0,
            payload_bytes: ft.copy_len,
            payload_padded_bytes: align_up(ft.copy_len as usize, BLOCK_ALIGN) as u32,
            commit_block_bytes: BLOCK_ALIGN as u32,
            frame_tag: u64::from(ft.frame_seq),
            black_rggb: [256, 256, 256, 256],
            white_level: 4095,
            wb_gains_q16: wb_q16,
            timecode_bcd: tc_bcd,
            pool_free_slots: 64u32.saturating_sub(u32::from(ft.ring_depth)),
        }
    }
}

#[derive(Clone, Debug)]
#[allow(dead_code)]
struct Ra5fFooter {
    crc_ok: bool,
    frame_seq: u32,
    tick10: u32,
    src_lead: u32,
    dma_src_phys_addr: u64,
    frame_bytes: u32,
    copy_len: u32,
    width_px: u16,
    height_rows: u16,
    stride_bytes: u32,
    ccd_id: u32,
    recmr_slot_idx: u16,
    ring_depth: u16,
    dropped_total: u32,
    clip_index: u32,
    dmac_ms: u32,
}

impl Ra5fFooter {
    fn parse(buf: &[u8]) -> Option<Self> {
        if buf.len() < 64 {
            return None;
        }
        if r_u32(buf, 0) != RA5F_MAGIC {
            return None;
        }
        let stored_crc = r_u32(buf, 60);
        let calc_crc = crc32(&buf[..60]);
        Some(Self {
            crc_ok: stored_crc == calc_crc,
            frame_seq: r_u32(buf, 0x04),
            tick10: r_u32(buf, 0x08),
            src_lead: r_u32(buf, 0x0C),
            dma_src_phys_addr: r_u64(buf, 0x10),
            frame_bytes: r_u32(buf, 0x18),
            copy_len: r_u32(buf, 0x1C),
            width_px: r_u16(buf, 0x20),
            height_rows: r_u16(buf, 0x22),
            stride_bytes: r_u32(buf, 0x24),
            ccd_id: r_u32(buf, 0x28),
            recmr_slot_idx: r_u16(buf, 0x2C),
            ring_depth: r_u16(buf, 0x2E),
            dropped_total: r_u32(buf, 0x30),
            clip_index: r_u32(buf, 0x34),
            dmac_ms: r_u32(buf, 0x38),
        })
    }
}

#[derive(Clone, Debug)]
#[allow(dead_code)]
struct Ra5aMetaInfo {
    frame_rec_bytes: usize,
    rec_start_tick10: u32,
    clip_index: u32,
    ccd_id: u32,
    recmr_profile: u32,
}

fn parse_ra5a_meta_file(path: &Path) -> Result<Ra5aMetaInfo, String> {
    let raw = fs::read(path).map_err(|e| format!("read meta {}: {e}", path.display()))?;
    if raw.len() != RA5A_META_BYTES {
        return Err(format!("meta {}: expected {RA5A_META_BYTES} B, got {}", path.display(), raw.len()));
    }
    if r_u32(&raw, 0) != RA5A_MAGIC {
        return Err(format!("meta {}: bad RA5A magic", path.display()));
    }
    let stored_crc = r_u32(&raw, RA5A_META_BYTES - 4);
    let mut check_buf = raw.clone();
    check_buf[RA5A_META_BYTES - 4..].fill(0);
    if stored_crc != crc32(&check_buf) {
        return Err(format!("meta {}: CRC32 mismatch", path.display()));
    }
    Ok(Ra5aMetaInfo {
        frame_rec_bytes: r_u32(&raw, 0x40 + 9 * 4) as usize,
        rec_start_tick10: r_u32(&raw, 0x118 + 19 * 4),
        clip_index: r_u32(&raw, 0x0C),
        ccd_id: r_u32(&raw, 0x28),
        recmr_profile: r_u32(&raw, 0x2C),
    })
}

fn auto_discover_meta(ra5f_path: &Path) -> Option<PathBuf> {
    let stem = ra5f_path.file_stem()?.to_str()?;
    let upper = stem.to_ascii_uppercase();
    let meta_prefix = if upper.starts_with("G5") {
        "O5"
    } else if upper.starts_with("S5") {
        "N5"
    } else if upper.starts_with("R5") {
        "M5"
    } else {
        return None;
    };
    let rest = &upper[2..];
    if rest.is_empty() || !rest.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let meta_name = format!("{meta_prefix}{rest}.BIN");
    let parent = ra5f_path.parent()?;
    for cand in [
        parent.join("DCIM").join("101_FUJI").join(&meta_name),
        parent.join(&meta_name),
    ] {
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

fn is_fraw_v1_file(path: &Path) -> Result<bool, String> {
    let mut f = File::open(path).map_err(|e| format!("open {}: {e}", path.display()))?;
    let mut magic = [0u8; 8];
    let n = f.read(&mut magic).map_err(|e| format!("read {}: {e}", path.display()))?;
    Ok(n == 8 && &magic == FRAW_MAGIC)
}

#[derive(Clone, Debug)]
#[allow(dead_code)]
struct Rm6eExt {
    ext_version: u16,
    meta_flags: u16,
    wb_g: u16,
    wb_r: u16,
    wb_b: u16,
    aperture_f100: u16,
    iso: u32,
    shutter_tv_x100: i32,
    iso_sv_x100: u16,
    focal_raw: u16,
    fps_idx: u32,
    fw_ver_num: u32,
    rec_start_tick10: u32,
    stop_reason: u32,
}

impl Rm6eExt {
    fn parse(buf: &[u8]) -> Option<Self> {
        if buf.len() < 64 || r_u32(buf, 0) != RM6E_MAGIC {
            return None;
        }
        let stored_crc = r_u32(buf, 60);
        if stored_crc != crc32(&buf[..60]) {
            return None;
        }
        Some(Self {
            ext_version: r_u16(buf, 0x04),
            meta_flags: r_u16(buf, 0x06),
            wb_g: r_u16(buf, 0x08),
            wb_r: r_u16(buf, 0x0A),
            wb_b: r_u16(buf, 0x0C),
            aperture_f100: r_u16(buf, 0x0E),
            iso: r_u32(buf, 0x10),
            shutter_tv_x100: r_i32(buf, 0x14),
            iso_sv_x100: r_u16(buf, 0x18),
            focal_raw: r_u16(buf, 0x1A),
            fps_idx: r_u32(buf, 0x1C),
            fw_ver_num: r_u32(buf, 0x20),
            rec_start_tick10: r_u32(buf, 0x24),
            stop_reason: r_u32(buf, 0x28),
        })
    }

    fn wb_q16(&self) -> Option<[u32; 3]> {
        if (self.meta_flags & 1) == 0 {
            return None;
        }
        if self.wb_g < 32 || self.wb_r < 32 || self.wb_b < 32
            || self.wb_g >= 16384 || self.wb_r >= 16384 || self.wb_b >= 16384
        {
            return None;
        }
        let rn = f64::from(self.wb_g) / f64::from(self.wb_r);
        let bn = f64::from(self.wb_g) / f64::from(self.wb_b);
        if !(0.20..=1.60).contains(&rn) || !(0.20..=1.60).contains(&bn) {
            return None;
        }
        Some([(rn * 65536.0).round() as u32, 65536, (bn * 65536.0).round() as u32])
    }

    fn fps_rational(&self) -> Option<(u32, u32)> {
        if (self.meta_flags & 1) == 0 {
            return None;
        }
        match self.fps_idx {
            0 => Some((20000, 1000)),
            1 => Some((24000, 1001)),
            2 => Some((24000, 1000)),
            3 => Some((25000, 1000)),
            4 => Some((30000, 1001)),
            5 => Some((50000, 1000)),
            6 => Some((60000, 1001)),
            _ => None,
        }
    }
}

fn detect_ra5f_rec_bytes(file: &File, file_size: u64, meta_rec_bytes: usize) -> Result<usize, String> {
    probe_ra5f_rec_bytes(file, file_size, meta_rec_bytes, false)
}

fn probe_ra5f_rec_bytes(
    file: &File,
    file_size: u64,
    meta_rec_bytes: usize,
    allow_later: bool,
) -> Result<usize, String> {
    if file_size < 128 {
        return Err(format!("RA5F file too small: {file_size} B"));
    }
    let mut b64 = [0u8; 64];
    let candidates = [
        meta_rec_bytes,
        17_636_160usize,
        17_636_096usize,
        13_390_016usize,
        13_390_464usize,
        13_390_400usize,
    ];
    for cand in candidates {
        if cand > 64 && file_size >= cand as u64 {
            if read_exact_at(file, &mut b64, (cand - 64) as u64).is_ok() {
                if let Some(ft) = Ra5fFooter::parse(&b64) {
                    let clen = ft.copy_len as usize;
                    if ft.crc_ok && (clen + 64 == cand || clen + 128 == cand) {
                        return Ok(cand);
                    }
                }
            }
        }
    }
    // A CCD 303 frame can exceed 55 MB. Search bounded blocks and include
    // the next 60 bytes so an aligned footer spanning a block is visible.
    const BLOCK: usize = 1024 * 1024;
    // Recovery can look beyond a damaged first footer without buffering whole frames.
    const MAX_RECORD: usize = 64 * BLOCK;
    let limit = if allow_later { 2 * MAX_RECORD } else { MAX_RECORD };
    let end = file_size.min(limit as u64) as usize;
    // An apparent later footer embedded in the payload must never take precedence
    // over a valid first footer. Finish the original search before using it.
    let mut fallback = None;
    let mut conflicting = false;
    let mut blob = vec![0u8; end.min(BLOCK + 60)];
    for start in (0..end).step_by(BLOCK) {
        let len = blob.len().min(end - start);
        if len < 64 {
            break;
        }
        read_exact_at(file, &mut blob[..len], start as u64)?;
        for i in (0..=len - 64).step_by(4) {
            if &blob[i..i + 4] != b"RA5F" {
                continue;
            }
            let Some(ft) = Ra5fFooter::parse(&blob[i..i + 64]) else { continue };
            let clen = ft.copy_len as usize;
            if !ft.crc_ok || clen == 0 || clen > MAX_RECORD - 64 {
                continue;
            }
            let end_off = start + i + 64;
            let plain = clen + 64;
            let extended = clen + 128;
            if end_off == plain || (end_off == extended && extended <= MAX_RECORD) {
                return Ok(end_off);
            }
            if !allow_later {
                continue;
            }
            // A later footer must end on a record boundary measured from byte zero.
            // copy_len excludes the footer and the optional RM6E extension.
            let candidate = match (end_off % plain == 0, extended <= MAX_RECORD && end_off % extended == 0) {
                (true, false) => plain,
                (false, true) => extended,
                (true, true) => {
                    // Short records can fit both strides. Require a valid RM6E to disambiguate.
                    let mut ext = [0u8; 64];
                    read_exact_at(file, &mut ext, (end_off - 128) as u64)?;
                    if Rm6eExt::parse(&ext).is_none() {
                        continue;
                    }
                    extended
                }
                _ => continue,
            };
            if let Some(previous) = fallback {
                conflicting |= previous != candidate;
            }
            fallback = Some(candidate);
        }
    }
    if conflicting {
        return Err("inconsistent RA5F record sizes during recovery".into());
    }
    fallback.ok_or_else(|| "could not locate valid RA5F commit footer".into())
}

#[allow(dead_code)]
struct Ra5fIndex {
    rec_bytes: usize,
    total_slots: usize,
    trailing_bytes: u64,
    frames: Vec<(usize, Ra5fFooter, Option<Rm6eExt>)>,
    rm6e_frames: usize,
    crc_bad: usize,
    seq_gaps: u64,
    peak_ring_depth: u16,
    max_dmac_ms: u32,
    avg_dmac_ms: f64,
}

fn scan_ra5f_index(file: &File, file_size: u64, rec_bytes: usize) -> Result<Ra5fIndex, String> {
    let total_slots = (file_size / rec_bytes as u64) as usize;
    let trailing_bytes = file_size % rec_bytes as u64;
    let mut frames = Vec::with_capacity(total_slots);
    let mut rm6e_frames = 0usize;
    let mut crc_bad = 0usize;
    let mut seq_gaps = 0u64;
    let mut prev_seq = 0u32;
    let mut peak_ring_depth = 0u16;
    let mut max_dmac_ms = 0u32;
    let mut dmac_sum = 0u64;
    let mut b128 = [0u8; 128];

    for slot in 0..total_slots {
        let end_off = ((slot + 1) as u64) * (rec_bytes as u64);
        let tail_slice = if rec_bytes >= 128 {
            read_exact_at(file, &mut b128, end_off - 128)?;
            &b128[64..128]
        } else {
            read_exact_at(file, &mut b128[64..128], end_off - 64)?;
            &b128[64..128]
        };
        match Ra5fFooter::parse(tail_slice) {
            Some(ft) if ft.crc_ok => {
                if !frames.is_empty() && prev_seq.checked_add(1) != Some(ft.frame_seq) {
                    seq_gaps += u64::from(ft.frame_seq.saturating_sub(prev_seq.saturating_add(1)).max(1));
                }
                prev_seq = ft.frame_seq;
                peak_ring_depth = peak_ring_depth.max(ft.ring_depth);
                max_dmac_ms = max_dmac_ms.max(ft.dmac_ms);
                dmac_sum += u64::from(ft.dmac_ms);
                let ext = if ft.copy_len as usize + 128 == rec_bytes {
                    Rm6eExt::parse(&b128[0..64])
                } else {
                    None
                };
                if ext.is_some() {
                    rm6e_frames += 1;
                }
                frames.push((slot, ft, ext));
            }
            _ => {
                crc_bad += 1;
            }
        }
    }
    let avg_dmac_ms = if frames.is_empty() {
        0.0
    } else {
        dmac_sum as f64 / frames.len() as f64
    };
    Ok(Ra5fIndex {
        rec_bytes,
        total_slots,
        trailing_bytes,
        frames,
        rm6e_frames,
        crc_bad,
        seq_gaps,
        peak_ring_depth,
        max_dmac_ms,
        avg_dmac_ms,
    })
}

// ============================================================================
// Native QuickTime .MOV LPCM (24-bit/48kHz) + SMPTE tmcd Extractor & BWF WAV
// ============================================================================

#[allow(dead_code)]
struct MovAudioAndTimecode {
    sample_rate: u32,
    channels: u16,
    bits_per_sample: u16,
    bytes_per_sample_frame: usize,
    total_samples: usize,
    video_fps_num: u32,
    video_fps_den: u32,
    video_frame_count: u32,
    tmcd_start_frame: u32,
    tmcd_fps: u32,
    pcm_24le: Vec<u8>,
}

impl MovAudioAndTimecode {
    fn timecode_bcd_for_frame(&self, frame_offset: usize) -> u32 {
        let fps = self.tmcd_fps.max(1) as u64;
        let total = u64::from(self.tmcd_start_frame) + frame_offset as u64;
        let ff = (total % fps) as u32;
        let secs_tot = total / fps;
        let ss = (secs_tot % 60) as u32;
        let mins_tot = secs_tot / 60;
        let mm = (mins_tot % 60) as u32;
        let hh = ((mins_tot / 60) % 24) as u32;
        let bcd = |v: u32| ((v / 10) << 4) | (v % 10);
        (bcd(hh) << 24) | (bcd(mm) << 16) | (bcd(ss) << 8) | bcd(ff)
    }

    fn slice_pcm_for_range(
        &self,
        start_frame_idx: usize,
        frame_count: usize,
        start_sample_offset: usize,
        fps_num: u32,
        fps_den: u32,
    ) -> Vec<u8> {
        // Exact rational match with pcm_audio_mux.py::slice_pcm_for_frame concatenated over frame_count frames
        let mut out = Vec::new();
        let sr = f64::from(self.sample_rate);
        let fd = f64::from(fps_den);
        let fnm = f64::from(fps_num);
        let bps = self.bytes_per_sample_frame;
        for rel in 0..frame_count {
            let fi = start_frame_idx + rel;
            let s0 = start_sample_offset + ((fi as f64) * sr * fd / fnm).round() as usize;
            let s1 = start_sample_offset + (((fi + 1) as f64) * sr * fd / fnm).round() as usize;
            if s1 <= s0 {
                continue;
            }
            let b0 = s0 * bps;
            let b1 = s1 * bps;
            let need = b1 - b0;
            if b0 >= self.pcm_24le.len() {
                out.resize(out.len() + need, 0);
            } else {
                let avail_end = b1.min(self.pcm_24le.len());
                out.extend_from_slice(&self.pcm_24le[b0..avail_end]);
                if avail_end < b1 {
                    out.resize(out.len() + (b1 - avail_end), 0);
                }
            }
        }
        out
    }
}

fn qt_iter_atoms(f: &mut File, start: u64, end: u64) -> Result<Vec<([u8; 4], u64, u64)>, String> {
    let mut out = Vec::new();
    let mut pos = start;
    let mut hdr = [0u8; 16];
    while pos + 8 <= end {
        f.seek(SeekFrom::Start(pos)).map_err(|e| format!("mov seek: {e}"))?;
        let to_read = (end - pos).min(16) as usize;
        f.read_exact(&mut hdr[..to_read]).map_err(|e| format!("mov read: {e}"))?;
        let mut alen = u64::from(r_be_u32(&hdr, 0));
        let atype: [u8; 4] = hdr[4..8].try_into().unwrap();
        let mut hsz = 8u64;
        if alen == 1 {
            if to_read < 16 {
                break;
            }
            alen = r_be_u64(&hdr, 8);
            hsz = 16;
        } else if alen == 0 {
            alen = end - pos;
        }
        if alen < hsz || pos + alen > end {
            break;
        }
        out.push((atype, pos + hsz, pos + alen));
        pos += alen;
    }
    Ok(out)
}

fn qt_find_child(f: &mut File, start: u64, end: u64, target: &[u8; 4]) -> Result<Option<(u64, u64)>, String> {
    for (atype, c0, c1) in qt_iter_atoms(f, start, end)? {
        if &atype == target {
            return Ok(Some((c0, c1)));
        }
    }
    Ok(None)
}

fn qt_parse_stsc_and_chunks(f: &mut File, stbl0: u64, stbl1: u64) -> Result<(Vec<(u32, u32)>, Vec<u64>), String> {
    let stsc = qt_find_child(f, stbl0, stbl1, b"stsc")?.ok_or("MOV missing stsc")?;
    f.seek(SeekFrom::Start(stsc.0 + 4)).map_err(|e| format!("{e}"))?;
    let mut b4 = [0u8; 4];
    f.read_exact(&mut b4).map_err(|e| format!("{e}"))?;
    let stsc_cnt = r_be_u32(&b4, 0) as usize;
    let mut raw_stsc = vec![0u8; stsc_cnt * 12];
    f.read_exact(&mut raw_stsc).map_err(|e| format!("{e}"))?;
    let mut stsc_entries = Vec::with_capacity(stsc_cnt);
    for i in 0..stsc_cnt {
        stsc_entries.push((r_be_u32(&raw_stsc, i * 12), r_be_u32(&raw_stsc, i * 12 + 4)));
    }

    let offsets = if let Some(co64) = qt_find_child(f, stbl0, stbl1, b"co64")? {
        f.seek(SeekFrom::Start(co64.0 + 4)).map_err(|e| format!("{e}"))?;
        f.read_exact(&mut b4).map_err(|e| format!("{e}"))?;
        let cnt = r_be_u32(&b4, 0) as usize;
        let mut raw = vec![0u8; cnt * 8];
        f.read_exact(&mut raw).map_err(|e| format!("{e}"))?;
        (0..cnt).map(|i| r_be_u64(&raw, i * 8)).collect()
    } else if let Some(stco) = qt_find_child(f, stbl0, stbl1, b"stco")? {
        f.seek(SeekFrom::Start(stco.0 + 4)).map_err(|e| format!("{e}"))?;
        f.read_exact(&mut b4).map_err(|e| format!("{e}"))?;
        let cnt = r_be_u32(&b4, 0) as usize;
        let mut raw = vec![0u8; cnt * 4];
        f.read_exact(&mut raw).map_err(|e| format!("{e}"))?;
        (0..cnt).map(|i| u64::from(r_be_u32(&raw, i * 4))).collect()
    } else {
        return Err("MOV missing stco/co64".into());
    };
    Ok((stsc_entries, offsets))
}

fn extract_mov_lpcm_and_tmcd(mov_path: &Path) -> Result<MovAudioAndTimecode, String> {
    let fsize = fs::metadata(mov_path)
        .map_err(|e| format!("stat {}: {e}", mov_path.display()))?
        .len();
    let mut f = File::open(mov_path).map_err(|e| format!("open {}: {e}", mov_path.display()))?;
    let moov = qt_find_child(&mut f, 0, fsize, b"moov")?
        .ok_or_else(|| format!("{}: missing moov atom", mov_path.display()))?;

    let mut vid_fps_num = 24000u32;
    let mut vid_fps_den = 1000u32;
    let mut vid_frames = 0u32;
    let mut sr = 48000u32;
    let mut ch = 2u16;
    let mut bpc = 24u16;
    let mut bpp = 6usize;
    let mut pcm_bytes = Vec::new();
    let mut tmcd_start = 0u32;
    let mut tmcd_fps = 24u32;

    for (atype, t0, t1) in qt_iter_atoms(&mut f, moov.0, moov.1)? {
        if &atype != b"trak" {
            continue;
        }
        let Some(mdia) = qt_find_child(&mut f, t0, t1, b"mdia")? else { continue };
        let Some(hdlr) = qt_find_child(&mut f, mdia.0, mdia.1, b"hdlr")? else { continue };
        let Some(mdhd) = qt_find_child(&mut f, mdia.0, mdia.1, b"mdhd")? else { continue };
        let Some(minf) = qt_find_child(&mut f, mdia.0, mdia.1, b"minf")? else { continue };
        let Some(stbl) = qt_find_child(&mut f, minf.0, minf.1, b"stbl")? else { continue };

        let mut subtype = [0u8; 4];
        f.seek(SeekFrom::Start(hdlr.0 + 8)).map_err(|e| format!("{e}"))?;
        f.read_exact(&mut subtype).map_err(|e| format!("{e}"))?;

        let mut mdhd_raw = [0u8; 32];
        let mdhd_len = (mdhd.1 - mdhd.0).min(32) as usize;
        f.seek(SeekFrom::Start(mdhd.0)).map_err(|e| format!("{e}"))?;
        f.read_exact(&mut mdhd_raw[..mdhd_len]).map_err(|e| format!("{e}"))?;
        let md_ts = if mdhd_raw[0] == 0 {
            r_be_u32(&mdhd_raw, 12)
        } else {
            r_be_u32(&mdhd_raw, 20)
        };

        if &subtype == b"vide" {
            if let Some(stsz) = qt_find_child(&mut f, stbl.0, stbl.1, b"stsz")? {
                let mut b4 = [0u8; 4];
                f.seek(SeekFrom::Start(stsz.0 + 8)).map_err(|e| format!("{e}"))?;
                f.read_exact(&mut b4).map_err(|e| format!("{e}"))?;
                vid_frames = r_be_u32(&b4, 0);
            }
            if let Some(stts) = qt_find_child(&mut f, stbl.0, stbl.1, b"stts")? {
                let mut b12 = [0u8; 12];
                f.seek(SeekFrom::Start(stts.0 + 4)).map_err(|e| format!("{e}"))?;
                f.read_exact(&mut b12).map_err(|e| format!("{e}"))?;
                let cnt = r_be_u32(&b12, 0);
                let sdelta = r_be_u32(&b12, 8);
                if cnt >= 1 && sdelta > 0 && md_ts > 0 {
                    vid_fps_num = md_ts;
                    vid_fps_den = sdelta;
                }
            }
        } else if &subtype == b"soun" {
            let Some(stsd) = qt_find_child(&mut f, stbl.0, stbl.1, b"stsd")? else { continue };
            let Some(stsz) = qt_find_child(&mut f, stbl.0, stbl.1, b"stsz")? else { continue };
            let mut b8 = [0u8; 8];
            f.seek(SeekFrom::Start(stsd.0 + 8)).map_err(|e| format!("{e}"))?;
            f.read_exact(&mut b8).map_err(|e| format!("{e}"))?;
            let e_len = r_be_u32(&b8, 0) as usize;
            let e_fmt: [u8; 4] = b8[4..8].try_into().unwrap();
            let mut entry = vec![0u8; e_len];
            f.seek(SeekFrom::Start(stsd.0 + 8)).map_err(|e| format!("{e}"))?;
            f.read_exact(&mut entry).map_err(|e| format!("{e}"))?;

            let is_be: bool;
            if &e_fmt == b"lpcm" && entry.len() >= 72 {
                sr = r_be_f64(&entry, 40).round() as u32;
                ch = r_be_u32(&entry, 48) as u16;
                bpc = r_be_u32(&entry, 56) as u16;
                let s_flags = r_be_u32(&entry, 60);
                bpp = r_be_u32(&entry, 64) as usize;
                is_be = ((s_flags >> 1) & 1) != 0;
            } else if &e_fmt == b"in24" || &e_fmt == b"sowt" || &e_fmt == b"twos" {
                sr = md_ts;
                let c_raw = r_be_u16(&entry, 24);
                ch = if c_raw == 0 { 2 } else { c_raw };
                bpc = if &e_fmt == b"in24" {
                    24
                } else {
                    let b_raw = r_be_u16(&entry, 26);
                    if b_raw == 0 { 24 } else { b_raw }
                };
                bpp = usize::from(ch) * usize::from(bpc / 8);
                is_be = &e_fmt == b"twos";
            } else {
                return Err(format!("unsupported audio codec in {}: {:?}", mov_path.display(), &e_fmt));
            }

            f.seek(SeekFrom::Start(stsz.0 + 4)).map_err(|e| format!("{e}"))?;
            f.read_exact(&mut b8).map_err(|e| format!("{e}"))?;
            let mut sample_size = r_be_u32(&b8, 0) as usize;
            let sample_count = r_be_u32(&b8, 4) as usize;
            if sample_size == 0 {
                sample_size = bpp;
            }

            let (stsc_entries, chunk_offsets) = qt_parse_stsc_and_chunks(&mut f, stbl.0, stbl.1)?;
            pcm_bytes = Vec::with_capacity(sample_count * sample_size);
            let mut rem = sample_count;
            let mut stsc_idx = 0usize;
            for (ci, &off) in chunk_offsets.iter().enumerate() {
                let chunk_num_1 = (ci + 1) as u32;
                while stsc_idx + 1 < stsc_entries.len() && stsc_entries[stsc_idx + 1].0 <= chunk_num_1 {
                    stsc_idx += 1;
                }
                let spc = stsc_entries[stsc_idx].1 as usize;
                let take = spc.min(rem);
                if take == 0 {
                    break;
                }
                let nbytes = take * sample_size;
                let base = pcm_bytes.len();
                pcm_bytes.resize(base + nbytes, 0);
                f.seek(SeekFrom::Start(off)).map_err(|e| format!("{e}"))?;
                f.read_exact(&mut pcm_bytes[base..base + nbytes]).map_err(|e| format!("{e}"))?;
                if is_be && bpc == 24 {
                    for o in (base..base + nbytes).step_by(3) {
                        pcm_bytes.swap(o, o + 2);
                    }
                }
                rem -= take;
            }
        } else if &subtype == b"tmcd" {
            if let Some(stsd) = qt_find_child(&mut f, stbl.0, stbl.1, b"stsd")? {
                let mut b8 = [0u8; 8];
                f.seek(SeekFrom::Start(stsd.0 + 8)).map_err(|e| format!("{e}"))?;
                f.read_exact(&mut b8).map_err(|e| format!("{e}"))?;
                let e_len = r_be_u32(&b8, 0) as usize;
                if &b8[4..8] == b"tmcd" && e_len >= 34 {
                    let mut te = vec![0u8; e_len];
                    f.seek(SeekFrom::Start(stsd.0 + 8)).map_err(|e| format!("{e}"))?;
                    f.read_exact(&mut te).map_err(|e| format!("{e}"))?;
                    let tc_nf = u32::from(te[32]);
                    if tc_nf > 0 {
                        tmcd_fps = tc_nf;
                    }
                }
            }
            let (_, tc_offsets) = qt_parse_stsc_and_chunks(&mut f, stbl.0, stbl.1)?;
            if let Some(&off) = tc_offsets.first() {
                let mut b4 = [0u8; 4];
                f.seek(SeekFrom::Start(off)).map_err(|e| format!("{e}"))?;
                f.read_exact(&mut b4).map_err(|e| format!("{e}"))?;
                tmcd_start = r_be_u32(&b4, 0);
            }
        }
    }

    if pcm_bytes.is_empty() {
        return Err(format!("no LPCM audio track extracted from {}", mov_path.display()));
    }
    if bpc != 24 || ch != 2 {
        return Err(format!("expected 24-bit stereo LPCM, got {bpc}-bit {ch}ch"));
    }
    let total_samples = pcm_bytes.len() / bpp;
    Ok(MovAudioAndTimecode {
        sample_rate: sr,
        channels: ch,
        bits_per_sample: bpc,
        bytes_per_sample_frame: bpp,
        total_samples,
        video_fps_num: vid_fps_num,
        video_fps_den: vid_fps_den,
        video_frame_count: vid_frames,
        tmcd_start_frame: tmcd_start,
        tmcd_fps,
        pcm_24le: pcm_bytes,
    })
}

fn write_bwf_wav_24bit(
    path: &Path,
    pcm_24le: &[u8],
    sample_rate: u32,
    channels: u16,
    start_tc_frames: u64,
    fps_num: u32,
    fps_den: u32,
) -> Result<usize, String> {
    let time_ref = ((start_tc_frames as f64) * f64::from(sample_rate) * (f64::from(fps_den) / f64::from(fps_num))).round() as u64;
    let mut bext = [0u8; 602];
    let desc = b"FUJIFILM GFX100 II RAW-A 24-bit/48kHz Synced PCM";
    let orig = b"GFX100II-RAW-A";
    bext[..desc.len()].copy_from_slice(desc);
    bext[256..256 + orig.len()].copy_from_slice(orig);
    bext[320..330].copy_from_slice(b"2026-12-17");
    bext[330..338].copy_from_slice(b"00:00:00");
    bext[338..346].copy_from_slice(&time_ref.to_le_bytes());
    bext[346..348].copy_from_slice(&1u16.to_le_bytes());

    let byte_rate = sample_rate * u32::from(channels) * 3;
    let block_align = channels * 3;
    let data_len = pcm_24le.len() as u32;
    let pad = pcm_24le.len() & 1;
    let riff_size = (4 + 8 + bext.len() + 8 + 16 + 8 + pcm_24le.len() + pad) as u32;

    let mut f = BufWriter::new(new_export_file(path)?);
    f.write_all(b"RIFF")
        .and_then(|_| f.write_all(&riff_size.to_le_bytes()))
        .and_then(|_| f.write_all(b"WAVEbext"))
        .and_then(|_| f.write_all(&(bext.len() as u32).to_le_bytes()))
        .and_then(|_| f.write_all(&bext))
        .and_then(|_| f.write_all(b"fmt "))
        .and_then(|_| f.write_all(&16u32.to_le_bytes()))
        .and_then(|_| f.write_all(&1u16.to_le_bytes()))
        .and_then(|_| f.write_all(&channels.to_le_bytes()))
        .and_then(|_| f.write_all(&sample_rate.to_le_bytes()))
        .and_then(|_| f.write_all(&byte_rate.to_le_bytes()))
        .and_then(|_| f.write_all(&block_align.to_le_bytes()))
        .and_then(|_| f.write_all(&24u16.to_le_bytes()))
        .and_then(|_| f.write_all(b"data"))
        .and_then(|_| f.write_all(&data_len.to_le_bytes()))
        .and_then(|_| f.write_all(pcm_24le))
        .and_then(|_| if pad == 1 { f.write_all(&[0u8]) } else { Ok(()) })
        .and_then(|_| f.flush())
        .map_err(|e| format!("write bwf wav: {e}"))?;
    Ok(8 + riff_size as usize)
}

// ============================================================================
// FRAW v1 Segment Scanner & Bayer Unpacker / CinemaDNG 1.4+ Encoder
// ============================================================================

struct FrameSlice {
    seg_idx: usize,
    hdr_off: usize,
    end_off: usize,
    header: FrameHeader,
    audio_range: Option<(usize, usize)>,
}

fn verify_commit(commit: &[u8], frm: &FrameHeader, payload: &[u8]) -> Result<Option<(usize, usize)>, String> {
    if commit.len() < 64 || commit.len() % BLOCK_ALIGN != 0 {
        return Err("bad commit block size".into());
    }
    let tail = commit.len() - 64;
    if &commit[tail..tail + 4] != FRME_MAGIC {
        return Err("missing FRME magic".into());
    }
    let stored = r_u32(commit, commit.len() - 4);
    let calc = crc32(&commit[tail..commit.len() - 4]);
    if stored != calc {
        return Err("FRME CRC32 mismatch".into());
    }
    let seq = r_u64(commit, tail + 8);
    let tag = r_u64(commit, tail + 16);
    let a0 = r_u64(commit, tail + 24);
    let a1 = r_u64(commit, tail + 32);
    let a2 = r_u64(commit, tail + 40);
    let plen = r_u32(commit, tail + 48) as usize;
    if seq != frm.frame_seq || tag != frm.frame_tag || plen != payload.len() {
        return Err("FRME metadata mismatch".into());
    }
    if (a0, a1, a2) != sample_anchors(payload) {
        return Err("FRME anchor mismatch".into());
    }
    if &commit[0..4] == AUDI_MAGIC {
        let alen = r_u32(commit, 4) as usize;
        if 8 + alen > tail {
            return Err("AUDI overflow".into());
        }
        return Ok(Some((8, 8 + alen)));
    }
    Ok(None)
}

fn scan_segments(
    paths: &[PathBuf],
    recover: bool,
) -> Result<(FileHeader, Vec<Vec<u8>>, Vec<FrameSlice>, Vec<String>), String> {
    let mut seg_data: Vec<Vec<u8>> = Vec::with_capacity(paths.len());
    let mut first_hdr: Option<FileHeader> = None;
    let mut frames: Vec<FrameSlice> = Vec::new();
    let mut warnings: Vec<String> = Vec::new();

    for (seg_idx, p) in paths.iter().enumerate() {
        let mut raw = Vec::new();
        File::open(p)
            .and_then(|mut f| f.read_to_end(&mut raw))
            .map_err(|e| format!("open {}: {e}", p.display()))?;
        let fhdr = FileHeader::parse(&raw)?;
        if let Some(ref first) = first_hdr {
            if fhdr.session_uuid != first.session_uuid {
                return Err(format!("{}: session_uuid mismatch", p.display()));
            }
        } else {
            first_hdr = Some(fhdr);
        }

        let mut off = BLOCK_ALIGN;
        let n = raw.len();
        while off + BLOCK_ALIGN <= n {
            if &raw[off..off + 4] != FRMH_MAGIC {
                if !recover {
                    return Err(format!("{}@{off:#x}: missing FRMH", p.display()));
                }
                warnings.push(format!("{}@{off:#x}: resync past non-FRMH", p.display()));
                off += BLOCK_ALIGN;
                continue;
            }
            let frm = match FrameHeader::parse(&raw[off..off + BLOCK_ALIGN]) {
                Ok(f) => f,
                Err(e) => {
                    if !recover {
                        return Err(format!("{}@{off:#x}: {e}", p.display()));
                    }
                    warnings.push(format!("{}@{off:#x}: skip corrupt FRMH ({e})", p.display()));
                    off += BLOCK_ALIGN;
                    continue;
                }
            };
            let p_off = off + BLOCK_ALIGN;
            let c_off = p_off + frm.payload_padded_bytes as usize;
            let end_off = c_off + frm.commit_block_bytes as usize;
            if frm.payload_bytes > frm.payload_padded_bytes || end_off > n {
                let msg = format!("{}@{off:#x}: truncated frame seq={}", p.display(), frm.frame_seq);
                if !recover {
                    return Err(msg);
                }
                warnings.push(msg);
                break;
            }
            let payload = &raw[p_off..p_off + frm.payload_bytes as usize];
            let commit = &raw[c_off..end_off];
            match verify_commit(commit, &frm, payload) {
                Ok(audio_rel) => {
                    let audio_range = audio_rel.map(|(a, b)| (c_off + a, c_off + b));
                    frames.push(FrameSlice {
                        seg_idx,
                        hdr_off: off,
                        end_off,
                        header: frm,
                        audio_range,
                    });
                    off = end_off;
                }
                Err(e) => {
                    let msg = format!("{}@{off:#x}: frame seq={} bad commit ({e})", p.display(), frm.frame_seq);
                    if !recover {
                        return Err(msg);
                    }
                    warnings.push(msg);
                    off += BLOCK_ALIGN;
                }
            }
        }
        if off < n {
            let msg = format!("{}@{off:#x}: trailing {} uncommitted bytes", p.display(), n - off);
            if !recover {
                return Err(msg);
            }
            warnings.push(msg);
        }
        seg_data.push(raw);
    }

    let hdr = first_hdr.ok_or_else(|| "no segments provided".to_string())?;
    Ok((hdr, seg_data, frames, warnings))
}

fn frame_dma_lead_bytes(flags: u32) -> usize {
    if (flags & 2) != 0 {
        ((flags >> 16) & 0xFF) as usize
    } else {
        0
    }
}

fn unpack_to_le16_into(fhdr: &FileHeader, payload: &[u8], out: &mut [u8]) -> Result<(), String> {
    let w = fhdr.dma_width as usize;
    let h = fhdr.dma_height as usize;
    let stride = fhdr.dma_stride as usize;
    let row_out = w * 2;
    if out.len() < h * row_out {
        return Err("output buffer too small".into());
    }
    if payload.len() < h * stride {
        return Err(format!("payload too small: {} < {}", payload.len(), h * stride));
    }
    match fhdr.packing_enum {
        PACKING_XP5_RAW12_LE => {
            let pairs = w / 2;
            let quads = pairs / 2;
            for y in 0..h {
                let src = &payload[y * stride..y * stride + stride];
                let dst = &mut out[y * row_out..(y + 1) * row_out];
                // 4-pixel (6-byte -> 8-byte) unrolled loop for clean LLVM SIMD auto-vectorization
                for q in 0..quads {
                    let s = q * 6;
                    let d = q * 8;
                    let b0 = src[s];
                    let b1 = src[s + 1];
                    let b2 = src[s + 2];
                    let b3 = src[s + 3];
                    let b4 = src[s + 4];
                    let b5 = src[s + 5];
                    let p0 = u16::from(b0) | ((u16::from(b1) & 0x0F) << 8);
                    let p1 = (u16::from(b1) >> 4) | (u16::from(b2) << 4);
                    let p2 = u16::from(b3) | ((u16::from(b4) & 0x0F) << 8);
                    let p3 = (u16::from(b4) >> 4) | (u16::from(b5) << 4);
                    let [a0, a1] = p0.to_le_bytes();
                    let [c0, c1] = p1.to_le_bytes();
                    let [e0, e1] = p2.to_le_bytes();
                    let [g0, g1] = p3.to_le_bytes();
                    dst[d] = a0;
                    dst[d + 1] = a1;
                    dst[d + 2] = c0;
                    dst[d + 3] = c1;
                    dst[d + 4] = e0;
                    dst[d + 5] = e1;
                    dst[d + 6] = g0;
                    dst[d + 7] = g1;
                }
                for p in (quads * 2)..pairs {
                    let b0 = src[p * 3];
                    let b1 = src[p * 3 + 1];
                    let b2 = src[p * 3 + 2];
                    let a = u16::from(b0) | ((u16::from(b1) & 0x0F) << 8);
                    let b = (u16::from(b1) >> 4) | (u16::from(b2) << 4);
                    let [a0, a1] = a.to_le_bytes();
                    let [c0, c1] = b.to_le_bytes();
                    let d = p * 4;
                    dst[d] = a0;
                    dst[d + 1] = a1;
                    dst[d + 2] = c0;
                    dst[d + 3] = c1;
                }
                if w & 1 == 1 {
                    let p = pairs;
                    let a = u16::from(src[p * 3]) | ((u16::from(src[p * 3 + 1]) & 0x0F) << 8);
                    let [a0, a1] = a.to_le_bytes();
                    dst[p * 4] = a0;
                    dst[p * 4 + 1] = a1;
                }
            }
        }
        PACKING_MIPI_RAW12 => {
            let pairs = w / 2;
            for y in 0..h {
                let src = &payload[y * stride..y * stride + stride];
                let dst = &mut out[y * row_out..(y + 1) * row_out];
                for p in 0..pairs {
                    let b0 = src[p * 3];
                    let b1 = src[p * 3 + 1];
                    let b2 = src[p * 3 + 2];
                    let a = (u16::from(b0) << 4) | (u16::from(b2) & 0x0F);
                    let b = (u16::from(b1) << 4) | (u16::from(b2) >> 4);
                    let [a0, a1] = a.to_le_bytes();
                    let [c0, c1] = b.to_le_bytes();
                    let d = p * 4;
                    dst[d] = a0;
                    dst[d + 1] = a1;
                    dst[d + 2] = c0;
                    dst[d + 3] = c1;
                }
            }
        }
        PACKING_RAW14_LE16 | PACKING_RAW16_LE16 => {
            for y in 0..h {
                out[y * row_out..(y + 1) * row_out]
                    .copy_from_slice(&payload[y * stride..y * stride + row_out]);
            }
        }
        other => return Err(format!("unsupported packing enum {other}")),
    }
    Ok(())
}

fn unpack_to_le16(fhdr: &FileHeader, payload: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = vec![0u8; fhdr.dma_width as usize * fhdr.dma_height as usize * 2];
    unpack_to_le16_into(fhdr, payload, &mut out)?;
    Ok(out)
}

fn estimate_auto_wb_q16(fhdr: &FileHeader, pixel_le16: &[u8], black: [u16; 4]) -> [u32; 3] {
    let w = fhdr.dma_width as usize;
    let h = fhdr.dma_height as usize;
    let y0 = (h / 5) & !1;
    let y1 = (h * 4 / 5) & !1;
    let x0 = (w / 5) & !1;
    let x1 = (w * 4 / 5) & !1;
    let cfa = cfa_bytes(fhdr.cfa_enum);

    let sample = |x: usize, y: usize| -> u16 {
        let i = (y * w + x) * 2;
        u16::from_le_bytes([pixel_le16[i], pixel_le16[i + 1]])
    };

    // Pass 1: 4096-bin histogram of green channel in center ROI to find 95th percentile
    let mut g_hist = [0u32; 4096];
    let mut total_px = 0u64;
    for y in (y0..y1).step_by(2) {
        for x in (x0..x1).step_by(2) {
            let q = [
                sample(x, y).saturating_sub(black[0]),
                sample(x + 1, y).saturating_sub(black[1]),
                sample(x, y + 1).saturating_sub(black[2]),
                sample(x + 1, y + 1).saturating_sub(black[3]),
            ];
            let mut g_sum = 0u32;
            let mut g_cnt = 0u32;
            for i in 0..4 {
                if cfa[i] == 1 {
                    g_sum += u32::from(q[i]);
                    g_cnt += 1;
                }
            }
            let g = ((g_sum / g_cnt.max(1)) as usize).min(4095);
            g_hist[g] += 1;
            total_px += 1;
        }
    }
    if total_px == 0 {
        return GFX100II_WB_DAYLIGHT_Q16;
    }
    let target95 = (total_px * 95) / 100;
    let mut acc = 0u64;
    let mut p95 = 0usize;
    for (v, &c) in g_hist.iter().enumerate() {
        acc += u64::from(c);
        if acc >= target95 {
            p95 = v;
            break;
        }
    }
    if p95 < 32 {
        return GFX100II_WB_DAYLIGHT_Q16;
    }
    let lo_g = ((p95 as f64) * 0.90) as u32;

    // Pass 2: collect R, G, B histograms of bright non-clipped pixels
    let mut r_hist = [0u32; 4096];
    let mut g2_hist = [0u32; 4096];
    let mut b_hist = [0u32; 4096];
    let mut sel = 0u64;
    for y in (y0..y1).step_by(2) {
        for x in (x0..x1).step_by(2) {
            let q = [
                sample(x, y).saturating_sub(black[0]),
                sample(x + 1, y).saturating_sub(black[1]),
                sample(x, y + 1).saturating_sub(black[2]),
                sample(x + 1, y + 1).saturating_sub(black[3]),
            ];
            let mut ch = [0u32; 3];
            let mut gc = 0u32;
            for i in 0..4 {
                let c = cfa[i] as usize;
                ch[c] += u32::from(q[i]);
                if c == 1 {
                    gc += 1;
                }
            }
            if gc == 2 {
                ch[1] /= 2;
            }
            if ch[1] >= lo_g && ch[1] <= 3600 && ch[0] <= 3600 && ch[2] <= 3600 {
                r_hist[(ch[0] as usize).min(4095)] += 1;
                g2_hist[(ch[1] as usize).min(4095)] += 1;
                b_hist[(ch[2] as usize).min(4095)] += 1;
                sel += 1;
            }
        }
    }
    if sel < 64 {
        return GFX100II_WB_DAYLIGHT_Q16;
    }
    let median_hist = |hist: &[u32; 4096], n: u64| -> f64 {
        let half = n / 2;
        let mut s = 0u64;
        for (v, &c) in hist.iter().enumerate() {
            s += u64::from(c);
            if s >= half {
                return v as f64;
            }
        }
        1.0
    };
    let med_r = median_hist(&r_hist, sel);
    let med_g = median_hist(&g2_hist, sel).max(1.0);
    let med_b = median_hist(&b_hist, sel);
    let rn = (med_r / med_g).clamp(0.25, 1.35);
    let bn = (med_b / med_g).clamp(0.25, 1.35);
    [(rn * 65536.0).round() as u32, 65536, (bn * 65536.0).round() as u32]
}

fn cfa_bytes(cfa: u16) -> [u8; 4] {
    match cfa {
        0 => [0, 1, 1, 2],
        1 => [1, 0, 2, 1],
        2 => [1, 2, 0, 1],
        3 => [2, 1, 1, 0],
        _ => [0, 1, 1, 2],
    }
}

fn build_cinemadng_header(
    fhdr: &FileHeader,
    frm: &FrameHeader,
    width: u32,
    height: u32,
    img_len: usize,
    active_area: [u32; 4],
    crop_orig: [u32; 2],
    crop_size: [u32; 2],
    baseline_ev_x100: i32,
    compression: DngCompression,
    exif: Option<&Rm6eExt>,
    nr_enc: Option<&nr::Encoding>,
) -> Vec<u8> {
    let cfa = cfa_bytes(fhdr.cfa_enum);
    let tc = frm.timecode_bcd;
    let tc_bytes = [
        (tc & 0xFF) as u8,
        ((tc >> 8) & 0xFF) as u8,
        ((tc >> 16) & 0xFF) as u8,
        ((tc >> 24) & 0xFF) as u8,
        0, 0, 0, 0,
    ];
    let mut entries: Vec<(u16, u16, u32, Vec<u8>)> = Vec::with_capacity(42);
    let u16v = |s: &[u16]| s.iter().flat_map(|v| v.to_le_bytes()).collect::<Vec<u8>>();
    let u32v = |s: &[u32]| s.iter().flat_map(|v| v.to_le_bytes()).collect::<Vec<u8>>();
    let rat = |s: &[(u32, u32)]| s.iter().flat_map(|&(a, b)| [a.to_le_bytes(), b.to_le_bytes()].concat()).collect::<Vec<u8>>();
    let srat = |s: &[(i32, i32)]| s.iter().flat_map(|&(a, b)| [a.to_le_bytes(), b.to_le_bytes()].concat()).collect::<Vec<u8>>();
    let asc = |s: &str| {
        let mut v = s.as_bytes().to_vec();
        v.push(0);
        v
    };

    let is_gfx100ii_dual =
        fhdr.color_matrix1_q16 == GFX100II_STDA_CM1_Q16 && fhdr.color_matrix2_q16 == GFX100II_D65_CM2_Q16;
    let is_dual = fhdr.color_matrix2_q16.iter().any(|&v| v != 0) && fhdr.color_matrix2_q16 != fhdr.color_matrix1_q16;

    let (cm1_pairs, cm2_pairs, illum1, illum2): (Vec<(i32, i32)>, Option<Vec<(i32, i32)>>, u16, Option<u16>) =
        if is_gfx100ii_dual {
            (
                GFX100II_CM1_STDA_RATIONAL.to_vec(),
                Some(GFX100II_CM2_D65_RATIONAL.to_vec()),
                17,
                Some(21),
            )
        } else if is_dual {
            (
                fhdr.color_matrix1_q16.iter().map(|&v| (v, 65536)).collect(),
                Some(fhdr.color_matrix2_q16.iter().map(|&v| (v, 65536)).collect()),
                17,
                Some(21),
            )
        } else {
            (
                fhdr.color_matrix1_q16.iter().map(|&v| (v, 65536)).collect(),
                None,
                21,
                None,
            )
        };

    let neutral = [
        (frm.wb_gains_q16[0].max(1), 65536),
        (frm.wb_gains_q16[1].max(1), 65536),
        (frm.wb_gains_q16[2].max(1), 65536),
    ];

    entries.push((254, 4, 1, u32v(&[0])));
    entries.push((256, 4, 1, u32v(&[width])));
    entries.push((257, 4, 1, u32v(&[height])));
    let bits_per_sample = match (nr_enc, compression) {
        (Some(e), DngCompression::Sof3) => u16::from(e.bits),
        _ => compression.bits_per_sample(),
    };
    entries.push((258, 3, 1, u16v(&[bits_per_sample])));
    entries.push((259, 3, 1, u16v(&[compression.tiff_compression()])));
    entries.push((262, 3, 1, u16v(&[32803])));
    if compression == DngCompression::Raw12 {
        entries.push((266, 3, 1, u16v(&[1]))); // FillOrder = 1 (MSB-first)
    }
    let mk = asc("FUJIFILM"); entries.push((271, 2, mk.len() as u32, mk));
    let md = asc("GFX100 II"); entries.push((272, 2, md.len() as u32, md));
    entries.push((273, 4, 1, vec![0; 4])); // StripOffsets placeholder
    entries.push((274, 3, 1, u16v(&[1])));
    entries.push((277, 3, 1, u16v(&[1])));
    entries.push((278, 4, 1, u32v(&[height])));
    entries.push((279, 4, 1, u32v(&[img_len as u32])));
    entries.push((284, 3, 1, u16v(&[1])));
    let sw = asc("GFX100II-RAW-A fraw-tool v1"); entries.push((305, 2, sw.len() as u32, sw));
    entries.push((33421, 3, 2, u16v(&[2, 2])));
    entries.push((33422, 1, 4, cfa.to_vec()));
    if exif.is_some() {
        entries.push((34665, 4, 1, vec![0; 4])); // ExifIFD pointer (patched after extra)
    }
    entries.push((50706, 1, 4, vec![1, 4, 0, 0]));
    entries.push((50707, 1, 4, vec![1, 1, 0, 0]));
    let um = asc("FUJIFILM GFX100 II"); entries.push((50708, 2, um.len() as u32, um));
    entries.push((50710, 1, 3, vec![0, 1, 2]));
    entries.push((50711, 3, 1, u16v(&[1])));
    entries.push((50713, 3, 2, u16v(&[2, 2])));
    if let Some(e) = nr_enc {
        // Denoised frames: stored values are either 16-bit linear or curve codes mapped by LinearizationTable;
        // BlackLevel / WhiteLevel describe the linearised values.
        if let Some(lut) = e.lut.as_ref() {
            entries.push((50712, 3, lut.len() as u32, u16v(lut)));
        }
        entries.push((50714, 4, 4, u32v(&[e.black; 4])));
        entries.push((50717, 4, 1, u32v(&[e.white])));
    } else {
        entries.push((50714, 4, 4, u32v(&frm.black_rggb.map(u32::from))));
        entries.push((50717, 4, 1, u32v(&[frm.white_level])));
    }
    entries.push((50718, 5, 2, rat(&[(1, 1), (1, 1)])));
    entries.push((50719, 4, 2, u32v(&crop_orig)));
    entries.push((50720, 4, 2, u32v(&crop_size)));
    entries.push((50721, 10, 9, srat(&cm1_pairs)));
    if let (Some(cm2), Some(il2)) = (cm2_pairs, illum2) {
        entries.push((50722, 10, 9, srat(&cm2)));
        entries.push((50779, 3, 1, u16v(&[il2])));
    }
    entries.push((50727, 5, 3, rat(&[(1, 1), (1, 1), (1, 1)])));
    entries.push((50728, 5, 3, rat(&neutral)));
    entries.push((50730, 10, 1, srat(&[(baseline_ev_x100, 100)])));
    entries.push((50778, 3, 1, u16v(&[illum1])));
    entries.push((50829, 4, 4, u32v(&active_area)));
    if is_gfx100ii_dual {
        entries.push((50964, 10, 9, srat(&GFX100II_FM1_STDA_RATIONAL)));
        entries.push((50965, 10, 9, srat(&GFX100II_FM2_D65_RATIONAL)));
    }
    entries.push((51043, 1, 8, tc_bytes.to_vec()));
    entries.push((51044, 10, 1, srat(&[(fhdr.fps_num as i32, fhdr.fps_den as i32)])));
    entries.sort_by_key(|e| e.0);

    let header_size = 8usize;
    let ifd_size = 2 + entries.len() * 12 + 4;
    let extra_base = header_size + ifd_size;
    let mut ifd = Vec::with_capacity(ifd_size);
    let mut extra = Vec::new();
    ifd.extend_from_slice(&(entries.len() as u16).to_le_bytes());
    let mut strip_pos = 0usize;
    let mut exif_ptr_pos = 0usize;

    for (tag, typ, cnt, val) in &entries {
        if *tag == 273 {
            strip_pos = ifd.len() + 8;
        } else if *tag == 34665 {
            exif_ptr_pos = ifd.len() + 8;
        }
        ifd.extend_from_slice(&tag.to_le_bytes());
        ifd.extend_from_slice(&typ.to_le_bytes());
        ifd.extend_from_slice(&cnt.to_le_bytes());
        if val.len() <= 4 {
            let mut pad = [0u8; 4];
            pad[..val.len()].copy_from_slice(val);
            ifd.extend_from_slice(&pad);
        } else {
            let off = (extra_base + extra.len()) as u32;
            ifd.extend_from_slice(&off.to_le_bytes());
            extra.extend_from_slice(val);
            if extra.len() & 1 == 1 {
                extra.push(0);
            }
        }
    }
    ifd.extend_from_slice(&0u32.to_le_bytes());

    if let Some(ex) = exif {
        while (extra_base + extra.len()) & 3 != 0 {
            extra.push(0);
        }
        let exif_ifd_off = (extra_base + extra.len()) as u32;
        ifd[exif_ptr_pos..exif_ptr_pos + 4].copy_from_slice(&exif_ifd_off.to_le_bytes());

        let mut e_ent: Vec<(u16, u16, u32, Vec<u8>)> = Vec::with_capacity(4);
        if (-1400..=1800).contains(&ex.shutter_tv_x100) {
            let sec = 2.0f64.powf(-(f64::from(ex.shutter_tv_x100)) / 100.0);
            let us = (sec * 1_000_000.0).round().clamp(1.0, 30_000_000.0) as u32;
            e_ent.push((33434, 5, 1, rat(&[(us, 1_000_000)])));
        }
        if (70..=6400).contains(&ex.aperture_f100) {
            e_ent.push((33437, 5, 1, rat(&[(u32::from(ex.aperture_f100), 100)])));
        }
        if (25..=204800).contains(&ex.iso) {
            e_ent.push((34855, 3, 1, u16v(&[ex.iso.min(65535) as u16])));
        }
        e_ent.push((36864, 7, 4, b"0232".to_vec()));
        e_ent.sort_by_key(|e| e.0);

        let e_ifd_sz = 2 + e_ent.len() * 12 + 4;
        let e_extra_base = exif_ifd_off as usize + e_ifd_sz;
        let mut e_ifd = Vec::with_capacity(e_ifd_sz);
        let mut e_extra = Vec::new();
        e_ifd.extend_from_slice(&(e_ent.len() as u16).to_le_bytes());
        for (tag, typ, cnt, val) in &e_ent {
            e_ifd.extend_from_slice(&tag.to_le_bytes());
            e_ifd.extend_from_slice(&typ.to_le_bytes());
            e_ifd.extend_from_slice(&cnt.to_le_bytes());
            if val.len() <= 4 {
                let mut pad = [0u8; 4];
                pad[..val.len()].copy_from_slice(val);
                e_ifd.extend_from_slice(&pad);
            } else {
                let off = (e_extra_base + e_extra.len()) as u32;
                e_ifd.extend_from_slice(&off.to_le_bytes());
                e_extra.extend_from_slice(val);
                if e_extra.len() & 1 == 1 {
                    e_extra.push(0);
                }
            }
        }
        e_ifd.extend_from_slice(&0u32.to_le_bytes());
        extra.extend_from_slice(&e_ifd);
        extra.extend_from_slice(&e_extra);
    }

    let pre_img = header_size + ifd.len() + extra.len();
    let pad16 = align_up(pre_img, 16) - pre_img;
    let strip_off = (pre_img + pad16) as u32;
    ifd[strip_pos..strip_pos + 4].copy_from_slice(&strip_off.to_le_bytes());

    let mut hdr = Vec::with_capacity(pre_img + pad16);
    hdr.extend_from_slice(b"II");
    hdr.extend_from_slice(&42u16.to_le_bytes());
    hdr.extend_from_slice(&(header_size as u32).to_le_bytes());
    hdr.extend_from_slice(&ifd);
    hdr.extend_from_slice(&extra);
    hdr.resize(pre_img + pad16, 0);
    hdr
}

fn write_cinemadng_file(
    out_path: &Path,
    fhdr: &FileHeader,
    frm: &FrameHeader,
    pixel_le16: &[u8],
    crop_active: bool,
    baseline_ev_x100: i32,
    compression: DngCompression,
    exif: Option<&Rm6eExt>,
    nr_enc: Option<&nr::Encoding>,
    crop_scratch: &mut Vec<u8>,
    encode_scratch: &mut Vec<u8>,
) -> Result<usize, String> {
    let (le16_slice, width, height, active_area, crop_orig, crop_size): (&[u8], u32, u32, [u32; 4], [u32; 2], [u32; 2]) =
        if crop_active {
            let ax = (fhdr.active_rect[0] & !1) as usize;
            let ay = (fhdr.active_rect[1] & !1) as usize;
            let aw = (fhdr.active_rect[2] & !1) as usize;
            let ah = fhdr.active_rect[3] as usize;
            let src_row = fhdr.dma_width as usize * 2;
            let need = aw * ah * 2;
            if crop_scratch.len() != need {
                crop_scratch.resize(need, 0);
            }
            for y in 0..ah {
                let s0 = (ay + y) * src_row + ax * 2;
                crop_scratch[y * aw * 2..(y + 1) * aw * 2].copy_from_slice(&pixel_le16[s0..s0 + aw * 2]);
            }
            let dx = fhdr.default_crop_rect[0].saturating_sub(ax as u32);
            let dy = fhdr.default_crop_rect[1].saturating_sub(ay as u32);
            let dw = fhdr.default_crop_rect[2].min((aw as u32).saturating_sub(dx));
            let dh = fhdr.default_crop_rect[3].min((ah as u32).saturating_sub(dy));
            (crop_scratch.as_slice(), aw as u32, ah as u32, [0, 0, ah as u32, aw as u32], [dx, dy], [dw, dh])
        } else {
            let a = fhdr.active_rect;
            let c = fhdr.default_crop_rect;
            (
                pixel_le16,
                fhdr.dma_width,
                fhdr.dma_height,
                [a[1], a[0], a[1] + a[3], a[0] + a[2]],
                [c[0], c[1]],
                [c[2], c[3]],
            )
        };

    let img_slice: &[u8] = match compression {
        DngCompression::Raw16 => le16_slice,
        DngCompression::Raw12 => {
            ljpeg_sof3::pack_le16_to_dng_raw12_msb(le16_slice, width as usize, height as usize, encode_scratch)?;
            encode_scratch.as_slice()
        }
        DngCompression::Sof3 => {
            let precision = nr_enc.map_or(12, |e| e.bits);
            ljpeg_sof3::encode_bayer_le16_to_sof3(le16_slice, width as usize, height as usize, precision, encode_scratch)?;
            encode_scratch.as_slice()
        }
    };

    let hdr = build_cinemadng_header(
        fhdr,
        frm,
        width,
        height,
        img_slice.len(),
        active_area,
        crop_orig,
        crop_size,
        baseline_ev_x100,
        compression,
        exif,
        nr_enc,
    );
    let mut f = new_export_file(out_path)?;
    f.write_all(&hdr).map_err(|e| format!("write hdr: {e}"))?;
    f.write_all(img_slice).map_err(|e| format!("write img: {e}"))?;
    Ok(hdr.len() + img_slice.len())
}

fn render_ppm16(fhdr: &FileHeader, frm: &FrameHeader, pixel_le16: &[u8]) -> Vec<u8> {
    let w = fhdr.dma_width as usize;
    let h = fhdr.dma_height as usize;
    let ow = w / 2;
    let oh = h / 2;
    let cfa = cfa_bytes(fhdr.cfa_enum);
    let min_b = *frm.black_rggb.iter().min().unwrap_or(&0) as f64;
    let scale = 65535.0 / ((frm.white_level as f64 - min_b).max(1.0));
    let mut out = format!("P6\n{ow} {oh}\n65535\n").into_bytes();
    out.reserve(ow * oh * 6);
    let sample = |x: usize, y: usize| -> u16 {
        let i = (y * w + x) * 2;
        u16::from_le_bytes([pixel_le16[i], pixel_le16[i + 1]])
    };
    for by in 0..oh {
        let y0 = by * 2;
        for bx in 0..ow {
            let x0 = bx * 2;
            let q = [
                sample(x0, y0).saturating_sub(frm.black_rggb[0]) as u32,
                sample(x0 + 1, y0).saturating_sub(frm.black_rggb[1]) as u32,
                sample(x0, y0 + 1).saturating_sub(frm.black_rggb[2]) as u32,
                sample(x0 + 1, y0 + 1).saturating_sub(frm.black_rggb[3]) as u32,
            ];
            let mut ch = [0u32; 3];
            let mut gc = 0u32;
            for i in 0..4 {
                let c = cfa[i] as usize;
                ch[c] += q[i];
                if c == 1 {
                    gc += 1;
                }
            }
            if gc == 2 {
                ch[1] /= 2;
            }
            for &v in &ch {
                let scaled = ((v as f64) * scale).round().clamp(0.0, 65535.0) as u16;
                out.extend_from_slice(&scaled.to_be_bytes());
            }
        }
    }
    out
}

fn write_wav_24bit(path: &Path, pcm: &[u8], sample_rate: u32, channels: u16) -> Result<(), String> {
    let mut f = BufWriter::new(new_export_file(path)?);
    let byte_rate = sample_rate * u32::from(channels) * 3;
    let block_align = channels * 3;
    let data_len = pcm.len() as u32;
    let riff_len = 36 + data_len;
    f.write_all(b"RIFF").and_then(|_| f.write_all(&riff_len.to_le_bytes()))
        .and_then(|_| f.write_all(b"WAVEfmt "))
        .and_then(|_| f.write_all(&16u32.to_le_bytes()))
        .and_then(|_| f.write_all(&1u16.to_le_bytes()))
        .and_then(|_| f.write_all(&channels.to_le_bytes()))
        .and_then(|_| f.write_all(&sample_rate.to_le_bytes()))
        .and_then(|_| f.write_all(&byte_rate.to_le_bytes()))
        .and_then(|_| f.write_all(&block_align.to_le_bytes()))
        .and_then(|_| f.write_all(&24u16.to_le_bytes()))
        .and_then(|_| f.write_all(b"data"))
        .and_then(|_| f.write_all(&data_len.to_le_bytes()))
        .and_then(|_| f.write_all(pcm))
        .map_err(|e| format!("write wav: {e}"))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum DngCompression {
    Raw16,
    Raw12,
    Sof3,
}

impl DngCompression {
    fn as_str(self) -> &'static str {
        match self {
            Self::Raw16 => "raw16",
            Self::Raw12 => "raw12",
            Self::Sof3 => "sof3",
        }
    }

    fn bits_per_sample(self) -> u16 {
        match self {
            Self::Raw16 => 16,
            Self::Raw12 | Self::Sof3 => 12,
        }
    }

    fn tiff_compression(self) -> u16 {
        match self {
            Self::Raw16 | Self::Raw12 => 1,
            Self::Sof3 => 7,
        }
    }
}

fn parse_dng_compression(s: &str) -> Result<DngCompression, String> {
    match s.to_ascii_lowercase().as_str() {
        "raw16" | "16" | "none" | "uncompressed" => Ok(DngCompression::Raw16),
        "raw12" | "12" => Ok(DngCompression::Raw12),
        "sof3" | "ljpeg" | "lossless" | "7" => Ok(DngCompression::Sof3),
        other => Err(format!(
            "unsupported --compression '{other}' (expected raw16, raw12, or sof3)"
        )),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PdafRepairMode {
    Auto,
    Force,
    Off,
}

impl PdafRepairMode {
    fn as_str(self) -> &'static str {
        match self {
            Self::Auto => "auto",
            Self::Force => "force",
            Self::Off => "off",
        }
    }
}

fn parse_pdaf_repair_mode(s: &str) -> Result<PdafRepairMode, String> {
    match s.to_ascii_lowercase().as_str() {
        "auto" => Ok(PdafRepairMode::Auto),
        "force" | "on" => Ok(PdafRepairMode::Force),
        "off" | "none" => Ok(PdafRepairMode::Off),
        other => Err(format!(
            "unsupported --pdaf-repair '{other}' (expected auto, force, or off)"
        )),
    }
}

enum WbSpec {
    Camera,
    Preset(&'static str, [u32; 3]),
    Auto,
    Custom([u32; 3]),
}

fn parse_wb_spec(s: &str) -> Result<WbSpec, String> {
    match s.to_ascii_lowercase().as_str() {
        "camera" | "live" => Ok(WbSpec::Camera),
        "daylight" | "d55" | "5500k" => Ok(WbSpec::Preset("daylight", GFX100II_WB_DAYLIGHT_Q16)),
        "d65" | "6500k" => Ok(WbSpec::Preset("d65", GFX100II_WB_D65_Q16)),
        "tungsten" | "stda" | "2856k" | "3200k" => Ok(WbSpec::Preset("tungsten", GFX100II_WB_TUNGSTEN_Q16)),
        "auto" => Ok(WbSpec::Auto),
        other => {
            let parts: Vec<&str> = other.split(',').collect();
            if parts.len() != 3 {
                return Err(format!("invalid --wb '{s}': use camera|daylight|d65|tungsten|auto|R,G,B"));
            }
            let r: f64 = parts[0].trim().parse().map_err(|_| format!("bad WB R in '{s}'"))?;
            let g: f64 = parts[1].trim().parse().map_err(|_| format!("bad WB G in '{s}'"))?;
            let b: f64 = parts[2].trim().parse().map_err(|_| format!("bad WB B in '{s}'"))?;
            if r <= 0.0 || g <= 0.0 || b <= 0.0 {
                return Err("WB components must be > 0".into());
            }
            Ok(WbSpec::Custom([
                (r * 65536.0).round() as u32,
                (g * 65536.0).round() as u32,
                (b * 65536.0).round() as u32,
            ]))
        }
    }
}

fn cmd_inspect_or_verify_ra5f(cmd: &str, path: &Path) -> Result<(), String> {
    let fsize = fs::metadata(path).map_err(|e| format!("stat {}: {e}", path.display()))?.len();
    let file = File::open(path).map_err(|e| format!("open {}: {e}", path.display()))?;
    let meta = auto_discover_meta(path).and_then(|p| parse_ra5a_meta_file(&p).ok());
    let rec_bytes = detect_ra5f_rec_bytes(&file, fsize, meta.as_ref().map_or(0, |m| m.frame_rec_bytes))?;
    let idx = scan_ra5f_index(&file, fsize, rec_bytes)?;
    let warnings = idx.crc_bad + usize::from(idx.trailing_bytes > 0);
    if cmd == "verify" && warnings > 0 {
        return Err(format!(
            "RA5F verify failed: crc_bad={}, trailing_uncommitted_bytes={}",
            idx.crc_bad, idx.trailing_bytes
        ));
    }
    let first = idx.frames.first();
    let (w, h, stride, ccd_id, clip_idx) = first.map_or((0, 0, 0, 0, 0), |(_, f, _)| {
        (f.width_px, f.height_rows, f.stride_bytes, f.ccd_id, f.clip_index)
    });
    let (fw_ver, iso0, ap0) = first
        .and_then(|(_, _, e)| e.as_ref())
        .map_or((0, 0, 0), |e| (e.fw_ver_num, e.iso, e.aperture_f100));
    println!(
        "{{\"command\":\"{cmd}\",\"format\":\"RA5F\",\"file_bytes\":{},\"record_bytes\":{},\"total_slots\":{},\"frames\":{},\"rm6e_frames\":{},\"fw_ver_num\":{},\"iso_f0\":{},\"aperture_f100_f0\":{},\"crc_bad_frames\":{},\"seq_gaps\":{},\"trailing_uncommitted_bytes\":{},\"ccd_id\":{},\"clip_index\":{},\"dma_width\":{},\"dma_height\":{},\"dma_stride\":{},\"peak_ring_depth\":{},\"max_dmac_ms\":{},\"avg_dmac_ms\":{:.2},\"meta_profile\":{},\"warnings\":{}}}",
        fsize, rec_bytes, idx.total_slots, idx.frames.len(), idx.rm6e_frames, fw_ver, iso0, ap0,
        idx.crc_bad, idx.seq_gaps, idx.trailing_bytes, ccd_id, clip_idx, w, h, stride,
        idx.peak_ring_depth, idx.max_dmac_ms, idx.avg_dmac_ms, meta.as_ref().map_or(0, |m| m.recmr_profile), warnings
    );
    Ok(())
}

// Preflight the batch before writing audio or frames. create_new at write time
// is still necessary for aliases, dangling symlinks and competing exporters.
fn check_export_paths(dir: &Path, prefix: &str, seq: impl Iterator<Item = u64>) -> Result<(), String> {
    if prefix.is_empty() || prefix.contains(['/', '\\']) || prefix == "." || prefix == ".." {
        return Err("--prefix must be a file name without directory components".into());
    }
    let mut seen = std::collections::HashSet::new();
    for id in seq {
        if !seen.insert(id) {
            return Err(format!("duplicate output frame number {id}"));
        }
        let path = dir.join(format!("{prefix}_{id:06}.dng"));
        match fs::symlink_metadata(&path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            Err(e) => return Err(format!("check {}: {e}", path.display())),
            Ok(_) => return Err(format!("{} already exists, choose a new output directory", path.display())),
        }
    }
    Ok(())
}

fn new_export_file(path: &Path) -> Result<File, String> {
    File::options().write(true).create_new(true).open(path)
        .map_err(|e| format!("cannot create {}: {e}", path.display()))
}

// Camera and auto WB depend on the first frame of the export selection,
// not necessarily the frame being previewed. Keep one policy for both paths.
#[derive(Clone, Copy)]
struct ExportWb {
    name: &'static str,
    neutral: [u32; 3],
}

impl ExportWb {
    fn for_frame(&self, ext: Option<&Rm6eExt>) -> [u32; 3] {
        if self.name == "camera" {
            ext.and_then(Rm6eExt::wb_q16).unwrap_or(self.neutral)
        } else {
            self.neutral
        }
    }
}

impl Ra5fIndex {
    fn export_wb(&self, file: &File, start: usize, spec: WbSpec) -> Result<ExportWb, String> {
        let (slot, ft, ext) = self.frames.get(start).ok_or("WB start frame out of range")?;
        let (name, neutral) = match spec {
            WbSpec::Camera => match ext.as_ref().and_then(Rm6eExt::wb_q16) {
                Some(q) => ("camera", q),
                None => ("daylight", GFX100II_WB_DAYLIGHT_Q16),
            },
            WbSpec::Preset(name, q) => (name, q),
            WbSpec::Custom(q) => ("custom", q),
            WbSpec::Auto => {
                let hdr = FileHeader::for_ra5f(ft, 24000, 1001);
                let mut rec = vec![0u8; self.rec_bytes];
                read_exact_at(file, &mut rec, (*slot as u64) * self.rec_bytes as u64)?;
                let payload = rec.get(ft.src_lead as usize..ft.copy_len as usize)
                    .ok_or("invalid WB source frame range")?;
                if (ft.stride_bytes as usize) < (ft.width_px as usize * 3).div_ceil(2)
                    || u64::from(ft.height_rows) * u64::from(ft.stride_bytes) > payload.len() as u64
                {
                    return Err("invalid WB source frame geometry".into());
                }
                let pixels = unpack_to_le16(&hdr, payload)?;
                ("auto", estimate_auto_wb_q16(&hdr, &pixels, [256; 4]))
            }
        };
        Ok(ExportWb { name, neutral })
    }

    // The index omits bad footers. Adjacent entries need not be adjacent frames.
    fn consecutive(&self, i: usize) -> bool {
        let (slot, a, _) = &self.frames[i];
        let (next, b, _) = &self.frames[i + 1];
        slot + 1 == *next && a.frame_seq.checked_add(1) == Some(b.frame_seq)
            && a.clip_index == b.clip_index && a.ccd_id == b.ccd_id
            && a.width_px == b.width_px && a.height_rows == b.height_rows
            && a.stride_bytes == b.stride_bytes
    }

    fn nr_window(&self, center: usize, radius: usize) -> (usize, usize) {
        let (mut lo, mut hi) = (center, center);
        while lo > center.saturating_sub(radius) && self.consecutive(lo - 1) {
            lo -= 1;
        }
        while hi < (center + radius).min(self.frames.len() - 1) && self.consecutive(hi) {
            hi += 1;
        }
        (lo, hi)
    }
}

fn cmd_direct_export(args: &[String]) -> Result<(), String> {
    let mut ra5f_path: Option<PathBuf> = None;
    let mut out_dir: Option<PathBuf> = None;
    let mut meta_path: Option<PathBuf> = None;
    let mut no_auto_meta = false;
    let mut mov_path: Option<PathBuf> = None;
    let mut audio_offset_override: Option<usize> = None;
    let mut wb_spec = WbSpec::Camera;
    let mut baseline_ev = 0.0f64;
    let mut crop_active = false;
    let mut compression = DngCompression::Raw16;
    let mut pdaf_repair = PdafRepairMode::Auto;
    let mut start_frame = 0usize;
    let mut max_frames: Option<usize> = None;
    let mut prefix = String::from("frame");
    let mut threads = thread::available_parallelism().map(|n| n.get().min(8)).unwrap_or(4);
    let mut nr_mode = nr::NrMode::Off;

    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "-o" | "--out" | "--out-dir" if i + 1 < args.len() => {
                out_dir = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "--compression" if i + 1 < args.len() => {
                compression = parse_dng_compression(&args[i + 1])?;
                i += 2;
            }
            "--nr" if i + 1 < args.len() => {
                nr_mode = nr::NrMode::parse(&args[i + 1])?;
                i += 2;
            }
            "--pdaf-repair" if i + 1 < args.len() => {
                pdaf_repair = parse_pdaf_repair_mode(&args[i + 1])?;
                i += 2;
            }
            "--meta" if i + 1 < args.len() => {
                meta_path = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "--no-auto-meta" => {
                no_auto_meta = true;
                i += 1;
            }
            "--mov" if i + 1 < args.len() => {
                mov_path = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "--audio-offset-frames" | "--offset-frames" if i + 1 < args.len() => {
                audio_offset_override = Some(args[i + 1].parse::<usize>().map_err(|_| "bad --audio-offset-frames")?);
                i += 2;
            }
            "--wb" if i + 1 < args.len() => {
                wb_spec = parse_wb_spec(&args[i + 1])?;
                i += 2;
            }
            "--baseline-ev" if i + 1 < args.len() => {
                baseline_ev = args[i + 1].parse::<f64>().map_err(|_| "bad --baseline-ev")?;
                i += 2;
            }
            "--crop-active" => {
                crop_active = true;
                i += 1;
            }
            "--start-frame" if i + 1 < args.len() => {
                start_frame = args[i + 1].parse::<usize>().map_err(|_| "bad --start-frame")?;
                i += 2;
            }
            "--max-frames" if i + 1 < args.len() => {
                max_frames = Some(args[i + 1].parse::<usize>().map_err(|_| "bad --max-frames")?);
                i += 2;
            }
            "--prefix" if i + 1 < args.len() => {
                prefix = args[i + 1].clone();
                i += 2;
            }
            "--threads" if i + 1 < args.len() => {
                threads = args[i + 1].parse::<usize>().unwrap_or(4).max(1);
                i += 2;
            }
            other if !other.starts_with('-') && ra5f_path.is_none() => {
                ra5f_path = Some(PathBuf::from(other));
                i += 1;
            }
            other => return Err(format!("unknown or incomplete direct-export option: {other}")),
        }
    }

    let ra5f_p = ra5f_path.ok_or("direct-export requires <ra5f.frw>")?;
    let out_d = out_dir.ok_or("direct-export requires -o <out_dir>")?;
    fs::create_dir_all(&out_d).map_err(|e| format!("mkdir {}: {e}", out_d.display()))?;

    let t0 = Instant::now();
    let fsize = fs::metadata(&ra5f_p).map_err(|e| format!("stat {}: {e}", ra5f_p.display()))?.len();
    let file = File::open(&ra5f_p).map_err(|e| format!("open {}: {e}", ra5f_p.display()))?;

    let resolved_meta_path = if meta_path.is_some() {
        meta_path
    } else if !no_auto_meta {
        auto_discover_meta(&ra5f_p)
    } else {
        None
    };
    let meta_info = match &resolved_meta_path {
        Some(mp) => Some(parse_ra5a_meta_file(mp)?),
        None => None,
    };

    let rec_bytes = detect_ra5f_rec_bytes(&file, fsize, meta_info.as_ref().map_or(0, |m| m.frame_rec_bytes))?;
    let idx = scan_ra5f_index(&file, fsize, rec_bytes)?;
    if idx.frames.is_empty() {
        return Err("no valid RA5F frames found".into());
    }

    let mov_audio = match &mov_path {
        Some(mp) => Some(extract_mov_lpcm_and_tmcd(mp)?),
        None => None,
    };

    let first_ext = idx.frames[0].2.as_ref();
    let (fps_num, fps_den) = if let Some(ref ma) = mov_audio {
        (ma.video_fps_num, ma.video_fps_den)
    } else if let Some((n, d)) = first_ext.and_then(|e| e.fps_rational()) {
        (n, d)
    } else {
        (24000, 1000)
    };
    let fps_val = f64::from(fps_num) / f64::from(fps_den);

    // Exact E3-calibrated A/V sync rule matching pcm_audio_mux.py (supports both O5xxxx.BIN and self-contained RM6E!)
    let first_ft = &idx.frames[0].1;
    let rec_start_t10 = meta_info
        .as_ref()
        .map(|m| m.rec_start_tick10)
        .filter(|&v| v > 0)
        .or_else(|| first_ext.map(|e| e.rec_start_tick10).filter(|&v| v > 0));
    let audio_offset_frames = if let Some(ov) = audio_offset_override {
        ov
    } else if let Some(t0_10) = rec_start_t10 {
        if first_ft.tick10 >= t0_10 && (first_ft.tick10 - t0_10) < 100 {
            let dt10 = first_ft.tick10 - t0_10;
            let dt_s = f64::from(dt10) * 0.01;
            let adj_s = if dt10 >= 12 { dt_s - 0.065 } else { dt_s };
            (adj_s * fps_val).round().max(0.0) as usize
        } else {
            1
        }
    } else if meta_info.is_some() {
        1
    } else {
        0
    };

    let total_valid = idx.frames.len();
    if start_frame >= total_valid {
        return Err(format!("--start-frame {start_frame} >= total valid frames {total_valid}"));
    }
    let end_frame = match max_frames {
        Some(0) => return Err("--max-frames must be positive".into()),
        Some(mf) => start_frame.saturating_add(mf).min(total_valid),
        None => total_valid,
    };
    let work_frames = &idx.frames[start_frame..end_frame];
    check_export_paths(&out_d, &prefix, work_frames.iter().map(|(_, f, _)| u64::from(f.frame_seq)))?;
    let fhdr = FileHeader::for_ra5f(&work_frames[0].1, fps_num, fps_den);
    let (img_w, img_h) = (fhdr.dma_width as usize, fhdr.dma_height as usize);
    let nr_params = nr_mode.params();
    let chunk = if nr_params.is_some() { 8 } else { 1 };
    let mut workers = threads.min(work_frames.len().div_ceil(chunk));
    if let Some(p) = nr_params {
        if img_w < 8 || img_h < 8 || img_w % 2 != 0 || img_h % 2 != 0 {
            return Err("NR requires even Bayer dimensions of at least 8 × 8".into());
        }
        workers = workers.min(nr::worker_limit(img_w * img_h, rec_bytes, p.radius)?);
    }
    let validate = |ft: &Ra5fFooter| -> Result<(), String> {
        if ft.width_px as usize != img_w || ft.height_rows as usize != img_h
            || ft.stride_bytes != fhdr.dma_stride || (ft.stride_bytes as usize) < (img_w * 3).div_ceil(2)
            || (ft.copy_len as usize) > rec_bytes - 64
            || (ft.copy_len.saturating_sub(ft.src_lead) as usize) < img_h * ft.stride_bytes as usize
        {
            return Err(format!("invalid or inconsistent RA5F geometry at frame {}", ft.frame_seq));
        }
        Ok(())
    };
    for (_, ft, _) in work_frames {
        validate(ft)?;
    }
    let baseline_ev_x100 = (baseline_ev * 100.0).round() as i32;

    let wb = idx.export_wb(&file, start_frame, wb_spec)?;
    let wb_q16 = wb.neutral;

    let mut bwf_wav_bytes = 0usize;
    let mut audio_pcm_bytes = 0usize;
    let mut tmcd_start_bcd = 0x0100_0000u32;
    if let Some(ref ma) = mov_audio {
        let start_sample_offset = ((audio_offset_frames as f64) * f64::from(ma.sample_rate) * f64::from(fps_den) / f64::from(fps_num)).round() as usize;
        let pcm = ma.slice_pcm_for_range(start_frame, work_frames.len(), start_sample_offset, fps_num, fps_den);
        audio_pcm_bytes = pcm.len();
        let start_tc_frames = u64::from(ma.tmcd_start_frame) + (audio_offset_frames + start_frame) as u64;
        tmcd_start_bcd = ma.timecode_bcd_for_frame(audio_offset_frames + start_frame);
        bwf_wav_bytes = write_bwf_wav_24bit(
            &out_d.join("audio.wav"),
            &pcm,
            ma.sample_rate,
            ma.channels,
            start_tc_frames,
            fps_num,
            fps_den,
        )?;
    }

    let next_idx = AtomicUsize::new(0);
    let total_in_bytes = AtomicUsize::new(0);
    let total_out_bytes = AtomicUsize::new(0);
    let pdaf_repaired_frames = AtomicUsize::new(0);
    let nr_gated_neighbours = AtomicUsize::new(0);
    let nr_gated_px = AtomicUsize::new(0);
    let le16_len = fhdr.dma_width as usize * fhdr.dma_height as usize * 2;
    let all_frames = &idx.frames[..];

    // Reads, unpacks and (for 8K) PDAF-repairs one frame of the clip into `le16`.
    let load_frame = |abs: usize, rec_buf: &mut Vec<u8>, le16: &mut Vec<u8>| -> Result<bool, String> {
        let (slot, ref ft, _) = all_frames[abs];
        validate(ft)?;
        let off = (slot as u64) * (rec_bytes as u64);
        read_exact_at(&file, rec_buf, off)?;
        let lead = ft.src_lead as usize;
        let copy_len = ft.copy_len as usize;
        if lead > copy_len || copy_len > rec_bytes {
            return Err(format!("corrupt lead/copy_len in seq {}", ft.frame_seq));
        }
        let payload = &rec_buf[lead..copy_len];
        unpack_to_le16_into(&fhdr, payload, le16)?;
        let try_pdaf = match pdaf_repair {
            PdafRepairMode::Force => true,
            PdafRepairMode::Auto => fhdr.fw_format_word == 303 || fhdr.dma_width >= 8000,
            PdafRepairMode::Off => false,
        };
        Ok(try_pdaf
            && ljpeg_sof3::repair_inline_pdaf_8k_le16(
                le16,
                img_w,
                img_h,
                fhdr.active_rect,
                pdaf_repair == PdafRepairMode::Force,
            ))
    };

    // Noise reduction setup: measure the clip's noise from a few frame pairs, then fix the storage encoding.
    let black0 = [256u16; 4];
    let white0 = 4095u32;
    let mut noise_model = nr::NoiseModel::DEFAULT;
    let mut noise_measured = false;
    if nr_params.is_some() {
        let n_all = all_frames.len();
        if n_all >= 2 {
            // Sample the same pairs for a full clip and a seek into it. A bad
            // footer or a break in the sequence disqualifies that pair.
            let hi = n_all - 2;
            let mut picks = vec![0, hi / 3, 2 * hi / 3, hi];
            picks.dedup();
            picks.retain(|&i| idx.consecutive(i));
            let mut rec_buf = vec![0u8; rec_bytes];
            let mut bufs: Vec<(Vec<u8>, Vec<u8>)> = Vec::new();
            for &pk in &picks {
                let mut a = vec![0u8; le16_len];
                let mut b = vec![0u8; le16_len];
                load_frame(pk, &mut rec_buf, &mut a)?;
                load_frame(pk + 1, &mut rec_buf, &mut b)?;
                bufs.push((a, b));
            }
            let pairs: Vec<(&[u8], &[u8])> = bufs.iter().map(|(a, b)| (a.as_slice(), b.as_slice())).collect();
            if let Some(m) = nr::estimate_noise(&pairs, img_w, img_h, black0, white0) {
                noise_model = m;
                noise_measured = true;
            }
        }
    }
    let nr_encoding = nr_params.map(|_| match compression {
        DngCompression::Raw16 => nr::Encoding::linear16(black0[0], white0, noise_model),
        DngCompression::Raw12 => nr::Encoding::curve(black0[0], white0, noise_model, nr_mode.code_step(), 12, 12),
        DngCompression::Sof3 => nr::Encoding::curve(black0[0], white0, noise_model, nr_mode.code_step(), 12, 14),
    });
    // With noise reduction each worker takes a run of consecutive frames so its neighbour window slides.
    let nr_neighbours = AtomicUsize::new(0);

    thread::scope(|s| -> Result<(), String> {
        let mut handles = Vec::with_capacity(workers);
        for _ in 0..workers {
            let fhdr_ref = &fhdr;
            let work_ref = work_frames;
            let out_ref = &out_d;
            let prefix_ref = &prefix;
            let mov_ref = &mov_audio;
            let next_ref = &next_idx;
            let in_ref = &total_in_bytes;
            let out_b_ref = &total_out_bytes;
            let pdaf_ref = &pdaf_repaired_frames;
            let index = &idx;
            let neighbours = &nr_neighbours;
            let gated_ref = &nr_gated_neighbours;
            let gated_px_ref = &nr_gated_px;
            let load_ref = &load_frame;
            let enc_ref = nr_encoding.as_ref();
            handles.push(s.spawn(move || -> Result<(), String> {
                let mut rec_buf = vec![0u8; rec_bytes];
                let mut le16_buf = vec![0u8; le16_len];
                let mut crop_scratch = Vec::new();
                let mut encode_scratch = Vec::new();
                let mut ws = nr_params.map(|_| nr::Workspace::new(img_w, img_h));
                let mut nr_out: Vec<f32> = if nr_params.is_some() { vec![0f32; img_w * img_h] } else { Vec::new() };
                let mut cache: std::collections::VecDeque<(usize, Vec<u8>, bool)> = std::collections::VecDeque::new();
                let mut pool: Vec<Vec<u8>> = Vec::new();
                loop {
                    let base = next_ref.fetch_add(chunk, Ordering::Relaxed);
                    if base >= work_ref.len() {
                        break;
                    }
                    for rel in base..(base + chunk).min(work_ref.len()) {
                        let (_, ref ft, ref ext_opt) = work_ref[rel];
                        let abs = start_frame + rel;
                        if let (Some(p), Some(ws), Some(enc)) = (nr_params.as_ref(), ws.as_mut(), enc_ref) {
                            let (lo, hi) = index.nr_window(abs, p.radius);
                            // Each worker only moves forward, including when it skips chunks.
                            while cache.front().is_some_and(|f| f.0 < lo) {
                                pool.push(cache.pop_front().unwrap().1);
                            }
                            let mut want = cache.back().map_or(lo, |f| f.0 + 1);
                            while want <= hi {
                                let mut buf = pool.pop().unwrap_or_else(|| vec![0u8; le16_len]);
                                let repaired = load_ref(want, &mut rec_buf, &mut buf)?;
                                cache.push_back((want, buf, repaired));
                                want += 1;
                            }
                            let center = abs - lo;
                            if cache[center].2 {
                                pdaf_ref.fetch_add(1, Ordering::Relaxed);
                            }
                            neighbours.fetch_add(hi - lo, Ordering::Relaxed);
                            let frames: Vec<&[u8]> = cache.iter().map(|f| f.1.as_slice()).collect();
                            let (gated, gated_px) = nr::denoise(ws, &frames, center, img_w, img_h, black0, noise_model, p, &mut nr_out);
                            gated_ref.fetch_add(gated, Ordering::Relaxed);
                            gated_px_ref.fetch_add(gated_px, Ordering::Relaxed);
                            enc.encode(&nr_out, &mut le16_buf);
                        } else if load_ref(abs, &mut rec_buf, &mut le16_buf)? {
                            pdaf_ref.fetch_add(1, Ordering::Relaxed);
                        }
                        let tc_bcd = match mov_ref {
                            Some(ma) => ma.timecode_bcd_for_frame(audio_offset_frames + start_frame + rel),
                            None => 0x0100_0000,
                        };
                        let frame_wb = wb.for_frame(ext_opt.as_ref());
                        let frm = FrameHeader::from_ra5f(ft, frame_wb, tc_bcd);
                        let fname = format!("{prefix_ref}_{:06}.dng", ft.frame_seq);
                        let written = write_cinemadng_file(
                            &out_ref.join(fname),
                            fhdr_ref,
                            &frm,
                            &le16_buf,
                            crop_active,
                            baseline_ev_x100,
                            compression,
                            ext_opt.as_ref(),
                            enc_ref,
                            &mut crop_scratch,
                            &mut encode_scratch,
                        )?;
                        in_ref.fetch_add(rec_bytes, Ordering::Relaxed);
                        out_b_ref.fetch_add(written, Ordering::Relaxed);
                    }
                }
                Ok(())
            }));
        }
        for h in handles {
            h.join().map_err(|_| "worker panicked".to_string())??;
        }
        Ok(())
    })?;

    let elapsed = t0.elapsed().as_secs_f64();
    let in_b = total_in_bytes.load(Ordering::Relaxed);
    let out_b = total_out_bytes.load(Ordering::Relaxed);
    let pdaf_n = pdaf_repaired_frames.load(Ordering::Relaxed);
    let in_mb_s = if elapsed > 0.0 { (in_b as f64 / 1e6) / elapsed } else { 0.0 };
    let out_mb_s = if elapsed > 0.0 { (out_b as f64 / 1e6) / elapsed } else { 0.0 };
    let warnings = idx.crc_bad + usize::from(idx.trailing_bytes > 0);
    let meta_str = resolved_meta_path
        .as_ref()
        .map(|p| json_escape(&p.display().to_string()))
        .unwrap_or_default();

    println!(
        "{{\"command\":\"direct-export\",\"ra5f_file\":\"{}\",\"meta_file\":\"{}\",\"out_dir\":\"{}\",\"compression\":\"{}\",\"pdaf_repair\":\"{}\",\"pdaf_repaired_frames\":{},\"frames_exported\":{},\"total_valid_frames\":{},\"rm6e_frames\":{},\"start_frame\":{},\"crc_bad_frames\":{},\"seq_gaps\":{},\"trailing_uncommitted_bytes\":{},\"geometry\":\"{}x{} (stride {})\",\"default_crop\":\"{}x{}\",\"fps\":\"{}/{}\",\"wb_mode\":\"{}\",\"wb_as_shot_neutral\":[{:.6},{:.6},{:.6}],\"baseline_ev\":{:.2},\"color_profile\":\"GFX100II_DUAL_ILLUM_ADOBE_DCP\",\"audio_muxed\":{},\"audio_offset_frames\":{},\"audio_pcm_bytes\":{},\"bwf_wav_bytes\":{},\"tmcd_start_bcd\":\"0x{:08x}\",\"peak_ring_depth\":{},\"warnings\":{},\"output_bytes\":{},\"elapsed_sec\":{:.4},\"input_mb_per_sec\":{:.1},\"output_mb_per_sec\":{:.1},\"threads\":{},\"nr\":\"{}\",\"nr_noise_measured\":{},\"nr_read_noise_dn\":{:.4},\"nr_gain_dn_per_dn\":{:.5},\"nr_code_bits\":{},\"nr_gated_neighbours\":{},\"nr_local_motion_pct\":{:.2}}}",
        json_escape(&ra5f_p.display().to_string()),
        meta_str,
        json_escape(&out_d.display().to_string()),
        compression.as_str(),
        pdaf_repair.as_str(),
        pdaf_n,
        work_frames.len(),
        total_valid,
        idx.rm6e_frames,
        start_frame,
        idx.crc_bad,
        idx.seq_gaps,
        idx.trailing_bytes,
        fhdr.dma_width,
        fhdr.dma_height,
        fhdr.dma_stride,
        fhdr.default_crop_rect[2],
        fhdr.default_crop_rect[3],
        fps_num,
        fps_den,
        wb.name,
        f64::from(wb_q16[0]) / 65536.0,
        f64::from(wb_q16[1]) / 65536.0,
        f64::from(wb_q16[2]) / 65536.0,
        baseline_ev,
        mov_audio.is_some(),
        audio_offset_frames,
        audio_pcm_bytes,
        bwf_wav_bytes,
        tmcd_start_bcd,
        idx.peak_ring_depth,
        warnings,
        out_b,
        elapsed,
        in_mb_s,
        out_mb_s,
        workers,
        if nr_params.is_some() { nr_mode.as_str() } else { "off" },
        noise_measured,
        noise_model.rn,
        noise_model.kg,
        nr_encoding.as_ref().map_or(0, |e| e.bits),
        nr_gated_neighbours.load(Ordering::Relaxed),
        100.0 * nr_gated_px.load(Ordering::Relaxed) as f64
            / (nr_neighbours.load(Ordering::Relaxed) * (img_w / 2) * (img_h / 2)).max(1) as f64
    );
    Ok(())
}

fn create_recovery_output(path: &Path) -> Result<BufWriter<File>, String> {
    // Claim the path atomically: even a different name can alias the input.
    File::options()
        .write(true)
        .create_new(true)
        .open(path)
        .map(BufWriter::new)
        .map_err(|e| match e.kind() {
            std::io::ErrorKind::AlreadyExists => {
                format!(
                    "recover: {} already exists; choose a new output path",
                    path.display()
                )
            }
            _ => format!("recover: cannot create {}: {e}", path.display()),
        })
}

fn run() -> Result<(), String> {
    let args: Vec<String> = env::args().collect();
    if args.len() == 2 && args[1] == "capabilities" {
        println!(r#"{{"direct_export_nr":true,"exclusive_export":true}}"#);
        return Ok(());
    }
    if args.len() < 3 {
        return Err(
            "Usage: fraw-tool <inspect|verify|recover|preview|export-cdng|direct-export> <inputs...> [options]".into(),
        );
    }
    let cmd = args[1].as_str();
    match cmd {
        "direct-export" => cmd_direct_export(&args),
        "inspect" | "verify" => {
            let paths: Vec<PathBuf> = args[2..].iter().map(PathBuf::from).collect();
            if paths.len() == 1 && !is_fraw_v1_file(&paths[0])? {
                return cmd_inspect_or_verify_ra5f(cmd, &paths[0]);
            }
            let (fhdr, _segs, frames, warnings) = scan_segments(&paths, cmd == "inspect")?;
            if cmd == "verify" && frames.is_empty() {
                return Err("verify: no valid FRAW frames found".into());
            }
            let total_dropped: u64 = frames.iter().map(|f| u64::from(f.header.dropped_since_prev)).sum();
            let min_free = frames.iter().map(|f| f.header.pool_free_slots).min().unwrap_or(0);
            let mut seq_gaps = 0u64;
            let mut min_dt_us = u64::MAX;
            let mut max_dt_us = 0u64;
            for w in frames.windows(2) {
                let d = w[1].header.frame_seq.saturating_sub(w[0].header.frame_seq);
                if d != 1 {
                    seq_gaps += d.saturating_sub(1);
                }
                let dt = w[1].header.capture_tick_us.saturating_sub(w[0].header.capture_tick_us);
                min_dt_us = min_dt_us.min(dt);
                max_dt_us = max_dt_us.max(dt);
            }
            if frames.len() < 2 {
                min_dt_us = 0;
            }
            println!(
                "{{\"command\":\"{cmd}\",\"segments\":{},\"frames\":{},\"camera_fw_id\":\"{:#x}\",\"source_tap\":{},\"fw_format_word\":\"{:#x}\",\"dma_width\":{},\"dma_height\":{},\"dma_stride\":{},\"container_bits\":{},\"valid_bits\":{},\"packing\":{},\"cfa\":{},\"fps_num\":{},\"fps_den\":{},\"reported_dropped\":{},\"seq_gaps\":{},\"min_dt_us\":{},\"max_dt_us\":{},\"min_pool_free_slots\":{},\"warnings\":{}}}",
                paths.len(), frames.len(), fhdr.camera_fw_id, fhdr.source_tap, fhdr.fw_format_word,
                fhdr.dma_width, fhdr.dma_height, fhdr.dma_stride, fhdr.container_bits, fhdr.valid_bits,
                fhdr.packing_enum, fhdr.cfa_enum, fhdr.fps_num, fhdr.fps_den,
                total_dropped, seq_gaps, min_dt_us, max_dt_us, min_free, warnings.len()
            );
            Ok(())
        }
        "recover" => {
            let mut inputs = Vec::new();
            let mut out_path: Option<PathBuf> = None;
            let mut i = 2;
            while i < args.len() {
                if args[i] == "-o" && i + 1 < args.len() {
                    out_path = Some(PathBuf::from(&args[i + 1]));
                    i += 2;
                } else {
                    inputs.push(PathBuf::from(&args[i]));
                    i += 1;
                }
            }
            let out_p = out_path.ok_or("recover requires -o <clean.frw>")?;
            if inputs.len() == 1 && !is_fraw_v1_file(&inputs[0])? {
                let fsize = fs::metadata(&inputs[0]).map_err(|e| format!("{e}"))?.len();
                let file = File::open(&inputs[0]).map_err(|e| format!("{e}"))?;
                let meta = auto_discover_meta(&inputs[0]).and_then(|p| parse_ra5a_meta_file(&p).ok());
                let hint = meta.as_ref().map_or(0, |m| m.frame_rec_bytes);
                let rec_bytes = probe_ra5f_rec_bytes(&file, fsize, hint, true)?;
                let mut idx = scan_ra5f_index(&file, fsize, rec_bytes)?;
                // A valid footer CRC alone does not prove that its payload fits
                // the recovered stride. Only copy complete, compatible slots.
                let indexed = idx.frames.len();
                idx.frames.retain(|(_, ft, _)| {
                    let len = ft.copy_len as usize;
                    len > 0 && matches!(rec_bytes.checked_sub(len), Some(64 | 128))
                });
                if idx.frames.is_empty() {
                    return Err("no complete RA5F records to recover".into());
                }
                let mut w = create_recovery_output(&out_p)?;
                let mut buf = vec![0u8; rec_bytes];
                for &(slot, _, _) in &idx.frames {
                    read_exact_at(&file, &mut buf, (slot as u64) * (rec_bytes as u64))?;
                    w.write_all(&buf).map_err(|e| format!("{e}"))?;
                }
                w.flush().map_err(|e| format!("{e}"))?;
                let warnings = idx.crc_bad + (indexed - idx.frames.len()) + usize::from(idx.trailing_bytes > 0);
                println!(
                    "{{\"command\":\"recover\",\"format\":\"RA5F\",\"recovered_frames\":{},\"warnings\":{},\"output\":\"{}\"}}",
                    idx.frames.len(), warnings, json_escape(&out_p.display().to_string())
                );
                return Ok(());
            }
            let (fhdr, segs, frames, warnings) = scan_segments(&inputs, true)?;
            if frames.is_empty() {
                return Err("recover: no valid FRAW frames found".into());
            }
            let mut w = create_recovery_output(&out_p)?;
            let mut hdr_copy = fhdr.raw;
            hdr_copy[0x20..0x24].copy_from_slice(&0u32.to_le_bytes()); // merged segment 0
            let crc = crc32(&hdr_copy[..BLOCK_ALIGN - 4]);
            hdr_copy[BLOCK_ALIGN - 4..BLOCK_ALIGN].copy_from_slice(&crc.to_le_bytes());
            w.write_all(&hdr_copy).map_err(|e| format!("{e}"))?;
            for f in &frames {
                w.write_all(&segs[f.seg_idx][f.hdr_off..f.end_off]).map_err(|e| format!("{e}"))?;
            }
            w.flush().map_err(|e| format!("{e}"))?;
            println!(
                "{{\"command\":\"recover\",\"recovered_frames\":{},\"warnings\":{},\"output\":\"{}\"}}",
                frames.len(), warnings.len(), json_escape(&out_p.display().to_string())
            );
            Ok(())
        }
        "preview" => {
            let input = PathBuf::from(&args[2]);
            let mut frame_idx = 0usize;
            let mut wb_info = None;
            let mut start = 0usize;
            let mut out_path: Option<PathBuf> = None;
            let mut i = 3;
            while i < args.len() {
                if args[i] == "--frame" && i + 1 < args.len() {
                    frame_idx = args[i + 1].parse().map_err(|_| "bad --frame")?;
                    i += 2;
                } else if args[i] == "--wb-info" {
                    wb_info = Some(parse_wb_spec(args.get(i + 1).ok_or("missing --wb-info mode")?)?);
                    i += 2;
                } else if args[i] == "--start-frame" {
                    start = args.get(i + 1).ok_or("missing --start-frame")?
                        .parse().map_err(|_| "bad --start-frame")?;
                    i += 2;
                } else if args[i] == "-o" && i + 1 < args.len() {
                    out_path = Some(PathBuf::from(&args[i + 1]));
                    i += 2;
                } else {
                    i += 1;
                }
            }
            let out_p = out_path.ok_or("preview requires -o <out.ppm>")?;
            if !is_fraw_v1_file(&input)? {
                let fsize = fs::metadata(&input).map_err(|e| format!("{e}"))?.len();
                let file = File::open(&input).map_err(|e| format!("{e}"))?;
                let meta = auto_discover_meta(&input).and_then(|p| parse_ra5a_meta_file(&p).ok());
                let rec_bytes = detect_ra5f_rec_bytes(&file, fsize, meta.as_ref().map_or(0, |m| m.frame_rec_bytes))?;
                let idx = scan_ra5f_index(&file, fsize, rec_bytes)?;
                let (slot, ref ft, ref ext) = *idx.frames.get(frame_idx).ok_or("frame index out of range")?;
                // Report the neutral separately: the PPM stays linear and unbalanced.
                let wb_field = if let Some(spec) = wb_info {
                    let q = idx.export_wb(&file, start, spec)?.for_frame(ext.as_ref());
                    format!(",\"wb_neutral_q16\":{q:?}")
                } else {
                    String::new()
                };
                let mut rec_buf = vec![0u8; rec_bytes];
                read_exact_at(&file, &mut rec_buf, (slot as u64) * (rec_bytes as u64))?;
                let fhdr = FileHeader::for_ra5f(ft, 24000, 1001);
                let frm = FrameHeader::from_ra5f(ft, GFX100II_WB_DAYLIGHT_Q16, 0x0100_0000);
                let le16 = unpack_to_le16(&fhdr, &rec_buf[ft.src_lead as usize..ft.copy_len as usize])?;
                let ppm = render_ppm16(&fhdr, &frm, &le16);
                new_export_file(&out_p)?.write_all(&ppm).map_err(|e| format!("write preview: {e}"))?;
                println!(
                    "{{\"command\":\"preview\",\"format\":\"RA5F\",\"frame_seq\":{},\"output\":\"{}\"{wb_field}}}",
                    ft.frame_seq, json_escape(&out_p.display().to_string())
                );
                return Ok(());
            }
            let (fhdr, segs, frames, _) = scan_segments(&[input], true)?;
            let f = frames.get(frame_idx).ok_or("frame index out of range")?;
            // FRAW v1 export reads the frame header, ignoring RA5F presets.
            let wb_field = if wb_info.is_some() {
                let q = f.header.wb_gains_q16.map(|v| v.max(1));
                format!(",\"wb_neutral_q16\":{q:?}")
            } else {
                String::new()
            };
            let p_off = f.hdr_off + BLOCK_ALIGN;
            let lead = frame_dma_lead_bytes(f.header.flags);
            let payload = &segs[f.seg_idx][p_off + lead..p_off + f.header.payload_bytes as usize];
            let le16 = unpack_to_le16(&fhdr, payload)?;
            let ppm = render_ppm16(&fhdr, &f.header, &le16);
            new_export_file(&out_p)?.write_all(&ppm).map_err(|e| format!("write preview: {e}"))?;
            println!(
                "{{\"command\":\"preview\",\"frame_seq\":{},\"output\":\"{}\"{wb_field}}}",
                f.header.frame_seq, json_escape(&out_p.display().to_string())
            );
            Ok(())
        }
        "export-cdng" => {
            let mut inputs = Vec::new();
            let mut out_dir: Option<PathBuf> = None;
            let mut crop_active = false;
            let mut baseline_ev = 0.0f64;
            let mut compression = DngCompression::Raw16;
            let mut pdaf_repair = PdafRepairMode::Auto;
            let mut threads = thread::available_parallelism().map(|n| n.get()).unwrap_or(4);
            let mut i = 2;
            while i < args.len() {
                if (args[i] == "-o" || args[i] == "--out" || args[i] == "--out-dir") && i + 1 < args.len() {
                    out_dir = Some(PathBuf::from(&args[i + 1]));
                    i += 2;
                } else if args[i] == "--compression" && i + 1 < args.len() {
                    compression = parse_dng_compression(&args[i + 1])?;
                    i += 2;
                } else if args[i] == "--pdaf-repair" && i + 1 < args.len() {
                    pdaf_repair = parse_pdaf_repair_mode(&args[i + 1])?;
                    i += 2;
                } else if args[i] == "--crop-active" {
                    crop_active = true;
                    i += 1;
                } else if args[i] == "--baseline-ev" && i + 1 < args.len() {
                    baseline_ev = args[i + 1].parse::<f64>().map_err(|_| "bad --baseline-ev")?;
                    i += 2;
                } else if args[i] == "--threads" && i + 1 < args.len() {
                    threads = args[i + 1].parse::<usize>().unwrap_or(4).max(1);
                    i += 2;
                } else {
                    inputs.push(PathBuf::from(&args[i]));
                    i += 1;
                }
            }
            let out_d = out_dir.ok_or("export-cdng requires -o <out_dir>")?;
            let t0 = Instant::now();
            let (fhdr, segs, frames, warnings) = scan_segments(&inputs, true)?;
            if frames.is_empty() {
                return Err("export-cdng: no valid FRAW frames found".into());
            }
            fs::create_dir_all(&out_d).map_err(|e| format!("{e}"))?;
            check_export_paths(&out_d, "frame", frames.iter().map(|f| f.header.frame_seq))?;
            let total_payload_bytes: usize = frames.iter().map(|f| f.header.payload_bytes as usize).sum();
            let baseline_ev_x100 = (baseline_ev * 100.0).round() as i32;

            // Concatenate any audio chunks in frame order
            let mut all_audio = Vec::new();
            for f in &frames {
                if let Some((a, b)) = f.audio_range {
                    all_audio.extend_from_slice(&segs[f.seg_idx][a..b]);
                }
            }
            if !all_audio.is_empty() {
                write_wav_24bit(&out_d.join("audio.wav"), &all_audio, 48000, 2)?;
            }

            let workers = threads.min(frames.len().max(1));
            let chunk = frames.len().div_ceil(workers);
            let le16_len = fhdr.dma_width as usize * fhdr.dma_height as usize * 2;
            let total_out_bytes = AtomicUsize::new(0);
            thread::scope(|s| -> Result<(), String> {
                let mut handles = Vec::new();
                for slice in frames.chunks(chunk.max(1)) {
                    let fhdr_ref = &fhdr;
                    let segs_ref = &segs;
                    let out_ref = &out_d;
                    let out_b_ref = &total_out_bytes;
                    handles.push(s.spawn(move || -> Result<(), String> {
                        let mut le16_buf = vec![0u8; le16_len];
                        let mut crop_scratch = Vec::new();
                        let mut encode_scratch = Vec::new();
                        for f in slice {
                            let p_off = f.hdr_off + BLOCK_ALIGN;
                            let lead = frame_dma_lead_bytes(f.header.flags);
                            let payload = &segs_ref[f.seg_idx][p_off + lead..p_off + f.header.payload_bytes as usize];
                            unpack_to_le16_into(fhdr_ref, payload, &mut le16_buf)?;
                            let try_pdaf = match pdaf_repair {
                                PdafRepairMode::Force => true,
                                PdafRepairMode::Auto => fhdr_ref.fw_format_word == 303 || fhdr_ref.dma_width >= 8000,
                                PdafRepairMode::Off => false,
                            };
                            if try_pdaf {
                                let _ = ljpeg_sof3::repair_inline_pdaf_8k_le16(
                                    &mut le16_buf,
                                    fhdr_ref.dma_width as usize,
                                    fhdr_ref.dma_height as usize,
                                    fhdr_ref.active_rect,
                                    pdaf_repair == PdafRepairMode::Force,
                                );
                            }
                            let name = format!("frame_{:06}.dng", f.header.frame_seq);
                            let written = write_cinemadng_file(
                                &out_ref.join(name),
                                fhdr_ref,
                                &f.header,
                                &le16_buf,
                                crop_active,
                                baseline_ev_x100,
                                compression,
                                None,
                                None,
                                &mut crop_scratch,
                                &mut encode_scratch,
                            )?;
                            out_b_ref.fetch_add(written, Ordering::Relaxed);
                        }
                        Ok(())
                    }));
                }
                for h in handles {
                    h.join().map_err(|_| "worker panicked".to_string())??;
                }
                Ok(())
            })?;

            let elapsed = t0.elapsed().as_secs_f64();
            let out_b = total_out_bytes.load(Ordering::Relaxed);
            let mb_s = if elapsed > 0.0 {
                (total_payload_bytes as f64 / 1e6) / elapsed
            } else {
                0.0
            };
            println!(
                "{{\"command\":\"export-cdng\",\"compression\":\"{}\",\"frames\":{},\"warnings\":{},\"audio_bytes\":{},\"output_bytes\":{},\"elapsed_sec\":{:.4},\"input_mb_per_sec\":{:.1},\"threads\":{}}}",
                compression.as_str(), frames.len(), warnings.len(), all_audio.len(), out_b, elapsed, mb_s, workers
            );
            Ok(())
        }
        other => Err(format!("unknown subcommand: {other}")),
    }
}

fn main() {
    if let Err(e) = run() {
        eprintln!("fraw-tool error: {e}");
        std::process::exit(1);
    }
}
