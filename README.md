# open-gfx100ii

**简体中文** | [English](./README.en.md) | [更新日志](./CHANGELOG.md) | [AI 一键部署指引](./DEPLOY_PROMPT.md) | [详细规格与实测](./ACHIEVEMENTS.md) | [上游与致谢](./UPSTREAM.md)

**FUJIFILM GFX100 II 纯内存（Slot 2 RAM-Only）开源视频、RAW 内录与监看增强套装（v0.3.4）。**

> **v0.3.4**　**真 4:3 Open Gate 扩展至四帧率（`23.98 / 24 / 25 / 29.97P`）**，已在 v2.50 实机通过 `0 ppm` 音画锁相、ProRes 422 LT、H.265 + 防抖 + F-Log2、消暗部横纹、黑电平与原厂 Q 菜单；同步修复 Windows / Linux / 非 Apple Silicon Clang 构建含 `raw-a` 组合时的 `.rodata.str1.1` 洞溢出与跨平台汇编报错（Issue #5）。[更新日志](./CHANGELOG.md)

- **支持固件**：GFX100 II **`v2.50`** 与 **`v2.51`**（所有模块均支持双版本构建）
- **完全无损**：100% 运行在易失内存，**绝不写入 NOR Flash 或 NVRAM**；关机拔卡（或普通开机）即瞬间恢复 100% 原厂固件
- **自由组合**：默认单张 Slot 2 SD 卡即包含全部 **6 项功能（六合一全能套装）**，也提供**命令行与本地桌面勾选界面**，按需自由挑选任意组合（全部 63 种非空组合零冲突）

![open-gfx100ii 总览](./docs/assets/01-overview-zh.svg)

