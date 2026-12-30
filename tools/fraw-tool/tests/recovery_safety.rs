//! Exercise the real CLI on synthetic records, never on camera media.
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

// Both formats store a little-endian CRC32 at the end of each header/footer.
fn seal(block: &mut [u8]) {
    let (data, checksum) = block.split_at_mut(block.len() - 4);
    let mut crc = !0u32;
    for &byte in data.iter() {
        crc ^= u32::from(byte);
        for _ in 0..8 {
            crc = (crc >> 1) ^ (0xedb88320 * (crc & 1));
        }
    }
    checksum.copy_from_slice(&(!crc).to_le_bytes());
}

fn ra5f() -> Vec<u8> {
    let mut record = vec![0; 128];
    let footer = &mut record[64..];
    footer[..4].copy_from_slice(b"RA5F");
    footer[4] = 1; // sequence
    footer[24] = 64; // frame bytes
    footer[28] = 64; // copy length
    seal(footer);
    record
}

fn segment(index: u8) -> Vec<u8> {
    const BLOCK: usize = 4096;
    let mut data = vec![0; 4 * BLOCK]; // file header, frame header, payload, commit
    data[..8].copy_from_slice(b"FRAW\0\0\x01\0");
    data[0x20] = index;
    seal(&mut data[..BLOCK]);
    let header = &mut data[BLOCK..2 * BLOCK];
    header[..4].copy_from_slice(b"FRMH");
    header[8] = index + 1;
    for offset in [0x1c, 0x20, 0x24] {
        header[offset..offset + 4].copy_from_slice(&(BLOCK as u32).to_le_bytes());
    }
    seal(header);
    let footer = &mut data[4 * BLOCK - 64..];
    footer[..4].copy_from_slice(b"FRME");
    footer[8] = index + 1;
    footer[48..52].copy_from_slice(&(BLOCK as u32).to_le_bytes());
    seal(footer);
    data
}

struct Clip {
    dir: PathBuf,
    inputs: Vec<&'static str>,
    expected: Vec<u8>,
}

impl Clip {
    fn recover(&self, output: &Path) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_fraw-tool"));
        cmd.current_dir(&self.dir)
            .arg("recover")
            .args(&self.inputs)
            .arg("-o")
            .arg(output);
        cmd
    }
}

fn both_formats(test: impl Fn(&Clip, &Path)) {
    run_cases(false, test);
}

fn run_cases(partial: bool, test: impl Fn(&Clip, &Path)) {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    for segmented in [false, true] {
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        let dir = Path::new(env!("CARGO_TARGET_TMPDIR"))
            .join(format!("recover-{}-{nonce}-{id}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let (inputs, expected) = if segmented {
            fs::write(dir.join("first.frw"), segment(0)).unwrap();
            let merged = [segment(0).as_slice(), &segment(1)[4096..]].concat();
            (vec!["first.frw", "input.frw"], merged)
        } else {
            (vec!["input.frw"], ra5f())
        };
        let mut data = if segmented { segment(1) } else { ra5f() };
        if partial {
            data.extend_from_slice(b"incomplete tail");
        }
        fs::write(dir.join("input.frw"), &data).unwrap();
        let clip = Clip {
            dir,
            inputs,
            expected,
        };
        test(&clip, &clip.dir.join("out.frw"));
        assert!(
            fs::read(clip.dir.join("input.frw")).unwrap() == data,
            "input modified: {:?}",
            clip.inputs
        );
        if segmented {
            assert!(fs::read(clip.dir.join("first.frw")).unwrap() == segment(0));
        }
    }
}

fn assert_conflict(result: Output) {
    let msg = String::from_utf8_lossy(&result.stderr);
    assert!(!result.status.success(), "{result:?}");
    assert!(msg.contains("already exists"), "{msg}");
}

fn check_recovery(clip: &Clip, out: &Path) {
    let result = clip.recover(out).output().unwrap();
    assert!(result.status.success(), "{result:?}");
    assert!(fs::read(out).unwrap() == clip.expected);
}

#[test]
fn recovers_to_new_file() {
    both_formats(check_recovery);
}

#[test]
fn drops_only_the_incomplete_tail() {
    run_cases(true, check_recovery);
}

#[test]
fn refuses_input_as_output() {
    both_formats(|c, _| assert_conflict(c.recover(Path::new("input.frw")).output().unwrap()));
}

#[test]
fn refuses_absolute_alias_of_relative_input() {
    both_formats(|c, _| assert_conflict(c.recover(&c.dir.join("input.frw")).output().unwrap()));
}

#[test]
fn preserves_unrelated_output() {
    both_formats(|c, out| {
        fs::write(out, b"prior output").unwrap();
        let result = c.recover(out).output().unwrap();
        assert!(fs::read(out).unwrap() == b"prior output");
        assert_conflict(result);
    });
}

#[test]
fn refuses_hard_link_to_input() {
    both_formats(|c, out| {
        fs::hard_link(c.dir.join("input.frw"), out).unwrap();
        assert_conflict(c.recover(out).output().unwrap());
    });
}

#[cfg(unix)]
#[test]
fn refuses_symlink_to_input() {
    both_formats(|c, out| {
        std::os::unix::fs::symlink("input.frw", out).unwrap();
        assert_conflict(c.recover(out).output().unwrap());
        assert!(out.is_symlink());
    });
}

#[test]
fn only_one_writer_can_claim_the_output() {
    both_formats(|c, out| {
        let start = || {
            c.recover(out)
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap()
        };
        let (a, b) = (start(), start());
        let (a, b) = (a.wait_with_output().unwrap(), b.wait_with_output().unwrap());
        assert_ne!(a.status.success(), b.status.success());
        assert_conflict(if a.status.success() { b } else { a });
        assert!(fs::read(out).unwrap() == c.expected);
    });
}

fn empty_fraw(cmd: &str) {
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR"))
        .join(format!("empty-{cmd}-{nonce}-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let mut corrupt = segment(0);
    corrupt[4096 + 100] ^= 1; // bad FRMH CRC, not a header-only clip
    for bytes in [&segment(0)[..4096], &corrupt[..]] {
        let path = dir.join("empty.frw");
        fs::write(&path, bytes).unwrap();
        let invoke = |name: &str| {
            let mut command = Command::new(env!("CARGO_BIN_EXE_fraw-tool"));
            command.current_dir(&dir).args([name, "empty.frw"]);
            if matches!(name, "recover" | "export-cdng") {
                command.args(["-o", "result"]);
            }
            command.output().unwrap()
        };
        let inspect = invoke("inspect");
        assert!(inspect.status.success());
        assert!(String::from_utf8_lossy(&inspect.stdout).contains("\"frames\":0,"));
        let r = invoke(cmd);
        assert!(!r.status.success(), "{cmd}: {r:?}");
        if cmd != "verify" || bytes.len() == 4096 {
            assert!(String::from_utf8_lossy(&r.stderr).contains("no valid FRAW frames"));
        }
        assert!(!dir.join("result").exists());
        assert!(fs::read(path).unwrap() == bytes);
    }
}

#[test]
fn cannot_recover_empty_fraw() {
    empty_fraw("recover");
}

#[test]
fn cannot_export_empty_fraw() {
    empty_fraw("export-cdng");
}

#[test]
fn cannot_verify_empty_fraw() {
    empty_fraw("verify");
}
