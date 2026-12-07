# Gen 2 歌曲修订与试听

CLI 使用 `gen2-*` 命令。MCP 使用相应的 `flow_score_gen2_*` 工具，入参放在 `request` 字段中。用 `schema` 查看版本 2 的 `song_revision` 和 `render_plan`，或传入 `{"command":"gen2-revise"}` 获取具体请求结构。

| 需要做什么 | 操作 |
| --- | --- |
| 从任意独立的词、Flow 或音符起稿 | `gen2-new` |
| 保存本地 WAV 的观测附件，再选声学候选成为目标 | `gen2-analyze`、`gen2-adopt` |
| 修订选区、补对齐、改时间线或产生多个候选 | `gen2-revise` |
| 将一份修订编成标准乐谱或表演计划 | `gen2-plan` |
| 输出与伴奏同采样零点的干声，读回 WAV 和散列 | `gen2-render` |
| 校验新版干声、计算预期 DAW 位置 | `gen2-handoff` |

词的字符区间为 Unicode 半开区间，同一次修订里的所有区间相对于父稿。保留词保有原来的音节 ID。改掉有对齐的音节时，可用 `replace_text.rebind` 指明 `alignment_id`、替换文本中的 `word_index` 和该词的 `syllable_index`，两个索引均从零开始。也可显式更新或移除对齐。候选会报告悬空链接、实际差异和硬保留约束。继续修改时，把所选候选的 `document` 和 `document_sha256` 用作下一轮的 `document` 和 `base_sha256`。

用 `samples` 表达从曲目样本零点算起的事件，或用 `beats` 表达相对下拍的有理数四分音符位置，另可指定有符号的 `offset_samples`。例如 `{"kind":"beats","start_beat":"1/2","length_beats":"2/5","offset_samples":-480}`。需要补入速度或下拍时，`set_clock` 提交完整的 `Timeline`，包括已有拍号和伴奏引用。项目采样率在新的修订中保持固定。录音分析文件记录源采样时钟、声学峰值、原生分析和可选 F0，作品修订引用该文件的散列。

每次编译显式选择 `score` 或 `performance`。前者以写入的音符时值为准，后者以 Flow 窗口为准，并在窗口内按比例布置连结的音符。两种计划都保留请求和投影信息。当前可试听单声道共振峰合成，回执记录音高和实际 PCM 活动。它面向短段落和单声部的英文发音试听。连到同一音节的多音符须连续，时钟采用常速。旧版的 SoulX、DiffSinger 和 DSH 入口使用各自已有的接口。

## 用同一条 beat 复现

在已安装 Flow Score 依赖及 `pitch` extra 的虚拟环境内，从仓库根目录运行。以真实单声道哼唱 WAV 替换示例输入，验收脚本需要三个在验收片段内互不重叠的声学候选。

```powershell
python -B scripts/verify_gen2.py --hum D:/fixtures/humming.wav --output D:/BuildScratch/FlowScore/gen2-demo/creative --scratch D:/BuildScratch/FlowScore/gen2-demo/tmp
python -B scripts/verify_gen2_fl.py --beat D:/BuildScratch/FlowScore/gen2-demo/creative/beat.wav --take humming=D:/BuildScratch/FlowScore/gen2-demo/creative/humming/combined.wav --take design=D:/BuildScratch/FlowScore/gen2-demo/creative/design/combined.wav --output-dir D:/BuildScratch/FlowScore/gen2-demo/fl --bpm 96 --meter 2/4 --zero-tick 96 --downbeat-offset-seconds 0.625
```

第一个脚本保存两路稿件、差异、试听和 CLI/MCP 比对回执。第二个脚本要求本机有 flstudio-cli 和 FL Studio，另存两个 FLP，重新读取 Playlist，并用原生 FL 引擎导出和比较两个音源的起点。它将伴奏和干声放在各自轨道，保留各自的文件采样零点和参考下拍。
