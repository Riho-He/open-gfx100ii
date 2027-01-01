# open-gfx100ii — 详细技术规格与实测成果（v0.4.0） / Verified Achievements & Specs

> **v0.4.0** 新增三大实机验证能力，与原有六合一共同构成 **九合一全能日常套装**（全部 9 模块零冲突共存于单张 Slot 2 纯内存卡，支持 GFX100 II `v2.50` & `v2.51` 双版本）：
> - **Plan B 原生菜单与机内纯内存开关（`native-menu`）**：机内实时开关 `INTERNAL RAW (RAW-A)`、`180 DEG SHUTTER`、`F-LOG2 SHARPNESS`（`OFF / ETERNA / HALF / ZERO`），并在 `GF → 动画模式` 新增独立 `4:3 OPEN GATE`（保留原厂 `35mm 4.8K 3:2` 与自定义图标）。
> - **GFX100RF 静态数码裁切（`rf-crop`）**：`拍摄设置` 第 18 项 `数码裁切`（`关闭 / 1.3x / 1.8x / 2.3x`），7 原生画幅动态单行像素提示、LCD/EVF 58% 暗遮罩与无损中心裁切，冷启动归零关闭。
> - **全局 UI 响应提速（`ui-turbo`）**：64 ms 极速动画 + OK/淡出瞬切、12 ms 按键与 8 向摇杆扫描（sub-MCU 24 ms 二分频保护）、200/60 ms 连发、RTOS 优先级与 EVF/触控延迟收紧（默认双 VSYNC 零撕裂日常版，可独立构建或自由组合）。
>
> All nine buildable modules coexist cleanly on a single Slot 2 RAM-only SD card across both GFX100 II v2.50 and v2.51 — zero NOR Flash / NVRAM writes. [更新日志](./CHANGELOG.md)

---

## 一览：原厂对比与核心突破

| 能力 | 原厂 GFX100 II | `open-gfx100ii` v0.4.0 | 关键技术要点 |
| :--- | :--- | :--- | :--- |
| **真 4:3 Open Gate** (`og-24p`) | 无（仅 35mm 4.8K 3:2 裁切） | **真 4:3 `3840×2880`（`23.98 / 24 / 25 / 29.97P`）**<br>满幅 `1.00×` 中画幅（`43.3×32.5 mm ≈ 1,407 mm²`，全画幅 3:2 的 `1.63×`） | 双 HTS 四档均 `0.000 ppm` 音画锁相、DC-DC PWM / IBIS `FreqMode` 锁相（零暗部横纹）、DPC / ISP / OB 黑电平 / GF 镜头全幅校正、动态 `fps_tier` 防抖同步、全 PDAF、半按/`AF-ON` 零视角跳变、ProRes & H.265 + F-Log2、原厂 Q 菜单与机内原生回放（v2.50 实机通过） |
| **真 8K 超采 4K** (`oversampled-4k`) | 4K 30P 跳行读出，锐度与摩尔纹受限 | **真 8K `1×1` 硬件超采 4K（`23.98–29.97P`）**<br>APS-H 画幅（`28.9×16.2 mm ≈ 469 mm²`，GFX `1.52×` / 等效 35mm `1.25×`） | 原厂 `SPI 12`（`7680×4320` 全像素）→ XP5 硬件 **RZL2** 精确 `2.000×` 整数超采 → `3840×2160`（H.265 4:2:2 10-bit & ProRes） |
| **180° 快门跟随** (`shutter-180`) | 切帧率快门不联动 | **全自动 180° 跟随 + 拨盘自由微调 + 机内开关** | 覆盖 `23.98/24/25/29.97/50/59.94P`；修复 `1/60` 粗步进吸回；易失内存状态字跨菜单不回退，零 NVRAM 写入 |
| **30 帧全示波器提速** (`fast-waveform`) | 四类示波器均固定 `200 ms`（约 5 帧） | **最高 30 帧（`30 ms`，原厂 6 倍）** | 在 `0x034DC9B0` 汇合点统一限幅 Waveform / 白色 Parade / RGB Parade / Vectorscope；保留 OFF 旁路、4 布局、硬件参数、忙保护与 32 字节防错版指纹 |
| **Open Gate HDMI 4:3 居中监看** (`hdmi-4x3`) | 普通 16:9 HDMI 监看 Open Gate 会横向拉伸 | **16:9 信号内 4:3 等比例居中 + 等宽黑边** | FHD 输出 `1440×1080`（±240 px 黑边），UHD 输出 `2880×2160`（±480 px 黑边）；不改编码流、LCD/EVF 或 HDMI RAW |
| **机内 12-bit 无压缩 Bayer RAW 内录** (`raw-a`) | 无机内无压缩 RAW（需外接 Atomos 录机） | **Slot 1 CFexpress Type B 持续无压缩 12-bit RAW12 内录 + 同期 `.MOV` 音频 + 机内开关** | Open Gate `3840×2880`（`423 MB/s`，60 秒 `25.38 GB` 实机零丢帧，活跃写速 `602 MB/s`）+ 4K（`321–402 MB/s`，62 秒实机零丢帧）；防覆盖续编 `G50000..G59999`；内置零依赖 Rust `fraw-tool` 直出 SOF3 无损 CinemaDNG（体积减半）+ 24-bit/48 kHz BWF WAV |
| **Plan B 原生机内菜单** (`native-menu`) | 无法机内切换增强开关，OG 需借用 35mm 槽位 | **独立 `GF → 4:3 OPEN GATE` + 三大纯内存开关** | 完整保留原厂 `35mm 4.8K 3:2`；新增 `INTERNAL RAW (RAW-A)`、`180 DEG SHUTTER`、`F-LOG2 SHARPNESS`（`OFF / ETERNA / HALF / ZERO`）；自定义 FFVG 菜单/Q 菜单/HUD/双卡位/肩屏图标；零 NVRAM 写入，免疫语言包重载（v2.50 实机通过） |
| **GFX100RF 静态数码裁切** (`rf-crop`) | GFX100 II 无数码裁切档位 | **`拍摄设置` 第 18 项 `数码裁切`（`关闭 / 1.3x / 1.8x / 2.3x`）** | 7 原生画幅动态单行精确 `宽x高 (xx.xMP)` 底栏；LCD/EVF 实时 58% 暗遮罩 + 裁切框；静态 L JPEG / RAW+JPEG 零插值中心裁切；纯 RAM 冷启动默认关闭，非支持模式自动变灰并清遮罩（v2.50 实机通过） |
| **全局 UI 响应提速** (`ui-turbo`) | 动画 `140–760 ms`、按键 `25 ms`、连发 `1000/250 ms`、`UILIB` 优先级 `9` | **64 ms 极速滑入 + OK 瞬切 + 12 ms 按键/摇杆 + 200/60 ms 连发 + RTOS/EVF/触控全栈收紧** | 独立占用 `[0x00EF8000, 0x00F00000)` (~21 KiB)；sub-MCU 24 ms 二分频防总线过载；保留 `deb=2` 防双击；默认双 VSYNC 零撕裂日常版（可选 `instant` 瞬切与实验 `60fps` 单 VSYNC）；跨版本原子校验回滚（v2.50 实机通过） |

