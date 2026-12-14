# open-gfx100ii

> **Open-source, RAM-only (Slot 2) firmware enhancements for the FUJIFILM GFX100 II.**  
> **First release — The Verified Video Trio**: **True 4:3 Open Gate 24P**, **8K `1×1` → 4K 30P Hardware Oversampling**, and **Reload-Safe 180° Shutter Angle Auto-Follow**, running together from a single **Slot 2 SD card** with **zero NOR Flash / NVRAM writes**.
>
> **FUJIFILM GFX100 II 开源纯内存（RAM-only / Slot 2）机身增强项目。**  
> **首期发布「实机已验证视频三件套」**：单张 Slot 2 SD 卡零冲突共存运行 **真 4:3 Open Gate（23.98P / 24.00P）**、**真 8K `1×1` 无跳行硬件超采 4K 30P**、**180° 快门角自动跟随**。**不刷写机身 NOR Flash 与 NVRAM，拔卡重启即 100% 恢复原厂固件。**
>
> 👉 **[Read the Dedicated Achievements Showcase / 查看独立成果专题介绍 → `ACHIEVEMENTS.md`](./ACHIEVEMENTS.md)**

---

## 1. Feature Summary / 核心功能一览

| Module | Replaced Stock Mode / 替换的原厂档位 | Active CMOS Area & Crop | Verified Output / 实际输出能力 | Firmware | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Open Gate 24P** (`opengate-24p`) | **Replaces `35mm (4.8K 3:2)` @ `23.98P / 24.00P`**<br>*(LCD menu label stays `35mm 4.8K 3:2`)* | **GF `1.00×`** (`≈ 43.3 × 32.5 mm`, **`1,407 mm²`**, **97.8%** of full GFX 4:3 / **1.63×** FF 3:2, `≈ 0.80×` 35mm eq.) | True **3840×2880 (4:3)** at **23.98P & 24.00P** (`0.000 ppm` dual-HTS), full **PDAF**, zero **S1/AF-ON** FOV jump, native in-camera playback, ProRes HQ/422/LT | `v2.50` | **Verified** |
| **8K `1×1` → 4K Oversampling** (`oversampled-4k`) | **Replaces `Premista (5.4K 17:9)` @ `23.98–29.97P`**<br>*(LCD menu label stays `Premista 5.4K`)* | **APS-H** — **GF `1.52×`** (`1.5167×`) / **`1.25×` 35mm eq.** (`28.9 × 16.2 mm`, **`469 mm²`**, diag `33.1 mm`; **32.6%** of GFX 4:3, **43.5%** of GFX 16:9, **1.35×** Super35, **1.51×** APS-C) | Unmodified stock `SPI 12` **7680×4320 `1×1`** full-pixel readout → **3840×2160** (`2.000×` integer hardware RZL2 downscale), **23.98 / 24 / 25 / 29.97P**, **H.265 4:2:2 10-bit** & **ProRes**, native 4K playback | `v2.50`, `v2.51` | **Verified** |
| **180° Shutter Angle Follow** (`shutter-180`) | **Replaces NO resolution slot** — global in Movie **S / M** manual shutter (HF Flickerless OFF, High Speed Rec OFF) | Works across **all** stock & modded video modes | Auto-tracks **180° shutter** on FPS change (`23.98/24→1/48`, `25→1/50`, `29.97→1/60`, `50→1/100`, `59.94→1/120`), preserves manual dial override, survives menu-exit parameter rebuilds via volatile RAM (`0x01DF5FFC`) | `v2.50`, `v2.51` | **Verified** |
| **R2 Video Trio Bundle** (`r2`) | All 3 active together; **all other stock modes untouched** (`8K`, `DCI 8K`, `4K HQ`, `4K`, `DCI 4K`, `FHD`, Stills) | Both **GF `1.00×` Open Gate** & **APS-H `1.52×` 8K→4K** active on one card | Zero-conflict coexistence in `<3.2 KB` of Section 4 cave RAM (`712 B` free), `0` FP/SIMD instructions, `0` NOR/NVRAM writes | `v2.50` | **Verified** |

