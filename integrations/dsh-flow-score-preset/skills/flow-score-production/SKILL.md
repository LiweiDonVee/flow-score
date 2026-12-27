---
name: flow-score-production
description: Write lyrics and Flow, analyze local vocal WAV, or hand off a timed Score, dry vocal and stems to protected FL Studio arrangement and mixing.
---

# Flow Score 歌曲制作

可以从歌词、旋律、Flow、WAV、beat/stems 或已有 FLP 开始。只运行当前需要的环节。

- 用 workspace_files status 确认权限和任务根。工作区内的原文件可读，也可用 import 放入 inputs。候选 Score、干声、FLP 和渲染输出使用新的文件名。清理、恢复和本地导出以工具回执为准。
- `flow_score` 的 `schema` 用 `request.command` 查询单个命令。新作默认使用 Gen 3。例 `{"operation":"gen3-new","request":{"project_path":"song.flow.sqlite","id":"song","lyrics":[{"id":"line","text":"原句"}]}}`。可独立提供 Flow、旋律或 `beat_path`。用 `gen3-import` 的 `source_path` 从旧稿、Gen 2 或 Gen 3 JSON 另建新工程。写入需要 workspace-write。用工具回执的 `ok` 和 `result.revision_sha256` 确认成功。
- 同一任务中保留 `request.project_path`。用 `gen3-history` 找回修订哈希，其余续作命令用 `request.revision_sha256` 选定版本。用 `gen3-inspect` 按 `occurrence_ids` 查看歌词落点、发音和音符。用 `gen3-revise` 提供 `mode`、`alternatives` 和 `policy`，或按需用 `gen3-propose`。只有用户能放宽硬规则。用 `gen3-assess` 核对、`gen3-compare` 搭配 `baseline_sha256` 对比。选择 `status: eligible` 的 `result.candidates[].revision_sha256` 继续编辑，保留原版。用 `gen3-export` 向新的 `output_path` 导出 JSON。
- 录音用 `gen3-analyze` 给出 `audio_path`、新 `analysis_path` 和 `take_id`，核对候选及录音零点。用 `gen3-adopt` 的 `analysis_path`、`analysis_sha256` 和 `event_ids` 选择要采纳的事件。观测附件和原录音留在本机。
- `gen3-compile` 检查计划。试听时用 `gen3-render` 指定 `mode`、`backend`、新的 WAV `output_path`，在外层用 `save_as` 保存 JSON 回执。对同一修订使用 `gen3-handoff`，把回执路径传入 `request.receipt_path`，按实际 FL 工程给出 `ppq` 和 `zero_tick`。先核对速度、拍号、参考下拍与 sample 0。

## 英文说唱候选
- 需要排序时，先准备候选。`scoring_backend` 省略或为 `auto` 时遵循本机配置。启用英文说唱默认评分后，`gemma4-e2b-rap` 使用本机 Gemma 4 E2B 英文说唱 LoRA，只评分，不生成歌词。独立比较用 `{"operation":"rank-candidates","request":{"left":"I catch the ","right":" before dawn","target":"night","candidates":["flight","light","door"]}}`。保留两侧空格和标点。
- 在已选 Gen 3 版本中改词，用 `gen3-propose`。例如原句为 `I catch the train before dawn`，在 `request.options` 给出 `{"line_id":"line","start_word":3,"end_word":4,"source":"supplied","texts":["flight","light","door"],"target":"night","rhyme_strength":1.2,"target_syllables":1}`。按实际稿件选区，也可用连续的 `word_ids`，需要时用 `rebind_equal_syllables:true`。分别检查排名、绑定和硬约束，再选可用候选。
- 旧稿 `write` 的自备候选用 `source:"provided"`，在 `request` 内设 `scoring_backend` 和 `use_model_for_ranking`。启用本机默认评分后，旧稿和 Gen 3 的自备候选省略开关即可评分。词典、搜索和生成的默认行为不变。
- 要旧模型，独立排序设 `request.scoring_backend:"mumble-rhyme"`，改词设 `request.options.scoring_backend:"mumble-rhyme"`。只用规则时省略后端和外部分数，独立排序设 `request.use_model:false`，Gen 3 设 `request.options.use_model_for_ranking:false`，旧稿设 `request.use_model_for_ranking:false`，改词使用自备文本。仅明确要求生成时用 `source:"qwen"`。
- 模型不可用时说明工具返回的原因和可选处理方式。不要自行下载、换模型或把规则结果说成模型评分。

## 旧稿兼容与制作

