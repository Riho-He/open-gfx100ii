# open-gfx100ii

[简体中文](./README.md) | **English** | [Changelog](./CHANGELOG.md) | [AI Guided Setup Prompt (CN)](./DEPLOY_PROMPT.md) | [Specs & Benchmarks](./ACHIEVEMENTS.md) | [Upstream & Credits](./UPSTREAM.md)

**Open-source Slot 2 RAM-only video, uncompressed internal Bayer RAW, native in-camera menu, digital stills crop, and global UI responsiveness suite for the FUJIFILM GFX100 II (v0.4.0).**

> **v0.4.0**　Adds three major camera-verified capabilities that compose cleanly with the classic 6-in-1 suite into a single **9-in-1 Flagship Daily Suite**:
> 1. **Plan B Native Menu & In-Camera Switches (`native-menu`)**: Adds volatile RAM-only switches inside `MOVIE SETTING` — **`INTERNAL RAW (RAW-A)`**, **`180 DEG SHUTTER`**, and **`F-LOG2 SHARPNESS`** (`OFF / ETERNA / HALF / ZERO`) — plus an independent native **`4:3 OPEN GATE`** mode under `GF → MOVIE MODE` (preserving stock `35mm 4.8K 3:2` and adding custom FFVG HUD / Q-menu / Sub-LCD icons).
> 2. **GFX100RF 4-Mode Digital Stills Crop (`rf-crop`)**: Adds **`DIGITAL CROP`** (`OFF / 1.3x / 1.8x / 2.3x`) at `SHOOTING SETTING` Page 3 Row 18 with a live single-line resolution footer across all 7 native aspect ratios (e.g., `4:3 9056x6792 (61.5MP)`), 58% dark LiveView mask + crop frame lines in LCD & EVF, lossless center JPEG / RAW+JPEG crop, and cold-boot reset to `OFF`.
> 3. **Global UI Responsiveness Boost (`ui-turbo`)**: Compresses menu slides to `64 ms` with instant 1-frame OK/freeze/fade, doubles physical key & 8-way Focus Lever scan cadence (`25 → 12 ms` with `/2` `24 ms` sub-MCU divider protection), clamps menu/playback key repeat (`200 / 60 ms`), boosts RTOS UI/VG task priority (`9→7`, `7→6`, `dly_tsk(3→1)`), and tightens EVF↔LCD OSD mute & touch timers (safe dual-VSYNC daily default; works standalone or fused with any module subset).
> 4. **Cleanup & Hardening**: Removes experimental 3D LUT tooling, integrates community `fraw-tool` hardening fixes (PR #6–#9), and documents upstream licensing boundaries ([`UPSTREAM.md`](./UPSTREAM.md)). [Changelog](./CHANGELOG.md)

- **Supported Firmware**: GFX100 II **`v2.50`** and **`v2.51`** (all 9 modules build and pass Unicorn ARM64 replay on both versions)
- **100% Reversible**: Runs purely in volatile RAM from SD Slot 2 — **zero writes to NOR Flash, NVRAM, or the EEPROM RAM mirror**. Power off and eject the card (or boot normally) to return immediately to stock firmware.
- **Modular Customizer**: Ships with the **9-in-1 Flagship Daily Suite (Plan B + RF Crop + UI Turbo)**, **Plan B 7-in-1**, **Classic 6-in-1 (stock menu labels)**, **R3 4-in-1**, **Standalone UI Turbo**, plus **CLI (`--features`) and Local Desktop Web UI (`--ui`)** free-form selection with live byte-budget meters.

![open-gfx100ii Overview](./docs/assets/01-overview-en.svg)

[1. Nine Features Explained](#1-nine-features-explained) · [2. Cold Boot & Recovery](#2-cold-boot--recovery) · [3. Build Your Slot 2 Card](#3-build-your-slot-2-card) · [4. RAW Post-Production (`fraw-tool`)](#4-raw-post-production-fraw-tool) · [5. Future Research](#5-future-research) · [7. Acknowledgments & Upstream](#7-acknowledgments--upstream)

---

## 1. Nine Features Explained

Choose the **9-in-1 Flagship Suite (Plan B Native Menu + Digital Crop + UI Turbo)** for native in-camera switches and independent `4:3 OPEN GATE`, or choose the **Classic 6-in-1 / R3** (zero UI string changes) or **Standalone `ui-turbo`**.

> **100% Untouched Stock Modes**: **`8K (16:9)`**, **`DCI 8K (17:9)`**, **`4K HQ`**, **`4K (16:9)`**, **`DCI 4K (17:9)`**, **`FHD`**, Scopes OFF, **stock `35mm (4.8K 3:2)` when Plan B is active**, and normal Stills modes remain completely stock.

### 1. True 4:3 Open Gate (`3840×2880` · 23.98 / 24 / 25 / 29.97P) `og-24p`

- **What it does**: Unlocks the full medium-format 4:3 sensor area (`1.00×` uncropped, `1.63×` the area of 35mm full frame) for anamorphic lenses, cinema 4:3 framing, or simultaneous horizontal/vertical delivery.
- **Specs**: True `3840×2880` (4:3) at **`23.98P / 24.00P / 25.00P / 29.97P`** with exact `0.000 ppm` A/V sync; supports **Apple ProRes 422 HQ / 422 / LT** and **H.265 4:2:2 10-bit** (with IBIS/DIS + F-Log2); full Phase-Detect AF (PDAF), zero S1/AF-ON crop jump, shadow horizontal banding eliminated, black level / DPC / ISP / GF lens corrections, stock Q-menu, and native in-camera playback.
- **How to enable**:
  - **With Plan B Native Menu (Recommended)**: `MOVIE` → `MOVIE SETTING` → `MOVIE MODE` → **`GF` → `4:3 OPEN GATE`** (with custom `OG 4:3` icons; stock `35mm 4.8K 3:2` stays untouched).
  - **Classic 6-in-1 / R3**: `MOVIE` → `MOVIE SETTING` → `MOVIE MODE` → **`35mm (4.8K 3:2)`** → **`23.98P / 24.00P / 25.00P / 29.97P`**.

### 2. 8K Oversampled 4K (`3840×2160` · 23.98–29.97P) `oversampled-4k`

- **What it does**: Replaces line-skipped 4K 30P softness and moiré with full-pixel `7680×4320` (`1×1`) sensor readout hardware-downscaled `2.000×` to sharp 4K.
- **Specs**: Standard `3840×2160` (16:9) at `23.98 / 24 / 25 / 29.97P`; **APS-H** sensor area (`1.52×` vs GFX / `1.25×` 35mm eq. — 35% larger than Super35, 51% larger than APS-C, matching stock 8K FOV); supports **H.265 4:2:2 10-bit** (SD card) and **ProRes** with native 4K playback.
- **How to enable**: `MOVIE` → `MOVIE SETTING` → `MOVIE MODE` → **`Premista (5.4K)`** → **`23.98P / 24P / 25P / 29.97P`**.

### 3. 180° Shutter Angle Follow `shutter-180`

- **What it does**: Automatically tracks a 180° shutter speed whenever you change movie frame rate, just like a cinema camera.
- **Specs**: Auto-sets **`23.98/24P → 1/48`**, **`25P → 1/50`**, **`29.97P → 1/60`**, **`50P → 1/100`**, **`59.94P → 1/120`**. Manual dial overrides (including off `1/60`) survive menu exits until the next frame-rate change.
- **How to enable**: Active in **Movie S / M manual shutter** (with HF Flickerless OFF and High Speed Rec OFF). With Plan B enabled, toggle freely under `MOVIE SETTING` → **`180 DEG SHUTTER`**.

### 4. 30 fps All-Scopes Boost `fast-waveform`

- **What it does**: Speeds up the sluggish stock `200 ms` (~5 fps) refresh across **all four active scope modes** — **White Waveform**, **White Parade**, **RGB Parade**, and **Vectorscope** — to **`30 ms` (up to 30 fps — 6× faster)** at their single convergence point (`0x034DC9B0`).
- **Specs**: Up to `30 fps` on 30/60 Hz feeds and `24 fps` on 24 Hz feeds; keeps all 4 native layouts, stock hardware descriptors, busy-flag protection, and resource-failure retry intact.
- **How to enable**: Enable any native scope in `DISP. CUSTOM SETTING` (Scopes OFF stays 100% stock bypass).

### 5. Open Gate HDMI 4:3 Centered Monitoring `hdmi-4x3`

- **What it does**: Prevents horizontal stretching when viewing Open Gate 4:3 on standard 16:9 external HDMI monitors / recorders (e.g., Atomos Ninja).
- **Specs**: Keeps a standard 16:9 HDMI signal with centered full-height 4:3 image and symmetric pillarboxes — **`1440×1080` (+`240 px` bars) on FHD** and **`2880×2160` (+`480 px` bars) on UHD**. Leaves internal recording, LCD/EVF, and HDMI RAW untouched.
- **How to enable**: Active automatically in Open Gate `23.98P / 24.00P / 25.00P / 29.97P` whenever **HDMI RAW output is OFF**.

### 6. Internal Uncompressed 12-bit Bayer RAW Recording (`RAW-A v1.0`) `raw-a`

- **What it does**: Records true pre-demosaic **12-bit uncompressed Bayer RAW** directly to **Slot 1 CFexpress Type B** with no external Atomos recorder required, while preserving concurrent stock `.MOV` recording (24-bit/48 kHz PCM audio) and live LCD/EVF monitoring.
- **Specs**:
  - Supports **Open Gate 4:3 `3840×2880` (`23.98P / 24.00P` ~`423 MB/s`, `25.00P` ~`441 MB/s`, recommend H.265 100–200M)** and **4K 16:9 (`23.98 / 24 / 25 / 29.97P`, ~`321–402 MB/s`)**; conservatively auto-skips RAW in **Open Gate `29.97P`** and 8K / 5.8K modes so `.MOV` records cleanly with zero silent drops.
  - **Daily-ready**: Anti-overwrite clip numbering (`G50000.FRW .. G59999.FRW`), uncapped duration/clips, per-frame live WB/ISO/shutter/aperture/FPS metadata, paired with [`tools/fraw-tool/`](./tools/fraw-tool/) for direct streaming into bit-exact **SOF3 lossless CinemaDNG (~50% smaller) + 24-bit/48 kHz BWF WAV**.
- **On-camera toggle**:
  - **With Plan B Native Menu (Recommended)**: Toggle **`INTERNAL RAW (RAW-A)`** (`ON / OFF`) directly inside `MOVIE SETTING` — shoot pure ProRes/H.265 with RAW OFF or turn RAW ON at any time on one SD card.
  - **Classic 6-in-1 (without `native-menu`)**: Always armed when loaded (omit `raw-a` for pure ProRes-only cards).
- **Media requirement**: Slot 1 **CFexpress Type B (exFAT)** with sustained write speed `≥ 450 MB/s` (VPG400 recommended).

### 7. Plan B Native Menu & In-Camera Switches `native-menu`

- **What it does**: Brings native Fujifilm slide-over drawers and RAM-only toggles directly into `MOVIE SETTING` while adding an independent `4:3 OPEN GATE` mode under `GF`.
- **Included (100% volatile RAM, zero NVRAM writes)**:
  - **Independent `4:3 OPEN GATE` (`3840×2880`)**: Listed under `MOVIE FORMAT: GF → MOVIE MODE` with custom FFVG icons (menu, Q-menu, LCD/EVF HUD, card-slot badges, top Sub-LCD bitmap) while keeping stock `35mm 4.8K 3:2` and both playback paths intact. `50P / 59.94P` fall back to `24P` and show disabled inside OG; guarded against stale cross-commits with HS Movie.
  - **`MOVIE SETTING` RAM-only switches**:
    - **`INTERNAL RAW (RAW-A)`** (`ON / OFF`)
    - **`180 DEG SHUTTER`** (`ON / OFF`)
    - **`F-LOG2 SHARPNESS`** (`OFF / ETERNA / HALF / ZERO`, default `ETERNA`): Applies GFX ETERNA 55's softer cinema F-Log / F-Log2 / F-Log2 C base sharpness curve (`[5..0]` vs stock `[11..0]`) live in-camera.
  - **Language-reload immune**: All custom UTF-16LE strings and icons reside in `[0x00DB1000, 0x00F00000)`, strictly outside the runtime `[0x00F00000, 0x00F60000)` language bank.

### 8. GFX100RF 4-Mode Digital Stills Crop (`1.3x / 1.8x / 2.3x`) `rf-crop`

- **What it does**: Brings GFX100RF-style multi-focal digital center crop framing to GFX100 II stills shooting with live dark masking in LCD & EVF and lossless center-cropped outputs.
- **How to enable**: `MENU/OK` → **`SHOOTING SETTING`** → Page 3 Row 18 **`DIGITAL CROP`** (volatile RAM-only; always resets to **`OFF`** on cold boot).
- **Four modes & live single-line resolution footer across all 7 native aspect ratios (`4:3 / 3:2 / 16:9 / 1:1 / 65:24 / 5:4 / 7:6`)**:

| Mode | Crop Factor | `4:3` Output | `3:2` Output | `16:9` Output |
| :--- | :---: | :--- | :--- | :--- |
| **`OFF`** | `1.00×` | `11648×8736 (101.8MP)` | `11648×7768 (90.5MP)` | `11648×6552 (76.3MP)` |
| **`1.3x`** | `1.29×` | `9056×6792 (61.5MP)` | `9056×6040 (54.7MP)` | `9056×5096 (46.1MP)` |
| **`1.8x`** | `1.81×` | `6448×4840 (31.2MP)` | `6448×4304 (27.8MP)` | `6448×3624 (23.4MP)` |
| **`2.3x`** | `2.28×` | `5120×3840 (19.7MP)` | `5120×3416 (17.5MP)` | `5120×2880 (14.7MP)` |

- **LiveView & safety boundaries**:
  - Active in Still **`P / S / A / M` + Image Size `L` + `JPEG` or `RAW+JPEG` + Single / `CL/CH` Drive + `35mm Format Mode OFF`**.
  - Renders a `58%` darkened mask + crisp frame lines in LCD & EVF; automatically greys out and clears the mask with a concise 1-line footer reason (e.g., `Set Image Size to L`) in Movie mode, 35mm ON, M/S size, RAW-only, HEIF/TIFF, or Bracket/Pixel Shift/Multi-Exposure.
  - Requires Plan B (`native-menu`); zero NVRAM writes; in `RAW+JPEG`, JPEG is cropped while `.RAF` preserves full uncropped sensor data.

### 9. Global UI Responsiveness Boost (`UI Turbo`) `ui-turbo`

- **What it does**: Eliminates GFX100 II menu sluggishness across four layers — animation engine, physical key/lever scanning, RTOS task scheduling, and EVF/touch timers. Lives cleanly in `[0x00EF8000, 0x00F00000)` (~21 KiB) and **builds standalone or composes with any subset (6-in-1, R3, or Plan B + RF Crop) with 0-byte conflicts**.
- **Four-layer acceleration (safe dual-VSYNC daily default)**:

| Layer | Stock GFX100 II | `ui-turbo` (Daily Default) | Safeguards |
| :--- | :--- | :--- | :--- |
| **Menu Animation Engine** (Sec 6) | Drawers/slides `140–280 ms`; OK blink/freeze `280–760 ms`; fades `500 ms` | **`fast` (default)**: slides/zooms **`64 ms`**, OK blink/freeze/fade **1-frame instant** (optional `--ui-turbo-mode instant` 0-extra-frame snap) | Always lands on exact endpoint geometry & fires full `done_cb` cleanup; preserves 5 s recurring text scroll |
| **Key & 8-Way Lever Scan** | `25 ms` (40 Hz) scan; nav/lever repeat `1000 ms` init / `250 ms` repeat | **`12 ms` (83 Hz) scan** (including main 8-way Focus Lever at 12 ms); menu/playback repeat **`200 ms` init / `60 ms` repeat** | Preserves `deb=2` anti-bounce; **`/2` divider keeps sub-MCU traffic at `24 ms`**; command dials remain stock `2 ms` (500 Hz) |
| **RTOS Scheduling & Wait** | `TSK_UILIB` prio `9`, `TSK_VGLI` prio `7`; busy wait `dly_tsk(3 ms)` | `TSK_UILIB` → **`7`**, `TSK_VGLI` → **`6`** (prevents inversion, stays below real-time HW tasks); poll **`1 ms`** | Preserves Core 0 affinity (never touches Core 2 Linux) |
| **EVF Switch & Touch Timers** | EVF↔LCD OSD mute `500–800 ms`; eye-sensor idle `100 ms`; menu-NG lock `400 ms`; touch long-press `900 ms` / release `64 ms` | OSD mute **`300 ms`**; eye-sensor idle **`50 ms`**; menu-NG **`180 ms`**; touch long-press **`500 ms`** / release **`48 ms`** / touch repeat cap **`60 ms`** | Zero EEPROM mirror writes; global `125 ms` timer divisor untouched |

- **Optional CLI switches**: `--ui-turbo-mode instant` (0-frame snap) and `--ui-turbo-60fps` (experimental single-VSYNC OSD; default dual-VSYNC is recommended for daily use).

### Active CMOS Area Reference

![GFX100 II Active CMOS Area Proportional Overlay](./docs/assets/02-sensor-areas-en.svg)

| Mode / Reference | Readout → Output | Physical Area | 35mm Eq. | Area Comparison |
| :--- | :--- | :--- | :--- | :--- |
| **GFX100 II Full 4:3** (Ref) | `11648×8736` (`101.8MP`) | `43.8 × 32.9 mm` (`1,439 mm²`) | `0.79×` | 100% GFX 4:3 |
| **Open Gate 4:3 (23.98–29.97P)** | `11520×8640` → **`3840×2880`** | **`43.3 × 32.5 mm`** (`1,407 mm²`) | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** FF 3:2 |
| **Digital Crop `1.3x / 1.8x / 2.3x` (4:3 Stills)** | `9056×6792` / `6448×4840` / `5120×3840` | `34.1×25.5` / `24.2×18.2` / `19.3×14.4 mm` | `1.02× / 1.43× / 1.80×` | `61.5MP / 31.2MP / 19.7MP` (all 7 aspects) |
| **8K → 4K Oversampling** | `7680×4320` → **`3840×2160`** | **`28.9 × 16.2 mm`** (`469 mm²`) | **`1.25×` (APS-H)** | **1.35×** Super35 / **1.51×** APS-C |
| *35mm Full Frame 16:9 (Ref)* | — | `36.0 × 20.25 mm` (`729 mm²`) | `1.00×` | Standard 16:9 Full Frame |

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
| **[GFX ETERNA 55 Updater](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)** (`GXUP0009.DAT`) | Builds containing **Open Gate / Plan B / `flog2c-cinema`**; not needed for standalone `ui-turbo` or `shutter-180,raw-a` | **v1.20** (required for Plan B sharpness curve): `342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3`<br>**v1.10**: `d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193` |

- Keep the ETERNA file on your computer only — **never** install it on a GFX100 II. Always pass your GFX100 II version (`2.50` or `2.51`) to `--fw-version`.
- Tools required: **Git**, **Python 3.10+**, **`clang`** (with AArch64 assembler/compiler: `xcode-select --install` on macOS, `sudo apt install clang` on Linux, `winget install LLVM.LLVM` on Windows), and **Rust `>= 1.88` + Cargo** (for the Slot 2 packager and `fraw-tool`).

### 4-Step Local Build

#### Step 1: Install Python Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

#### Step 2: Build the External Slot 2 Packager (One-Time)

```bash
python3 scripts/build_packager.py
```

When you see `[PASS] Packager ready`, continue to Step 3. The executable is `build/packager/gfx100ii-sd-card` (`.exe` on Windows). The [build script](scripts/build_packager.py) fetches pinned [openfugaku-tools `98e18fe`](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9) and compiles our standalone `GPL-2.0-only` [wrapper](tools/gfx100ii-sd-card.rs) with locked dependencies.

#### Step 3: Build via Local Desktop UI or CLI

**Option A: Local Modular Customizer UI (Pick Any Subset of the 9 Modules & Live Memory Map)**

```bash
python3 build.py --ui --port 8765 --firmware-dir firmware --out-dir build \
  --packager build/packager/gfx100ii-sd-card
```

Open **`http://127.0.0.1:8765/`** in your desktop browser, pick `v2.50` or `v2.51`, choose the flagship **9-in-1 Daily Suite** preset (or toggle any valid subset), inspect live memory meters, and download your audited Slot 2 `.zip`.

**Option B: One-Command CLI**

```bash
# 1. Recommended Flagship 9-in-1 (Plan B Native Menu + In-Camera RAW/Shutter/Sharpness + RF Crop 1.3x/1.8x/2.3x + UI Turbo)
python3 build.py --target plan-b --rf-crop --ui-turbo --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 2. Standalone Global UI Turbo (no ETERNA updater needed, safe dual-VSYNC daily default)
python3 build.py --target ui-turbo --fw-version 2.50 --firmware-dir firmware --out-dir build-ui \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 3. Classic 6-in-1 Full Suite (zero UI string changes)
python3 build.py --fw-version 2.50 --firmware-dir firmware --out-dir build-full \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 4. Daily ProRes-only 6-in-1 (R3 + HDMI 4:3 + UI Turbo, omits raw-a)
python3 build.py --features og-24p,oversampled-4k,shutter-180,fast-waveform,hdmi-4x3,ui-turbo \
  --fw-version 2.50 --firmware-dir firmware --out-dir build-prores \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 5. Optional UI Turbo animation/VSYNC switches (`instant` 0-frame snap or `--ui-turbo-60fps`)
python3 build.py --target ui-turbo --ui-turbo-mode instant --fw-version 2.50 --firmware-dir firmware --out-dir build-instant \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip
```

> **Experimental CLI targets**: `--target opengate-48p` (48.00P / 47.95P Open Gate, composable with `--flog2c-cinema`) and `--target flog2c-cinema` remain available for standalone testing.

> **Match Your Firmware Version**: Always match `v2.50` vs `v2.51` to your camera body, and copy `ffboot.bin` and `marble_init.bin` together as a pair from the same build folder.

#### Step 4: Format SD Card (MBR + FAT32) & Copy to Root

1. Format an SD card as **MBR + FAT32** (the XP5 early bootloader does **not** boot from exFAT or GPT):
   - **`≤ 32 GB` SDHC**: Format natively as **MBR + FAT32**.
   - **`> 32 GB` SDXC**: Create a `≤ 32 GB` (e.g., 16 GB) primary **MBR FAT32** partition (format inside the camera later to restore full capacity).
2. Copy **`ffboot.bin`** and **`marble_init.bin`** directly to the **root directory** of the FAT32 partition, safely eject, and follow [Section 2](#2-cold-boot--recovery).

---

## 4. RAW Post-Production (`fraw-tool`)

Use the zero-dependency Rust converter in [`tools/fraw-tool/`](./tools/fraw-tool/) to stream `.FRW` files directly from your Slot 1 CFexpress card into color-calibrated **CinemaDNG + synced 24-bit/48 kHz BWF WAV** for DaVinci Resolve:

> **Rebuild before use**: Run `cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml` to include the latest recovery & non-clobbering safety fixes (PR #6–#9).

**Option A: Local Desktop Batch Transcode GUI**

```bash
python3 tools/fraw-tool/gui.py --open
# or: python3 build.py --raw-ui
```

Opens **`http://127.0.0.1:8766/`** (Chinese / English / Korean / Japanese): auto-detects CFexpress cards, pairs `.MOV` audio/timecode, renders source frame previews, checks free disk headroom, recovers damaged power-loss clips, and batch-exports with **SOF3 lossless compression** (~50% smaller, bit-exact with NR off; [NR usage & limits](tools/fraw-tool/README.md)).

**Option B: Direct CLI**

```bash
cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml
./tools/fraw-tool/target/release/fraw-tool inspect /Volumes/CFEXPRESS/G50000.FRW
./tools/fraw-tool/target/release/fraw-tool direct-export \
  /Volumes/CFEXPRESS/G50000.FRW \
  --mov /Volumes/CFEXPRESS/DCIM/101_FUJI/DSCF0001.MOV \
  --compression sof3 \
  --out ./export_clip01
```

---

## 5. Future Research

Active research tracks (not yet buildable; reserved as budget simulation slots in the customizer UI):

- **Autofocus Enhancements**: Subject recognition, identity retention, and anti-distraction tracking AF research.
- **Next-Gen Modularity & More Memory Space**: Tracking next-gen modular/stage-2 boot loaders and exploring additional safe camera memory regions so future AF modules can coexist freely.

---

## 6. Developer Reference

<details>
<summary>Show: Verification Gates, Memory Map & Unit Tests</summary>

- **Zero FP/SIMD & Indirect-Branch Guard**: Every synthesized AArch64 instruction is verified via Capstone.
- **Stock Anchor & Byte-Exact Audit**: Every stock call prologue digest, Section-5/Section-6 atomic installer guard, cross-version fail-closed rollback, `ffboot.bin` diff (0 unapproved bytes), and `marble_init.bin` CRC32 + zero-run disjointness is verified automatically.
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
- **Trademarks**: "FUJIFILM", "GFX", "GFX100 II", "GFX100RF", "GFX ETERNA", and "Premista" are registered trademarks or **trademark** property of FUJIFILM Corporation and/or its affiliates. "Apple" and "ProRes" are trademarks of Apple Inc. "Adobe", "DNG", and "CinemaDNG" are trademarks of Adobe Inc. "Blackmagic Design" and "DaVinci Resolve" are trademarks of Blackmagic Design Pty. Ltd. "Sony" is a trademark of Sony Group Corporation. "Atomos" and "Ninja" are trademarks of Atomos Limited. "CFexpress" is a trademark of the CompactFlash Association. All trademarks are referenced solely for technical interoperability.
- **No Copyrighted Firmware**: Zero vendor binaries or firmware dumps are distributed here; users supply their own official `.DAT` updaters locally.
- **No Warranty**: Provided **"AS IS"**, **without warranty of any kind**. Even with **RAM-only** Slot 2 boot, modifying camera runtime behavior carries risk — verify thoroughly before critical shoots.
- **License**: **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](./LICENSE). To remain license-compatible with upstream [`openfugaku-tools`](https://github.com/openfugaku/openfugaku-tools) (`GPL-2.0-only`), the standalone host wrapper [`tools/gfx100ii-sd-card.rs`](./tools/gfx100ii-sd-card.rs) is explicitly licensed **`GPL-2.0-only`** and invoked strictly out-of-process as an external CLI. Full license boundaries and third-party notices are documented in [`UPSTREAM.md`](./UPSTREAM.md).
