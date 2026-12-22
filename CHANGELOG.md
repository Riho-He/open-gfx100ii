# 更新日志 · Changelog

## v0.3.3 — RAW 降噪与四语言转码界面 / RAW Noise Reduction & Multilingual Converter

| 简体中文 | English |
| --- | --- |
| **已有 v0.3.2 启动卡？** 可以继续使用。本版更新的是电脑端转码、恢复和打包工具，无需重新制卡。 | **Already using a v0.3.2 boot card?** Keep using it. This update covers the desktop converter, recovery tool and packager. |
| **RAW 降噪（实验性，默认关闭）**　导出 RA5F 格式的 `.FRW` 素材时，可在去马赛克前降低噪声。标准档最多融合 7 帧，强档最多融合 9 帧。遇到跳帧或损坏的记录时，融合会在该处断开。 | **RAW noise reduction (experimental, off by default).** Reduce noise in RA5F `.FRW` clips before demosaicing. Standard combines up to 7 frames and Strong up to 9. Fusion stops at gaps and invalid records. |
| **保留细纹，减少运动时的过度平滑。** 多帧融合后，转码器对四个 Bayer 平面分别做重叠 4×4 离散余弦变换（DCT），共同判断哪些细节值得保留。遇到快速摇镜时，转码器会用当前帧限制平滑强度。缺少可靠纹理时会跳过位移校正。 | **Preserve fine textures and limit smoothing during motion.** After fusion, the converter applies overlapping 4×4 discrete cosine transforms (DCT) to each Bayer plane and uses all four planes to identify detail. During fast pans, the current frame helps limit smoothing. The converter skips shift correction when there is too little texture for reliable alignment. |
| **四语言转码界面**　可在侧栏切换中文、English、한국어 和日本語。浏览器记住语言，切换时保留所选素材和导出设置。预览显示源帧，降噪在导出时生效。 | **Four interface languages.** Switch between Chinese, English, Korean and Japanese in the sidebar without losing your selection or export settings. The browser remembers your language. Preview shows the source frame. Noise reduction runs during export. |
| **保护原素材和已有导出**　`fraw-tool recover` 只创建新文件，保护单个 RA5F 文件和分段 FRAW v1 素材。界面每次导出都新建目录，命令行拒绝覆盖同名 DNG 或 WAV。 | **Protect footage and previous exports.** `fraw-tool recover` creates new files only, for both single RA5F files and segmented FRAW v1 clips. The GUI creates a fresh folder for each export. The CLI refuses to overwrite existing DNG or WAV files. |
| **一条命令构建 Slot 2 打包器**　脚本获取固定版本的上游源码，自动加入包装器、编译并检查程序。中英文 README 和 Claude Code 部署指引已同步更新。定制界面会显示实际使用的打包器路径。 | **Build the Slot 2 packager with one command.** The script fetches a pinned upstream revision, adds the wrapper, builds it and verifies the executable. Both READMEs and the Claude Code setup guide now use this workflow. The customizer displays the selected packager path. |

#### 更新转码器 / Update the converter

从解压后的项目根目录重新编译并打开界面。即使已安装旧版，也需要重新编译才能启用降噪。

From the extracted project root, rebuild the converter and open the GUI. Rebuild even if you already have an older binary to enable noise reduction.

```bash
cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml
python3 tools/fraw-tool/gui.py --open
```

| 简体中文 | English |
| --- | --- |
| **建议先比较同一段的 24 帧。** 分别用关闭和标准档导出，检查暗部、细纹理和运动边缘。两档都可能削弱极淡的运动细节，强档更明显。降噪会改变像素，请保留原始 `.FRW`。 | **Compare the same 24 frames first.** Export once with NR Off and once with Standard. Check shadows, fine textures and moving edges. Both modes can soften faint moving details, especially Strong. NR changes pixel values, so keep your original `.FRW` files. |
| 命令行使用 `direct-export` 的 `--nr off`、`--nr standard` 或 `--nr strong`。FRAW v1 和混合批次仅支持关闭降噪。 | For CLI exports, use `direct-export` with `--nr off`, `--nr standard` or `--nr strong`. NR stays off for FRAW v1 and mixed batches. |

