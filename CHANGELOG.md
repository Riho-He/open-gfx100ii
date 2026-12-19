# 更新日志 · Changelog

## v0.3.1 · 2026-12-20 · Open Gate 暗部水平条纹（Banding）修复

### 中文

- **修复 Open Gate 23.98P / 24.00P 阴影滚动水平条纹（Banding）**：
  - 感谢社区测试反馈：此前所有 Open Gate 版本在暗部拉亮播放时会出现轻微的周期性滚动水平条纹（在 `.FRW` RAW、F-Log2 与 H.265 均可见，在原厂 4K 16:9 中不存在）。
  - **根因与修复**：Open Gate 时序行 `timing_row[113]`（实际行周期 `HTS = 494 / 496`）此前从 GFX100 II 原厂 `row 81`（`HTS = 508 / 510`）复制辅助项 `TROW_AUX0 / TROW_AUX1 / TROW_AUX2`，导致板载 DC-DC 电源 PWM 同步时钟分频与 IBIS 载波 `FreqMode` 停留在 `HTS = 508` 档位（`FreqMode = 1`），与 `HTS = 494` 行频失锁产生拍频干扰。本版改为对齐同为 `HTS = 494 / 496` 的原厂 4K 16:9 `row 79`（`FreqMode = 4`，`ch1/ch3` 分频与 `494 = 26×19` 整数锁相，同步将电子快门时间偏置 `TROW_AUX2` 校准为 `408`）。
  - **零回归边界**：仅调整 Open Gate 独占行 `timing_row[113]` 的 3 处只读查表偏移，补丁字数与引导链布局零增长，不触碰任何原厂模式；同步生效于 GFX100 II `v2.50` / `v2.51` 双版本及全部包含 `og-24p` 的构建目标（`--target full`、`--target r3`、`--target og-24p` 与 `--features` / `--ui` 定制组合）。
  - **验证结果**：新增双版本 `TROW_AUX0/1/2 == row 79` 离线 Unicorn 回归断言（`tests/` 全量 14 项通过、`scripts/release_audit.py` 0 告警）；并在真实 GFX100 II v2.50 机身上完成极限暗部（12-bit RAW 阴影均值仅高于黑电平 `+0.9 DN`）与原厂 4K 16:9 同机位 A/B 实拍对比——修复后 Open Gate 在光学黑边、12-bit RAW 阴影频谱及 10-bit H.265 同暗部区域中均无周期水平条纹，暗部噪底与原厂 4K 16:9 基准完全一致。
  - **升级指引**：已制作含 Open Gate 的旧版启动卡（`v0.3.0` 及更早）用户，请拉取本版源码按机身版本重新构建，并成对替换 Slot 2 SD 卡根目录的 `ffboot.bin` 与 `marble_init.bin`（不含 Open Gate 的组合无需重建）。

### English

- **Fix Open Gate 23.98P / 24.00P Shadow Line Banding**:
  - Thanks to community test feedback identifying faint moving horizontal shadow banding unique to Open Gate (visible across `.FRW` RAW, F-Log2, and H.265, absent in stock 4K 16:9).
  - **Root cause & fix**: Open Gate's `timing_row[113]` (`HTS = 494 / 496`) previously copied `TROW_AUX0 / TROW_AUX1 / TROW_AUX2` from stock GFX100 II `row 81` (`HTS = 508 / 510`), selecting `FreqMode = 1` instead of `FreqMode = 4` for the board DC-DC regulator PWM sync clocks and IBIS carrier — causing an unlocked beat against the `HTS = 494` line rate. `v0.3.1` aligns `TROW_AUX0/1/2[113]` to stock 4K 16:9 `row 79` (same `HTS = 494 / 496`, `FreqMode = 4` integer-locked via `494 = 26×19`, and exact electronic shutter offset `TROW_AUX2 = 408`).
  - **Zero-regression footprint**: Changes only 3 read-only table offsets on Open Gate's isolated `timing_row[113]` with zero code-cave growth and zero impact on any stock mode. Applies across both GFX100 II `v2.50` and `v2.51` for every build containing `og-24p` (`--target full`, `--target r3`, `--target og-24p`, and `--features` / `--ui` custom bundles).
  - **Verification**: Added dual-version Unicorn regression checks verifying `TROW_AUX0/1/2[113] == row 79` (`14/14` tests pass, `release_audit.py` clean). Verified on real GFX100 II v2.50 hardware in an extreme deep-shadow A/B test (`+0.9 DN` above 12-bit RAW black level) against stock 4K 16:9: both 12-bit RAW (optical black + active shadow FFT) and 10-bit H.265 match stock 4K 16:9's noise floor with zero periodic horizontal banding.
  - **Upgrade**: Users with existing `v0.3.0` (or earlier) Open Gate Slot 2 cards should pull `v0.3.1`, rebuild for their camera firmware (`2.50` or `2.51`), and replace `ffboot.bin` and `marble_init.bin` together (non-Open-Gate bundles are unchanged).

