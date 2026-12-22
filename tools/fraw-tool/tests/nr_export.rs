//! Small synthetic XP5 RAW12 clips exercise the actual converter, without camera media.
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::SystemTime;

fn record(seq: u32, level: u16, bad: bool) -> Vec<u8> {
    let pair = [
        level as u8,
        ((level >> 8) | (level << 4)) as u8,
        (level >> 4) as u8,
    ];
    let mut raw = pair.repeat(64 * 48 / 2);
    let mut f = [0u8; 64];
    f[..4].copy_from_slice(b"RA5F");
    for (offset, v) in [
        (4, seq),
        (24, raw.len() as u32),
        (28, raw.len() as u32),
        (32, 64 | (48 << 16)),
        (36, 96),
        (40, 348),
    ] {
        f[offset..offset + 4].copy_from_slice(&v.to_le_bytes());
    }
    let mut crc = !0u32;
    for &v in &f[..60] {
        crc ^= u32::from(v);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb88320 * (crc & 1));
        }
    }
    f[60..].copy_from_slice(&(!crc ^ bad as u32).to_le_bytes());
    raw.extend(f);
    raw
}

struct Fixture(PathBuf);
impl Fixture {
    fn new(records: &[(u32, u16, bool)]) -> Self {
        static ID: AtomicU32 = AtomicU32::new(0);
        let nanos = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!(
            "nr-{}-{}-{}",
            std::process::id(),
            nanos,
            ID.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        let clip: Vec<u8> = records
            .iter()
            .flat_map(|&(n, x, bad)| record(n, x, bad))
            .collect();
        fs::write(dir.join("input.frw"), clip).unwrap();
        Self(dir)
    }
    fn run(&self, out: &str, args: &[&str]) -> Output {
        Command::new(env!("CARGO_BIN_EXE_fraw-tool"))
            .current_dir(&self.0)
            .args(["direct-export", "input.frw", "-o", out])
            .args(args)
            .output()
            .unwrap()
    }
    fn ok(&self, out: &str, args: &[&str]) -> String {
        let r = self.run(out, args);
        assert!(r.status.success(), "{}", String::from_utf8_lossy(&r.stderr));
        String::from_utf8(r.stdout).unwrap()
    }
    fn frame(&self, out: &str, seq: u32) -> Vec<u8> {
        fs::read(self.0.join(out).join(format!("frame_{seq:06}.dng"))).unwrap()
    }
}
#[test]
fn windows_end_at_missing_or_invalid_records() {
    let reference = Fixture::new(&[(1, 512, false)]);
    let options = ["--nr", "standard", "--max-frames", "1"];
    reference.ok("nr", &options);
    let expected = reference.frame("nr", 1);
    for tail in [
        vec![(101, 513, false)],
        vec![(2, 512, true), (3, 513, false)],
        vec![(9, 512, true), (2, 513, false)],
    ] {
        let mut frames = vec![(1, 512, false)];
        frames.extend(tail);
        let f = Fixture::new(&frames);
        f.ok("nr", &options);
        assert!(f.frame("nr", 1) == expected);
    }
    let valid = Fixture::new(&[(1, 512, false), (2, 513, false)]);
    valid.ok("nr", &options);
    assert!(valid.frame("nr", 1) != expected);
}
#[test]
fn cached_pdaf_is_counted_once_per_exported_frame() {
    let f = Fixture::new(
        &(1..=18)
            .map(|i| (i, 512 + (i % 3) as u16, false))
            .collect::<Vec<_>>(),
    );
    for n in ["1", "2"] {
        let j = f.ok(
            n,
            &["--nr", "strong", "--threads", n, "--pdaf-repair", "force"],
        );
        assert!(j.contains("\"pdaf_repaired_frames\":18,"), "{j}");
    }
    for n in 1..=18 {
        assert!(f.frame("1", n) == f.frame("2", n));
    }
    let j = f.ok(
        "seek",
        &[
            "--nr",
            "strong",
            "--threads",
            "32",
            "--pdaf-repair",
            "force",
            "--start-frame",
            "8",
            "--max-frames",
            "1",
        ],
    );
    assert!(j.contains("\"threads\":1,") && j.contains("\"pdaf_repaired_frames\":1,"));
    assert!(f.frame("seek", 9) == f.frame("1", 9));
}
#[test]
fn off_and_default_match_for_every_encoding() {
    let f = Fixture::new(&[(1, 512, false), (2, 514, false)]);
    for c in ["raw12", "raw16", "sof3"] {
        let name = format!("off_{c}");
        f.ok(c, &["--compression", c]);
        f.ok(&name, &["--compression", c, "--nr", "off"]);
        for i in 1..=2 {
            assert!(f.frame(c, i) == f.frame(&name, i));
        }
        for mode in ["standard", "strong"] {
            let dest = format!("{mode}_{c}");
            let report = f.ok(&dest, &["--compression", c, "--nr", mode]);
            let bits = match c {
                "raw12" => 12,
                "raw16" => 16,
                _ => 14,
            };
            assert!(report.contains(&format!("\"nr_code_bits\":{bits},")));
            assert!(f.frame(&dest, 1) != f.frame(c, 1));
        }
    }
}
#[test]
fn collisions_abort_before_new_frames_and_keep_old_content() {
    let f = Fixture::new(&[(1, 512, false), (2, 513, false)]);
    fs::create_dir(f.0.join("out")).unwrap();
    fs::write(f.0.join("out/frame_000002.dng"), b"keep").unwrap();
    assert!(!f.run("out", &["--nr", "strong"]).status.success());
    assert!(!f.0.join("out/frame_000001.dng").exists());
    assert_eq!(f.frame("out", 2), b"keep");
    for args in [
        ["--nr", "unknown"],
        ["--prefix", "../input"],
        ["--max-frames", "0"],
    ] {
        assert!(!f.run("other", &args).status.success());
    }
    let dup = Fixture::new(&[(1, 512, false), (1, 513, false)]);
    assert!(!dup.run("out", &[]).status.success());
}
#[test]
fn reject_experimental_dng_reprocessing() {
    let f = Fixture::new(&[(1, 512, false)]);
    f.ok("original", &[]);
    let before = f.frame("original", 1);
    let r = Command::new(env!("CARGO_BIN_EXE_fraw-tool"))
        .current_dir(&f.0)
        .args(["nr-dng", "original", "-o", "original"])
        .output()
        .unwrap();
    assert!(!r.status.success());
    assert!(before == f.frame("original", 1));
}

#[test]
fn large_record_with_a_footer_spanning_two_blocks() {
    use std::io::{Seek, SeekFrom, Write};
    let f = Fixture::new(&[]);
    let path = f.0.join("input.frw");
    let mut file = fs::OpenOptions::new().write(true).open(&path).unwrap();
    let offset = 55 * 1024 * 1024 - 32;
    let mut footer = [0u8; 64];
    footer[..4].copy_from_slice(b"RA5F");
    footer[4] = 1;
    footer[28..32].copy_from_slice(&(offset as u32).to_le_bytes());
    let mut crc = !0u32;
    for &byte in &footer[..60] {
        crc ^= u32::from(byte);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb88320 * (crc & 1));
        }
    }
    footer[60..].copy_from_slice(&(!crc).to_le_bytes());
    file.seek(SeekFrom::Start(offset)).unwrap();
    file.write_all(&footer).unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_fraw-tool"))
        .arg("inspect")
        .arg(path)
        .output()
        .unwrap();
    assert!(out.status.success(), "{out:?}");
    assert!(String::from_utf8(out.stdout)
        .unwrap()
        .contains("\"frames\":1,"));
}