> **Why do the menu names stay `35mm 4.8K 3:2` and `Premista 5.4K`? / 为什么菜单文字没有改名？**  
> To stay minimal and 100% safe across all camera languages, these patches do **not** modify Fujifilm's UI text strings. Instead, they hijack two rarely used cinema-crop slots (`35mm 4.8K 3:2` and `Premista 5.4K`) while leaving every everyday mode (**`8K`**, **`DCI 8K`**, **`4K HQ`**, **`4K`**, **`DCI 4K`**, **`FHD`**, and all **Still Photo** modes) **100% untouched**. See [Section 4](#4-on-camera-usage--实机操作与替换档位指南) for step-by-step selection instructions.

### Active CMOS Area Reference / 实际成像 CMOS 面积对照（基于 GFX100 II `3.76 µm` 像元）

| Format / 模式 | Active Pixels / 实际读出像素 | Physical Size / 物理尺寸 | Diagonal / 对角线 | Active Area / 成像面积 | Crop vs GFX / 机身裁切 | 35mm Eq. Crop / 等效全画幅 | Area Comparison / 面积对比 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **GFX100 II Full 4:3** (Reference) | `11648 × 8736` | `43.8 × 32.9 mm` | `54.8 mm` | `1,439 mm²` | `1.00×` | `0.79×` | 100% GFX 4:3 (`1.67×` FF 3:2) |
| **Open Gate 4:3 (23.98/24P)** | `11520 × 8640` (3×3 → `3840×2880`) | **`43.3 × 32.5 mm`** | **`54.2 mm`** | **`1,407 mm²`** | **`1.00×`** (GF) | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** FF 3:2 |
| **8K `1×1` → 4K Oversampling** | `7680 × 4320` (`1×1` → `3840×2160`) | **`28.9 × 16.2 mm`** | **`33.1 mm`** | **`469 mm²`** | **`1.52×`** (`1.5167×`) | **`1.25×`** (**APS-H**) | **32.6%** GFX 4:3 / **43.5%** GFX 16:9 / **64.3%** FF 16:9 / **1.35×** Super35 / **1.51×** APS-C |
| *35mm Full Frame 16:9 (Ref)* | — | `36.0 × 20.25 mm` | `41.3 mm` | `729 mm²` | `1.22×` | `1.00×` | Reference 16:9 Full Frame |
| *Super35 16:9 / APS-C 16:9 (Ref)* | — | `24.9×14.0` / `23.5×13.2 mm` | `28.6` / `27.0 mm` | `349` / `311 mm²` | `1.76×` / `1.86×` | `1.45×` / `1.53×` | Smaller than 8K `1×1` APS-H |

---

## 2. Clean-Room & Safety Design / 零版权残留与硬件安全架构

1. **Zero Vendor Binaries Distributed / 零原厂固件分发**  
   This repository contains **source code and recipes only**. It does **not** include any FUJIFILM `.DAT` updaters, decompressed firmware dumps, `ffboot.bin` / `marble_init.bin` images, or pre-generated `.ram_patches.json` files. All patch manifests are synthesized locally on your own machine from official `.DAT` updaters you download directly from FUJIFILM.