---

## [v0.3.0](https://github.com/Riho-He/open-gfx100ii/releases/tag/v0.3.0) · 2026-12-18 · RAW-A v1.0 无压缩内录、Open Gate HDMI 4:3 与模块化定制打包器

### 中文

- **机内 12-bit 无压缩 Bayer RAW 内录（`raw-a` · RAW-A v1.0 日常版）**：
  - 无需外接 Atomos 录机，直接将传感器去马赛克前的 12-bit 无压缩 Bayer RAW 持续写入 Slot 1 CFexpress Type B 卡，同期原厂 `.MOV`（含 24-bit/48 kHz 音频）与 LCD/EVF 实时监看完好。
  - 支持 **Open Gate 4:3 `3840×2880`（23.98P / 24.00P）** 与 **4K 16:9（23.98 / 24 / 25 / 29.97P）**；自动安全跳过 8K/5.8K。
  - 已修复防覆盖与长录上限：开机自动探测续编 `G50000.FRW .. G59999.FRW`、不限时长与段数、卡满/出错安全收尾；逐帧写入实时相机白平衡、ISO、快门、光圈、帧率与同步时间戳。
  - 随仓库内置零依赖 Rust 后期工具 [`tools/fraw-tool/`](./tools/fraw-tool/) 与**本地桌面端一键批量转码台 GUI**（`python3 tools/fraw-tool/gui.py --open` / `python3 build.py --raw-ui`）：自动发现 CFexpress 卡并配对同期 `.MOV` 音频、支持逐帧画面预览与断电抢救，内置 GFX100 II 双光源色彩矩阵，支持 **`--compression sof3`（ISO/IEC 10918-1 Lossless JPEG 逐位无损压缩，磁盘体积省约 50%）**、`raw12` 与 `raw16` 三种格式及 `--pdaf-repair`。
- **Open Gate HDMI 4:3 居中监看（`hdmi-4x3`）**：
  - Open Gate 23.98/24P 外接普通 HDMI 监视器/录机时保持标准 16:9 信号、4:3 画面居中撑满高度、左右等宽黑边（FHD `1440×1080` +240 px，UHD `2880×2160` +480 px），不拉伸、不裁切。
- **模块化自由勾选打包器（命令行 `--features` + 本地桌面端网页界面 `--ui`）**：
  - 现有 6 个模块（`og-24p`、`oversampled-4k`、`shutter-180`、`fast-waveform`、`hdmi-4x3`、`raw-a`）全部零冲突共存于单张 Slot 2 卡（默认 `--target full` 六合一全能套装），并支持自由勾选全部 **63 种非空组合**（双版本 `v2.50 / v2.51` 共 126 组合全通过 Unicorn 引导链仿真验真）。
  - 经典 **R3 四合一（`--target r3`）** 及各单功能目标保持 100% 向后兼容。
- **文档与 AI 陪跑部署提示词全面重写**：按单个功能结构重写中英文 `README`，并同步升级 `DEPLOY_PROMPT.md`。

### English

- **Internal 12-bit Uncompressed Bayer RAW Recording (`raw-a` · RAW-A v1.0 Daily-Ready)**:
  - Records true pre-demosaic 12-bit Bayer RAW directly to Slot 1 CFexpress Type B while keeping stock `.MOV` (24-bit/48 kHz PCM audio) and live LCD/EVF monitoring active.
  - Supports **Open Gate 4:3 `3840×2880` (23.98P / 24.00P)** and **4K 16:9 (23.98 / 24 / 25 / 29.97P)**; safely auto-skips 8K / 5.8K.
  - Includes power-cycle-safe anti-overwrite numbering (`G50000.FRW .. G59999.FRW`), uncapped duration/clips, graceful card-full handling, per-frame live WB/ISO/shutter/aperture/FPS metadata, zero-dependency Rust converter [`tools/fraw-tool/`](./tools/fraw-tool/) (bit-exact **`--compression sof3` Lossless JPEG ~50% smaller**, `raw12`, `raw16`, `--pdaf-repair`), and a **local desktop batch transcode GUI** (`python3 tools/fraw-tool/gui.py --open` / `python3 build.py --raw-ui`) with CFexpress card detection, `.MOV` audio auto-pairing, live frame preview, disk-headroom meter, and one-click recovery.
- **Open Gate HDMI 4:3 Centered Monitoring (`hdmi-4x3`)**:
  - Preserves true 4:3 aspect on standard 16:9 HDMI monitors/recorders during Open Gate 23.98/24P (FHD `1440×1080` +240 px bars, UHD `2880×2160` +480 px bars) with HDMI RAW OFF.
