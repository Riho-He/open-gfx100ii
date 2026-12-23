# open-gfx100ii — 详细技术规格与实测成果（v0.3.4） / Verified Achievements & Specs

> **v0.3.4** 将真 4:3 Open Gate 扩展至 **`23.98 / 24.00 / 25.00 / 29.97P` 四帧率共存**（已在 GFX100 II `v2.50` 实机通过 0 ppm 音画锁相、ProRes 422 LT、H.265 + 防抖 + F-Log2、消暗部横纹、黑电平与原厂 Q 菜单，`v2.51` 已通过双版本离线验真），同步修复非 Apple Silicon / Windows / Linux Clang 编译 `raw-a` 的 `.rodata.str1.1` 溢出与跨平台汇编问题（Issue #5）。[更新日志](./CHANGELOG.md)
>
> Open Gate 4:3 四帧率（23.98–29.97P）· 8K 超采 4K · 180° 快门跟随（含 1/60 修复）· 30 帧全示波器提速 · Open Gate HDMI 4:3 居中监看 · RAW-A v1.0 12-bit 无压缩 Bayer RAW 内录（配零依赖 Rust `fraw-tool` 直出 CinemaDNG + 同步音频）。
>
> All six modules coexist cleanly on a single Slot 2 RAM-only SD card across both GFX100 II v2.50 and v2.51 — zero NOR Flash / NVRAM writes.

---

## 一览：原厂对比与核心突破

| 能力 | 原厂 GFX100 II | `open-gfx100ii` v0.3.4 | 关键技术要点 |
| :--- | :--- | :--- | :--- |
| **真 4:3 Open Gate** (`og-24p`) | 无（仅 35mm 4.8K 3:2 裁切） | **真 4:3 `3840×2880`（`23.98 / 24 / 25 / 29.97P`）**<br>满幅 `1.00×` 中画幅（`43.3×32.5 mm ≈ 1,407 mm²`，全画幅 3:2 的 `1.63×`） | 双 HTS 四档均 `0.000 ppm` 音画锁相、DC-DC PWM / IBIS `FreqMode` 锁相（零暗部横纹）、DPC / ISP / OB 黑电平 / GF 镜头全幅校正、动态 `fps_tier` 防抖同步、全 PDAF、半按/`AF-ON` 零视角跳变、ProRes & H.265 + F-Log2、原厂 Q 菜单与机内原生回放（v2.50 实机通过） |
| **真 8K 超采 4K** (`oversampled-4k`) | 4K 30P 跳行读出，锐度与摩尔纹受限 | **真 8K `1×1` 硬件超采 4K（`23.98–29.97P`）**<br>APS-H 画幅（`28.9×16.2 mm ≈ 469 mm²`，GFX `1.52×` / 等效 35mm `1.25×`） | 原厂 `SPI 12`（`7680×4320` 全像素）→ XP5 硬件 **RZL2** 精确 `2.000×` 整数超采 → `3840×2160`（H.265 4:2:2 10-bit & ProRes） |
| **180° 快门跟随** (`shutter-180`) | 切帧率快门不联动 | **全自动 180° 跟随 + 拨盘自由微调** | 覆盖 `23.98/24/25/29.97/50/59.94P`；修复 `1/60` 粗步进吸回；易失内存状态字跨菜单不回退，零 NVRAM 写入 |
| **30 帧全示波器提速** (`fast-waveform`) | 四类示波器均固定 `200 ms`（约 5 帧） | **最高 30 帧（`30 ms`，原厂 6 倍）** | 在 `0x034DC9B0` 汇合点统一限幅 Waveform / 白色 Parade / RGB Parade / Vectorscope；重编码 `adrp x0, #0x5b25000`；保留 OFF 旁路、4 布局、硬件参数、忙保护与 32 字节防错版指纹（波形已实机通过，Parade/矢量仪 E2 已验待实机） |
| **Open Gate HDMI 4:3 居中监看** (`hdmi-4x3`) | 普通 16:9 HDMI 监看 Open Gate 会横向拉伸 | **16:9 信号内 4:3 等比例居中 + 等宽黑边** | FHD 输出 `1440×1080`（±240 px 黑边），UHD 输出 `2880×2160`（±480 px 黑边）；不改编码流、LCD/EVF 或 HDMI RAW |
| **机内 12-bit 无压缩 Bayer RAW 内录** (`raw-a`) | 无机内无压缩 RAW（需外接 Atomos 录机） | **Slot 1 CFexpress Type B 持续无压缩 12-bit RAW12 内录 + 同期 `.MOV` 音频与实时监看** | Open Gate `3840×2880`（`423 MB/s`，60 秒 `25.38 GB` 实机零丢帧，活跃写速 `602 MB/s`）+ 4K（`321–402 MB/s`，62 秒实机零丢帧）；防覆盖续编 `G50000..G59999`；逐帧 `RM6E` 实时白平衡/ISO/快门/光圈；内置零依赖 Rust `fraw-tool` 零中间盘直出色彩标定 CinemaDNG（含 **`--compression sof3` 无损压缩省约 50% 体积**）+ 24-bit/48 kHz BWF WAV |
| **模块化自由定制** (`--features` / `--ui`) | 固定单包 | **六合一单卡共存 + 63 种自由组合 × 双固件（126/126 Unicorn 验真）** | 2-bit LZSS 动态规划压缩将 RAW-A + HDMI 运行载荷压缩至 Section 4 非代码段尾；支持命令行 `--features` 与本地桌面端勾选台 `--ui`，实时显示 Section-4 / BSS 字节预算条 |

