# fraw-tool · RAW 降噪 / RAW noise reduction

**实验性功能，默认关闭。** 感谢 [markerchun](https://github.com/Riho-He/open-gfx100ii/issues/3#issuecomment-7904801707) 提供 GPL-3.0 降噪算法及多语言翻译，也感谢 [Yuqian-Shi](https://github.com/Riho-He/open-gfx100ii/pull/4) 修复恢复时覆盖文件的问题。

在本目录重新编译后启动。GUI 支持中文、English、한국어、日本語。浏览器记住语言，同一标签页刷新时保留降噪档。预览显示源帧，降噪在导出时生效。

**Experimental and off by default.** Thanks to [markerchun](https://github.com/Riho-He/open-gfx100ii/issues/3#issuecomment-7904801707) for the algorithm and translations and [Yuqian-Shi](https://github.com/Riho-He/open-gfx100ii/pull/4) for safer recovery.

From this directory, build the current binary and launch the local desktop GUI. The browser remembers your language. Reloading the same tab keeps the NR selection. Preview shows the source frame.

```sh
cargo build --release --locked
python3 -B gui.py --open
```

## 先试导 24 帧 / Try 24 frames

```sh
./target/release/fraw-tool direct-export G50000.FRW --nr standard --compression sof3 --max-frames 24 -o ./G50000_NR_standard
```

| Mode | 时域窗口 / Temporal window | 建议 / Use |
| --- | --- | --- |
| `off` | 1 | 默认。保留原有转换流程。Default, original conversion path. |
| `standard` | ≤ 7 | 先试这一档。Start here for static shadows. |
| `strong` | ≤ 9 | 弱纹理损失较多。Compare fine detail before choosing this mode. |

- 仅支持 RA5F 的 `direct-export`。FRAW v1 或混合批次关闭降噪。旧转换器仍可常规导出，需重新编译才能开启降噪。GUI 每次新建目录，命令行拒绝覆盖同名 DNG、WAV 或恢复文件。中途取消可能留下未完成的文件，重试请用新目录。
- 在 Bayer 平面上做运动检测和多帧融合，跳号或坏帧处停止。运动区域仍有空间滤波。输出是经过处理的 Bayer 数据。保留原始 FRW。测不出噪声时用 ISO 800 参考值。暗部效果依素材而异，静态降噪不能代表传感器动态范围提高。
- 开启降噪时，每个导出进程按约 3 GiB 的图像缓冲预算限制并发，实际内存还包含音频、索引等。限制输出范围只限制写出的帧，降噪可能读取前后帧和全片抽样。需要更多转换时间，文件大小也会变化。
- 降噪后，SOF3 保存 12 或 14 位编码值，RAW12 保存 12 位编码值，两者都需要软件正确读取 DNG 的 `LinearizationTable`。RAW16 使用线性值。长片导出前，请先在剪辑软件中试导一小段。
- 多帧融合后，转码器对各 Bayer 平面做重叠 4×4 离散余弦变换（DCT）。四个平面共同判断哪些细节要保留，颜色值分别处理。画面运动可能导致噪声估计偏高，因此会参考当前帧限制平滑强度。
- 建议从标准档开始。极弱的运动细节在两档下都可能变淡。已用合成片段和一组公开手机 RAW 连拍做离线测试。GFX 实拍、不同 ISO 和剪辑软件兼容性仍待验证。

## Export behavior

- NR requires RA5F clips and a current `direct-export` binary. FRAW v1, mixed batches and older converters can still export with NR off. The GUI reserves a new folder for every run. The CLI refuses existing DNG, WAV and recovery targets. Use a fresh folder after cancellation, since partial files may remain.
- The temporal filter skips motion and stops at gaps or bad records. Spatial filtering also applies in moving areas. Keep the original FRW. NR changes Bayer samples and may soften detail. Noise measurement falls back to an ISO 800 model when data are insufficient. Static noise improvements do not measure sensor dynamic range.
- With NR on, SOF3 stores 12- or 14-bit codes and RAW12 stores 12-bit codes. Both use a DNG `LinearizationTable`. RAW16 is linear. Black and white after linearization are 4096 and 65520. Lossless JPEG preserves encoded codes. Verify editor support before a long export.
- `--threads` is an upper bound. The converter budgets roughly 3 GiB for image buffers per NR process, excluding audio and other overhead. Frame ranges limit output only. Temporal neighbors and noise samples may come from elsewhere in the clip.
- After temporal fusion, the converter applies overlapping 4×4 discrete cosine transforms (DCT) to each Bayer plane. It estimates detail across all four planes while keeping color values separate. A check on the current frame limits smoothing when motion inflates the noise estimate.
- Try Standard first. Both modes can weaken very faint moving details. Offline tests used synthetic clips and a public phone RAW burst. GFX footage, different ISO settings and editor compatibility still need testing.

## Tests

```sh
cargo test --locked
cargo test --release --locked
python3 -B -m unittest discover -s tests
```
