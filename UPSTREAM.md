# 上游项目、许可边界与致谢 / Upstream, Licensing & Acknowledgments

本文件完整记录 `open-gfx100ii` 所依赖的上游项目、工具链、公开技术标准、标定数据来源、社区贡献者以及开源协议边界。

This document records all upstream projects, toolchains, open technical standards, calibration data provenance, community contributors, and license boundaries for `open-gfx100ii`.

---

## 一、核心上游项目 / Core Upstream Projects

| 项目 / Project | 作者与社区 / Authors & Community | 固定版本 / Pinned Revision | 协议 / License | 在本项目中的作用 / Role in `open-gfx100ii` |
| :--- | :--- | :--- | :--- | :--- |
| [**`openfugaku/openfugaku-tools`**](https://github.com/openfugaku/openfugaku-tools)<br>（原 [`justjake/fujimod`](https://github.com/justjake/fujimod) · [fujimod.com](https://fujimod.com/)） | Jake Teton-Landis (`justjake`) 与 OpenFugaku / FujiMod / FujiHack 社区贡献者 | [`98e18fef3ba438b17f2c9bde06bc032f284059a9`](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9) | **`GPL-2.0-only`** | 提供 GFX100 II (XP5) Slot 2 纯内存 `sd-boot-v1` 恢复加载器、`fujimod-recovery` Rust crate，以及 `Recipe`（[`recipes/gfx100ii_v250_slot2.json`](./recipes/gfx100ii_v250_slot2.json)）与 `RamPatches` JSON 接口格式。 |

> **上游隔离方式 / Upstream Separation**:
> - 本仓库**不打包也不复制**任何 `openfugaku-tools` 源码、预编译二进制或生成载荷。
> - [`scripts/build_packager.py`](./scripts/build_packager.py) 仅在用户本地临时目录按固定 commit SHA 拉取上游源码，放入本仓库的轻量包装入口 [`tools/gfx100ii-sd-card.rs`](./tools/gfx100ii-sd-card.rs)，使用上游锁定的 `Cargo.lock` 本地编译出独立 CLI 可执行文件 `gfx100ii-sd-card`。
> - [`build.py`](./build.py) 与 [`src/bundle_r3.py`](./src/bundle_r3.py) 仅通过进程外子进程命令行（`subprocess.run`）和标准 JSON 文件（`Recipe` + `.ram_patches.json`）调用该独立可执行文件。

---

## 二、开源协议边界（`GPL-3.0` 与 `GPL-2.0-only`） / License Boundary

为确保本项目与上游 `GPL-2.0-only` 工具之间不存在任何许可证兼容性冲突，本仓库明确划定如下边界：

1. **主项目代码（`GPL-3.0`）**：本仓库中的全部固件补丁合成器（[`build.py`](./build.py)、[`src/`](./src/)）、洁净室构建与审计脚本（[`scripts/`](./scripts/)）、测试套件（[`tests/`](./tests/)）以及零依赖 Rust RAW 后期工具与桌面转码台（[`tools/fraw-tool/`](./tools/fraw-tool/)）均采用 **GNU General Public License v3.0 (`GPL-3.0`)** 许可（详见 [`LICENSE`](./LICENSE)）。
2. **Slot 2 打包包装器（[`tools/gfx100ii-sd-card.rs`](./tools/gfx100ii-sd-card.rs)，`GPL-2.0-only`）**：该独立源文件在其文件头显式声明 **`SPDX-License-Identifier: GPL-2.0-only`**，与上游 `openfugaku/openfugaku-tools`（`fujimod-recovery`，`GPL-2.0-only`）保持协议一致。当用户通过 `scripts/build_packager.py` 将其与 `fujimod-recovery` 静态链接为本地 `gfx100ii-sd-card` 可执行文件时，生成的二进制整体遵循 `GPL-2.0-only`，不与主仓库的 `GPL-3.0` 发生冲突。
3. **进程外独立调用**：主构建器（`GPL-3.0`）与本地编译生成的 `gfx100ii-sd-card`（`GPL-2.0-only`）之间严格作为独立程序通过命令行参数与 JSON 文件通信，不发生任何代码链接或内存共享。
4. **可选仿真测试工具（`Unicorn Engine`，`GPL-2.0-only`）**：[`requirements.txt`](./requirements.txt) 中的可选依赖 `unicorn` 仅由用户在本地自选安装以运行离线 ARM64 启动链验证测试，不随本仓库分发，也不链接至任何发布产物。

---

## 三、第三方库与构建工具链 / Third-Party Libraries & Toolchains

以下均为用户在本地环境独立安装的开源工具或依赖库，本仓库不内嵌其源码或二进制：

| 工具 / 库 | 上游地址 | 许可协议 | 用途说明 |
| :--- | :--- | :--- | :--- |
| **Capstone** (`capstone>=5.0.0`) | [capstone-engine/capstone](https://github.com/capstone-engine/capstone) | `BSD-3-Clause` | AArch64 指令反汇编回环核验、零浮点/AdvSIMD 与零间接跳转安全守卫 |
| **pyelftools** (`pyelftools>=0.30`) | [eliben/pyelftools](https://github.com/eliben/pyelftools) | `Public Domain` / `Unlicense` | 解析 Clang 汇编与链接产出的 AArch64 ELF 目标文件与节表 |
| **Unicorn Engine** (`unicorn>=2.1.0`，可选) | [unicorn-engine/unicorn](https://github.com/unicorn-engine/unicorn) | `GPL-2.0-only` | 可选的本地离线 ARM64 引导链、寄存器/栈守恒与全组合仿真回归验证 |
| **LLVM / Clang** (`clang --target=aarch64-none-elf`) | [llvm/llvm-project](https://github.com/llvm/llvm-project) | `Apache-2.0 WITH LLVM-exception` | AArch64 汇编器与纯整数无浮点 C 模块编译器 |
| **Rust & Cargo** (`>= 1.88`) | [rust-lang/rust](https://github.com/rust-lang/rust) | `MIT OR Apache-2.0` | 编译零外部依赖的 `tools/fraw-tool` 与本地 `gfx100ii-sd-card` 包装器 |
| **Python** (`3.10+`) | [python/cpython](https://github.com/python/cpython) | `PSF-2.0` | 主构建器、本地桌面勾选台与离线单元测试运行环境 |
| **Git** | [git/git](https://github.com/git/git) | `GPL-2.0-only` | `scripts/build_packager.py` 校验并拉取固定版本 `openfugaku-tools` |

> 注：[`tools/fraw-tool/`](./tools/fraw-tool/) 仅依赖 Rust 标准库（`std`），**0 外部 Cargo crate 依赖**。在临时目录编译本地 `gfx100ii-sd-card` 时，`fujimod-recovery` 使用其上游 `Cargo.lock` 锁定的依赖 crate（如 `serde`、`serde_json`、`thiserror` 等 `MIT OR Apache-2.0` 库及 `fujimod-*` `GPL-2.0-only` crate），均遵循各自许可协议。

---

## 四、公开技术标准、算法与标定数据说明 / Standards, Algorithms & Data Provenance

| 项目 / Standard or Reference | 应用位置 / Where Used | 来源与洁净室说明 / Provenance & Clean-Room Notes |
| :--- | :--- | :--- |
| **ISO/IEC 10918-1 (ITU-T T.81)** Lossless JPEG (`SOF3`) & Fig. K.3 `Adjust_BITS` | [`tools/fraw-tool/src/ljpeg_sof3.rs`](./tools/fraw-tool/src/ljpeg_sof3.rs) | 依据公开国际标准编写的纯 Rust 洁净室 12-bit 逐位无损编码器 |
| **Adobe DNG 1.4+ / CinemaDNG**、**TIFF 6.0 / TIFF-EP**、**EXIF 2.32** | [`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs) | 依据公开规范编写的洁净室单 IFD / Exif IFD CinemaDNG 写入器（含 12-bit MSB-packed `FillOrder=1` 与 `LinearizationTable`） |
| **EBU Tech 3285** Broadcast Wave Format (BWF WAV, `bext` v1) | [`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs) | 依据公开规范编写的 24-bit / 48 kHz 同步 BWF WAV 音频导出器 |
| **Apple QuickTime File Format (QTFF)** | [`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs) | 依据公开封装格式编写的伴随 `.MOV` LPCM 音频与 `tmcd` 时间码解析器 |
| **PNG (ISO/IEC 15948)**、**Netpbm P6 PPM**、**IEC 61966-2-1 (sRGB)** | [`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs)、[`tools/fraw-tool/gui.py`](./tools/fraw-tool/gui.py) | 零外部依赖的纯标准库预览渲染 |
| **IEEE 802.3 CRC-32 (`0xEDB88320`)** | [`src/raw_a/builder.py`](./src/raw_a/builder.py)、[`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs) | 标准多项式完整性校验 |
| **GFX100 II 双光源 3×3 色彩标定矩阵与白平衡参考值** | [`tools/fraw-tool/src/main.rs`](./tools/fraw-tool/src/main.rs) | 仅内嵌经真实 GFX100 II 实机 `.RAF` / `.MOV` 交叉验证且与官方 Adobe Standard DCP 数值一致的 3×3 CIE XYZ 线性标定矩阵（`ColorMatrix1/2`、`ForwardMatrix1/2`）与白平衡中性常数；本仓库**不分发**任何 Adobe DCP 二进制文件、色调曲线或 LUT |
| **RAW 时域多帧与联合 Bayer 4×4 DCT 降噪管线** | [`tools/fraw-tool/src/nr.rs`](./tools/fraw-tool/src/nr.rs) | 基于 `@markerchun` 在 Issue #3 贡献的 GPL-3.0 原始多帧降噪算法，结合标准广义 Anscombe 方差稳定变换（VST/iVST）、Lucas-Kanade 配准、Lanczos-3 重采样及 4×4 正交 DCT-II 收缩改进实现 |

---

## 五、社区贡献者致谢 / Community Contributors

衷心感谢以下社区成员通过代码提交、实机验证、算法贡献、多语言翻译与缺陷反馈推动 `open-gfx100ii` 持续演进：

- [**`@markerchun`**](https://github.com/markerchun)（Issue [#2](https://github.com/Riho-He/open-gfx100ii/issues/2)、[#3](https://github.com/Riho-He/open-gfx100ii/issues/3)）：提出 Open Gate HDMI 4:3 与 RAW 需求；在 GFX100 II v2.51 上完成大量实机负载与热测试，定位并反馈 Open Gate 暗部水平条纹（促成 `v0.3.1` 修复）与暗场静态坏点（促成 `v0.3.2` 修复）；贡献原始 GPL-3.0 多帧 RAW 降噪算法、测试数据及四语言（中/英/韩/日）GUI 翻译（`v0.3.3`）。
- [**`@Yuqian-Shi`**](https://github.com/Yuqian-Shi)（PR [#4](https://github.com/Riho-He/open-gfx100ii/pull/4) 及后续 PR [#6](https://github.com/Riho-He/open-gfx100ii/pull/6)–[#9](https://github.com/Riho-He/open-gfx100ii/pull/9)）：修复 `fraw-tool recover` 可能覆盖已有输出文件的隐患并补充完整原子安全测试（`v0.3.3`），并持续贡献 `fraw-tool` 稳健性修复。
- [**`@CarpYang`**](https://github.com/CarpYang)（Issue [#1](https://github.com/Riho-He/open-gfx100ii/issues/1)）：反馈富士官网已下架 GFX ETERNA 55 v1.10 并推动 `v0.2.1` 自动兼容 v1.20 固件。
- [**`@xpleasediex`**](https://github.com/xpleasediex)（Issue [#5](https://github.com/Riho-He/open-gfx100ii/issues/5)）：反馈 `gfx100ii-sd-card` 打包器配置难题与跨平台 / 非 Apple Silicon Clang 编译 `raw-a` 时的 `.rodata.str1.1` 溢出问题，促成 `v0.3.3` 一键编译脚本与 `v0.3.4` 跨平台修复。

---

## 六、洁净室与零原厂二进制承诺 / Clean-Room & Zero Vendor Binary Policy

- 本仓库**零字节**托管或分发任何富士胶片原厂 `.DAT` 固件、预生成 `ffboot.bin` / `marble_init.bin` 启动映像或内存转储文件。
- 所有官方固件输入（GFX100 II `v2.50` / `v2.51` `GXUP0006.DAT` 及可选 GFX ETERNA 55 `v1.10` / `v1.20` `GXUP0009.DAT`）均由机主从富士官方网站自行下载，并在本地按官方 SHA-256 校验后实时合成。
- 每次提交与发布前均由 [`scripts/release_audit.py`](./scripts/release_audit.py) 自动检查二进制文件、私有路径、大段可疑十六进制表、协议文件与 SPDX 头完整性。