---

## 核心模块详解

### 1. 真 4:3 Open Gate（`3840×2880` @ `23.98P / 24.00P / 25.00P / 29.97P`）
- 覆盖 `43.3 × 32.5 mm`（对角线 `54.2 mm`，占整块中画幅 CMOS `97.8%`），已在 GFX100 II `v2.50` 实机通过四帧率全通、0 ppm 音画锁相、ProRes 422 LT、H.265 + IBIS/DIS 防抖 + F-Log2、暗部横纹消除、黑电平与原厂 Q 菜单。
- 借用独立的 `35mm 4.8K 3:2` 槽位（`size=15, asp=1`），不触碰原厂 Pair 52/53 及任何其余 518 个传感器模式；`s_fov` 增加 `movie_aspect == 1` 校验保护原厂 `35mm 4.8K 16:9` 视角。
- 72 MHz 双 HTS 时序（基于 ETERNA 55 `RATE_BANK[81]` `VTS=4862`）四档均精确到 `0.000 ppm`；`TROW_AUX0/1/2` 对齐 `HTS = 494/496` 原厂 4K 档位锁定 DC-DC PWM 与 IBIS `FreqMode`（零暗部横纹）；修复 `RECCONT` `0x7F` 冷启动卡死并动态提供 `CCD 348` `fps_tier`（`24 / 25 / 30`）同步 IBIS/TG/MOVDC；9 处 `CCD == 348` PDAF 桩与 Section 6 微跳板打通全相位对焦与机内原生回放。

### 2. 真 8K `1×1` 无跳行硬件超采 4K（`23.98–29.97P`）
- 直接复用原厂未修改的 `SPI 12`（`CCD 301..304`，`7680×4320` 全像素，APS-H `1.52×`），零传感器时序/边距改动。
- 在 `Premista 5.4K` 独占几何行（`GEOMETRY_TABLE[13]`）触发 XP5 硬件 **RZL2** 精确 `2.000×` 盒式预降采样（`33.2 MP → 8.3 MP`），支持 H.265 4:2:2 10-bit（SD 直录）与 ProRes，原生 4K 回放。

### 3. 电影级 180° 快门角自动跟随（Reload-Safe）
- 自动联动 `23.98/24P→1/48`、`25P→1/50`、`29.97P→1/60`、`50P→1/100`、`59.94P→1/120`。
- 修复从 `1/60` 向两边拧拨盘被原厂粗步进吸回的问题；通过 Section 4 RW 尾部 4 字节易失状态字（`0x01DF5FFC`）实现跨菜单不回滚、零 NVRAM 写入。

### 4. 30 帧全示波器提速（Fast Waveform / All-Scopes · `30 ms`）
- 在 Waveform（`mode=1`）、白色 Parade（`mode=2`）、RGB Parade（`mode=3`）与 Vectorscope（`mode=4`）读取 16 位间隔后的唯一汇合点 `0x034DC9B0` 执行 5 指令 `min(w1, 30 ms)` 限幅并按 Cave PC 重编码 `adrp x0, #0x5b25000`（0 函数调用、0 栈写入、0 浮点/SIMD），在 30/60 Hz 下达 30 fps（原厂 6 倍）。
- 完整保留 OFF / 非法模式原厂旁路、4 种布局、原厂硬件提交参数、忙保护与资源失败重试，启动时校验含版本相关 `bl` 的 32 字节指纹（白色波形已实机通过，Parade / Vectorscope 已完成双版本 Unicorn E2 验真待实机验收）。

