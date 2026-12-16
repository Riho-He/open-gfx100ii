# open-gfx100ii

**简体中文** | [English](./README.en.md) | [更新日志](./CHANGELOG.md)

![open-gfx100ii R3 四合一视频与监看套装总览](./docs/assets/01-overview-zh.svg)

> **FUJIFILM GFX100 II 开源纯内存（RAM-Only / Slot 2）机身增强项目。**  
> **v0.2.1「四合一视频与监看套装（`r3`）」**：单张 Slot 2 SD 卡零冲突共存运行 **真 4:3 Open Gate 24P**、**真 8K `1×1` 无跳行硬件超采 4K 30P**、**180° 快门角自动跟随**、**30 帧高刷波形图（`30 ms`）**。<br>
> **固件支持**：`v2.50` 全套已实机验证；`v2.51` 已完成全套（含 Open Gate / R2 / R3）移植，目前处于**验证状态（双版本 Unicorn 模拟器仿真与逐字节审计已通过，待实机测试）**。  
> **全程不刷写主板 NOR Flash 与 NVRAM，关机拔卡即 100% 恢复原厂固件。**
>
> 🤖 **不懂命令行？** → [**复制 AI Agent 一键陪跑部署提示词（`DEPLOY_PROMPT.md`）**](./DEPLOY_PROMPT.md)  
> 🏆 **想看详细技术指标与实测成果？** → [**查看四合一核心成果专题（`ACHIEVEMENTS.md`）**](./ACHIEVEMENTS.md)

---

## 1. 核心功能一览

| 模块 | 借用的原厂档位 | 实际成像 CMOS 与画幅 | 实机验证输出能力 | 支持固件 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **真 4:3 Open Gate 24P**<br>(`opengate-24p`) | **替换 `35mm (4.8K 3:2)` 下的 `23.98P / 24.00P`**<br>*（菜单名称保持不变）* | **GF `1.00×` 满幅中画幅**<br>`43.3 × 32.5 mm` / **`1,407 mm²`**<br>（占完整 GFX 4:3 的 **97.8%**，全画幅 3:2 的 **1.63 倍**，等效 35mm `≈ 0.80×`） | 真 **`3840×2880`（4:3）** `23.98P & 24.00P`（双 HTS `0.000 ppm`）、全相位对焦（PDAF）、半按快门 / `AF-ON` 零视角跳变、机内原生回放、ProRes HQ/422/LT | `v2.50` / `v2.51` | **`v2.50` 实机已验**<br>`v2.51` 验证中（模拟器已过，待实机） |
| **真 8K `1×1` 超采 4K**<br>(`oversampled-4k`) | **替换 `Premista (5.4K 17:9)` 下的 `23.98–29.97P`**<br>*（菜单名称保持不变）* | **APS-H 画幅** — **GF `1.52×`**（`1.5167×`）<br>`28.9 × 16.2 mm` / **`469 mm²`**（对角线 `33.1 mm`）<br>（等效 35mm **`1.25×`**，比 Super35 大 **35%**、比 APS-C 大 **51%**） | 直接驱动原厂 `SPI 12` **`7680×4320` `1×1`** 全像素无跳行读出 → XP5 **RZL2** 硬件精确 `2.000×` 整数超采 → **`3840×2160`**（`23.98 / 24 / 25 / 29.97P`），支持 **H.265 4:2:2 10-bit** 与 **ProRes**，机内原生 4K 回放 | `v2.50`、`v2.51` | **实机已验** |
| **180° 快门角自动跟随**<br>(`shutter-180`) | **不占任何分辨率档位**<br>（视频 **S / M** 手动快门全局生效，需关高频防频闪与高速录像） | 所有原厂与补丁视频模式通用 | 切换帧率自动联动 **180° 快门**（`23.98/24→1/48`、`25→1/50`、`29.97→1/60`、`50→1/100`、`59.94→1/120`）；支持拨盘手动覆盖；借助易失内存（`0x01DF5FFC`）跨菜单重载不回退 | `v2.50`、`v2.51` | **实机已验** |
| **30 帧高刷波形图**<br>(`fast-waveform`) | **不占任何拍摄档位**<br>（沿用原厂白色波形图菜单，无新增开关或文字改动） | 所有原厂与补丁视频模式通用<br>*（仅加速白色 Waveform；Parade 与 Vectorscope 维持原厂 `200 ms`）* | 将刷新间隔从原厂 **`200 ms`（约 5 帧）** 缩短至 **`30 ms`（最高 30 帧** — 30/60 Hz 输入 `30 帧`、24 Hz 输入 `24 帧`，**原厂 6 倍**）；完整保留原厂 4 布局、17 项计算参数、忙保护、资源失败重试、32 位计时跨零、OFF 旁路与 32 字节启动指纹防误写（`0` 浮点/SIMD） | `v2.50` / `v2.51` | **`v2.50` 实机已验**<br>`v2.51` 验证中（模拟器已过，待实机） |
| **R3 四合一单卡套装**<br>(`r3`，默认推荐) | **以上 4 项同时运行在单张 Slot 2 SD 卡上**<br>其余所有原厂档位 100% 保持原样 | Open Gate 4:3 + APS-H 8K→4K + 180° 快门 + 30 帧波形图同卡共存 | Section 4 空洞共占 `908` 字（仍余 `552 B` 空闲），`0` 浮点/SIMD 指令，`0` 字节 NOR/NVRAM 写入，全 4 模块 Unicorn 仿真 + 逐字节 SD 卡审计通过 | `v2.50` / `v2.51` | **`v2.50` 实机已验**<br>`v2.51` 验证中（模拟器已过，待实机） |

