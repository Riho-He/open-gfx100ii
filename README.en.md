# open-gfx100ii

[简体中文](./README.md) | **English** | [Changelog](./CHANGELOG.md) | [AI Guided Setup Prompt (CN)](./DEPLOY_PROMPT.md) | [Specs & Benchmarks](./ACHIEVEMENTS.md) | [Upstream & Credits](./UPSTREAM.md)

**Open-source Slot 2 RAM-only video, uncompressed internal Bayer RAW, and monitoring suite for the FUJIFILM GFX100 II (v0.3.4).**

> **v0.3.4**　**True 4:3 Open Gate expanded to 4 framerates (`23.98 / 24 / 25 / 29.97P`)**, camera-verified on GFX100 II v2.50 with `0 ppm` A/V sync, ProRes 422 LT, H.265 + IBIS/DIS + F-Log2, shadow banding eliminated, black level, and stock Q-menu; plus cross-platform / non-Apple-Silicon Clang fixes for the `.rodata.str1.1` `raw-a` cave overflow and Windows/Linux assembly (Issue #5). [Changelog](./CHANGELOG.md)

- **Supported Firmware**: GFX100 II **`v2.50`** and **`v2.51`** (all modules build for both versions)
- **100% Reversible**: Runs purely in volatile RAM from SD Slot 2 — **zero writes to NOR Flash or NVRAM**. Power off and remove the card (or boot normally) to return immediately to stock firmware.
- **Modular Customizer**: Ships with a **6-in-1 Full Suite** default on one Slot 2 SD card, plus a **CLI (`--features`) and local desktop web UI (`--ui`)** to freely combine any of the **63 non-empty subsets** with live byte-budget meters.

![open-gfx100ii Overview](./docs/assets/01-overview-en.svg)

[1. Six Features Explained](#1-six-features-explained) · [2. Cold Boot & Recovery](#2-cold-boot--recovery) · [3. Build Your Slot 2 Card](#3-build-your-slot-2-card) · [4. RAW Post-Production (`fraw-tool`)](#4-raw-post-production-fraw-tool) · [5. Future Research](#5-future-research) · [7. Acknowledgments & Upstream](#7-acknowledgments--upstream)

---

## 1. Six Features Explained

None of the modules alter Fujifilm's UI text strings (keeping every camera language 100% intact). Only the first two modules borrow rarely used cinema-crop slots; the other four take no resolution slot at all.

> **100% Untouched Stock Modes**: **`8K (16:9)`**, **`DCI 8K (17:9)`**, **`4K HQ`**, **`4K (16:9)`**, **`DCI 4K (17:9)`**, **`FHD`**, Scopes OFF, and **all Still Photography modes** remain completely stock.

### 1. True 4:3 Open Gate (`3840×2880` · 23.98 / 24 / 25 / 29.97P) `og-24p`

- **What it does**: Unlocks the full medium-format 4:3 sensor area (`1.00×` uncropped, `1.63×` the area of 35mm full frame) for anamorphic lenses, cinema 4:3 framing, or simultaneous horizontal/vertical delivery.
- **Specs**: True `3840×2880` (4:3) at **`23.98P / 24.00P / 25.00P / 29.97P`** with exact `0.000 ppm` A/V sync; supports **Apple ProRes 422 HQ / 422 / LT** and **H.265 4:2:2 10-bit** (with IBIS/DIS + F-Log2); full Phase-Detect AF (PDAF), zero S1/AF-ON crop jump, shadow horizontal banding eliminated, black level / DPC / ISP / GF lens corrections, stock Q-menu, and native in-camera playback.
- **How to enable**: `MOVIE` → `MOVIE SETTING` → `MOVIE MODE` → **`35mm (4.8K 3:2)`** → **`23.98P / 24.00P / 25.00P / 29.97P`**.
- **How to confirm**: The menu label stays `35mm (4.8K 3:2)`, LiveView switches immediately to full medium-format 4:3, and recorded clips are `3840×2880` with native on-camera playback.

### 2. 8K Oversampled 4K (`3840×2160` · 23.98–29.97P) `oversampled-4k`

- **What it does**: Replaces line-skipped 4K 30P softness and moiré with full-pixel `7680×4320` (`1×1`) sensor readout hardware-downscaled `2.000×` to sharp 4K.
- **Specs**: Standard `3840×2160` (16:9) at `23.98 / 24 / 25 / 29.97P`; **APS-H** sensor area (`1.52×` vs GFX / `1.25×` 35mm eq. — 35% larger than Super35, 51% larger than APS-C, matching stock 8K FOV); supports **H.265 4:2:2 10-bit** (SD card) and **ProRes** with native 4K playback.
- **How to enable**: `MOVIE` → `MOVIE SETTING` → `MOVIE MODE` → **`Premista (5.4K)`** → **`23.98P / 24P / 25P / 29.97P`**.
- **How to confirm**: The menu label stays `Premista (5.4K)`, LiveView switches from 17:9 to standard `16:9` matching stock `8K` FOV, and recorded clips are standard 4K.

### 3. 180° Shutter Angle Follow `shutter-180`

- **What it does**: Automatically tracks a 180° shutter speed whenever you change movie frame rate, just like a cinema camera.
- **Specs**: Auto-sets **`23.98/24P → 1/48`**, **`25P → 1/50`**, **`29.97P → 1/60`**, **`50P → 1/100`**, **`59.94P → 1/120`**. You can dial away manually in either direction (including off `1/60`), and your override survives menu exits until the next frame-rate change.
- **How to enable**: Global in **Movie S / M manual shutter** (with **HF Flickerless OFF** and **High Speed Rec OFF**).
- **Boundaries**: Stills, Auto shutter, BULB, HF Flickerless, and High Speed Rec stay 100% stock.

### 4. 30 fps All-Scopes Boost `fast-waveform`

- **What it does**: Speeds up the sluggish stock `200 ms` (~5 fps) refresh across **all four active scope modes** — **White Waveform**, **White Parade**, **RGB Parade**, and **Vectorscope** — to **`30 ms` (up to 30 fps — 6× faster)** at their single convergence point (`0x034DC9B0`).
- **Specs**: Up to `30 fps` on 30/60 Hz feeds and `24 fps` on 24 Hz feeds; keeps all 4 native layouts, stock hardware descriptors, busy-flag non-reentrancy protection, and resource-failure retry intact. (White Waveform is camera-verified on v2.50/v2.51; Parade & Vectorscope are E2 Unicorn-verified on both versions and awaiting final camera verification.)
- **How to enable**: Enable any native scope (Waveform / White Parade / RGB Parade / Vectorscope) in `DISP. CUSTOM SETTING`.
- **Boundaries**: Scopes OFF and invalid modes remain 100% stock bypass; the native busy guard prevents overlap if any scope's hardware execution exceeds 30 ms.

### 5. Open Gate HDMI 4:3 Centered Monitoring `hdmi-4x3`

- **What it does**: Prevents horizontal stretching when viewing Open Gate 4:3 on standard 16:9 external HDMI monitors / recorders (e.g., Atomos Ninja).
- **Specs**: Keeps a standard 16:9 HDMI signal with full-height centered 4:3 image and symmetric pillarboxes — **`1440×1080` (+`240 px` bars) on FHD** and **`2880×2160` (+`480 px` bars) on UHD**. Leaves internal recording, LCD/EVF, and HDMI negotiation untouched.
- **How to enable**: Active automatically in Open Gate `23.98P / 24.00P / 25.00P / 29.97P` whenever **HDMI RAW output is OFF**.
- **Boundaries**: Applies only to Open Gate 4-framerate standard HDMI monitoring; 16:9 modes stay full-width and HDMI RAW stays stock.

### 6. Internal Uncompressed 12-bit Bayer RAW Recording (`RAW-A v1.0` · Tested & Daily-Ready) `raw-a`

- **What it does**: Records true pre-demosaic **12-bit uncompressed Bayer RAW** directly to **Slot 1 CFexpress Type B** with no external Atomos recorder required, while preserving concurrent stock `.MOV` recording (with 24-bit/48 kHz PCM audio) and live LCD/EVF monitoring.
- **Specs**:
  - Supports **Open Gate 4:3 `3840×2880` (`23.98P / 24.00P` ~`423 MB/s`, `25.00P` ~`441 MB/s`, recommend H.265 100–200M)** and **4K 16:9 (`23.98 / 24 / 25 / 29.97P`, ~`321–402 MB/s`)**; conservatively auto-skips RAW in **Open Gate `29.97P`** (near CFexpress sustained limit) and 8K / 5.8K modes so `.MOV` records cleanly with zero silent drops.
  - **Daily-ready fixes**: Anti-overwrite clip numbering across reboots/card swaps (`G50000.FRW .. G59999.FRW`), uncapped duration and clip count, graceful card-full / I/O-error recovery without freezing the camera.
  - **Per-frame live camera metadata**: Embeds live camera WB, ISO, shutter, aperture, FPS, and A/V sync ticks into every frame. Paired with the included zero-dependency Rust CLI [`tools/fraw-tool/`](./tools/fraw-tool/) to stream directly from CFexpress into color-calibrated **CinemaDNG + 24-bit/48 kHz BWF WAV** (including bit-exact **`--compression sof3` lossless JPEG compression**, cutting disk size ~50%) for DaVinci Resolve.
- **How to enable**: Always armed when loaded — simply press record in Open Gate or 4K mode. `.FRW` RAW clips write to the Slot 1 CFexpress root (`G5xxxx.FRW`) alongside companion metadata (`DCIM/101_FUJI/O5xxxx.BIN`) and stock `.MOV`.
- **Important note (RAW vs ProRes-only)**: There is currently **no on-camera toggle to disable RAW** once `raw-a` is loaded — every Open Gate / 4K recording will simultaneously write `.FRW` (~`25 GB/min` in Open Gate) alongside the stock `.MOV` (ProRes / H.265). When recording RAW, set the companion `.MOV` to **ProRes 422 LT** (or low-bitrate H.265) to leave ample CFexpress headroom. **If you only want pure Open Gate ProRes without writing RAW, omit `raw-a` when building** (use `r3` or the non-RAW 5-in-1 subset), or keep two Slot 2 SD cards ("Daily ProRes" vs "RAW") for 3-second switching.
- **Media requirement**: Slot 1 **CFexpress Type B (exFAT)** card with sustained write speed `≥ 450 MB/s` (VPG400 recommended). Sudden power-loss clips recover cleanly via `fraw-tool recover` / `direct-export`.

### Active CMOS Area Reference

![GFX100 II Active CMOS Area Proportional Overlay](./docs/assets/02-sensor-areas-en.svg)

| Mode / Reference | Readout → Output | Physical Area | 35mm Eq. | Area Comparison |
| :--- | :--- | :--- | :--- | :--- |
| **GFX100 II Full 4:3** (Ref) | `11648×8736` | `43.8 × 32.9 mm` (`1,439 mm²`) | `0.79×` | 100% GFX 4:3 |
| **Open Gate 4:3 (23.98–29.97P)** | `11520×8640` → **`3840×2880`** | **`43.3 × 32.5 mm`** (`1,407 mm²`) | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** FF 3:2 |
| **8K → 4K Oversampling** | `7680×4320` → **`3840×2160`** | **`28.9 × 16.2 mm`** (`469 mm²`) | **`1.25×` (APS-H)** | **1.35×** Super35 / **1.51×** APS-C |
| *35mm Full Frame 16:9 (Ref)* | — | `36.0 × 20.25 mm` (`729 mm²`) | `1.00×` | Standard 16:9 Full Frame |
| *Super35 / APS-C 16:9 (Ref)* | — | `24.9×14.0` / `23.5×13.2 mm` | `1.45×` / `1.53×` | Smaller than 8K→4K APS-H |

---

## 2. Cold Boot & Recovery

![Slot 2 3-Step Cold Boot and On-Camera Menu Mapping](./docs/assets/03-usage-boot-en.svg)

1. Switch the camera **OFF**, then **remove and reinsert the battery** (essential when `HIGH PERFORMANCE / QUICK START` sleep is enabled).
2. Insert the boot SD card into **Slot 2** (SD slot; Slot 1 holds your CFexpress card).
3. **Press and hold the Rear Command Dial (click inward) + `AF-ON`**, then switch the camera **ON**.
4. Release the buttons once the switch is ON.

**Return to Stock**: Power off and eject the Slot 2 card (or boot normally without the key combo) to return immediately to 100% stock firmware.

---

## 3. Build Your Slot 2 Card

> **Prefer guided setup?** Copy [`DEPLOY_PROMPT.md`](./DEPLOY_PROMPT.md) (Chinese) into Claude Code / Cursor / Codex / Antigravity for step-by-step AI-assisted building, formatting, and verification.

### Prerequisites (Clean-Room Official `.DAT` Files)

This repository distributes **source code and recipes only** — zero vendor binaries. Place your official FUJIFILM `.DAT` updaters into `./firmware/` (gitignored):

| File | Required For | Official SHA-256 |
| :--- | :--- | :--- |
| **`GFX100II_v2.50_GXUP0006.DAT`** | All `v2.50` targets | `b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1` |
| **`GFX100II_v2.51_GXUP0006.DAT`** | All `v2.51` targets | `cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59` |
| **[GFX ETERNA 55 Updater](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)** (`GXUP0009.DAT`) | Only builds containing **Open Gate** (`full` / `r3` / `og-24p` / `all`); skipped for non-Open-Gate combinations | **v1.20**: `342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3`<br>**v1.10**: `d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193` |

- Keep the ETERNA file on your computer only — **never** install it on a GFX100 II. Always pass your GFX100 II version (`2.50` or `2.51`) to `--fw-version`.
- Tools required: **Git**, **Python 3.10+**, **`clang`** (with AArch64 assembler/compiler), and **Rust `>= 1.88` + Cargo** (for the Slot 2 packager and `fraw-tool`).

### 4-Step Local Build

#### Step 1: Install Python Dependencies

Run the Bash examples from the project root. In PowerShell, use `py -3 -m venv .venv`, activate with `.venv\Scripts\Activate.ps1`, then use `python` and put each command on one line.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

#### Step 2: Build the External Slot 2 Packager (One-Time)

Run this from the `open-gfx100ii` root. The first build needs internet access. You can build the packager without firmware or an SD card.

```bash
python3 scripts/build_packager.py
```

When you see `[PASS] Packager ready`, continue to Step 3. The executable is `build/packager/gfx100ii-sd-card` (with `.exe` on Windows). To check it, run `build/packager/gfx100ii-sd-card --help`.

- The [build script](scripts/build_packager.py) fetches [openfugaku-tools at 98e18fe](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9) into a temporary directory, adds our [Rust wrapper](tools/gfx100ii-sd-card.rs) and builds with Cargo's locked dependencies. No copying or release download is needed. Upstream's `fujimod-sd-card` takes different arguments. Renaming it will not work.
- Reruns reuse a verified build when the upstream revision, wrapper, host and binary checksum match. If the output directory is occupied or verification fails, run `python3 scripts/build_packager.py --out-dir build/packager-new` and use the printed executable path for `--packager` below.

#### Step 3: Build via Local Desktop UI or CLI

**Option A: Local Modular Customizer UI (Pick Any Subset & See Live Byte Budget)**

```bash
python3 build.py --ui --port 8765 --firmware-dir firmware --out-dir build \
  --packager build/packager/gfx100ii-sd-card
```

Open **`http://127.0.0.1:8765/`** in your desktop browser, pick `v2.50` or `v2.51`, toggle any combination of the 6 modules, inspect live Section-4/BSS meters, and build/download your audited Slot 2 `.zip`.

**Option B: One-Command CLI**

```bash
# 1. Default 6-in-1 Full Suite (Open Gate + 8K->4K + 180° Shutter + 30 fps Waveform + HDMI 4:3 + RAW-A v1.0)
python3 build.py --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 2. Daily ProRes-only 5-in-1 (omits raw-a so Open Gate / 4K records stock ProRes/H.265 only, no .FRW)
python3 build.py --features og-24p,oversampled-4k,shutter-180,fast-waveform,hdmi-4x3 --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 3. Classic R3 4-in-1 Quartet (without RAW-A / HDMI 4:3)
python3 build.py --target r3 --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 4. Custom subset (pick any of: og-24p, oversampled-4k, shutter-180, fast-waveform, hdmi-4x3, raw-a)
python3 build.py --features og-24p,shutter-180,hdmi-4x3,raw-a --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 5. Lightweight 4K RAW + 180° Shutter (no ETERNA updater needed)
python3 build.py --features shutter-180,raw-a --fw-version 2.51 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip
```

> **Match Your Firmware Version**: Always match `v2.50` vs `v2.51` to your camera body, and copy `ffboot.bin` and `marble_init.bin` together as a pair from the same build folder.

#### Step 4: Format SD Card (MBR + FAT32) & Copy to Root

1. Format an SD card as **MBR + FAT32** (the XP5 early bootloader does **not** boot from exFAT or GPT):
   - **`≤ 32 GB` SDHC**: Format natively as **MBR + FAT32**.
   - **`> 32 GB` SDXC**: Create a `≤ 32 GB` (e.g., 16 GB) primary **MBR FAT32** partition (format inside the camera later to restore full capacity).
2. Copy **`ffboot.bin`** and **`marble_init.bin`** directly to the **root directory** of the FAT32 partition, safely eject, and follow [Section 2](#2-cold-boot--recovery).

---

## 4. RAW Post-Production (`fraw-tool`)

Use the zero-dependency Rust converter in [`tools/fraw-tool/`](./tools/fraw-tool/) to stream `.FRW` files directly from your Slot 1 CFexpress card into color-calibrated **CinemaDNG + synced 24-bit/48 kHz BWF WAV** for DaVinci Resolve (0 bytes of intermediate disk copy):

> **Rebuild before using recovery or noise reduction.** Run `cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml` from the project root, then reopen the GUI. If the destination already exists, choose a different output folder in the GUI or a new filename with `-o` on the command line.

**Option A: Local Desktop Batch Transcode GUI (Recommended — Auto-Pair Audio, Frame Preview & Progress)**

```bash
# Pure Python 3.10+ stdlib; includes a one-click "Compile fraw-tool" button if not built yet
python3 tools/fraw-tool/gui.py --open
# or: python3 build.py --raw-ui
```

Opens **`http://127.0.0.1:8766/`** in your desktop browser: auto-detects mounted CFexpress cards, scans all `.FRW` clips, auto-pairs companion `.MOV` audio/timecode, renders live sRGB frame previews, checks free disk headroom, recovers truncated power-loss clips, and batch-exports with **SOF3 lossless compression** (~50% smaller and bit-exact with NR off).

**Experimental RAW noise reduction defaults to off.** The sidebar offers Chinese, English, Korean and Japanese. The preview shows the source frame. NR runs on export for RA5F-only selections. Compare the same 24 frames with Off and Standard (up to 7 frames) first. Strong (up to 9 frames) may soften fine detail. Keep your original FRW files. The GUI creates separate folders per mode and numbers repeated exports. The CLI refuses existing DNG and WAV destinations. [Usage and validation limits](tools/fraw-tool/README.md)

**Option B: Direct CLI**

```bash
cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml

# Inspect & verify a recorded RAW clip
./tools/fraw-tool/target/release/fraw-tool inspect /Volumes/CFEXPRESS/G50000.FRW

# Recommended: direct-export bit-exact SOF3 lossless CinemaDNG (~50% smaller than raw16) + synced WAV
./tools/fraw-tool/target/release/fraw-tool direct-export \
  /Volumes/CFEXPRESS/G50000.FRW \
  --mov /Volumes/CFEXPRESS/DCIM/101_FUJI/DSCF0001.MOV \
  --compression sof3 \
  --out ./export_clip01
```

- **Compression options with NR off (`--compression`)**:
  - **`sof3` (recommended, 12-bit ISO/IEC 10918-1 Lossless JPEG)**: 100% bit-exact (`MaxAbsDiff = 0`), shrinks Open Gate 24P CinemaDNG from ~`32 GB/min` (`raw16`) down to ~`14–17 GB/min` while decoding natively in DaVinci Resolve Studio. *(Note: macOS Finder QuickLook may not preview single-IFD SOF3 DNG thumbnails, while DaVinci Resolve imports them natively.)*
  - **`raw12`**: Uncompressed 12-bit MSB-packed CinemaDNG (`-25%` vs `raw16`).
  - **`raw16` (default)**: Uncompressed 16-bit LE CinemaDNG for maximum viewer/QuickLook compatibility.
- **Useful flags**: `--crop-active` (trim optical black borders), `--start-frame N --max-frames M` (quick clip preview), `--wb camera|auto|daylight|d65|tungsten`, and `--pdaf-repair auto|force|off`.

---

## 5. Future Research

Active research tracks (not yet buildable; reserved as budget simulation slots in the customizer UI):

- **Autofocus Enhancements**: Subject recognition, identity retention, and anti-distraction tracking AF research.
- **Hardware 3D LUT & Color Tools**: On-camera 17³ hardware 3D LUT preloading and additional monitoring tools.
- **Next-Gen Modularity & More Memory Space**: Tracking next-gen modular/stage-2 boot loaders and exploring additional safe camera memory regions so future AF and color modules can coexist freely.

---

## 6. Developer Reference

<details>
<summary>Show: Verification Gates, Memory Map & Unit Tests</summary>

- **Zero FP/SIMD & Indirect-Branch Guard**: Every synthesized AArch64 instruction is verified via Capstone.
- **Stock Anchor & Byte-Exact Audit**: Every stock call prologue digest, Section-5 boot fingerprint, `ffboot.bin` diff (0 unapproved bytes), and `marble_init.bin` CRC32 is verified automatically.
- **Self-check commands**:

```bash
python3 scripts/release_audit.py
python3 -m unittest discover -s tests -v
GFX_FIRMWARE_DIR=./firmware python3 -m unittest discover -s tests -v
```

</details>

---

## 7. Acknowledgments & Upstream

`open-gfx100ii` builds on the work of the Fujifilm open-source ecosystem, compiler/analysis toolchains, and community contributors (see [`UPSTREAM.md`](./UPSTREAM.md) for the complete dependency, standard, and license inventory):

- **Upstream Slot 2 Boot Tooling**: Special thanks to [**`openfugaku/openfugaku-tools`**](https://github.com/openfugaku/openfugaku-tools) (formerly [`justjake/fujimod`](https://github.com/justjake/fujimod) / [FujiMod](https://fujimod.com/), by Jake Teton-Landis `justjake` and the OpenFugaku / FujiMod / FujiHack contributors, `GPL-2.0-only`, pinned at commit [`98e18fe`](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9)) for the XP5 Slot 2 RAM-only `sd-boot-v1` recovery loader, `fujimod-recovery` crate, and `Recipe` / `RamPatches` interfaces.
- **Open-Source Toolchains & Verification**: Thanks to [Capstone](https://github.com/capstone-engine/capstone) (`BSD-3-Clause`), [pyelftools](https://github.com/eliben/pyelftools) (`Public Domain`), [Unicorn Engine](https://github.com/unicorn-engine/unicorn) (optional, `GPL-2.0-only`), [LLVM / Clang](https://github.com/llvm/llvm-project) (`Apache-2.0 WITH LLVM-exception`), and [Rust / Cargo](https://github.com/rust-lang/rust) (`MIT OR Apache-2.0`).
- **Community Contributors**:
  - [**`@markerchun`**](https://github.com/markerchun) ([#2](https://github.com/Riho-He/open-gfx100ii/issues/2), [#3](https://github.com/Riho-He/open-gfx100ii/issues/3)): HDMI 4:3 & RAW requests, GFX100 II v2.51 on-camera testing, shadow banding (v0.3.1) & dark-frame hot pixel (v0.3.2) reports, original GPL-3.0 multi-frame RAW NR algorithm, measurements, and 4-language GUI translations (v0.3.3).
  - [**`@Yuqian-Shi`**](https://github.com/Yuqian-Shi) ([#4](https://github.com/Riho-He/open-gfx100ii/pull/4), [#6](https://github.com/Riho-He/open-gfx100ii/pull/6)–[#9](https://github.com/Riho-He/open-gfx100ii/pull/9)): Non-clobbering `fraw-tool recover` safety fix, regression tests, and ongoing `fraw-tool` hardening.
  - [**`@CarpYang`**](https://github.com/CarpYang) ([#1](https://github.com/Riho-He/open-gfx100ii/issues/1)): Reported ETERNA 55 v1.10 removal and prompted v1.20 auto-detection (v0.2.1).
  - [**`@xpleasediex`**](https://github.com/xpleasediex) ([#5](https://github.com/Riho-He/open-gfx100ii/issues/5)): Reported packager setup friction and cross-platform / non-Apple-Silicon Clang `.rodata.str1.1` build overflow (v0.3.3 & v0.3.4).

---

## 8. Legal Notice, Disclaimers & License

- **Unofficial Community Project**: Independent, non-commercial open-source research project. **Not affiliated** with, endorsed by, authorized by, or sponsored by FUJIFILM Corporation.
- **Trademarks**: "FUJIFILM", "GFX", "GFX100 II", "GFX ETERNA", and "Premista" are registered trademarks or **trademark** property of FUJIFILM Corporation and/or its affiliates. "Apple" and "ProRes" are trademarks of Apple Inc. "Adobe", "DNG", and "CinemaDNG" are trademarks of Adobe Inc. "Blackmagic Design" and "DaVinci Resolve" are trademarks of Blackmagic Design Pty. Ltd. "Sony" is a trademark of Sony Group Corporation. "Atomos" and "Ninja" are trademarks of Atomos Limited. "CFexpress" is a trademark of the CompactFlash Association. All trademarks are referenced solely for technical interoperability.
- **No Copyrighted Firmware**: Zero vendor binaries or firmware dumps are distributed here; users supply their own official `.DAT` updaters locally.
- **No Warranty**: Provided **"AS IS"**, **without warranty of any kind**. Even with **RAM-only** Slot 2 boot, modifying camera runtime behavior carries risk — verify thoroughly before critical shoots.
- **License**: **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](./LICENSE). To remain license-compatible with upstream [`openfugaku-tools`](https://github.com/openfugaku/openfugaku-tools) (`GPL-2.0-only`), the standalone host wrapper [`tools/gfx100ii-sd-card.rs`](./tools/gfx100ii-sd-card.rs) is explicitly licensed **`GPL-2.0-only`** and invoked strictly out-of-process as an external CLI. Full license boundaries and third-party notices are documented in [`UPSTREAM.md`](./UPSTREAM.md).
