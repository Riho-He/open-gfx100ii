# open-gfx100ii

[简体中文](./README.md) | **English** | [Changelog](./CHANGELOG.md)

![open-gfx100ii R3 4-in-1 Video Quartet Overview](./docs/assets/01-overview-en.svg)

> **Open-source, RAM-only (Slot 2) firmware enhancements for the FUJIFILM GFX100 II.**  
> **v0.2.1 — The 4-in-1 Video Quartet (`r3`)**: **True 4:3 Open Gate 24P**, **8K `1×1` → 4K 30P Hardware Oversampling**, **Reload-Safe 180° Shutter Angle Auto-Follow**, and **30 fps Fast Waveform (`30 ms`)**, running **together on a single Slot 2 SD card** with **zero NOR Flash / NVRAM writes**.<br>
> **Firmware status**: `v2.50` is fully camera-verified; `v2.51` full builds (Open Gate / R2 / R3 / Fast Waveform) are in **testing status** (**Unicorn ARM64 emulator & byte-exact CRC32 audits passed**, pending real-camera verification).  
> **Power off and eject the Slot 2 card to return immediately to 100% stock firmware.**
>
> 🤖 **Not a developer?** → [**Copy our AI Agent Guided Deployment Prompt (`DEPLOY_PROMPT.md`, CN)**](./DEPLOY_PROMPT.md)  
> 🏆 **Want detailed benchmarks & verified specs?** → [**Read the Achievements Showcase (`ACHIEVEMENTS.md`)**](./ACHIEVEMENTS.md)

---

## 1. Feature Summary

| Module | Replaced Stock Mode | Active CMOS Area & Scope | Verified Output | Firmware | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Open Gate 24P**<br>(`opengate-24p`) | **Replaces `35mm (4.8K 3:2)` @ `23.98P / 24.00P`**<br>*(LCD menu label stays `35mm 4.8K 3:2`)* | **GF `1.00×`** (`≈ 43.3 × 32.5 mm`, **`1,407 mm²`**, **97.8%** of full GFX 4:3 / **1.63×** FF 3:2, `≈ 0.80×` 35mm eq.) | True **3840×2880 (4:3)** at **23.98P & 24.00P** (`0.000 ppm` dual-HTS), full **PDAF**, zero **S1/AF-ON** FOV jump, native in-camera playback, ProRes HQ/422/LT | `v2.50` / `v2.51` | **`v2.50` Verified**<br>`v2.51` Testing (emulator passed, pending camera) |
| **8K `1×1` → 4K Oversampling**<br>(`oversampled-4k`) | **Replaces `Premista (5.4K 17:9)` @ `23.98–29.97P`**<br>*(LCD menu label stays `Premista 5.4K`)* | **APS-H** — **GF `1.52×`** (`1.5167×`) / **`1.25×` 35mm eq.** (`28.9 × 16.2 mm`, **`469 mm²`**, diag `33.1 mm`; **32.6%** of GFX 4:3, **43.5%** of GFX 16:9, **1.35×** Super35, **1.51×** APS-C) | Unmodified stock `SPI 12` **7680×4320 `1×1`** full-pixel readout → **3840×2160** (`2.000×` integer hardware RZL2 downscale), **23.98 / 24 / 25 / 29.97P**, **H.265 4:2:2 10-bit** & **ProRes**, native 4K playback | `v2.50`, `v2.51` | **Verified** |
| **180° Shutter Angle Follow**<br>(`shutter-180`) | **Replaces NO resolution slot** — global in Movie **S / M** manual shutter (HF Flickerless OFF, High Speed Rec OFF) | Works across **all** stock & modded video modes | Auto-tracks **180° shutter** on FPS change (`23.98/24→1/48`, `25→1/50`, `29.97→1/60`, `50→1/100`, `59.94→1/120`), preserves manual dial override, survives menu-exit parameter rebuilds via volatile RAM (`0x01DF5FFC`) | `v2.50`, `v2.51` | **Verified** |
| **Fast Waveform — 30 fps**<br>(`fast-waveform`) | **Replaces NO shooting mode** — accelerates stock **white Waveform** via the native menu (no new toggle / UI text changes) | Works across **all** stock & modded video modes *(white Waveform only; Parade & Vectorscope stay stock `200 ms`)* | Clamps refresh interval from stock **`200 ms` (~5 fps)** down to **`30 ms` (up to `30 fps`** — `30 fps` @ 30/60 Hz input, `24 fps` @ 24 Hz; **6× stock**); preserves all 4 layouts, 17 stock calc params, busy guard, resource-failure retry, 32-bit timer wraparound, OFF bypass & 32-byte boot fingerprint guard (`0` FP/SIMD) | `v2.50` / `v2.51` | **`v2.50` Verified**<br>`v2.51` Testing (emulator passed, pending camera) |
| **R3 4-in-1 Video Quartet**<br>(`r3`, Default) | **All 4 active together on ONE card**; all other stock modes untouched (`8K`, `DCI 8K`, `4K HQ`, `4K`, `DCI 4K`, `FHD`, Stills) | **Open Gate 4:3** + **APS-H 8K→4K** + **180° Shutter** + **30 fps Waveform** all active on one Slot 2 SD card | Zero-conflict coexistence in `908` Section 4 words (`552 B` cave still free), `0` FP/SIMD instructions, `0` NOR/NVRAM writes, full 4-module Unicorn + byte-exact SD audit verified | `v2.50` / `v2.51` | **`v2.50` Verified**<br>`v2.51` Testing (emulator passed, pending camera) |

