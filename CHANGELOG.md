# 更新日志 · Changelog

## 2026-12-16 · R3 四合一 · Unreleased

- R3 是 v2.50 和 v2.51 唯一的组合包。原来使用 `--target r2` 的命令请去掉这个参数。四个独立目标保留，`all` 生成五份清单，制卡时选用 R3。
- 180° 快门跟随后，手动调速卡在 1/60 的问题已修复。两个机身固件版本均已通过实机测试。
- R3 is now the only bundle. Remove `--target r2` from older commands. The four standalone modules remain available. The 1/60 manual shutter fix passed camera tests on v2.50 and v2.51.

## v0.2.1 · 2026-12-16 · ETERNA 55 v1.20

构建 Open Gate、R2 或 R3 时，现在可以直接使用[富士官网](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/)提供的 **GFX ETERNA 55 v1.20**，无需再找 v1.10。感谢 @CarpYang 在 [#1](https://github.com/Riho-He/open-gfx100ii/issues/1) 中反馈。

- **原有命令继续有效。** 把 `GXUP0009.DAT` 放入 `firmware/`，构建器会自动识别 v1.10 或 v1.20。两版共存时优先选 v1.20，也可用 `--eterna-dat <路径>` 指定文件。
- **机身版本仍选 2.50 或 2.51。** ETERNA 固件只供电脑读取参数，切勿刷入 GFX100 II。已有启动卡无需因 ETERNA 版本变化重新制作。
- **验证结果。** 对同一机身版本，两版 ETERNA 生成的六份补丁清单和 R3 的两个启动文件均逐字节一致。构建器校验整包、解压数据和九处 Open Gate 参数，并在回执中记录 ETERNA 版本和 SHA-256。

自 v0.2.0 标签以来，Open Gate 24P、R2、R3 也已支持 GFX100 II v2.51 构建。**v2.51 已通过 Unicorn ARM64 回放和启动文件 CRC32 校验，仍待实机验证。**

### English

Open Gate, R2 and R3 now accept the [official GFX ETERNA 55 v1.20 download](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx-eterna-55/). The same commands still work with v1.10. Place `GXUP0009.DAT` in `firmware/`. The builder prefers v1.20 when both files are present. Use `--eterna-dat <path>` to choose one.

Keep `--fw-version` set to your GFX100 II firmware (2.50 or 2.51). Never install the ETERNA updater on the GFX100 II. For each camera version, both ETERNA inputs produced byte-identical manifests and R3 boot files. Existing cards need no rebuild for this change.

This release also includes Open Gate 24P, R2 and R3 builds for GFX100 II v2.51. **ARM64 emulation and boot file CRC32 checks passed. Camera testing is still pending for v2.51.**