---

## 核心架构详解

### 1. Plan B 原生机内菜单（`native-menu`）与 `[0x00DB1000, 0x00F00000)` 空洞
- 使用经逐字节零校验的 Section 1 后 `1.31 MiB` RWX 内存空洞 `[0x00DB1000, 0x00F00000)`（严格低于运行期语言包重载区间 `[0x00F00000, 0x00F60000)`），在 `ffboot.bin` 保持严格 2 文件结构与 `31,416,320 B` 恒定体积下注入状态区、UTF-16LE 消息池、克隆扩展后的 `MenuNode` / `MenuChild` / `MenuVisual` 表、FFVG 矢量图标、影子表与纯整数 AArch64 钩子代码。
- 通过影子表与零破坏分支桩把 `og-24p` 的 Section-4/5 `.rodata` 修改转为动态条件路由：仅在选中 `GF → 4:3 OPEN GATE` 时激活 Open Gate，未激活时原厂 `35mm 4.8K 3:2` 与全部其余模式 100% 保持原厂路径。
- `F-LOG2 SHARPNESS` 开关直接从本地官方 GFX ETERNA 55 v1.20 固件动态提取 16 档 ISO 基础锐度曲线（`[5..0]`），支持机内热切换 `OFF`（原厂 `[11..0]`）、`ETERNA`（`[5..0]`）、`HALF`（`stock >> 1`）与 `ZERO`（`0`）。

