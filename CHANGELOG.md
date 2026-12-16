# 更新日志 · Changelog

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