2. **100% RAM-Only Boot (Slot 2) / 纯内存运行，绝不刷写主板**  
   Patches execute solely in volatile camera DRAM loaded from **SD Card Slot 2** via [`fujimod`](https://github.com/justjake/fujimod) SD-boot v1. Internal NOR Flash and NVRAM are never written. Power off and eject the Slot 2 card (or power on normally without the boot key combo) to return immediately to 100% stock firmware.
3. **Strict Verification Gates / 三层自动化校验**
   - Every emitted AArch64 instruction is round-trip verified via **Capstone** and checked for **zero FP/AdvSIMD instructions**.
   - Every stock instruction/table offset is strictly validated against SHA-256-verified official `.DAT` streams before patching.
   - Optional Slot 2 SD card packaging performs a **byte-exact diff audit** on `ffboot.bin` (0 unapproved bytes allowed) and **CRC32 verification** on `marble_init.bin`.

---

## 3. Quick Start — One-Command Local Build / 一键本地构建指南

### Prerequisites / 环境准备

- **Python 3.10+** (`capstone`, `pyelftools`)
- **`clang`** with AArch64 assembler support (needed to assemble `src/shutter_180/follow.S`; on macOS: `xcode-select --install`, on Linux: `sudo apt install clang`)
- Official FUJIFILM `.DAT` updaters placed in a local `firmware/` folder (gitignored):
  - **Required for all targets (`v2.50`)**: `GFX100II_v2.50_GXUP0006.DAT` (SHA-256 `b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1`)
  - **Required for `opengate-24p` & `r2` (`v2.50`)**: `ETERNA_GXUP0009.DAT` (GFX ETERNA 55 v1.10, SHA-256 `d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193`) — read locally at build time for sensor SPI / receiver / PDAF geometry tables
  - **Optional (`v2.51` standalone `oversampled-4k` / `shutter-180`)**: `GFX100II_v2.51_GXUP0006.DAT` (SHA-256 `cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59`)

### Step 1: Install Python Dependencies / 安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Step 2: Build Patch Manifests Locally / 一键生成补丁清单

```bash
# Default: build the merged R2 Video Trio (Open Gate 24P + 8K->4K + 180° Shutter) for v2.50
python3 build.py --target r2 --firmware-dir firmware --out-dir build

# Or build all v2.50 standalone manifests + merged R2 bundle at once
python3 build.py --target all --fw-version 2.50 --firmware-dir firmware --out-dir build

# Build v2.51 standalone manifests (8K->4K Oversampling + 180° Shutter Follow)
python3 build.py --target all --fw-version 2.51 --firmware-dir firmware --out-dir build
```

Generated manifests and a SHA-256 build receipt are written to `./build/` (gitignored):
- `build/r2_video_trio_v250.ram_patches.json`
- `build/opengate_24p_v250.ram_patches.json`
- `build/oversampled_4k_v250.ram_patches.json` / `oversampled_4k_v251.ram_patches.json`
- `build/shutter_180_v250.ram_patches.json` / `shutter_180_v251.ram_patches.json`

### Step 3: Package Slot 2 RAM-Only SD Card / 打包 Slot 2 启动卡

Install or build a `fujimod-recovery` SD-boot v1 packager from upstream [`justjake/fujimod`](https://github.com/justjake/fujimod) (note: upstream `fujimod` is licensed separately under GPL-2.0 and invoked externally as a standalone CLI binary), then run:

```bash
python3 build.py --target r2 --firmware-dir firmware --out-dir build \
  --sd-card --packager /path/to/gfx100ii-sd-card --zip
```

This automatically verifies that `ffboot.bin` differs from stock by **0 unapproved bytes** and `marble_init.bin` updates **only** its 4-byte `CRC32`, then outputs `build/sd-card-r2-v250/` containing:
- `ffboot.bin`
- `marble_init.bin`

### Step 4: Boot on GFX100 II (Slot 2 Only) / 相机实机启动方法

1. Format an SD card as **FAT32** (or use an existing FAT32 card) and copy **`ffboot.bin`** and **`marble_init.bin`** to the **root directory**.
2. Insert the SD card into **Slot 2** of a GFX100 II running matching stock firmware (`v2.50` for the R2 Video Trio).
3. With the camera powered off, **press and hold the Rear Command Dial + `AF-ON`**, then switch the camera **ON**.
4. Release the buttons once the camera boots. All three Video Trio features are now active in RAM until power-off!

---

## 4. On-Camera Usage / 实机操作与替换档位指南

After booting from the Slot 2 SD card (`Rear Command Dial Press + AF-ON + Power ON`), the camera LCD menu still shows the original Fujifilm slot names — use the table below to select each mod directly:

| What You Want / 你想用的功能 | Which Original Slot Was Replaced / 替换了哪个原厂档位 | How to Turn It On / 机内菜单怎么选 | How to Confirm It Is Active / 怎么确认已生效 |
| :--- | :--- | :--- | :--- |
| **Open Gate 4:3**<br>(`3840×2880`, GF `1.00×`) | **`35mm (4.8K 3:2)`**<br>(`23.98P` & `24.00P`) | **MOVIE** → `MOVIE SETTING` → `MOVIE MODE` → select **`35mm` / `4.8K (3:2)`** → choose **`23.98P`** or **`24.00P`** (Apple ProRes 422 / LT / HQ) | LiveView switches to **full medium-format 4:3 FOV** (no 35mm crop, zero S1/AF-ON FOV jump); recorded file is **`3840×2880` (4:3)** and plays back natively on-camera |
| **8K `1×1` → 4K Oversampling**<br>(`3840×2160`, APS-H `1.52×`) | **`Premista (5.4K 17:9)`**<br>(`23.98 / 24 / 25 / 29.97P`) | **MOVIE** → `MOVIE SETTING` → `MOVIE MODE` → select **`Premista` / `5.4K`** → choose **`23.98P` / `24P` / `25P` / `29.97P`**, codec **H.265 4:2:2 10-bit** (SD card) or **ProRes** | LiveView switches from `17:9` to **`16:9`** at the exact stock `8K` APS-H FOV (`1.52×` GF / `1.25×` 35mm); recorded file is standard **`3840×2160` 4K** with native 4K playback |
| **180° Shutter Angle Follow**<br>(`1/48 .. 1/120`) | **None** *(works globally across all video modes)* | **MOVIE** → **S** or **M** mode → **Manual shutter** → set **High-Frequency Flickerless = OFF** & **High Speed Rec = OFF** → change movie frame rate | Switching FPS automatically tracks `23.98/24→1/48`, `25→1/50`, `29.97→1/60`, `50→1/100`, `59.94→1/120`; manual shutter dial overrides & holds at that FPS; exiting menus keeps the followed shutter |

- **What stays 100% stock / 哪些原厂模式完全不受影响？**  
  **`8K (16:9)`**, **`DCI 8K (17:9)`**, **`4K HQ`**, **`4K (16:9)`**, **`DCI 4K (17:9)`**, **`FHD`**, and **all Still Photography modes** remain **100% unmodified**.

---

## 5. Architecture & Memory Coexistence Map / 架构与内存共存图

All three modules coexist cleanly inside GFX100 II Section 4 (`stream_00`) with **zero address overlap**:

```text
Section 4 RX Code Cave [0x016F5368 .. 0x016F6000) (3,224 B total)
├── 0x016F5368 .. 0x016F53F0  (136 B) : opengate-24p LiveView 4:3 + AF Box stubs (2 chain branches to os4k)
├── 0x016F53F0 .. 0x016F5400  ( 16 B) : shutter-180 table lookup tail (100% verbatim; + scattered RET gaps)
├── 0x016F5400 .. 0x016F5BFC (2044 B) : opengate-24p Sec5/Sec6 trampolines, tables, PDAF & S1 FOV stubs (1 chain call)
├── 0x016F5C00 .. 0x016F5D38  (312 B) : oversampled-4k leaf apply helper, 11 Sec5 entries & 4 stubs
└── 0x016F5D38 .. 0x016F6000  (712 B) : FREE unused cave space

Section 4 RW Tail [0x01DF5FFC .. 0x01DF6000) (4 B)
└── 0x01DF5FFC                (  4 B) : shutter-180 volatile runtime association word (zero-initialized in stock image)
```

---

## 6. Repository Self-Check & Tests / 自检与单元测试

Before committing or pushing any changes, run the automated copyright/hygiene audit gate and unit tests:

```bash
# 1. Automated copyright / binary / privacy / syntax audit (must report 0 findings)
python3 scripts/release_audit.py

# 2. Standalone unit tests (AArch64 encoders, 0-FP guard, Method-4 LZSS decoder, audit gate)
python3 -m unittest discover -s tests -v

# 3. Optional end-to-end build verification against your local official .DAT directory
GFX_FIRMWARE_DIR=./firmware python3 -m unittest discover -s tests -v
```

---

## 7. Project Structure / 目录结构

```text
open-gfx100ii/
├── build.py                         # One-command local synthesis & optional Slot 2 SD packaging CLI
├── ACHIEVEMENTS.md                  # Dedicated showcase of verified breakthroughs & specs
├── README.md                        # Bilingual documentation (this file)
├── LICENSE                          # GNU General Public License v3.0
├── requirements.txt                 # Python dependencies
├── recipes/
│   └── gfx100ii_v250_slot2.json     # Clean JSON Slot 2 RAM-only boot recipe (metadata/hashes only)
├── src/
│   ├── aarch64.py                   # Pure-Python AArch64 encoders, Capstone verifier, 0-FP/SIMD guard
│   ├── firmware_dat.py              # Pure-Python XP5 .DAT verifier & Method-4 LZSS unpacker
│   ├── opengate_24p.py              # Clean-room Open Gate 3840x2880 (23.98P/24.00P) builder
│   ├── oversampled_4k.py            # Clean-room 8K 1x1 -> 4K 30P RZL2 oversampling builder (v2.50/v2.51)
│   ├── shutter_180/
│   │   ├── follow.S                 # Reload-safe 189-word AArch64 shutter follow assembly
│   │   └── builder.py               # Clean-room shutter-180 builder & verifier (v2.50/v2.51)
│   └── bundle_r2.py                 # R2 Video Trio merger & byte-exact SD card auditor
├── scripts/
│   └── release_audit.py             # Pre-push copyright, binary, privacy & syntax self-check gate
└── tests/
    └── test_release_package.py      # Standalone unit & optional end-to-end test suite
```

---

## 8. Roadmap / 后续路线规划

`open-gfx100ii` launches with the real-camera-verified **Video Trio (`v0.1.0`)**. Upcoming modules planned for this same repository include:

- **Autofocus Enhancements / 对焦增强**：实机验证通过后的主体识别与追焦改进模块（与视频三件套同卡共存）
- **Color & Monitoring Tools / 色彩与监看工具**：硬件 3D LUT、示波器等影视工作流增强
- **Future Modular Boot / 下一代模块化启动**：持续跟进上游 `fujimod` SD Boot V2 对 XP5 / GFX100 II 的支持，探索按需热选补丁模块

---

## 9. Legal Notice, Disclaimers & License / 法律声明与开源协议

- **Unofficial Community Project / 非官方独立研究项目**: This is an independent, non-commercial open-source research project. It is **not affiliated with, endorsed by, authorized by, or sponsored by FUJIFILM Corporation**.
- **Trademarks / 商标声明**: "FUJIFILM", "GFX", "GFX100 II", "GFX ETERNA", and "Premista" are registered trademarks or trademarks of FUJIFILM Corporation and/or its affiliates. "Apple" and "ProRes" are trademarks of Apple Inc. All trademarks are referenced solely for descriptive interoperability and remain the property of their respective owners.
- **No Copyrighted Firmware / 零版权固件承诺**: No copyrighted firmware binaries, binary deltas extracted from proprietary images, or camera memory dumps are hosted or distributed here. Users must independently obtain official firmware updaters from FUJIFILM to run local patch synthesis.
- **No Warranty — Use at Your Own Risk / 免责声明**: This software is provided **"AS IS"**, **without warranty of any kind**, express or implied. Modifying camera runtime behavior — even via RAM-only SD boot — carries inherent risk. You assume full responsibility for verifying your firmware version, battery level, and test footage before any critical shoot.
- **License / 开源许可**: Licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](./LICENSE). Independent upstream tools such as [`fujimod`](https://github.com/justjake/fujimod) (GPL-2.0) are not bundled and remain governed by their own licenses.