[一、六大功能详解](#一六大功能详解) · [二、相机冷启动与还原](#二相机冷启动与还原) · [三、制作启动卡（AI 陪跑 / 图形勾选 / 命令行）](#三制作启动卡) · [四、RAW 后期导出（fraw-tool）](#四raw-素材后期导出fraw-tool) · [五、后续研究方向](#五后续研究方向) · [七、致谢与上游项目](#七致谢与上游项目)

---

## 一、六大功能详解

所有功能均**不改动原厂菜单文字**（保证全语言菜单兼容与极简安全）：只有前两项各借用一个极少使用的电影裁切档位，其余四项不占任何原厂拍摄档位。

> **完全不受影响的原厂功能**：原厂 **`8K (16:9)`**、**`DCI 8K (17:9)`**、**`4K HQ`**、**`4K (16:9)`**、**`DCI 4K (17:9)`**、**`FHD`**、示波器关闭（OFF），以及**全部静态拍照模式** 100% 保持原厂。

### 1. 真 4:3 Open Gate（`3840×2880` · 23.98 / 24 / 25 / 29.97P） `og-24p`

- **有什么用**：解放整块中画幅 4:3 传感器（`1.00×` 无裁切，面积是 35mm 全画幅 3:2 的 `1.63 倍`），适合变宽镜头、电影 4:3 构图及横竖屏二次裁切。
- **具体规格**：真 `3840×2880`（4:3），支持 **`23.98P / 24.00P / 25.00P / 29.97P`** 四帧率 `0.000 ppm` 精确音画锁相；支持 **Apple ProRes 422 HQ / 422 / LT** 与 **H.265 4:2:2 10-bit**（含防抖 IBIS/DIS + F-Log2）；完整保留相位对焦（PDAF）、半按快门 / `AF-ON` 视角零跳变、暗部横纹消除、黑电平/静态坏点/GF 镜头校正、原厂 Q 菜单与机内原生回放。
- **相机里怎么开**：`视频模式` → `动画设置` → `动画模式` → 选 **`35mm (4.8K 3:2)`** → 帧率选 **`23.98P / 24.00P / 25.00P / 29.97P`**。
- **怎么确认已生效**：菜单名仍显示 `35mm (4.8K 3:2)`，但实时取景立刻变为满幅 4:3 大视野，半按对焦无裁切跳变，录出文件为 `3840×2880` 且机内可直接回放。

### 2. 8K 超采 4K（`3840×2160` · 23.98–29.97P） `oversampled-4k`

- **有什么用**：告别原厂普通 4K 30P 跳行读出带来的锐度损失与摩尔纹，用原厂 8K 全像素无跳行读出（`7680×4320`）经硬件精确 2× 超采输出高解析力 4K。
- **具体规格**：标准 `3840×2160`（16:9），支持 `23.98 / 24 / 25 / 29.97P`；画幅与原厂 8K 一致（**APS-H**，相对 GFX 裁切 `1.52×`，等效 35mm `1.25×`，比 Super35 大 35%、比 APS-C 大 51%）；支持 **H.265 4:2:2 10-bit**（SD 卡可直录）与 **ProRes**，支持机内原生回放。
- **相机里怎么开**：`视频模式` → `动画设置` → `动画模式` → 选 **`Premista (5.4K)`** → 帧率选 **`23.98P / 24P / 25P / 29.97P`**。
- **怎么确认已生效**：菜单名仍显示 `Premista (5.4K)`，取景比例由 17:9 变为标准 `16:9`，视野与原厂 `8K` 模式完全一致，录出标准 4K 文件。

### 3. 180° 快门角自动跟随 `shutter-180`

- **有什么用**：像电影机一样，在视频模式下切换帧率时快门速度自动保持标准 180° 运动模糊比例，不必每次切帧率再手动算快门。
- **具体规格**：自动联动 **`23.98/24P → 1/48`**、**`25P → 1/50`**、**`29.97P → 1/60`**、**`50P → 1/100`**、**`59.94P → 1/120`**；切帧率后随时可拧拨盘手动改速（含从 `1/60` 向两边自由微调），进出菜单不弹回，直到下一次切换帧率才重新自动跟随。
- **相机里怎么开**：不占用分辨率档位，在 **视频模式 S 档或 M 档（手动快门）** 全局自动生效（需关闭 **`高频防频闪`** 与 **`高速录像`**）。
- **注意边界**：拍照模式、自动快门、BULB、高频防频闪和高速录像均 100% 走原厂逻辑。

### 4. 30 帧全示波器提速 `fast-waveform`

- **有什么用**：原厂波形图、白色 Parade、RGB Parade 与矢量示波器均固定每 `200 ms` 才刷新一次（约 5 帧），运镜或拉曝光时卡顿明显；在四条示波器调度路径的唯一汇合点统一提速至 `30 ms`（最高 **30 帧**，原厂 6 倍）后实时跟手顺滑。
- **具体规格**：同时覆盖 **白色波形图（Waveform）**、**白色 Parade**、**RGB Parade** 与 **矢量示波器（Vectorscope）**；30/60 Hz 监看最高 `30 fps`，24 Hz 监看 `24 fps`；100% 保留原厂 4 种尺寸/位置布局、硬件计算参数、忙保护与资源失败重试机制（注：白色波形图已在 v2.50/v2.51 实机通过，Parade / Vectorscope 已完成双版本 Unicorn E2 验真、待实机最终复核）。
- **相机里怎么开**：不占用拍摄档位，直接在原厂 **`显示自定义设置`** 中开启任意示波器（Waveform / 白色 Parade / RGB Parade / Vectorscope）即可。
- **注意边界**：关闭示波器（OFF）与异常模式 100% 保持原厂旁路；受原厂硬件忙保护约束，若 Parade / Vectorscope 单帧硬件耗时超过 30 ms 会自动按安全节拍降频而不丢帧或卡死。

### 5. Open Gate HDMI 4:3 居中监看 `hdmi-4x3`

- **有什么用**：解决外接普通 HDMI 监看器/录机（如 Atomos Ninja 等）看 Open Gate 4:3 时画面被横向拉伸的问题，让外接监看画面保持正确 4:3 几何比例。
- **具体规格**：保持标准 16:9 HDMI 信号输出，将 4:3 有效画面上下撑满、左右居中加等宽黑边——**FHD（`1920×1080`）输出 `1440×1080`（两侧各 `240 px` 黑边）**，**UHD（`3840×2160`）输出 `2880×2160`（两侧各 `480 px` 黑边）**；不改动机内编码流、LCD/EVF 取景或 HDMI 协商参数。
- **相机里怎么开**：与 `og-24p` 搭配装入后自动生效；在 Open Gate `23.98P / 24.00P / 25.00P / 29.97P` 且**关闭 HDMI RAW 输出**时，接通 HDMI 外接监视器即可看到居中 4:3 画面。
- **注意边界**：仅作用于 Open Gate 四帧率常规 HDMI 监看；切到其他 16:9 档位自动恢复满宽，开启 HDMI RAW 时走原厂逻辑。

### 6. 机内 12-bit 无压缩 Bayer RAW 内录（RAW-A v1.0 · 已测通过 / 日常可用） `raw-a`

- **有什么用**：无需外接 Atomos 录机，直接把传感器去马赛克前的 **12-bit 无压缩 Bayer RAW** 持续写入 **Slot 1 CFexpress Type B** 卡；同时完整保留原厂同期 `.MOV`（含 24-bit/48 kHz 音频）与 LCD/EVF 实时监看。
- **具体规格**：
  - 支持 **Open Gate 4:3 `3840×2880`（`23.98P / 24.00P` 约 `423 MB/s`；`25.00P` 约 `441 MB/s`，建议配 H.265 100–200M）** 与 **4K 16:9（`23.98 / 24 / 25 / 29.97P`，约 `321–402 MB/s`）**；**Open Gate `29.97P`**（逼近卡速上限）及 8K / 5.8K 自动保守跳过 RAW，仅录原厂 `.MOV` 杜绝静默丢帧。
  - **已修复防覆盖与长录限制**：开机自动探测 Slot 1 已有文件并顺延编号（`G50000.FRW .. G59999.FRW`），重启或换卡绝不覆盖旧素材；解除时长与段数限制，卡满或写入出错时优雅收尾不死机。
  - **逐帧相机真实元数据**：每帧自动写入实时相机白平衡、ISO、快门、光圈、帧率与音画同步时间戳，配合仓库内置 [`tools/fraw-tool/`](./tools/fraw-tool/) 直接零中间盘输出色彩标定好的 **CinemaDNG + 24-bit/48 kHz BWF WAV**（支持 **`--compression sof3` 逐位无损压缩，磁盘体积直接减半**）进达芬奇调色。
- **相机里怎么开**：不占用任何额外档位；开机后正常按录影键拍 Open Gate 或 4K 视频，相机在录原厂 `.MOV` 的同时自动在 Slot 1 根目录同步写出 `G5xxxx.FRW`（并在 `DCIM/101_FUJI/` 写出配套元数据 `O5xxxx.BIN`）。
- **重要提醒（与纯 ProRes / H.265 的取舍）**：装入 `raw-a` 后目前**没有机内开关可临时关闭 RAW**——只要使用含 `raw-a` 的启动卡，拍 Open Gate / 4K 时**一定会同时写入 RAW `.FRW`（Open Gate 约 `25 GB/分钟`）+ 原厂 `.MOV`（ProRes / H.265）**，且建议拍 RAW 时将伴随 `.MOV` 设为 **ProRes 422 LT**（或低码率 H.265）给 CFexpress 写卡留足余量。**如果平时只需要拍纯 Open Gate ProRes（不需要 RAW），构建时请不要勾选 `raw-a`**（只装 `R3` 四合一或不含 `raw-a` 的五合一），或者准备两张 Slot 2 SD 卡分别放「日常纯 ProRes」与「RAW 专用」，换卡冷启动 3 秒切换。
- **存储卡要求**：Slot 1 请使用持续写速 `≥ 450 MB/s`（推荐 **VPG400**）的 **CFexpress Type B（exFAT）** 卡；断电等极端情况可用 `fraw-tool recover` 无损恢复所有已写完整帧。

### 画幅与成像面积对照

![GFX100 II 实际 CMOS 成像画幅等比例叠图](./docs/assets/02-sensor-areas-zh.svg)

| 模式 / 参照 | 读出像素 → 输出 | 实际物理画幅 | 等效 35mm | 面积对比 |
| :--- | :--- | :--- | :--- | :--- |
| **GFX100 II 完整 4:3**（参考） | `11648×8736` | `43.8 × 32.9 mm`（`1,439 mm²`） | `0.79×` | 100% GFX 4:3 |
| **Open Gate 4:3（23.98–29.97P）** | `11520×8640` → **`3840×2880`** | **`43.3 × 32.5 mm`**（`1,407 mm²`） | **`≈ 0.80×`** | **97.8%** GFX 4:3 / **1.63×** 全画幅 3:2 |
| **8K 超采 4K（23.98–29.97P）** | `7680×4320` → **`3840×2160`** | **`28.9 × 16.2 mm`**（`469 mm²`） | **`1.25×`（APS-H）** | **1.35×** Super35 / **1.51×** APS-C（同原厂 8K 视角） |
| *35mm 全画幅 16:9（参考）* | — | `36.0 × 20.25 mm`（`729 mm²`） | `1.00×` | 标准全画幅 16:9 |
| *Super35 / APS-C 16:9（参考）* | — | `24.9×14.0` / `23.5×13.2 mm` | `1.45×` / `1.53×` | 均小于 8K 超采 4K 的 APS-H 区域 |

---

## 二、相机冷启动与还原

![Slot 2 三步冷启动与菜单档位映射图](./docs/assets/03-usage-boot-zh.svg)

准备好 Slot 2 启动 SD 卡后，按以下 4 步开机即可进入内存增强模式：

1. **关机并重装电池**：若机内开启了 `高性能 / 快速启动`，单拨开关只是休眠，必须先取下电池等 2 秒再装回。
2. **插卡到 Slot 2**：将启动 SD 卡插入机身 **Slot 2（SD 卡槽）**（Slot 1 照常插 CFexpress 录素材）。
3. **按组合键开机**：**按住「后指令拨盘（垂直往里按）+ `AF-ON`」不松手**，同时把电源开关拨到 **`ON`**。
4. **松手完成**：开关拨到位后松开按键，亮屏即已生效。

**恢复原厂**：正常关机后拔出 Slot 2 卡（或不按组合键直接开机），相机立刻回到 100% 原厂固件。

---

## 三、制作启动卡

> **零基础推荐（不懂命令行）**：直接打开 [**`DEPLOY_PROMPT.md`**](./DEPLOY_PROMPT.md)，把提示词整段复制给 **Claude Code / Cursor / Codex / Antigravity**，AI 会用大白话一步步带你选功能、校验官方 `.DAT` 固件、构建启动卡并格式化写入，一直陪你到真机验收与 RAW 导出。

### 洁净室准备（自备官方 `.DAT` 固件）

本仓库仅包含源码与配方，**不分发任何原厂固件二进制**。请先从富士官网下载对应固件放入本地 `firmware/` 目录（已加入 `.gitignore`）：

| 文件 | 适用范围 | 官方 SHA-256 校验值 |
| :--- | :--- | :--- |
| **`GFX100II_v2.50_GXUP0006.DAT`** | `v2.50` 机身所有目标必需 | `b5bba32fd98dc5f2364852d1007d1fe6c004216e601972d5760aae7f1254d6b1` |
| **`GFX100II_v2.51_GXUP0006.DAT`** | `v2.51` 机身所有目标必需 | `cae1d15051466b1fb1467e5910269a4056aba05ad7c0c3181668bc78530cbc59` |
| **[GFX ETERNA 55 官方固件](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)**（`GXUP0009.DAT`） | 仅包含 **Open Gate（`full` / `r3` / `og-24p` / `all`）** 时需要；不含 Open Gate 的组合（如 `shutter-180,raw-a`）**不需要** | **v1.20**：`342af015a4dc0d301f3aa45fb6402b910b2221bf0bfe3c0192fd1801cda2f3f3`<br>**v1.10**：`d1a28cace1bafba6155dda60063ec55997bc40fae22a77fc32c98e2ee64c7193` |

- 构建器按内容自动识别 ETERNA v1.20 / v1.10（两版提取的 Open Gate 参数完全一致，共存时优先 v1.20；也可用 `--eterna-dat <路径>` 指定）。
- **ETERNA 文件仅供电脑端提取参数，切勿刷入 GFX100 II**；`--fw-version` 始终填写 GFX100 II 机身版本（`2.50` 或 `2.51`）。

### 本地构建 4 步（支持图形勾选界面 & 命令行）

所需工具：**Git**、**Python 3.10+**、**`clang`**（支持 AArch64 汇编：macOS 运行 `xcode-select --install`，Linux 运行 `sudo apt install clang`，Windows 安装 LLVM 或用 WSL2）、**Rust `>= 1.88` + Cargo**（编译外部 SD 打包器与 `fraw-tool` 时需要）。

#### 第 1 步：安装 Python 依赖

以下示例在项目根目录用 Bash 运行。PowerShell 下先用 `py -3 -m venv .venv` 创建环境，运行 `.venv\Scripts\Activate.ps1` 激活，后续用 `python` 并把每条命令写在一行。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

#### 第 2 步：一键编译 Slot 2 打包器

在 `open-gfx100ii` 根目录运行下面的命令。首次编译需要联网，打包器本身不需要固件或存储卡。

```bash
python3 scripts/build_packager.py
```

看到 `[PASS] Packager ready` 后直接进入第 3 步。默认产物为 `build/packager/gfx100ii-sd-card`，Windows 上带 `.exe`。可用 `build/packager/gfx100ii-sd-card --help` 检查程序入口。

- [构建脚本](scripts/build_packager.py)在临时目录获取 [openfugaku-tools 固定版本 98e18fe](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9)，加入本项目的 [Rust 包装器](tools/gfx100ii-sd-card.rs)，用 Cargo 锁定的依赖编译。无需手动复制源码或下载预编译程序。上游的 `fujimod-sd-card` 接受不同的参数，不能改名代用。
- 再次运行时，脚本会核对上游版本、包装器源码、平台和产物校验值，匹配时直接复用。若目标目录已被占用或校验失败，改用 `python3 scripts/build_packager.py --out-dir build/packager-new`，并把下面的 `--packager` 参数改为新打印的文件路径。

#### 第 3 步：生成启动卡文件（图形界面勾选 或 命令行一键打包）

**方式 A：启动本地桌面端模块化勾选台（推荐，直观看到空间预算并自由勾选）**

```bash
python3 build.py --ui --port 8765 --firmware-dir firmware --out-dir build \
  --packager build/packager/gfx100ii-sd-card
```

启动后在电脑浏览器打开 **`http://127.0.0.1:8765/`**，左侧选择 `v2.50` 或 `v2.51`、自由勾选任意模块（或选 presets 预设），实时查看机身字节预算条，一键生成、验真并下载专属 Slot 2 `.zip`。

**方式 B：直接用命令行打包**

```bash
# 1. 默认：六合一全能套装（Open Gate + 8K→4K + 180° 快门 + 30 帧波形图 + HDMI 4:3 + RAW-A v1.0）
python3 build.py --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip
# （v2.51 机身把 2.50 改成 2.51 即可）

# 2. 日常纯 ProRes 五合一（不含 RAW-A，适合平时只想拍纯 Open Gate ProRes / H.265、不写 .FRW 的用户）
python3 build.py --features og-24p,oversampled-4k,shutter-180,fast-waveform,hdmi-4x3 --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 3. 经典 R3 四合一（不含 RAW-A 与 HDMI 4:3）
python3 build.py --target r3 --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 4. 任意自由组合（6 个模块随意挑：og-24p / oversampled-4k / shutter-180 / fast-waveform / hdmi-4x3 / raw-a）
python3 build.py --features og-24p,shutter-180,hdmi-4x3,raw-a --fw-version 2.50 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip

# 5. 仅 4K RAW + 180° 快门（无需 ETERNA 55 固件）
python3 build.py --features shutter-180,raw-a --fw-version 2.51 --firmware-dir firmware --out-dir build \
  --sd-card --packager build/packager/gfx100ii-sd-card --zip
```

构建器会自动校验 `ffboot.bin`（`0` 未授权差异字节）和 `marble_init.bin`（CRC32），并输出成对启动文件 `ffboot.bin` 与 `marble_init.bin`。

> **严禁跨版本混用**：启动卡必须与机身固件版本严格一致（`v2.50` / `v2.51`），且 `ffboot.bin` 与 `marble_init.bin` 必须从同一次构建目录中**成对拷贝**。

#### 第 4 步：格式化 MBR + FAT32 并拷入根目录

1. 相机底层引导程序**仅支持 MBR + FAT32**（不支持 exFAT 或 GPT）：
   - **`≤ 32 GB` SDHC 卡（最省心）**：直接格式化为 **MBR + FAT32**（macOS 磁盘工具选 `MS-DOS (FAT)` + `主引导记录`）。
   - **`> 32 GB` SDXC 卡（64 GB / 128 GB+）**：划分一个 `≤ 32 GB`（如 16 GB）的 **MBR FAT32 主分区**即可（macOS：`diskutil partitionDisk ... MBR FAT32 GFXBOOT 16G Free %noformat% R`；Windows：`diskpart` 建 MBR + 16 GB FAT32 分区）。*日后在相机内点一次「格式化」即可恢复整卡容量。*
2. 将 **`ffboot.bin`** 与 **`marble_init.bin`** **直接拷贝到 FAT32 根目录**（勿放子文件夹），安全弹出后按[第二节](#二相机冷启动与还原)冷启动。

---

## 四、RAW 素材后期导出（`fraw-tool`）

录制完 RAW-A 素材后，把 **Slot 1 CFexpress 卡**插上电脑，使用仓库自带的零依赖 Rust 工具 [`tools/fraw-tool/`](./tools/fraw-tool/) 一键把 `G5xxxx.FRW` 转为标准 **CinemaDNG 序列 + 同步 24-bit/48 kHz BWF WAV**（无需拷贝庞大的中间 `.FRW` 文件，直接流式导出进 DaVinci Resolve 调色）：

> **恢复或降噪前请更新转换器。** 在项目根目录运行 `cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml`，再重新打开转码台。若恢复目标已存在，请在界面中选择其他输出目录，或在命令行用 `-o` 指定新文件名。

**方式 A：启动本地桌面端一键批量转码台（推荐，免记命令、自动配对音频与实时预览）**

```bash
# 仅需 Python 3.10+ 标准库；未编译 fraw-tool 时可在界面左下角点击「一键编译」
python3 tools/fraw-tool/gui.py --open
# 或：python3 build.py --raw-ui
```

启动后自动打开 **`http://127.0.0.1:8766/`**：左侧自动发现已插上的 CFexpress 卡，一键扫描卡内全部 `.FRW` 素材并自动配对同期 `.MOV` 音频与时码、支持逐段帧画面预览、断电残尾一键抢救、实时目标盘空间预算条与进度条，默认勾选 **SOF3 无损压缩** 一键批量导出。

**实验性 RAW 降噪，默认关闭。** 侧栏可切换中文、英文、韩文和日文。右侧显示源帧，降噪在导出时生效。只选 RA5F 素材时可用标准档（最多 7 帧）或强档（最多 9 帧）。建议用相同的 24 帧对比关闭和标准档。强档可能使细节变软，请保留原始 FRW。GUI 会给不同档位分目录，重名时再追加序号。命令行需指定未占用的文件名，已有同名 DNG 或 WAV 会报错。[使用方法和验证边界](tools/fraw-tool/README.md)

**方式 B：命令行直接导出**

```bash
# 首次编译（零外部 crate 依赖，数秒完成）
cargo build --release --locked --manifest-path tools/fraw-tool/Cargo.toml

# 查看并校验卡上的 RAW 文件
./tools/fraw-tool/target/release/fraw-tool inspect /Volumes/CFEXPRESS/G50000.FRW

# 推荐：零中间盘直出 SOF3 无损压缩 CinemaDNG + 同步 WAV（100% 逐位无损，体积比 16-bit 无压缩省约 50%）
./tools/fraw-tool/target/release/fraw-tool direct-export \
  /Volumes/CFEXPRESS/G50000.FRW \
  --mov /Volumes/CFEXPRESS/DCIM/101_FUJI/DSCF0001.MOV \
  --compression sof3 \
  --out ./export_clip01
```

- **关闭降噪时的三种导出格式（`--compression`）**：
  - **`sof3`（推荐，ISO/IEC 10918-1 Lossless JPEG 12-bit）**：100% 数学逐位无损（`MaxAbsDiff = 0`），Open Gate 24P 磁盘占用从 `raw16` 的 ~`32 GB/min` 降至 ~`14–17 GB/min`（省约一半硬盘空间），已验证 DaVinci Resolve Studio 原生零差解码。（注：macOS 访达 / 预览对单 IFD SOF3 缩略图可能不显示预览，拖入达芬奇可正常识别调色。）
  - **`raw12`**：标准 12-bit MSB 无压缩 CinemaDNG（比 `raw16` 省 `25%` 空间）。
  - **`raw16`（默认）**：16-bit LE 无压缩 CinemaDNG，兼容所有第三方看图器与 macOS 预览。
- **其他常用参数**：加 `--crop-active` 裁去黑边保留有效画幅；加 `--start-frame 100 --max-frames 24` 快速试看片段；白平衡默认优先读取每帧相机真实白平衡，也支持 `--wb auto / daylight / d65 / tungsten`；如遇到 8K 样本，支持 `--pdaf-repair auto / force / off`。
- 若拍摄中发生意外断电，运行 `fraw-tool recover` 或 `direct-export` 均可无损救回所有完整帧。

---

## 五、后续研究方向

以下能力仍在离线研发与探索阶段，暂未开放构建（在本地勾选界面中也保留了预算模拟插槽）：

- **自动对焦增强（Autofocus）**：主体识别、人物保持与抗干扰追焦研究，待实机标定达标后开放。
- **硬件 3D LUT 与色彩工具**：机内 17³ 硬件 3D LUT 预加载路径与更多色彩监看工作流研究。
- **下一代模块化与更大空间探索**：持续跟进下一代模块化启动加载机制（如二级按需加载）并探索机身更多可用内存空间，为未来大体积 AF / 色彩模块提供更宽裕的同卡共存空间。

---

## 六、开发者参考

<details>
<summary>展开查看：三层自动化安全校验机制</summary>

1. **AArch64 指令与零浮点守卫**：每条生成的指令均经 **Capstone** 反汇编回环核验，强制 **0 条浮点 / AdvSIMD 指令**、0 条间接跳转（`br`/`blr`）。
2. **官方原厂字节指纹校验**：打补丁前针对 SHA-256 校验通过的官方 `.DAT` 核对所有外部调用入口摘要与 Section 5 启动指纹（Fast Waveform 32 字节、HDMI 32 字节、RAW-A 全钩子与目标洞全零校验），版本不符自动跳过。
3. **启动镜像逐字节审计 + Unicorn 仿真**：打包 Slot 2 启动卡时自动核验 `ffboot.bin` 未授权差异字节严格为 `0`、`marble_init.bin` 仅更新 4 字节 CRC32；安装 `unicorn` 后自动执行全启动链仿真（含正常安装、解压失败、目标洞非零与钩子篡改拦截）。

</details>

<details>
<summary>展开查看：六合一 Section 4 / Section 5 内存共存图</summary>

全部 6 个模块（`og-24p` + `oversampled-4k` + `shutter-180` + `fast-waveform` + `hdmi-4x3` + `raw-a`）零冲突共存于 GFX100 II `v2.50` 与 `v2.51` 单张 Slot 2 卡中：

```text
Section 4 RX 代码空洞 [0x016F5368 .. 0x016F6000)（3,224 B）
├── 0x016F5368 .. 0x016F53F0  (136 B) : og-24p 4:3 取景与对焦框桩
├── 0x016F53F0 .. 0x016F5400  ( 16 B) : shutter-180 查表尾部（+ 零散 RET 空隙）
├── 0x016F5400 .. 0x016F5C00 (2048 B) : og-24p Sec5/Sec6 跳板、参数表、四帧率路由、PDAF 与 S1 防跳变桩
├── 0x016F5C00 .. 0x016F5D38  (312 B) : oversampled-4k 应用器、11 条 Sec5 表项与 4 处桩
├── 0x016F5D38 .. 0x016F5F00  (456 B) : raw-a 368 B LZSS 解压安装器（不含 RAW 时为 328 B 独立 HDMI 4:3）
├── 0x016F5F00 .. 0x016F5FA0  (160 B) : fast-waveform 30 ms 尾链安装器
└── 0x016F5FA0 .. 0x016F6000  ( 96 B) : raw-a / hdmi-4x3 钩子校验元数据表

Section 4 非代码段尾（3,112 B）+ RW 状态尾字（4 B）
├── 0x01CABC70 / 0x01D02CE0 / 0x01DF5A80 : raw-a (+ hdmi-4x3) 2-bit LZSS 压缩载荷（2,985–3,104 B，0 B RX 溢出）
└── 0x01DF5FFC .. 0x01DF6000  (  4 B)    : shutter-180 易失内存跨菜单状态字

Section 5 运行区（解压后写入）
├── 0x02D12680 .. 0x02D12E00 (1,920 B) : RAW-A v1.0 运行期状态与异步写队列（尾端保留 64 B 哨兵）
├── 0x02D13060 .. 0x02D13EF0 (3,728 B) : RAW-A v1.0 (3,560 B) + HDMI 4:3 运行选择器 (168 B)
└── 0x0355CC70 / 0x0355D330  (4,192 B) : CAVE_C / CAVE_A 100% 留白，预留给未来 AF 模块
```

</details>

<details>
<summary>展开查看：仓库目录结构与自检 / 单元测试命令</summary>

```text
open-gfx100ii/
├── build.py                         # 一键构建、模块化 --features 定制与 --ui 桌面勾选台入口
├── README.md / README.en.md         # 中英文主说明文档
├── DEPLOY_PROMPT.md                 # AI Agent 零基础陪跑部署提示词
├── ACHIEVEMENTS.md                  # 实测成果与详细技术规格
├── CHANGELOG.md                     # 版本更新日志
├── UPSTREAM.md                      # 上游项目、协议边界、公开标准与社区致谢
├── LICENSE                          # GNU General Public License v3.0
├── requirements.txt                 # Python 依赖
├── docs/assets/                     # 中英文 SVG 矢量示意图
├── recipes/gfx100ii_v250_slot2.json # 洁净室 Slot 2 启动配方（仅元数据与哈希）
├── src/
│   ├── aarch64.py / firmware_dat.py / video_layout.py
│   ├── opengate_24p.py              # Open Gate 4:3 构建器
│   ├── oversampled_4k.py            # 8K 超采 4K 构建器
│   ├── shutter_180/                 # 180° 快门跟随（含 1/60 修复）
│   ├── fast_waveform/               # 30 帧高刷白色波形图
│   ├── hdmi_monitor/                # Open Gate HDMI 4:3 居中监看
│   ├── raw_a/                       # RAW-A v1.0 内录构建器 + 洁净室编译器 + 2-bit LZSS
│   ├── customizer/                  # 6 模块全组合引擎 + 本地桌面端侧边栏勾选 UI
│   └── bundle_r3.py                 # R3 四合一合并器与 SD 逐字节审计器
├── tools/fraw-tool/                 # 零依赖 Rust CLI + 本地桌面批量转码 GUI（SOF3 无损 CinemaDNG + BWF WAV）
├── scripts/release_audit.py         # 推送前版权、二进制、隐私与语法审计门禁
└── tests/                           # 离线单元测试与双版本 Unicorn 仿真回放测试
```

```bash
# 1. 版权 / 二进制 / 隐私 / 语法审计（必须 0 问题）
python3 scripts/release_audit.py

# 2. 离线单元测试
python3 -m unittest discover -s tests -v

# 3. 结合本地官方 .DAT 固件做端到端完整构建与 Unicorn 回放测试
GFX_FIRMWARE_DIR=./firmware python3 -m unittest discover -s tests -v
```

</details>

---

## 七、致谢与上游项目

`open-gfx100ii` 离不开富士开源生态、底层编译/分析工具链以及社区朋友的贡献（完整依赖、公开标准、标定数据来源与协议清单见 [**`UPSTREAM.md`**](./UPSTREAM.md)）：

- **上游 Slot 2 启动工具链**：特别感谢 [**`openfugaku/openfugaku-tools`**](https://github.com/openfugaku/openfugaku-tools)（原 [`justjake/fujimod`](https://github.com/justjake/fujimod) / [FujiMod](https://fujimod.com/)，作者 Jake Teton-Landis `justjake` 与 OpenFugaku / FujiMod / FujiHack 社区贡献者，`GPL-2.0-only`，固定版本 [`98e18fe`](https://github.com/openfugaku/openfugaku-tools/commit/98e18fef3ba438b17f2c9bde06bc032f284059a9)）提供的 XP5 Slot 2 纯内存 `sd-boot-v1` 恢复加载器、`fujimod-recovery` crate 与 `Recipe` / `RamPatches` 接口。
- **开源工具与离线验证引擎**：感谢 [Capstone](https://github.com/capstone-engine/capstone)（`BSD-3-Clause`）、[pyelftools](https://github.com/eliben/pyelftools)（`Public Domain`）、[Unicorn Engine](https://github.com/unicorn-engine/unicorn)（可选，`GPL-2.0-only`）、[LLVM / Clang](https://github.com/llvm/llvm-project)（`Apache-2.0 WITH LLVM-exception`）与 [Rust / Cargo](https://github.com/rust-lang/rust)（`MIT OR Apache-2.0`）。
- **社区贡献者**：
  - [**`@markerchun`**](https://github.com/markerchun)（[#2](https://github.com/Riho-He/open-gfx100ii/issues/2)、[#3](https://github.com/Riho-He/open-gfx100ii/issues/3)）：提出 HDMI 4:3 与 RAW 需求，完成 GFX100 II v2.51 实机测试并反馈暗部横纹（v0.3.1）与暗场坏点（v0.3.2），贡献原始 GPL-3.0 多帧 RAW 降噪算法、实测数据及四语言 GUI 翻译（v0.3.3）。
  - [**`@Yuqian-Shi`**](https://github.com/Yuqian-Shi)（[#4](https://github.com/Riho-He/open-gfx100ii/pull/4)、[#6](https://github.com/Riho-He/open-gfx100ii/pull/6)–[#9](https://github.com/Riho-He/open-gfx100ii/pull/9)）：修复 `fraw-tool recover` 覆盖风险、补充回归测试并持续改进 `fraw-tool` 稳健性。
  - [**`@CarpYang`**](https://github.com/CarpYang)（[#1](https://github.com/Riho-He/open-gfx100ii/issues/1)）：反馈 ETERNA 55 v1.10 下架并推动 v1.20 自动识别支持（v0.2.1）。
  - [**`@xpleasediex`**](https://github.com/xpleasediex)（[#5](https://github.com/Riho-He/open-gfx100ii/issues/5)）：反馈打包器配置痛点及跨平台 / 非 Apple Silicon Clang 编译 `raw-a` 的 `.rodata.str1.1` 溢出问题（v0.3.3 & v0.3.4）。

---

## 八、法律声明与开源协议

- **非官方独立研究项目**：本项目为独立、非商业开源研究，与富士胶片株式会社（FUJIFILM Corporation）无任何隶属、授权、背书或赞助关系（This independent open-source project is **not affiliated** with, endorsed by, authorized by, or sponsored by FUJIFILM Corporation）。
- **商标声明（Trademarks）**："FUJIFILM"、"GFX"、"GFX100 II"、"GFX ETERNA" 与 "Premista" 为 FUJIFILM Corporation 及其关联公司的注册商标或商标；"Apple" 与 "ProRes" 为 Apple Inc. 的商标；"Adobe"、"DNG" 与 "CinemaDNG" 为 Adobe Inc. 的商标；"Blackmagic Design" 与 "DaVinci Resolve" 为 Blackmagic Design Pty. Ltd. 的商标；"Sony" 为 Sony Group Corporation 的商标；"Atomos" 与 "Ninja" 为 Atomos Limited 的商标；"CFexpress" 为 CompactFlash Association 的商标（registered trademarks or **trademark** property of their respective owners），均仅作技术互操作性描述引用。
- **零版权固件承诺**：本仓库不托管也不分发任何受版权保护的原厂固件二进制、固件差分或内存转储；所有补丁均由用户基于自备官方固件在本地实时合成。
- **免责声明（No Warranty）**：本软件按“现状”（"AS IS"）提供，不附带任何明示或暗示的担保（without **warranty** of any kind）。即便采用纯内存（**RAM-only**）Slot 2 启动，修改相机运行时行为仍存在风险；正式拍摄前请务必核对固件版本与电量并充分实测。
- **开源协议**：本项目主代码采用 **GNU General Public License v3.0 (GPL-3.0)** 许可协议（详见 [`LICENSE`](./LICENSE)）。为与上游 [`openfugaku-tools`](https://github.com/openfugaku/openfugaku-tools)（`GPL-2.0-only`）保持完全的许可兼容，独立主机侧包装器 [`tools/gfx100ii-sd-card.rs`](./tools/gfx100ii-sd-card.rs) 显式采用 **`GPL-2.0-only`** 许可，并由构建脚本严格作为外部 CLI 进程外调用；完整协议边界与第三方声明详见 [`UPSTREAM.md`](./UPSTREAM.md)。