> **Why do the menu names stay `35mm 4.8K 3:2` and `Premista 5.4K`?**  
> To stay minimal and 100% safe across all camera languages, these patches do **not** modify Fujifilm's UI text strings. Instead, they hijack two rarely used cinema-crop slots (`35mm 4.8K 3:2` and `Premista 5.4K`) while leaving every everyday mode (**`8K`**, **`DCI 8K`**, **`4K HQ`**, **`4K`**, **`DCI 4K`**, **`FHD`**, and all **Still Photo** modes) **100% untouched**. See [Section 2](#2-on-camera-usage--slot-mapping) below for step-by-step selection instructions.
>
> **Building for `v2.51` (Testing Status — Emulator Verified)**  
> `--fw-version 2.51` now supports **`opengate-24p`**, **`r2`**, and **`r3`** (plus standalone `fast-waveform`, `oversampled-4k`, and `shutter-180`, which do not require `ETERNA_GXUP0009.DAT`). The `v2.51` Open Gate / R2 / R3 and Fast Waveform builds are marked as **testing status**: **dual-version Unicorn ARM64 emulation and byte-exact CRC32 audits passed, pending real-camera testing**. Start with standalone `opengate-24p` first to confirm recording, AF, and playback before trying `r2` / `r3`. The default remains `v2.50` R3 (all six `v2.50` manifests remain byte-identical); never mix boot files across firmware versions.

### Active CMOS Area Reference (GFX100 II `3.76 µm` Pitch)

![GFX100 II Active CMOS Area Proportional Overlay](./docs/assets/02-sensor-areas-en.svg)

