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

每次编译显式选择 `score` 或 `performance`。前者以写入的音符时值为准，后者以 Flow 窗口为准，并在窗口内按比例布置连结的音符。两种计划都保留请求和投影信息。共振峰是默认试听后端，回执记录音高和实际 PCM 活动。试听面向短段落和单声部的英文发音。连到同一音节的多音符须连续，时钟采用常速。

## 用 SoulX-Singer 唱同一份乐谱

使用 [本机 SoulX 运行时](soulx-singer.md)。编译一份 `mode: "score"` 的计划后，将原 `plan`、`plan_sha256` 和干声 `output_path` 送给 `gen2-render`，显式指定 `backend: "soulx-singer"`。可通过可选的 `soulx` 对象选择参考音色和推理参数。默认采用此前本机验证的 `en_target`、`continuous`、32 步、CFG 3 和 seed 2407。

SoulX 使用已对齐歌词、MIDI 音高和音符边界。编译的采样边界直接映射到 20 ms 模型帧。Gen 2 检查音符内的每帧音高条件，在上游留下 PAD 时用同音符已映射的元音填补，并记录补齐帧数。干声维持计划的采样零点、采样率和长度，可按同一份计划交接 FL。模型生成自己的音素时长、气息和基频轮廓。实际起音和音高可用等响对照脚本另行测量。

## 用同一条 beat 复现

在已安装 Flow Score 依赖及 `pitch` extra 的虚拟环境内，从仓库根目录运行。以真实单声道哼唱 WAV 替换示例输入，验收脚本需要三个在验收片段内互不重叠的声学候选。

```powershell
python -B scripts/verify_gen2.py --hum D:/fixtures/humming.wav --output D:/BuildScratch/FlowScore/gen2-demo/creative --scratch D:/BuildScratch/FlowScore/gen2-demo/tmp
python -B scripts/verify_gen2_fl.py --beat D:/BuildScratch/FlowScore/gen2-demo/creative/beat.wav --take humming=D:/BuildScratch/FlowScore/gen2-demo/creative/humming/combined.wav --take design=D:/BuildScratch/FlowScore/gen2-demo/creative/design/combined.wav --output-dir D:/BuildScratch/FlowScore/gen2-demo/fl --bpm 96 --meter 2/4 --zero-tick 96 --downbeat-offset-seconds 0.625
```

第一个脚本保存两路稿件、差异、试听和 CLI/MCP 比对回执。第二个脚本要求本机有 flstudio-cli 和 FL Studio，另存两个 FLP，重新读取 Playlist，并用原生 FL 引擎导出和比较两个音源的起点。它将伴奏和干声放在各自轨道，保留各自的文件采样零点和参考下拍。

使用 `scripts/verify_gen2_soulx_ab.py` 对比两种歌声时，保留上一段的 `creative` 目录，用每路 `combined-score.plan.json` 编译结果各渲染一份 SoulX 干声。把它和渲染回执分别保存为 `humming/soulx.wav`、`humming/soulx.render.json` 和 `design` 下的对应文件，然后运行脚本。它使用已有的 `combined-score.wav` 作为 A 版，共用同一伴奏，仅调整每版人声的固定增益，并重新测量混合 WAV。

```powershell
python -B scripts/verify_gen2_soulx_ab.py --creative D:/BuildScratch/FlowScore/gen2-demo/creative --renders D:/BuildScratch/FlowScore/gen2-demo/soulx --output-dir D:/BuildScratch/FlowScore/gen2-demo/ab
```

比较两次 SoulX 演唱时，用 `--baseline-renders` 指向旧人声目录，用 `--renders` 指向候选。脚本核对两次的计划、伴奏、采样时钟、参考录音和模型配置。可用 `--route` 只试听一份续稿，`--target-lufs` 设置试听目标，两路都受可用真峰值余量限制。

逐音回执同时保留宽带活动、稳定有声段和连续三帧接近目标音高的时间。目标音高的判断含 75 与 50 音分两档容差，并检查前一音高的延续。遇到跨音符的连续有声段或分析窗口仍有活动时，边界可以是未决。它们用于定位问题，精听和人工音素标注用于确认词的真实起止。