#### 构建打包器 / Build the packager

仅在需要制作新启动卡时运行。首次构建需要联网、Git、Python 3.10+ 和 Rust 1.88+（含 Cargo）。

Run this if you need to prepare a new boot card. The first build requires internet access, Git, Python 3.10+ and Rust 1.88+ with Cargo.

```bash
python3 scripts/build_packager.py
```

#### 验证与致谢 / Verification and credits

| 简体中文 | English |
| --- | --- |
| **降噪对比。** 在 14 个合成 RAW 场景中，新标准档导出 RAW16 的平均峰值信噪比（PSNR）比早期采用双边滤波的实验版高 3.98 dB。该结果仅适用于本次测试，不能换算为相机动态范围。 | **Denoising benchmark.** Across 14 synthetic RAW scenes, Standard averaged 3.98 dB higher peak signal-to-noise ratio (PSNR) in RAW16 exports than the earlier experimental bilateral filter. This result is specific to the test set and does not measure camera dynamic range. |
| 在 macOS 上关闭降噪后，RAW16、RAW12、SOF3 的样本输出分别与 v0.3.2 逐字节一致。降噪另用一组公开的手机 RAW 连拍做了检查。GFX100 II 实拍运动画面和 DaVinci Resolve 对降噪 DNG 的兼容性仍待验证。 | With NR off on macOS, the RAW16, RAW12 and SOF3 sample outputs each matched v0.3.2 byte for byte. We also checked denoising on a public phone RAW burst. Motion on GFX100 II footage and DaVinci Resolve support for denoised DNGs still need verification. |
| 离线构建 GFX100 II v2.50、v2.51 的六合一配置，两版的启动文件均与 v0.3.2 一致。本次未做实机测试。 | Both boot files from the full six-module build matched v0.3.2 for GFX100 II firmware v2.50 and v2.51 in offline tests. No new camera tests were run. |
| 感谢 [markerchun](https://github.com/Riho-He/open-gfx100ii/issues/3#issuecomment-7904801707) 提供原始多帧降噪算法、界面翻译和测试数据，感谢 [Yuqian-Shi](https://github.com/Riho-He/open-gfx100ii/pull/4) 修复恢复时的覆盖问题，感谢 [xpleasediex](https://github.com/Riho-He/open-gfx100ii/issues/5) 反馈打包器构建困难。 | Thanks to [markerchun](https://github.com/Riho-He/open-gfx100ii/issues/3#issuecomment-7904801707) for the original multi-frame NR algorithm, translations and measurements, [Yuqian-Shi](https://github.com/Riho-He/open-gfx100ii/pull/4) for the recovery fix, and [xpleasediex](https://github.com/Riho-He/open-gfx100ii/issues/5) for reporting the packager setup problem. |

---

## v0.3.2 — Open Gate Image Quality Fixes & 30 fps All-Scopes Monitoring

*2026-12-21*

### 中文

- **修复 Open Gate 23.98P / 24.00P 暗场亮点（前端静态坏点校正）**
  - 感谢社区提供暗场对照样片。测试发现，即使刚在机内执行过 `PIXEL MAPPING`，Open Gate 画面中仍会出现位置固定的亮点。
  - 一位用户在 GFX100 II v2.51 上盖好镜头盖，以 ISO 800、24P、F-Log2 拍摄暗场。H.265 画面中可见约 43 个亮点，12-bit `.FRW` RAW 中有 13 个坏点超过 `+4 DN` 阈值。同一机身分别用原厂和打补丁后的 4K 16:9 模式拍摄时，传感器相同区域均未检出坏点。
  - **根因与修复**　此前 Open Gate 读取的静态坏点表项为空。本版将 Open Gate 成像通路的静态坏点校正（DPC）查询改为读取机身已有的全幅 4:3 坏点表，直接使用本机的校准数据。
  - **保留 PDAF 校正链路**　原厂共享校准表、全局传感器模式码和独立的相位对焦坏点校正通路均保持不变。补丁不会改写机身保存的校准数据。

- **修正 Open Gate 全幅 ISP 校正中心与光学黑区采样位置**
  - **ISP 校正中心**　修正沿用原裁切视频模式参数造成的 351 行纵向偏差。三路图像处理均采用与全幅 4:3 读出区域对应的校正中心，覆盖首次完整装载和后续单独更新。
  - **光学黑区采样**　将主光学黑区采样窗口和全部 9 个辅助统计窗口的纵向位置对齐 Open Gate 传感器读出区域，保留原厂校准值、边界限幅和启用条件。
  - 继续保留 `v0.3.1` 的 Open Gate 暗部水平条纹修复。

- **修正 Open Gate 原生 GF 镜头校正参考尺寸**
  - **根因与修复**　原有视频模式查表逻辑可能将裁切后的传感器尺寸传给原生 GF 镜头校正流程。现在两处尺寸查询均使用全幅参考尺寸 `11604×8700`，与 GFX ETERNA 55 原厂 Open Gate 一致。
  - 保留原厂镜头校准曲线、变焦与对焦插值、手动镜头校正设置。录像分辨率保持不变。
  - **交叉验证**　使用 GF45-100mmF4 R LM OIS WR 的校准数据进行离线仿真。**120 组变焦与对焦样本**中，三路镜头校正输出参数块均与 GFX ETERNA 55 v1.20 逐字节一致。

- **将波形图提速扩展至全部四种监看示波器（`fast-waveform`）**
  - 此前仅标准白色波形图支持提速。
  - `v0.3.2` 将以下四种原厂示波器的**刷新调度间隔上限统一设为 30 ms（最高 30 fps）**。
    - 白色波形图（White Waveform）
    - 白色 Parade（White Parade）
    - RGB Parade
    - 矢量示波器（Vectorscope）
  - 保留全部 4 种原厂显示布局、硬件处理参数、硬件忙保护及资源申请失败后的重试机制。关闭示波器（OFF）时沿用原厂逻辑。
  - 实际刷新率取决于监看帧率与硬件负载。

- **兼容性与回归验证**
  - 支持 GFX100 II **`v2.50` 和 `v2.51`** 两版固件。
  - **63 种非空功能组合 × 2 个固件版本（126/126）**全部通过离线构建与冲突检查，另通过 664 个 Unicorn 启动验证场景。
  - 每版固件均穷举检查了 **519 个传感器模式**。四项成像修正仅作用于 Open Gate（`CCD 348`）。
  - AF、PDAF、对焦区域映射、对焦框几何，以及半按快门和按下 `AF-ON` 时的视角稳定性均通过离线仿真回归测试。
  - **14/14 项发布测试通过**，`scripts/release_audit.py` 审计结果为 0 个问题。
  - 继续支持六合一全能套装（Full）、经典 R3 四合一、各单功能独立构建及模块化定制打包器。

- **升级指引**
  - 使用 `v0.3.1` 或更早版本且启用了 Open Gate 或示波器提速的用户，请下载新版源码，按机身当前固件版本（`2.50` 或 `2.51`）重新构建。
  - 请使用同一次构建生成的 `ffboot.bin` 和 `marble_init.bin` 成对替换旧文件。
  - 如果当前组合既不含 `og-24p`，也不含 `fast-waveform`，则无需为本版重新构建。
  - 继续采用 **Slot 2 纯内存（RAM-only）启动**，不改写 NOR Flash 或 NVRAM。

> **验证状态**　本次新增修正均已通过双版本离线验证。暗场亮点抑制效果、镜头校正后的画面几何、自动对焦精度，以及新增三种示波器的实际刷新表现，仍待实机复测。

### English

- **Fix Open Gate 23.98P / 24.00P Hot Pixels (Static Defect Pixel Correction)**
  - Thanks to community testing that identified persistent bright pixels in Open Gate footage, even immediately after performing in-camera `PIXEL MAPPING`.
  - In one reported dark-frame test on a GFX100 II v2.51 at ISO 800, 24P, F-Log2, approximately 43 bright pixels were visible in H.265 footage and 13 defective pixels exceeded `+4 DN` in 12-bit `.FRW` RAW. The same physical sensor area produced clean footage in stock and patched 4K 16:9 modes.
  - **Root cause & fix** — Open Gate was referencing an empty static defect correction entry. This release redirects the imaging DPC lookup exclusively for Open Gate to the camera's existing full-sensor 4:3 defect map, allowing the image-processing pipeline to use the camera's own calibrated defect data.
  - **PDAF protection** — Preserves the original shared calibration tables, global sensor mode code and independent phase-detection defect correction path. No changes to the camera's stored calibration data.

- **Correct Open Gate Full-Sensor ISP Geometry & Optical Black Sampling**
  - **ISP correction centers** — Corrects a 351-row vertical offset inherited from the original cropped video geometry. All three ISP correction channels now use the proper full-sensor 4:3 reference center, including both initial configuration and subsequent parameter updates.
  - **Optical black calibration** — Corrects the vertical alignment of the main optical black window and all nine auxiliary sampling windows to match the Open Gate sensor readout, preserving factory calibration values, boundary limits and enable conditions.
  - Retains the Open Gate shadow banding fix introduced in `v0.3.1`.

- **Correct Native GF Lens Correction Geometry in Open Gate**
  - **Root cause & fix** — The original video-mode lookup could supply cropped sensor reference dimensions to the native GF lens correction pipeline. Both dimension queries now use the correct `11604×8700` full-sensor reference, matching the factory GFX ETERNA 55 Open Gate implementation.
  - Preserves original lens calibration curves, zoom and focus interpolation, manual lens correction settings and recording resolution.
  - **Cross-verification** — Using GF45-100mmF4 R LM OIS WR calibration data, all **120 zoom and focus samples** matched the GFX ETERNA 55 v1.20 reference across all three lens correction channels, with byte-for-byte identical output parameter blocks in offline emulation.

- **Expand Fast Waveform to All Four Monitoring Scopes (`fast-waveform`)**
  - Previously, only the standard white waveform benefited from accelerated refresh.
  - `v0.3.2` extends the **30 ms refresh interval cap (up to 30 fps)** to all four native monitoring scopes.
    - White Waveform
    - White Parade
    - RGB Parade
    - Vectorscope
  - Preserves all four native display layouts, hardware processing parameters, busy-state protection and resource retry behavior. The OFF setting retains its original behavior.
  - Actual refresh rate depends on the monitoring frame rate and hardware workload.

- **Compatibility & Regression Verification**
  - Fully supports GFX100 II firmware **`v2.50` and `v2.51`**.
  - All **63 non-empty feature combinations × 2 firmware versions (126/126)** passed offline synthesis and conflict checks, including 664 Unicorn startup verification cases.
  - Exhaustively checked all **519 sensor modes per firmware version**. The four imaging corrections are isolated to Open Gate (`CCD 348`).
  - AF, PDAF, AF region mapping, focus box geometry and shutter half-press / `AF-ON` field-of-view regression checks passed in offline emulation.
  - All **14/14 release tests passed**, with zero findings from `scripts/release_audit.py`.
  - Existing 6-in-1 Full Suite, R3 quartet, standalone modules and modular customizer remain supported.

- **Upgrade Instructions**
  - Users running `v0.3.1` or earlier with Open Gate or Fast Waveform enabled should download the updated source and rebuild for their exact camera firmware version (`2.50` or `2.51`).
  - Replace `ffboot.bin` and `marble_init.bin` together using files from the same build.
  - Configurations containing neither `og-24p` nor `fast-waveform` do not require rebuilding for this update.
  - As always, operation remains **Slot 2 RAM-only**, with no NOR Flash or NVRAM modifications.

> **Verification status** — All new corrections have passed dual-firmware offline verification. Final on-camera validation of dark-frame hot pixel suppression, lens correction geometry, autofocus accuracy and the newly accelerated monitoring scopes is pending.

---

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