| Format | Active Pixels | Physical Size | Diagonal | Active Area | Crop vs GFX | 35mm Eq. Crop | Area Comparison |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **GFX100 II Full 4:3** (Ref) | `11648 × 8736` | `43.8 × 32.9 mm` | `54.8 mm` | `1,439 mm²` | `1.00×` | `0.79×` | 100% GFX 4:3 (`1.67×` FF 3:2) |
| **Open Gate 4:3 (23.98 / 24P)** | `11520 × 8640` (3×3 → `3840×2880`) | **`43.3 × 32.5 mm`** | **`54.2 mm`** | **`1,407 mm²`** | **`1.00×`** (GF) | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** FF 3:2 |
| **8K `1×1` → 4K Oversampling** | `7680 × 4320` (`1×1` → `3840×2160`) | **`28.9 × 16.2 mm`** | **`33.1 mm`** | **`469 mm²`** | **`1.52×`** (`1.5167×`) | **`1.25×`** (**APS-H**) | **32.6%** GFX 4:3 / **43.5%** GFX 16:9 / **64.3%** FF 16:9 / **1.35×** Super35 / **1.51×** APS-C |
| *35mm Full Frame 16:9 (Ref)* | — | `36.0 × 20.25 mm` | `41.3 mm` | `729 mm²` | `1.22×` | `1.00×` | Reference 16:9 Full Frame |
| *Super35 / APS-C 16:9 (Ref)* | — | `24.9×14.0` / `23.5×13.2 mm` | `28.6` / `27.0 mm` | `349` / `311 mm²` | `1.76×` / `1.86×` | `1.45×` / `1.53×` | Smaller than 8K `1×1` APS-H |

---

## 2. On-Camera Usage & Slot Mapping

![Slot 2 3-Step Cold Boot and On-Camera Menu Mapping](./docs/assets/03-usage-boot-en.svg)

Once your Slot 2 SD card is prepared, boot into volatile RAM mode in 4 steps:

1. Switch the camera **OFF**, then **remove and reinsert the battery** (critical if `HIGH PERFORMANCE` / `QUICK START` sleep mode is enabled).
2. Insert the boot SD card into **Slot 2** (SD slot, not Slot 1 CFexpress).
3. **Press and hold the Rear Command Dial (click inward) + `AF-ON`**, then switch the camera **ON**.
4. Release the buttons once the switch is ON. All modules are now active in RAM until power-off; eject the Slot 2 card or boot normally to return immediately to 100% stock firmware.

After booting, select each feature directly from the unmodified stock menu:

| Feature | Replaced Stock Slot | How to Turn It On | How to Confirm It Is Active |
| :--- | :--- | :--- | :--- |
| **Open Gate 4:3**<br>(`3840×2880`, GF `1.00×`) | **`35mm (4.8K 3:2)`**<br>(`23.98P` & `24.00P`) | **MOVIE** → `MOVIE SETTING` → `MOVIE MODE` → select **`35mm` / `4.8K (3:2)`** → choose **`23.98P`** or **`24.00P`** (Apple ProRes 422 / LT / HQ) | LiveView switches to **full medium-format 4:3 FOV** (no 35mm crop, zero S1/AF-ON FOV jump); recorded file is **`3840×2880` (4:3)** and plays back natively on-camera |
| **8K `1×1` → 4K Oversampling**<br>(`3840×2160`, APS-H `1.52×`) | **`Premista (5.4K 17:9)`**<br>(`23.98 / 24 / 25 / 29.97P`) | **MOVIE** → `MOVIE SETTING` → `MOVIE MODE` → select **`Premista` / `5.4K`** → choose **`23.98P` / `24P` / `25P` / `29.97P`**, codec **H.265 4:2:2 10-bit** (SD card) or **ProRes** | LiveView switches from `17:9` to **`16:9`** at the exact stock `8K` APS-H FOV (`1.52×` GF / `1.25×` 35mm); recorded file is standard **`3840×2160` 4K** with native 4K playback |
| **180° Shutter Angle Follow**<br>(`1/48 .. 1/120`) | **None** *(global across all video modes)* | **MOVIE** → **S** or **M** mode → **Manual shutter** → set **High-Frequency Flickerless = OFF** & **High Speed Rec = OFF** → change movie frame rate | Switching FPS automatically tracks `23.98/24→1/48`, `25→1/50`, `29.97→1/60`, `50→1/100`, `59.94→1/120`; manual shutter dial overrides & holds at that FPS; exiting menus keeps the followed shutter |
| **Fast Waveform — 30 fps**<br>(`30 ms`, included in **R3** & standalone) | **None** *(uses native Waveform menu)* | Enable stock **White Waveform** in **`DISP. CUSTOM SETTING`** (all 4 sizes & positions work natively in any video mode) | White Waveform responds smoothly at up to **30 fps** (`30 ms`, **6×** stock 5 fps / `200 ms`); exposure readout, appearance, 4 layouts, busy guard & Parade/Vectorscope (`200 ms`) stay 100% stock |