- **Modular Customizer (`--features` CLI + `--ui` Local Desktop Web UI)**:
  - All 6 modules coexist cleanly on a single Slot 2 SD card (`--target full` default 6-in-1), with arbitrary selection across all **63 non-empty subsets × v2.50/v2.51 (126/126 Unicorn-verified)** and live Section-4/BSS budget meters.
  - Classic `--target r3` (4-in-1) and standalone module targets remain 100% backward compatible.
- **Rewritten Docs & Guided AI Deployment Prompt**: Cleaner feature-by-feature `README.md` / `README.en.md` and updated `DEPLOY_PROMPT.md`.

---

## [v0.2.2](https://github.com/Riho-He/open-gfx100ii/releases/tag/v0.2.2) · 2026-12-16 · 180° Shutter Fix & R3 Update

### 中文

**R3 四项功能及 1/60 快门修复均已在 GFX100 II v2.50 和 v2.51 上通过实机测试。** 在视频 S/M 档切换帧率后，180° 快门跟随会设置一次快门速度。此后可以从 1/60 向两边调节，退出菜单保留手动值。下一次改变帧率时恢复自动跟随。

**R3 四合一成为唯一组合包**，包含 Open Gate 24P、8K 超采 4K、180° 快门跟随和 30 ms 白色波形图。

- 原命令使用 `--target r2` 时，移除这两个参数即可默认构建 R3。四个独立功能仍可单独构建。
- `--target all` 生成五份清单。加上 `--sd-card` 时只打包 R3。
- 已使用旧版启动卡的用户，请用本版源码按机身固件版本重新构建，并成对替换 `ffboot.bin` 和 `marble_init.bin`。仅限 Slot 2 RAM-only。

### English

**All four R3 features, including the 1/60 shutter fix, passed camera tests on GFX100 II v2.50 and v2.51.** After a frame-rate change in Movie S or M, you can now dial the shutter speed in either direction from 1/60. Your choice survives menu exit. Automatic 180° follow resumes on the next frame-rate change.

**R3 is the only bundle.** It combines Open Gate 24P, 8K oversampled 4K, 180° shutter follow and the 30 ms white waveform.

- Remove `--target r2` from older commands to build R3 by default. All four standalone targets remain available.
- `--target all` builds five manifests. Adding `--sd-card` packages R3 only.
- To update an existing card, rebuild from this source for your camera firmware and replace `ffboot.bin` and `marble_init.bin` together. Use Slot 2 only (RAM-only).

## v0.2.1 · 2026-12-16 · ETERNA 55 v1.20

构建 Open Gate、R2 或 R3 时，现在可以直接使用[富士官网](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)提供的 **GFX ETERNA 55 v1.20**，无需再找 v1.10。感谢 @CarpYang 在 [#1](https://github.com/Riho-He/open-gfx100ii/issues/1) 中反馈。

- **原有命令继续有效。** 把 `GXUP0009.DAT` 放入 `firmware/`，构建器会自动识别 v1.10 或 v1.20。两版共存时优先选 v1.20，也可用 `--eterna-dat <路径>` 指定文件。
- **机身版本仍选 2.50 或 2.51。** ETERNA 固件只供电脑读取参数，切勿刷入 GFX100 II。已有启动卡无需因 ETERNA 版本变化重新制作。
- **验证结果。** 对同一机身版本，两版 ETERNA 生成的六份补丁清单和 R3 的两个启动文件均逐字节一致。构建器校验整包、解压数据和九处 Open Gate 参数，并在回执中记录 ETERNA 版本和 SHA-256。

自 v0.2.0 标签以来，Open Gate 24P、R2、R3 也已支持 GFX100 II v2.51 构建。v0.2.1 发布时已完成 Unicorn ARM64 回放和启动文件 CRC32 校验。后续实机结果见 v0.2.2。

### English

Open Gate, R2 and R3 now accept the [official GFX ETERNA 55 v1.20 download](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/). The same commands still work with v1.10. Place `GXUP0009.DAT` in `firmware/`. The builder prefers v1.20 when both files are present. Use `--eterna-dat <path>` to choose one.

Keep `--fw-version` set to your GFX100 II firmware (2.50 or 2.51). Never install the ETERNA updater on the GFX100 II. For each camera version, both ETERNA inputs produced byte-identical manifests and R3 boot files. Existing cards need no rebuild for this change.

This release also includes Open Gate 24P, R2 and R3 builds for GFX100 II v2.51. ARM64 emulation and boot file CRC32 checks passed at release time. See v0.2.2 for subsequent camera test results.
