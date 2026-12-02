# 0.1.3 验证

## 两个前身的接口

| 来源 | 已对照的操作 | 复现范围 |
|---|---|---|
| Mumble Rhyme 0.3.2 | 词典发音、查韵、参数化排名、候选生成、真实 token 路径、模型状态与固定修订下载配置 | 真实 4B NF4 推理带原始生成分数。其他三个模型和量化组合检查了配置或缓存的解析行为。 |
| Freestyle Prosody Extractor 0.1.1 | 配置、WAV 分析、原生数据导出 | CLI、MCP 和原生命令的原生字段对照覆盖了乐句边界、候选拍格和状态。 |
| Flow Score | 录音分析、生成 Flow 和旋律、基于上一轮 Score 改动、渲染干声 | 在两种入口用同一份公开真人短录音运行同一请求，结果一致。试听的人工听感待确认。 |

固定模型修订通过空缓存取回了公开的 Hugging Face 配置文件（3,161 字节）。权重的完整冷下载待验证。

## 性能

用完整 [vocadito 17 号录音](https://zenodo.org/records/5578807) 对照 0.1.2 源码基线 `f3af2e7c9d4ca68116652284a90fc087db24a025` 与 0.1.3。输入含 103 个观测候选和 4,725 帧音高。两版 MCP stdio 各预热一次，再交错各测七次。seed-flow 含旋律的往返中位数从 98.67 ms 降到 87.30 ms，耗时减少 11.5%。CLI 与每次 MCP 的完整返回一致，包括 Flow、旋律与映射。[原始计时和结果哈希](timing.json)

仓库附带本地 [验证脚本](../scripts/verify_release.py)。使用录音、伴奏与空的输出目录运行 smoke。benchmark 接受两版 wheel 的路径、完整录音和空的输出目录。参数和用法见以下命令。

    python scripts/verify_release.py smoke --help
    python scripts/verify_release.py benchmark --help

## SoulX-Singer integration (2026-12-02)

Flow Score 0.1.4 and the packaged DSH preset 0.1.3 were exercised on Windows with the pinned SoulX-Singer code and checkpoint, CUDA PyTorch 2.8.0 and an RTX 5080. The fixture is the original three-note, 3/4 example in `examples/singing-render.json`.

- Packaged CLI and MCP stdio accepted the same score, reference and render settings. With the same synthetic 48 kHz beat, both wrote identical mono PCM24 WAV hashes, 72,000 frames, sample zero aligned to the beat.
- A fresh isolated DSH 0.2.2-rc.1 session selected the installed preset, compiled a short melody into a saved singing score, rendered it through the real `flow_score` tool, and mapped the resulting 1.5-second WAV to the expected FL Playlist tick. The tool refused read-only, outside-workspace and duplicate-output writes.
- The automated suite also checks compilation against irrelevant changes to Flow timing and rejects ambiguous lyric links and curved pitches. Dry-WAV pitch estimates are signal measurements. Listening review is independent.

[Install the renderer and see request formats](soulx-singer.md)