### 2. GFX100RF 静态数码裁切（`rf-crop`）
- 复用 Plan B 原生菜单空洞，在 `SHOOTING SETTING (0x01983930)` 末尾扩展第 18 项 `数码裁切 (DIGITAL CROP)`，原子级校验 8 处 Section 5 静态拍照管线钩子与 4 处 Section 6 LiveView 遮罩钩子；仅当 Sec5 + Sec6 全部钩子通过原厂字节指纹校验后才将第 18 项发布可见，跨版本或单字篡改时 0 字节写入并自动隐藏。
- 动态语言分发（`0x029701B8`）：简体中文走 `FONT_GB.FDL`、繁体中文走 `FONT_BIG5.FDL`、其余 33 种语言走纯 ASCII 英文，构建期直接对照官方 `.DAT` 字库做 100% 字形审计，同时硬性约束单行底部栏（`0x0652CDE0` `640×36 px` / `0x0652D050` `620×24 px`，`MAX_FOOTER_LINES = 1`）杜绝底栏截断。
- 实拍管线采用 4 槽环形拍摄上下文锁存（`H1a` → `H3c` YC 中心裁切 → `H4` 写入 EXIF/记录尺寸），确保连续拍摄、高速连拍及模式切换间零串帧；在 `RAW+JPEG` 下仅裁剪 JPEG 管线而完整保留全像素 `.RAF`。

### 3. 全局 UI 响应提速（`ui-turbo`）
- 严格采用纯整数、零浮点、无重定位的 AArch64 汇编构建（支持 macOS / Linux / Windows Clang），独立驻留于 `[0x00EF8000, 0x00F00000)`（~21 KiB），在 Section 5 / Section 6 加载调用的紧随指令（`call + 4`）挂载原子校验安装器，与视频链路和 Plan B 的 `bl` 跳板严格正交、**0 字节地址冲突**。
- **按键与摇杆分频架构**：将 Slot 0 扫描周期从 `25 ms` 缩至 `12 ms`（因为 `12 % 10 != 0`，精确保持原厂硬件定时器 `hw_timer_start` 路径），保留 `deb = 2` 防机械抖动，让机身主 8 向拨杆与 ADC 按键每拍（`12 ms`）均获新样本；同时在 `0x014FFBD0` / `0x01500074` 对 sub-MCU 通信执行相位二分频（`24 ms`）并等比校准长按/超时计数器与预览长延迟描述符，保证总线零过载且非菜单计时不漂移。
- **调度与显示策略**：将 `TSK_UILIB` (TID 95) 由优先级 9 提至 7、`TSK_VGLI` (TID 144) 由 7 提至 6（均严格保持 Core 0 亲和性且低于硬件采集任务），并将 `VGLI` 空闲轮询 `dly_tsk(3)` 收紧至 `dly_tsk(1)`；默认保持原厂双 VSYNC 零撕裂策略，同时保留可选 `--ui-turbo-60fps` 单 VSYNC 开关用于实机对比研究。

### 4. 视频与 RAW-A v1.0 核心基线
- **Open Gate 4:3 四帧率**（`23.98 / 24.00 / 25.00 / 29.97P`）：72 MHz 双 HTS 时序四档均 `0.000 ppm` 音画锁相；`TROW_AUX0/1/2` 对齐原厂 `HTS = 494/496` 4K 行锁定 DC-DC PWM 与 IBIS 载波消除暗部横纹；全幅 DPC / ISP / OB 黑电平 / GF 镜头几何校正；动态 `fps_tier` 同步 IBIS/TG/MOVDC。
- **8K 超采 4K / 180° 快门 / 30 帧全示波器 / HDMI 4:3 / RAW-A v1.0**：完整继承 v0.3.4 实机验证基线；RAW-A v1.0 经零 `.rodata` 优化压至 `3,560 B`（六合一 LZSS `3,104 / 3,112 B`，`0 B` RX 溢出），搭配零依赖 Rust `fraw-tool`（SOF3 无损压缩、防覆盖恢复、受损尾抢救、四语言桌面批量转码 GUI）。

---

## 工程验证与洁净室保障

- **真机验证（GFX100 II `v2.50`）**：四帧率 Open Gate（`23.98–29.97P`）、8K 超采 4K、180° 快门跟随、30 帧白色波形、RAW-A v1.0 连续 60 秒 0 丢帧内录、Plan B 原生菜单、GFX100RF 静态数码裁切（`1.3x / 1.8x / 2.3x` + 单行动态分辨率底栏）及全局 UI Turbo（独立版与九合一融合版）均已完成实机测试。
- **离线全量门禁（`v2.50` & `v2.51` 双版本）**：全套 Python 单元测试、双版本 Unicorn ARM64 启动链与运行时仿真（含真机打包 `ffboot.bin` 回读回放、跨版本静默回退、只读 EEPROM 镜像守卫与零 NVRAM 陷阱）、`fraw-tool` Rust 测试与 `scripts/release_audit.py`（0 findings）全面通过。
- **100% 洁净室开源**：仓库零原厂二进制与预生成补丁，许可证与上游归属边界完整记录于 [`UPSTREAM.md`](./UPSTREAM.md)。