> **为什么相机菜单里没有改名？**  
> 为了保持极简并 100% 兼容相机所有语言菜单，补丁**不会改动原厂菜单文字**，而是借用了两个日常极少使用的电影裁切档位（`35mm 4.8K 3:2` 与 `Premista 5.4K`）。所有常用原厂模式——**`8K`、`DCI 8K`、`4K HQ`、`4K`、`DCI 4K`、`FHD`** 及**全部拍照模式**——**100% 原封不动**。具体选法见下方[实机操作与档位速查](#2-实机操作与档位速查)。
>
> **关于 `v2.51` 构建包（验证状态 · 模拟器已过）**  
> 本仓库已支持 `--fw-version 2.51` 构建 **`opengate-24p`**、**`r2`** 与 **`r3`**（以及无需 `ETERNA_GXUP0009.DAT` 的独立 `fast-waveform` / `oversampled-4k` / `shutter-180`）。`v2.51` 的 Open Gate / R2 / R3 与波形图目前标注为**验证状态**：**双版本 Unicorn 模拟器仿真与逐字节 CRC32 审计均已通过，尚未实机测试**。实机首次验证建议先测独立 `opengate-24p`，确认录像、对焦与回放正常后再测 `r2` / `r3`。默认命令仍构建 `v2.50` R3（`v2.50` 全部六份构建清单逐字节不变）；每张卡仅限对应固件机身，严禁跨版本混用。

### 实际 CMOS 成像面积对照（基于 GFX100 II `3.76 µm` 单像元）

![GFX100 II 实际 CMOS 成像画幅等比例叠图](./docs/assets/02-sensor-areas-zh.svg)

| 模式 / 画幅参照 | 实际读出像素 | 物理尺寸 | 对角线 | 有效面积 | 相对 GFX 裁切 | 等效 35mm | 直观面积对比 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **GFX100 II 完整 4:3**（参考） | `11648 × 8736` | `43.8 × 32.9 mm` | `54.8 mm` | `1,439 mm²` | `1.00×` | `0.79×` | 100% GFX 4:3（全画幅 3:2 的 `1.67×`） |
| **Open Gate 4:3（23.98 / 24P）** | `11520 × 8640`（3×3 → `3840×2880`） | **`43.3 × 32.5 mm`** | **`54.2 mm`** | **`1,407 mm²`** | **`1.00×`**（GF） | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** 全画幅 3:2 |
| **8K `1×1` 超采 4K 30P** | `7680 × 4320`（`1×1` → `3840×2160`） | **`28.9 × 16.2 mm`** | **`33.1 mm`** | **`469 mm²`** | **`1.52×`**（`1.5167×`） | **`1.25×`**（**APS-H**） | **32.6%** GFX 4:3 / **43.5%** GFX 16:9 / **64.3%** 全画幅 16:9 / **1.35×** Super35 / **1.51×** APS-C |
| *35mm 全画幅 16:9（参考）* | — | `36.0 × 20.25 mm` | `41.3 mm` | `729 mm²` | `1.22×` | `1.00×` | 标准全画幅 16:9 参考 |
| *Super35 / APS-C 16:9（参考）* | — | `24.9×14.0` / `23.5×13.2 mm` | `28.6` / `27.0 mm` | `349` / `311 mm²` | `1.76×` / `1.86×` | `1.45×` / `1.53×` | 均小于 8K `1×1` 的 APS-H 成像区 |

---

## 2. 实机操作与档位速查

![Slot 2 三步冷启动与菜单档位映射图](./docs/assets/03-usage-boot-zh.svg)

制作好 Slot 2 启动 SD 卡后，按以下方法开机即可在内存中激活全部功能：

1. **关机并重新插拔电池**（若机内开启了 `高性能 / 快速启动`，单拨电源只是休眠，必须先断电重装电池）。
2. 将启动 SD 卡插入机身 **Slot 2（SD 卡槽）**（Slot 1 可正常插 CFexpress 录素材）。
3. **同时按住「后指令拨盘（垂直往里按）+ `AF-ON`」不松手**，将电源开关拨到 **`ON`**。
4. 开关拨到位后松开按键，亮屏即已进入内存增强模式；**下次关机拔卡或普通开机，立刻恢复 100% 原厂固件**。

开机后，直接对照下表在相机原厂菜单中选用各项功能：

| 你想开启的功能 | 替换了哪个原厂档位 | 相机菜单怎么点 | 怎么一眼确认已生效 |
| :--- | :--- | :--- | :--- |
| **真 4:3 Open Gate**<br>（`3840×2880` · GF `1.00×`） | **`35mm (4.8K 3:2)`**<br>（`23.98P` 与 `24.00P`） | **视频模式** → `动画设置` → `动画模式` → 选 **`35mm` / `4.8K (3:2)`** → 帧率选 **`23.98P`** 或 **`24.00P`**（Apple ProRes 422 / LT / HQ） | 实时取景立刻变为 **4:3 中画幅满幅大视野**（无 35mm 裁切，半按快门 / `AF-ON` 画面不跳裁切）；录出文件为 **`3840×2880`（4:3）**，机内可直接正常回放 |
| **真 8K `1×1` 超采 4K**<br>（`3840×2160` · APS-H `1.52×`） | **`Premista (5.4K 17:9)`**<br>（`23.98 / 24 / 25 / 29.97P`） | **视频模式** → `动画设置` → `动画模式` → 选 **`Premista` / `5.4K`** → 帧率选 **`23.98P / 24P / 25P / 29.97P`**，编码选 **H.265 4:2:2 10-bit**（SD 卡可直录）或 **ProRes** | 取景比例从 `17:9` 变为标准 **`16:9`**，视野与原厂 `8K` 模式完全一致（APS-H `1.52×`）；录出文件为标准 **`3840×2160` 4K**，支持机内原生回放 |
| **180° 快门角自动跟随**<br>（`1/48 ~ 1/120`） | **无** *（所有视频模式全局生效）* | **视频模式** → **S 档或 M 档** → **手动快门** → 关闭 **`高频防频闪`** 与 **`高速录像`** → 切换帧率即可 | 切帧率自动联动 `23.98/24→1/48`、`25→1/50`、`29.97→1/60`、`50→1/100`、`59.94→1/120`；拧拨盘可随时手动接管并保持；进出菜单不会回滚 |
| **30 帧高刷波形图**<br>（`30 ms` · R3 已包含） | **无** *（沿用原厂波形图菜单）* | 在原厂 **`显示自定义设置`**（`DISP. CUSTOM SETTING`）中打开 **白色波形图（Waveform）**（4 种尺寸与位置均原生支持） | 白色波形图从原厂 5 帧（`200 ms`）跃升至最高 **30 帧（`30 ms`）**，跟手顺滑；曝光读数、外观、忙保护及 Parade / Vectorscope（`200 ms`）完全保持原厂 |

- **完全不受影响的原厂功能**：**`8K (16:9)`**、**`DCI 8K (17:9)`**、**`4K HQ`**、**`4K (16:9)`**、**`DCI 4K (17:9)`**、**`FHD`**、**RGB Parade & Vectorscope (`200 ms`)**，以及**所有静态拍照模式**均保持 100% 原厂行为。

---

## 3. 安全边界与洁净室架构

1. **零原厂固件分发（洁净室开源）**  
   本仓库仅包含**源代码与纯 JSON 启动配方**，不包含任何富士 `.DAT` 官方固件、解压后的固件镜像、`ffboot.bin` / `marble_init.bin` 或预生成的 `.ram_patches.json`。所有补丁均由你在本地基于官方 `.DAT` 实时合成。
2. **100% 纯内存启动（RAM-Only / Slot 2）**  
   补丁通过 [`fujimod`](https://github.com/justjake/fujimod) SD-Boot v1 机制从 **SD 卡 Slot 2** 载入机身易失内存运行，绝不写入主板 NOR Flash 与 NVRAM。关机拔卡（或不按组合键普通开机）即瞬间回归 100% 原厂固件。
3. **三层自动化安全校验**
   - 每条生成的 AArch64 指令均经过 **Capstone** 反汇编回环校验，并强制执行 **0 条浮点 / AdvSIMD 指令**铁律。
   - 所有原厂指令与数据表偏移（包括 Fast Waveform 的 32 字节 Section 5 启动指纹）在打补丁前都会针对 SHA-256 校验通过的官方 `.DAT` 流进行严格核对。
   - 打包 Slot 2 启动卡时自动执行 **`ffboot.bin` 逐字节差异审计**（允许未授权变更字节数严格为 `0`）以及 **`marble_init.bin` 4 字节 CRC32 校验**。

---

## 4. 快速上手：本地一键构建与制作启动卡

> **如果你不熟悉终端命令**，可以直接跳到 [**`DEPLOY_PROMPT.md`**](./DEPLOY_PROMPT.md)，把提示词整段复制给 Claude Code / Cursor / Codex / Antigravity，让 AI Agent 一步步带你完成全流程。

### 环境准备

- **Python 3.10+**（依赖 `capstone`、`pyelftools`）
- **`clang`**（需支持 AArch64 汇编，用于汇编 `follow.S` 与 `wave.S`；macOS：`xcode-select --install`，Linux：`sudo apt install clang`，Windows：`winget install LLVM.LLVM` 或使用 WSL2）
- **Rust `>= 1.88`**（`cargo` / `rustc`，edition 2024 — 仅步骤 3 编译外部 `gfx100ii-sd-card` 打包器时需要）
- 将自备的富士官方 `.DAT` 固件放入本地 `firmware/` 目录（已加入 `.gitignore`）：
  - **`v2.50` 全系列目标必需**（`r3` / `r2` / `fast-waveform` / `oversampled-4k` / `shutter-180` / `opengate-24p`）：`GFX100II_v2.50_GXUP0006.DAT`（SHA-256 `b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1`）
  - **v2.51 全系列目标必需** `GFX100II_v2.51_GXUP0006.DAT`（SHA-256 `cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59`）
- 两版机身构建 **`opengate-24p`、`r2`、`r3` 或 `all`** 时，还需要一份 [GFX ETERNA 55 官方固件](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)。保留文件名 `GXUP0009.DAT` 即可。独立的 `fast-waveform`、`oversampled-4k`、`shutter-180` 无需此文件。
  - v1.20 · SHA-256 `342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3`
  - v1.10 · SHA-256 `d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193`

构建器按文件内容识别版本。两版都在目录中时优先使用 v1.20，也可用 `--eterna-dat <路径>` 指定文件。两版提取的 9 项 Open Gate 参数完全相同。ETERNA 文件仅供电脑读取，切勿刷入 GFX100 II。`--fw-version` 始终填写机身版本（2.50 或 2.51）。

### 步骤 1：安装 Python 依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 步骤 2：本地合成补丁清单

```bash
# 默认：生成 v2.50 R3 四合一视频与监看套装（Open Gate 24P + 8K→4K + 180° 快门 + 30 帧波形图）
python3 build.py --target r3 --firmware-dir firmware --out-dir build

# 生成独立 30 帧高刷波形图（30 ms，支持 v2.50 / v2.51，无需 ETERNA 固件）
python3 build.py --target fast-waveform --fw-version 2.50 --firmware-dir firmware --out-dir build
python3 build.py --target fast-waveform --fw-version 2.51 --firmware-dir firmware --out-dir build

# 一次性生成 v2.50 全部独立清单 + R2 三合一 + R3 四合一
python3 build.py --target all --fw-version 2.50 --firmware-dir firmware --out-dir build

# v2.51 独立 OG 与全部六份清单，均需 ETERNA 固件
python3 build.py --target opengate-24p --fw-version 2.51 --firmware-dir firmware --out-dir build
python3 build.py --target all --fw-version 2.51 --firmware-dir firmware --out-dir build
```

生成的补丁清单与 SHA-256 构建回执会输出至 `./build/`（已忽略提交）：
- `build/r3_video_quartet_v250.ram_patches.json` / `r3_video_quartet_v251.ram_patches.json` *（`908` 字 — 默认四合一单卡）*
- `build/r2_video_trio_v250.ram_patches.json` / `r2_video_trio_v251.ram_patches.json` *（`868` 字 — 上一代三合一）*
- `build/fast_waveform_v250.ram_patches.json` / `fast_waveform_v251.ram_patches.json` *（`45` 字 — 独立 30 ms / 最高 30 帧）*
- `build/opengate_24p_v250.ram_patches.json` / `opengate_24p_v251.ram_patches.json`
- `build/oversampled_4k_v250.ram_patches.json` / `oversampled_4k_v251.ram_patches.json`
- `build/shutter_180_v250.ram_patches.json` / `shutter_180_v251.ram_patches.json`

### 步骤 3：编译外部打包器并打包 Slot 2 启动卡

`build.py --sd-card --packager` 通过外部独立进程调用满足以下接口的打包器：  
`<packager> sd-boot-v1-startup <recipe.json> <GXUP0006.DAT> <out_dir> [--ram-patches <patch.json>]`（仅输出 `ffboot.bin` 与 `marble_init.bin`）。

由于上游 [`justjake/fujimod`](https://github.com/justjake/fujimod)（GPL-2.0-only，未内置于本仓库）自带的 `fujimod-sd-card` 仅按内置机型 ID 查找配方，不支持直接传入外部 JSON 路径，请先在本地克隆 `justjake/fujimod` 并编译一个极简包装二进制：

1. 在 `open-gfx100ii` 目录外克隆上游 `justjake/fujimod`（已验证兼容提交 `98e18fe`）：

```bash
git clone https://github.com/justjake/fujimod.git
```

2. 将下方最小包装器保存为 `fujimod/crates/recovery/src/bin/gfx100ii-sd-card.rs`：

<details>
<summary>展开查看 <code>fujimod/crates/recovery/src/bin/gfx100ii-sd-card.rs</code> 完整源码（56 行）</summary>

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

3. 仅编译轻量的 `fujimod-recovery` crate（Rust `>= 1.88`，macOS / Linux / Windows 通用）：

```bash
cd fujimod
cargo build --release -p fujimod-recovery --bin gfx100ii-sd-card
```

编译产物位于 `fujimod/target/release/gfx100ii-sd-card`（Windows 为 `gfx100ii-sd-card.exe`）。*（如未来上游 `main` 调整 `Recipe` / `fujimod_recovery` 接口，可在 `fujimod` 中切换至已验证提交 `git checkout 98e18fe` 后重新编译。）*

4. 回到 `open-gfx100ii` 目录打包 Slot 2 启动卡文件：

```bash
# v2.51 测试卡，目标可选 opengate-24p、r2 或 r3
python3 build.py --target opengate-24p --fw-version 2.51 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip

# 打包 v2.50 R3 四合一单卡（4 项功能同卡生效）
python3 build.py --target r3 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip

# 或打包独立 30 帧高刷波形图（同时支持 v2.50 与 v2.51）
python3 build.py --target fast-waveform --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager ../fujimod/target/release/gfx100ii-sd-card --zip
```

构建器会自动校验 `ffboot.bin` 相对原厂**仅包含已授权补丁字节（0 未授权字节）**，并核验 `marble_init.bin` 仅更新 4 字节 `CRC32`，随后在 `build/sd-card-<target>-v250/`（或 `v251`）中生成一对启动文件：
- `ffboot.bin`
- `marble_init.bin`

> **严格匹配机身版本**：Slot 2 启动卡（`v2.50` vs `v2.51`）必须与相机当前原厂固件版本完全一致，且 `ffboot.bin` 与 `marble_init.bin` 必须从同一次构建目录中**成对拷贝**。

### 步骤 4：准备 MBR + FAT32 启动卡并写卡

1. 准备一张 **MBR + FAT32** 格式的 SD 卡（XP5 早期引导程序**不支持 exFAT 或 GPT**）：
   - **`≤ 32 GB` SDHC 卡（最省心）**：直接格式化为 **MBR + FAT32**（macOS 磁盘工具选 `MS-DOS (FAT)` + `主引导记录`；Windows / Linux 格为 `FAT32`）。
   - **`> 32 GB` SDXC 卡（64 GB / 128 GB / 256 GB+）**：出厂默认为 exFAT，划分一个 **`≤ 32 GB`（如 16 GB）的 MBR FAT32 主分区**即可（macOS：`diskutil partitionDisk ... MBR FAT32 GFXBOOT 16G Free %noformat% R`；Windows：`diskpart` 执行 `convert mbr` + `create partition primary size=16384` + `format fs=fat32 quick`；Linux：`parted` + `mkfs.vfat -F 32`）。*日后在相机内点一次「格式化」即可恢复整卡全容量。*
2. 将 **`ffboot.bin`** 与 **`marble_init.bin`** **直接拷贝到 FAT32 分区根目录**（勿套子文件夹），核对校验和后安全弹出。
3. 参照上方[第 2 节：实机操作与档位速查](#2-实机操作与档位速查)完成断电重装电池、插入 **Slot 2** 并按住 **后指令拨盘 + `AF-ON`** 开机即可。

---

## 5. 架构与 Section 4 内存共存图

**R3 四合一（`r3_video_quartet_v250` / `r3_video_quartet_v251`）** 将全部 4 个模块零重叠地编排在 GFX100 II Section 4（`stream_00`）代码空洞中，装完后仍余 **552 B** 可用空间：

```text
Section 4 RX 代码空洞 [0x016F5368 .. 0x016F6000)（总计 3,224 B）
├── 0x016F5368 .. 0x016F53F0  (136 B) : opengate-24p 4:3 取景与对焦框桩代码（2 处链式跳转至 os4k）
├── 0x016F53F0 .. 0x016F5400  ( 16 B) : shutter-180 查表尾部（100% 原封保留 + 零散 RET 空隙）
├── 0x016F5400 .. 0x016F5BFC (2044 B) : opengate-24p Sec5/Sec6 跳板、参数表、PDAF 与 S1 防跳变桩（1 处链调用）
├── 0x016F5C00 .. 0x016F5D38  (312 B) : oversampled-4k 叶子应用器（末尾 1 处尾跳至 fast-waveform）、11 条 Sec5 表项与 4 处桩
├── 0x016F5D38 .. 0x016F5F00  (456 B) : 空闲未占用空洞
├── 0x016F5F00 .. 0x016F5FA0  (160 B) : fast-waveform 尾链安装器（cbnz w19 + 32 字节 Sec5 指纹守卫 + 5 指令 30 ms 限幅）
└── 0x016F5FA0 .. 0x016F6000  ( 96 B) : 空闲未占用空洞（R3 共剩余 552 B）

Section 4 RW 尾部 [0x01DF5FFC .. 0x01DF6000)（4 B）
└── 0x01DF5FFC                (  4 B) : shutter-180 易失内存运行时关联字（原厂镜像初始为 0）
```

**启动执行链（`v2.50`: `0x015D71FC` / `v2.51`: `0x015D7204`）**：
1. 原厂 `load_section5`（`v2.50`: `0x0158F288` / `v2.51`: `0x0158F290`）解包 Section 5，返回值保存于 `w19`。
2. `opengate-24p` 写入 168 个 Section 5 补丁字并调用 `os4k_apply`（`0x016F5C00`），后者写入 `oversampled-4k` 的 11 个 Section 5 字。
3. `os4k_apply` 尾跳（`0x016F5C28: b #0x16f5f00`）进入 `fast-waveform`，依次校验 `w19 == 0` 及 `0x034DC9A0..0x034DC9C0` 处精确 **32 字节原厂波形图指纹**，匹配后仅在 `0x034DC9AC` 写入单条分支（`b #0x16f5f60`）、完成 D/I-Cache 同步（`dc cvac; dsb ish; ic ivau; dsb ish; ic ialluis; dsb ish; isb`），并以原封不动的 `w0 = w19` 返回 `0x016F5438`。
4. `shutter-180` 在 Section 4 内 100% 原封不动独立工作（`189` 字，易失状态位于 `0x01DF5FFC`）。

---

## 6. 仓库自检与单元测试

提交或推送前，请运行自动化版权/合规审计门禁与单元测试：

```bash
# 1. 自动化版权 / 二进制 / 隐私 / 语法审计（必须为 0 项问题）
python3 scripts/release_audit.py

# 2. 离线单元测试（AArch64 编码器、0-FP 守卫、Fast Waveform 汇编、Method-4 LZSS、审计门禁）
python3 -m unittest discover -s tests -v

# 3. 可选：使用本地官方 .DAT 固件目录执行端到端完整构建测试
# 安装 Unicorn 后可回放模式切换，完整验证需要两版 GFX 和 ETERNA 固件。
GFX_FIRMWARE_DIR=./firmware python3 -m unittest discover -s tests -v
```

---

## 7. 目录结构

```text
open-gfx100ii/
├── build.py                         # 一键本地补丁合成与 Slot 2 SD 卡打包 CLI
├── README.md                        # 中文默认说明文档（本文件）
├── README.en.md                     # 英文说明文档（English documentation）
├── ACHIEVEMENTS.md                  # 四合一实测成果与详细规格专题
├── DEPLOY_PROMPT.md                 # AI Agent 一键陪跑部署提示词（零命令行）
├── LICENSE                          # GNU General Public License v3.0
├── requirements.txt                 # Python 依赖
├── docs/
│   └── assets/                      # README 中英文矢量示意图（纯 SVG，零二进制）
├── recipes/
│   └── gfx100ii_v250_slot2.json     # 洁净室 Slot 2 纯内存启动配方（仅含元数据与哈希）
├── src/
│   ├── aarch64.py                   # 纯 Python AArch64 编码器、Capstone 校验、0-FP/SIMD 守卫
│   ├── firmware_dat.py              # 纯 Python XP5 .DAT 校验与 Method-4 LZSS 解包器
│   ├── video_layout.py              # 双版本加载、取景与对焦框地址
│   ├── opengate_24p.py              # 洁净室 Open Gate 3840×2880（23.98P/24.00P）构建器
│   ├── oversampled_4k.py            # 洁净室 8K 1×1 → 4K 30P RZL2 超采构建器（v2.50 / v2.51）
│   ├── shutter_180/
│   │   ├── follow.S                 # 跨菜单重载安全 189 字 AArch64 180° 快门跟随汇编
│   │   └── builder.py               # 洁净室 shutter-180 构建与校验器（v2.50 / v2.51）
│   ├── fast_waveform/
│   │   ├── wave.S                   # 30 ms（最高 30 帧）白色波形图限幅汇编（支持独立与 R3 尾链）
│   │   └── builder.py               # 洁净室 fast-waveform 构建与 32 字节指纹校验器（v2.50 / v2.51）
│   └── bundle_r2.py                 # R2 三合一 / R3 四合一合并器、双版本配方派生与 SD 逐字节审计器
├── scripts/
│   └── release_audit.py             # 推送前版权、二进制、隐私与语法自动审计脚本
└── tests/
    ├── test_release_package.py      # 离线单元测试与可选端到端构建测试
    └── test_video_modes.py          # 双版本 ARM64 Unicorn 仿真回放测试（v2.50 / v2.51）
```

---

## 8. 后续路线规划

本地构建器已支持 `v2.50` 与 `v2.51` 的 R3、R2 及全部独立模块（其中 `v2.51` Open Gate / R2 / R3 与波形图处于**验证状态**，Unicorn 模拟器仿真与逐字节审计已过，待实机测试）。后续规划包括：

- **对焦增强**：实机验证通过后的主体识别与追焦改进模块（与现有视频模块同卡共存）
- **色彩与监看工具**：硬件 3D LUT 及更多示波器 / 监看工作流增强
- **下一代模块化启动**：持续跟进上游 `fujimod` SD Boot V2 对 XP5 / GFX100 II 的支持，探索按需热选补丁模块

---

## 9. 法律声明与开源协议

- **非官方独立研究项目**：本项目为独立、非商业的开源技术研究项目，与富士胶片株式会社（FUJIFILM Corporation）无任何隶属、授权、背书或赞助关系（This independent open-source project is **not affiliated** with, endorsed by, authorized by, or sponsored by FUJIFILM Corporation）。
- **商标声明（Trademarks）**："FUJIFILM"、"GFX"、"GFX100 II"、"GFX ETERNA" 与 "Premista" 为 FUJIFILM Corporation 及其关联公司的注册商标或商标；"Apple" 与 "ProRes" 为 Apple Inc. 的商标（registered trademarks or **trademark** property of their respective owners），本仓库仅作技术互操作性描述引用。
- **零版权固件承诺**：本仓库不托管也不分发任何受版权保护的原厂固件二进制、从专有镜像提取的二进制差分或相机内存转储；用户需自行从富士官网获取官方固件以在本地运行补丁合成。
- **免责声明（No Warranty）**：本软件按“现状”（"AS IS"）提供，不附带任何明示或暗示的担保（without **warranty** of any kind）。即便采用纯内存（**RAM-only**）Slot 2 启动，修改相机运行时行为仍存在固有风险；在任何重要拍摄前，请务必自行核对固件版本、电池电量并充分实拍测试。
- **开源协议**：本项目采用 **GNU General Public License v3.0 (GPL-3.0)** 许可协议——详见 [`LICENSE`](./LICENSE)。[`fujimod`](https://github.com/justjake/fujimod)（GPL-2.0）等独立上游工具未打包在本仓库内，继续遵循其各自开源协议。