- **100% untouched stock modes**: **`8K (16:9)`**, **`DCI 8K (17:9)`**, **`4K HQ`**, **`4K (16:9)`**, **`DCI 4K (17:9)`**, **`FHD`**, **RGB Parade & Vectorscope (`200 ms`)**, and **all Still Photography modes**.

---

## 3. Clean-Room & Safety Design

1. **Zero Vendor Binaries Distributed**  
   This repository contains **source code and recipes only**. It does **not** include any FUJIFILM `.DAT` updaters, decompressed firmware dumps, `ffboot.bin` / `marble_init.bin` images, or pre-generated `.ram_patches.json` files. All patch manifests are synthesized locally on your own machine from official `.DAT` updaters you download directly from FUJIFILM.
2. **100% RAM-Only Boot (Slot 2)**  
   Patches execute solely in volatile camera DRAM loaded from **SD Card Slot 2** via [`fujimod`](https://github.com/justjake/fujimod) SD-boot v1. Internal NOR Flash and NVRAM are never written. Power off and eject the Slot 2 card (or power on normally without the boot key combo) to return immediately to 100% stock firmware.
3. **Strict Verification Gates**
   - Every emitted AArch64 instruction is round-trip verified via **Capstone** and checked for **zero FP/AdvSIMD instructions**.
   - Every stock instruction/table offset (including Fast Waveform's boot-time 32-byte Section 5 fingerprint) is strictly validated against SHA-256-verified official `.DAT` streams before patching.
   - Optional Slot 2 SD card packaging performs a **byte-exact diff audit** on `ffboot.bin` (0 unapproved bytes allowed) and **CRC32 verification** on `marble_init.bin`.

---

## 4. Quick Start — One-Command Local Build

### Prerequisites

- **Python 3.10+** (`capstone`, `pyelftools`)
- **`clang`** with AArch64 assembler support (needed to assemble `src/shutter_180/follow.S` and `src/fast_waveform/wave.S`; on macOS: `xcode-select --install`, on Linux: `sudo apt install clang`, on Windows: `winget install LLVM.LLVM` or WSL2)
- **Rust `>= 1.88`** (`cargo` / `rustc`, edition 2024 — only required in Step 3 to build the external `gfx100ii-sd-card` packager binary from upstream `justjake/fujimod`)
- Official FUJIFILM `.DAT` updaters placed in a local `firmware/` folder (gitignored):
  - **Required for `v2.50` targets (`r3`, `r2`, `fast-waveform`, `oversampled-4k`, `shutter-180`, `opengate-24p`)**: `GFX100II_v2.50_GXUP0006.DAT` (SHA-256 `b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1`)
  - **Required for all v2.51 targets** — `GFX100II_v2.51_GXUP0006.DAT` (SHA-256 `cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59`)
- **For either camera version**, `opengate-24p`, `r2`, `r3` and `all` also need one [official GFX ETERNA 55 updater](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/). Keep the filename `GXUP0009.DAT`. Standalone `fast-waveform`, `oversampled-4k` and `shutter-180` builds skip this file.
  - v1.20 · SHA-256 `342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3`
  - v1.10 · SHA-256 `d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193`

The builder verifies the file contents and prefers v1.20 when both versions are present. Use `--eterna-dat <path>` to select a specific file. Both versions supply identical data for all nine Open Gate rows. Keep the ETERNA file on your computer. Never install it on a GFX100 II. Set `--fw-version` to the camera firmware version (2.50 or 2.51).

### Step 1: Install Python Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Step 2: Build Patch Manifests Locally

```bash
# Default: build the unified R3 4-in-1 Video Quartet (Open Gate 24P + 8K->4K + 180° Shutter + 30 fps Fast Waveform) for v2.50
python3 build.py --target r3 --firmware-dir firmware --out-dir build

# Build standalone 30 fps Fast Waveform (30 ms) for v2.50 or v2.51 (no ETERNA .DAT needed)
python3 build.py --target fast-waveform --fw-version 2.50 --firmware-dir firmware --out-dir build
python3 build.py --target fast-waveform --fw-version 2.51 --firmware-dir firmware --out-dir build

# Build all v2.50 standalone manifests + R2 Trio + R3 4-in-1 Quartet at once
python3 build.py --target all --fw-version 2.50 --firmware-dir firmware --out-dir build

# v2.51 standalone OG and all six manifests (both require ETERNA)
python3 build.py --target opengate-24p --fw-version 2.51 --firmware-dir firmware --out-dir build
python3 build.py --target all --fw-version 2.51 --firmware-dir firmware --out-dir build
```

Generated manifests and a SHA-256 build receipt are written to `./build/` (gitignored):
- `build/r3_video_quartet_v250.ram_patches.json` / `r3_video_quartet_v251.ram_patches.json` *(`908` words — unified 4-in-1 single-card default)*
- `build/r2_video_trio_v250.ram_patches.json` / `r2_video_trio_v251.ram_patches.json` *(`868` words — previous 3-in-1 bundle)*
- `build/fast_waveform_v250.ram_patches.json` / `fast_waveform_v251.ram_patches.json` *(`45` words — standalone 30 ms / up to 30 fps)*
- `build/opengate_24p_v250.ram_patches.json` / `opengate_24p_v251.ram_patches.json`
- `build/oversampled_4k_v250.ram_patches.json` / `oversampled_4k_v251.ram_patches.json`
- `build/shutter_180_v250.ram_patches.json` / `shutter_180_v251.ram_patches.json`

### Step 3: Build External Packager & Package Slot 2 RAM-Only SD Card

`build.py --sd-card --packager` invokes an external `fujimod-recovery` CLI binary with the contract `<packager> sd-boot-v1-startup <recipe.json> <GXUP0006.DAT> <out_dir> [--ram-patches <patch.json>]` (emitting only `ffboot.bin` and `marble_init.bin`). Because upstream [`justjake/fujimod`](https://github.com/justjake/fujimod)'s built-in `fujimod-sd-card` CLI only looks up bundled catalog IDs (`Recipe::bundled`) rather than external recipe JSON paths, build a minimal external wrapper binary inside your own local clone of `justjake/fujimod` first (note: upstream `fujimod` is licensed separately under GPL-2.0-only, is not bundled in this repository, and is invoked externally as a standalone subprocess):

1. Clone upstream `justjake/fujimod` outside `open-gfx100ii` (verified compatible with commit `98e18fe`):

```bash
git clone https://github.com/justjake/fujimod.git
```

2. Save the minimal wrapper below as `fujimod/crates/recovery/src/bin/gfx100ii-sd-card.rs` (for local compilation inside your `justjake/fujimod` workspace under its upstream license):

<details>
<summary>Show <code>fujimod/crates/recovery/src/bin/gfx100ii-sd-card.rs</code> (56 lines)</summary>

```rust
use fujimod_recovery::ram_patch::RamPatches;
use fujimod_recovery::{Recipe, StartupOptions, StartupStop};
use std::{env, fs, path::PathBuf};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.len() < 4 || args[0] != "sd-boot-v1-startup" {
        return Err(
            "Usage: gfx100ii-sd-card sd-boot-v1-startup <recipe.json> <GXUP0006.DAT> <out_dir> [--ram-patches <file>]"
                .into(),
        );
    }
    let recipe_path = &args[1];
    let dat_path = &args[2];
    let out_dir = PathBuf::from(&args[3]);
    let mut ram_patches_path: Option<PathBuf> = None;
    let mut i = 4;
    while i < args.len() {
        match args[i].as_str() {
            "--ram-patches" => {
                i += 1;
                ram_patches_path = Some(PathBuf::from(
                    args.get(i).ok_or("missing --ram-patches path")?,
                ));
            }
            other => return Err(format!("unknown flag: {other}").into()),
        }
        i += 1;
    }

    let recipe: Recipe = serde_json::from_str(&fs::read_to_string(recipe_path)?)?;
    let source = fs::read(dat_path)?;
    let options = StartupOptions {
        stop: StartupStop::Continue,
        ..StartupOptions::default()
    };
    let files = if let Some(patches_path) = &ram_patches_path {
        let patches = RamPatches::read(patches_path)?;
        recipe.build_startup_with_ram_patches(&source, options, &patches)?
    } else {
        recipe.build_startup_with_options(&source, options)?
    };

    if out_dir.exists() {
        return Err(format!("output directory already exists: {}", out_dir.display()).into());
    }
    fs::create_dir_all(&out_dir)?;
    for file in files
        .into_iter()
        .filter(|f| !f.name.eq_ignore_ascii_case(&recipe.update_filename))
    {
        fs::write(out_dir.join(&file.name), &file.bytes)?;
    }
    Ok(())
}
```

</details>

3. Compile only the lightweight `fujimod-recovery` crate (Rust `>= 1.88`; works on macOS, Linux, and Windows):

```bash
cd fujimod
cargo build --release -p fujimod-recovery --bin gfx100ii-sd-card
```

This produces `fujimod/target/release/gfx100ii-sd-card` (`gfx100ii-sd-card.exe` on Windows). *(If upstream `main` later changes `Recipe` / `fujimod_recovery` APIs, check out verified commit `98e18fe` in `fujimod` and rebuild.)*

4. Return to `open-gfx100ii` and package your Slot 2 SD card files:

```bash
# v2.51 test card. Choose one of opengate-24p, r2 or r3.
python3 build.py --target opengate-24p --fw-version 2.51 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip

# Package the unified R3 4-in-1 Video Quartet (v2.50 — all 4 features on ONE SD card)
python3 build.py --target r3 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip

# Or package standalone 30 fps Fast Waveform (supports both v2.50 and v2.51)
python3 build.py --target fast-waveform --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip
```

This automatically verifies that `ffboot.bin` differs from stock by **0 unapproved bytes** and `marble_init.bin` updates **only** its 4-byte `CRC32`, then outputs `build/sd-card-<target>-v250/` (or `v251`) containing:
- `ffboot.bin`
- `marble_init.bin`

> **Firmware Matching Warning**: Always match the packaged Slot 2 card (`v2.50` vs `v2.51`) to your camera's installed stock firmware, and always copy `ffboot.bin` and `marble_init.bin` together as a pair from the same build folder.

### Step 4: Format SD Card (MBR + FAT32) & Copy Files

1. Prepare an SD card formatted as **MBR + FAT32** (the XP5 early bootloader **cannot** boot from **exFAT** or **GPT**):
   - **`≤ 32 GB` SDHC card (easiest)**: Format natively as **MBR + FAT32** (`MS-DOS (FAT)` + `Master Boot Record` on macOS Disk Utility, or `FAT32` on Windows/Linux).
   - **`> 32 GB` SDXC card (64 GB / 128 GB / 256 GB+)**: Ships as exFAT; create a **`≤ 32 GB` (e.g. 16 GB) primary MBR FAT32 partition** (using native `diskutil partitionDisk ... MBR FAT32 GFXBOOT 16G Free %noformat% R` on macOS, `diskpart` `convert mbr` + `create partition primary size=16384` + `format fs=fat32 quick` on Windows, or `parted` + `mkfs.vfat -F 32` on Linux). *To restore full capacity later, simply format the card inside the camera.*
2. Copy **`ffboot.bin`** and **`marble_init.bin`** directly to the **root directory** of the FAT32 partition (not inside a subfolder), verify checksums, and safely eject.
3. Follow [Section 2](#2-on-camera-usage--slot-mapping) to power-cycle the battery, insert into **Slot 2**, and cold-boot with **Rear Command Dial Press + `AF-ON`**.

---

## 5. Architecture & Memory Coexistence Map

All four modules in **R3 (`r3_video_quartet_v250` / `r3_video_quartet_v251`)** coexist cleanly inside GFX100 II Section 4 (`stream_00`) with **zero address overlap** and **552 B** of cave RAM still free:

```text
Section 4 RX Code Cave [0x016F5368 .. 0x016F6000) (3,224 B total)
├── 0x016F5368 .. 0x016F53F0  (136 B) : opengate-24p LiveView 4:3 + AF Box stubs (2 chain branches to os4k)
├── 0x016F53F0 .. 0x016F5400  ( 16 B) : shutter-180 table lookup tail (100% verbatim; + scattered RET gaps)
├── 0x016F5400 .. 0x016F5BFC (2044 B) : opengate-24p Sec5/Sec6 trampolines, tables, PDAF & S1 FOV stubs (1 chain call)
├── 0x016F5C00 .. 0x016F5D38  (312 B) : oversampled-4k leaf apply helper (1 tail-branch to fast-waveform), 11 Sec5 entries & 4 stubs
├── 0x016F5D38 .. 0x016F5F00  (456 B) : FREE unused cave space
├── 0x016F5F00 .. 0x016F5FA0  (160 B) : fast-waveform tail installer (cbnz w19 + 32-byte Sec5 fingerprint guard + 5-insn 30 ms clamp)
└── 0x016F5FA0 .. 0x016F6000  ( 96 B) : FREE unused cave space (552 B free total in R3)

Section 4 RW Tail [0x01DF5FFC .. 0x01DF6000) (4 B)
└── 0x01DF5FFC                (  4 B) : shutter-180 volatile runtime association word (zero-initialized in stock image)
```

**Boot execution chain (`v2.50`: `0x015D71FC` / `v2.51`: `0x015D7204`)**:
1. Stock `load_section5` (`v2.50`: `0x0158F288` / `v2.51`: `0x0158F290`) unpacks Section 5; its return code is saved in `w19`.
2. `opengate-24p` applies its 168 Section 5 words and calls `os4k_apply` (`0x016F5C00`), which applies `oversampled-4k`'s 11 Section 5 words.
3. `os4k_apply` tail-branches (`0x016F5C28: b #0x16f5f00`) into `fast-waveform`, which checks `w19 == 0` and verifies the exact **32-byte Section 5 Waveform fingerprint** (`0x034DC9A0..0x034DC9C0`) before writing the single branch at `0x034DC9AC` (`b #0x16f5f60`), syncing D/I-cache (`dc cvac; dsb ish; ic ivau; dsb ish; ic ialluis; dsb ish; isb`), and returning to `0x016F5438` with the original `w0 = w19` intact.
4. `shutter-180` remains 100% verbatim in Section 4 (`189` words, volatile state at `0x01DF5FFC`).

---

## 6. Repository Self-Check & Tests

Before committing or pushing any changes, run the automated copyright/hygiene audit gate and unit tests:

```bash
# 1. Automated copyright / binary / privacy / syntax audit (must report 0 findings)
python3 scripts/release_audit.py

# 2. Standalone unit tests (AArch64 encoders, 0-FP guard, Fast Waveform assembly, Method-4 LZSS, audit gate)
python3 -m unittest discover -s tests -v

# 3. Optional end-to-end build verification against your local official .DAT directory
# Add Unicorn for mode switching tests. Supply both GFX versions and ETERNA for full coverage.
GFX_FIRMWARE_DIR=./firmware python3 -m unittest discover -s tests -v
```

---

## 7. Project Structure

```text
open-gfx100ii/
├── build.py                         # One-command local synthesis & optional Slot 2 SD packaging CLI
├── README.md                        # Default Chinese documentation
├── README.en.md                     # English documentation (this file)
├── ACHIEVEMENTS.md                  # Dedicated showcase of verified breakthroughs & specs
├── DEPLOY_PROMPT.md                 # Copy-paste AI Agent guided deployment prompt (CN)
├── LICENSE                          # GNU General Public License v3.0
├── requirements.txt                 # Python dependencies
├── docs/
│   └── assets/                      # README vector diagrams (ZH/EN pure SVG, zero binary)
├── recipes/
│   └── gfx100ii_v250_slot2.json     # Clean JSON Slot 2 RAM-only boot recipe (metadata/hashes only)
├── src/
│   ├── aarch64.py                   # Pure-Python AArch64 encoders, Capstone verifier, 0-FP/SIMD guard
│   ├── firmware_dat.py              # Pure-Python XP5 .DAT verifier & Method-4 LZSS unpacker
│   ├── video_layout.py              # Versioned loader, aspect and AF addresses
│   ├── opengate_24p.py              # Clean-room Open Gate 3840x2880 (23.98P/24.00P) builder
│   ├── oversampled_4k.py            # Clean-room 8K 1x1 -> 4K 30P RZL2 oversampling builder (v2.50/v2.51)
│   ├── shutter_180/
│   │   ├── follow.S                 # Reload-safe 189-word AArch64 shutter follow assembly
│   │   └── builder.py               # Clean-room shutter-180 builder & verifier (v2.50/v2.51)
│   ├── fast_waveform/
│   │   ├── wave.S                   # 30 ms (up to 30 fps) white Waveform clamp assembly (standalone & R3 tail-chained)
│   │   └── builder.py               # Clean-room fast-waveform builder & 32-byte fingerprint verifier (v2.50/v2.51)
│   └── bundle_r2.py                 # R2 Trio & R3 4-in-1 Quartet merger, v2.50/v2.51 recipe derivation & SD auditor
├── scripts/
│   └── release_audit.py             # Pre-push copyright, binary, privacy & syntax self-check gate
└── tests/
    ├── test_release_package.py      # Standalone unit & optional end-to-end test suite
    └── test_video_modes.py          # Dual-version ARM64 Unicorn replay suite (v2.50 / v2.51)
```

---

## 8. Roadmap

The local builder supports R3, R2, and all standalone modules on both `v2.50` and `v2.51` (`v2.51` Open Gate / R2 / R3 and Fast Waveform builds are in **testing status** — Unicorn emulator & byte-exact audits passed, pending real-camera verification). Planned work includes:

- **Autofocus Enhancements**: Real-camera-verified subject recognition and tracking AF improvements (coexisting on the same card as video modules)
- **Color & Monitoring Tools**: Hardware 3D LUT support and additional scopes / monitoring workflow enhancements
- **Future Modular Boot**: Tracking upstream `fujimod` SD Boot V2 for XP5 / GFX100 II toward on-demand module selection

---

## 9. Legal Notice, Disclaimers & License

- **Unofficial Community Project**: This is an independent, non-commercial open-source research project. It is **not affiliated** with, endorsed by, authorized by, or sponsored by FUJIFILM Corporation.
- **Trademarks**: "FUJIFILM", "GFX", "GFX100 II", "GFX ETERNA", and "Premista" are registered trademarks or trademarks of FUJIFILM Corporation and/or its affiliates. "Apple" and "ProRes" are trademarks of Apple Inc. All trademarks are referenced solely for descriptive interoperability and remain the property of their respective owners.
- **No Copyrighted Firmware**: No copyrighted firmware binaries, binary deltas extracted from proprietary images, or camera memory dumps are hosted or distributed here. Users must independently obtain official firmware updaters from FUJIFILM to run local patch synthesis.
- **No Warranty — Use at Your Own Risk**: This software is provided **"AS IS"**, **without warranty of any kind**, express or implied. Modifying camera runtime behavior — even via RAM-only SD boot — carries inherent risk. You assume full responsibility for verifying your firmware version, battery level, and test footage before any critical shoot.
- **License**: Licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](./LICENSE). Independent upstream tools such as [`fujimod`](https://github.com/justjake/fujimod) (GPL-2.0) are not bundled and remain governed by their own licenses.