- 既有稿件可直接接续。用 `gen2-new` 从独立的歌词、Flow 或音符起稿。录音可用 `gen2-analyze` 存为观测附件，再用 `gen2-adopt` 采纳明确选中的声学候选，保留原始观测。局部编辑与多个候选用 `gen2-revise`。用新的 `save_as` 保存响应，下一轮通过 `score_file` 和从零开始的 `candidate` 选中所需修订。硬规则只有用户能放宽。
- 调用 gen2-new 时给 request.id 一个唯一字符串。每条已有歌词放进 request.lyrics 数组，含 id 和 text。实际调用示例为 `{"operation":"gen2-new","request":{"id":"draft-1","lyrics":[{"id":"line-1","text":"原句"}]},"save_as":"draft-1.json"}`。save_as 是外层字段。以工具的 ok 和文档内容确认创建成功。返回 invalid_data 时按 details 修正参数。
- 用 `gen2-plan` 编译 `score` 或 `performance` 计划，再以所存计划为 `score_file` 调用 `gen2-render`。设新的 `request.output_path` 保存 WAV，同时用 `save_as` 保存渲染回执。标准乐谱计划可显式选择 `soulx-singer` 演唱。`gen2-handoff` 读取保存的计划与 `receipt_file`，按实际 FL 工程的 `request.ppq` 和文件零点 `request.zero_tick` 验证对齐。选择哪个环节和候选由当前任务决定。
- 旧 Score 可继续用 `analyze`、`seed-flow`、`seed-melody`、`align`、`check`、`write`、`revise` 和 `compare` 编辑，直接从旧稿生成 WAV 或 FL 交接。用已有 Score 或回执的 `score_file` 接续。
- 将录音、样本和分轨留在本机。带模型的写词选项读取既有本地缓存。首次下载模型由本机维护者通过已安装的 Flow Score CLI 另行完成。
- 用户要求用 Basalt 给已有候选打分时，先用 `capabilities` 核对 `basalt_scoring`，再调用 `rank-candidates`，在 `request.scoring_backend` 中选 `basalt-gemma4-12b`、`basalt-gemma4-26b` 或 `basalt-qwen4-35b-a3b-nvfp4`。查看候选、右文与联合分数。Qwen4 的模板与正文合计最多 248 token，超长时根据回执缩短上下文。押韵和音节权重沿用 Mumble Rhyme。
- 设置实际 BPM、拍号、参考下拍时间和段长。若有 beat，先用 beat_path 关联实际文件。render 的干 WAV 从 Score 的 sample 0 开始，可能含前导静音。它只作示意、比较与工程占位。
- 从标准乐谱起步时，调用 `singing-render`，传 `singing_score` 或 `score_file`。现有 Score 可通过 `singing-plan` 选取有歌词对齐的固定音高旋律，保存返回的唱谱。需要把带滑音的旋律转成标准乐谱时，可在确认后选择 `pitch_projection: "initial-midi"`，并按回执检查受影响的音符。选定 `reference`（`en_target` 或 `en_prompt`）与 `grouping`（`continuous` 或 `phrases`），用新 .wav 文件名和 `save_as` 保存。按 `capabilities` 查看宿主配置，演唱途中只使用本机依赖。按回执分别核对谱面输入和实际波形，请用户确认人声听感。
- 根据目标 FL 工程读回 PPQ、速度和拍号。Gen 3、Gen 2 分别用相应的 handoff 命令。旧 Score 或唱谱用 flow_handoff，score_zero_tick 指文件 sample 0 在工程的目标 tick，reference_downbeat_tick 标出拍格参考点。存在拾音或 pre-roll 时保留其差值。用同一个 sample-zero 锚点安放按该时钟导出的 beat、干声和分轨。检查量化误差、已有速度变化/拍号标记和拉伸设置。不同段拥有不同网格时，分段对照实际 FL 时间映射。
- 现有工程先 inspect、playlist list、project validate。用 flstudio-cli-agent 的保存工程配方。新工程可用 project build 写独立节奏、低频、和声或旋律 Pattern，按段落放入 Playlist，通过 Mixer 路由和处理。更换示意人声时保留原干声和前版 FLP。真人替换使用相同起点和明确的剪辑窗口，替换后检查实际 Playlist。
- 混音和母带使用 `project edit` 顶层 `fx_chains` 安装或重排效果，再另存重开。先查看 [效果链请求与原生验收](../flstudio-cli-agent/references/command-recipes.md#混音和母带的效果链)，用真实 `.fst` 路径和已读回的槽号。预混和母带各自输出原生 WAV，测整曲 LUFS 与真峰值。
- 用 native render、audio preview 的 Mixer 轨选择和 audio loudness 验证主混音与分轨。导出同起点和同段长时填写 start_seconds、end_seconds。依据反馈只改必要位置，另存再渲染并读回差异。证据包括工程、样本引用、时间轴、轨道路由、处理设置、响度和峰值。听感由能试听的人确认。