### 5. Open Gate HDMI 4:3 居中监看（`hdmi-4x3`）
- 在 `MOVDC` 目标窗选择点（`0x034CC930`）检查显示通道 2、Movie 模式、`35mm 4.8K 3:2`、`23.98/24/25/29.97P`、HDMI RAW 关闭、逐行时序与 FHD/UHD 输出类型，仅在全部命中时切换为独立 4:3 居中窗口（FHD `1440×1080` +240 px，UHD `2880×2160` +480 px）。
- 不改共享显示表、源帧、机内编码流或 HDMI 协商参数；未搭配 RAW-A 时以独立 328 B 32 字节指纹保护模块运行，与 RAW-A 共存（六合一）时自动以紧凑 168 B 运行段随 LZSS 解压至 Page-0 RX 空洞，零地址冲突。

### 6. 机内 12-bit 无压缩 Bayer RAW 内录（`RAW-A v1.0`）与 `fraw-tool`
- **硬件链路**：挂接 `align_raw_slot`、`raw_dma_submit`、`raw_frame_cb`（100% ISR 安全无阻塞入队）、`recmvfDmacCopy` 与 `recmvf_post_close` 五处节点；每帧通过原厂同步 DMAC 将 12-bit packed `aRAW` 数据搬入动态借用的 `aAvStrm` 大环（52 帧 Open Gate / 68 帧 4K 缓冲），再由 `TSK_FS` 异步 1–4 帧合并零空隙写入 Slot 1 CFexpress Type B，停录时完整排空并归还原厂池上限。
- **实机验证基线**：在真实 GFX100 II 机身上完成 4K 16:9 62 秒（`19.91 GB`）与全画幅 4:3 Open Gate `3840×2880` 23.98P 60 秒（`25.38 GB` 单文件）连续无压缩内录，**全程 0 丢帧、0 PDAF 污染、0 热降速**，活跃 RAW 写速达 `602.6 MB/s`，峰值环深仅 `4/52（7.7%）`，8/8 组 1 kHz 蜂鸣-闪白音画同步残差 `< 15 ms`，60 秒实拍秒表误差 `-2 ms`。
- **v1.0 日常实用化升级**：增加开机只读探测防覆盖续编（`G50000.FRW .. G59999.FRW`）、解除 1,500 帧/4 段上限、卡满/写入报错安全停录不死机、每帧 128 字节尾部内嵌 `RM6E` 实时相机白平衡/ISO/快门/光圈/帧率/同步时间戳 + `RA5F` CRC32 提交尾。
- **零依赖 Rust 后期工具与桌面批量转码台（`tools/fraw-tool`）**：内置经官方 Adobe Standard DCP 与实机 `.RAF` 交叉标定的 GFX100 II 双光源色彩矩阵（StdA + D65），支持 `inspect / verify / recover / preview / export-cdng / direct-export`；新增纯 Rust 零依赖 **ISO/IEC 10918-1 Lossless JPEG（`--compression sof3`）** 与 12-bit 无压缩（`raw12`），`MaxAbsDiff = 0` 逐位无损且可将 Open Gate CinemaDNG 体积较 16-bit 无压缩缩减约 `48%–54%`（~`32 GB/min → ~14–17 GB/min`），并配套零依赖本地桌面端批量转码 GUI（`python3 tools/fraw-tool/gui.py --open` / `python3 build.py --raw-ui`），支持 CFexpress 自动发现、`.MOV` 音频自动配对、帧画面实时预览、空间预估与断电抢救。

---

## 工程架构含金量：六合一单卡零冲突与 126 组合矩阵验真

1. **最优 2-bit LZSS 压缩与紧致引导链**：
   - 经跨工具链零 `.rodata` 优化与 29.97P 守卫合入后，将 `3,560 B` RAW-A v1.0（以及六合一时的 `168 B` HDMI 4:3 运行段，共 `3,728 B`）经动态规划 2-bit LZSS 压缩至 `2,985–3,104 B`（`0 B` RX 溢出），放入 Section 4 已验证的三段非代码尾区，通过仅 `368 B` 的纯整数 AArch64 引导器在 Section 5 解压后执行全钩子校验、目标洞全零守卫、原地解压、`dc cvac` / `ic ialluis` 缓存同步与热补丁写入。
2. **双版本 126/126 组合全通过 Unicorn 仿真与逐字节审计**：
   - 6 个可用模块的全部 `2⁶ - 1 = 63` 种非空子集 × `v2.50 / v2.51`（共 **126 种组合**）全部通过 ARM64 Unicorn 引导链仿真（涵盖正常安装、解压失败拦截、目标洞被占拒绝、全钩子篡改拒绝、`shutter-180` 状态字守恒与栈/寄存器守恒）及 `ffboot.bin` 0 未授权字节差分审计。
3. **100% 洁净室开源工程**：
   - 仓库内 0 字节原厂固件二进制与预生成补丁，全部外部调用入口使用 SHA-256 摘要校验，配合 `scripts/release_audit.py` 自动化门禁保障持续合规。
