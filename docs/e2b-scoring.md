# 英文说唱候选评分

在安装了本地适配器的环境里，`capabilities` 的 `lyrics_scoring.english_rap_default` 会显示 `gemma4-e2b-rap`。这个后端只给已有词段评分。生成、搜索和字典查韵仍走原来的工具。没有本地配置的安装保留原有默认行为。

## 提供候选

下面的请求可保存为 UTF-8 文件 `choices.json`，运行 `flow-score rank-candidates --input choices.json`。在 MCP 中调用 `flow_score_rank_candidates`，把相同对象放进 `request`。在 DSH 中调用 `flow_score`，把 `operation` 设为 `rank-candidates`。

```json
{
  "left": "I catch the ",
  "right": " before dawn",
  "target": "night",
  "candidates": ["flight", "light", "tomorrow"],
  "strength": 1.2,
  "target_syllables": 1
}
```

在已有 Gen 3 工程中，`gen3-propose` 的 `options` 可以写成下面这样。例中的原行是 “I catch the train before dawn”。选择范围左闭右开，调用方仍需在请求外层提供工程路径和原版本哈希。

```json
{
  "line_id": "line",
  "start_word": 3,
  "end_word": 4,
  "source": "supplied",
  "texts": ["flight", "light", "tomorrow"],
  "target": "night",
  "rhyme_strength": 1.2,
  "target_syllables": 1
}
```

Gen 3 可以省略韵脚与韵权重，只按上下文比较。每个替换取所选行的左右文。候选分数决定排序，工程的硬约束单独决定是否可写入分支。旧 Score 用 `write` 的 `source: "provided"`，把开关放在请求顶层。

| 需要的行为 | 独立排序 | Gen 3 的 options 或旧稿 write |
| --- | --- | --- |
| 本机英文说唱默认值 | 省略 scoring_backend | 自备文本，省略两个开关 |
| 明确选用微调版 | scoring_backend = gemma4-e2b-rap | 同左 |
| 原版模型 | scoring_backend = mumble-rhyme | 同左 |
| 关闭模型 | use_model = false | use_model_for_ranking = false |
| 自备概率 | model_scores | 仅 Gen 3 自备文本支持 model_scores |
| 其他显式评分器 | [Basalt](basalt-scoring.md) | Gen 3 还要设 use_model_for_ranking = true，旧稿 write 不支持 |

关闭模型或自备概率时省略后端。明确选择 Qwen 的 `model` 或 `quantization` 仍走 Mumble Rhyme。Mumble 原生 NF4 要求 CUDA，无韵脚的原生 Qwen 路径还需要当前 Python 环境具有模型依赖。混用互斥配置会被拒绝。

## 本机配置

工具从运行它的 Python 环境根目录读取 `flow-score-scoring.json`。也可以在宿主进程设置 `FLOW_SCORE_SCORING_CONFIG` 指定另一个文件。路径相对配置文件解析。下面是结构示例，替换为自己的本机路径及适配器 SHA-256。不要把解释器路径和模型位置放在歌曲、工具参数或共享预设里。

```json
{
  "english_rap_default": true,
  "python": "model-env/Scripts/python.exe",
  "base": "models/gemma-4-E2B",
  "adapter": "models/rap-adapter",
  "adapter_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "scratch_dir": "scratch",
  "device": "cpu",
  "threads": 6
}
```

- 运行时已验证 PyTorch 2.8、Transformers 5.20.2、Tokenizers 0.23.3 和 PEFT 0.21.3。PEFT 独立安装时，可用可选的 `dependencies` 指向本机受信任的包目录。工作进程使用离线加载。CPU 模式屏蔽 CUDA。手动选择 `cuda` 才检查 BF16 支持与至少 11000 MiB 空闲显存。
- 使用 `google/gemma-4-E2B` 修订 `433813a669639fd7eaa83155828e9000ed357d53` 的原始单文件权重、配置与 tokenizer。该版加载 rank 8 的英文说唱 LoRA，检查分词文件、适配器文件哈希和所有 410 个加载矩阵。能力查询只检查路径。缺文件或不兼容时实际评分会报错，工具不会自行选另一个模型。仓库不含权重或训练正文。
- Gemma 4 E2B 基座的模型卡标注为 Apache-2.0，获取和再分发须遵守[上游条款](https://gemma.ai/resources/apache-2/)。`v0.3.0` Release 另附三份 Flow Score 适配器和 `SHA256SUMS`，不附基座、训练语料或盲测原始题。适配器公开为模型资产，训练材料的权利不随权重授予。详见 [第三方声明](../THIRD_PARTY_NOTICES.md) 和 [发布范围](release-0.3.0-gen3.md)。
- `auto` 用于主要创作英文说唱的宿主。只有各候选含字母且候选与左右文中的字母都属于拉丁字母时才自动选择。该判断无法区分英语和其他拉丁文字语言，也不判断曲风。其他语言、混写或跨风格任务可显式指定后端，或关闭模型。中文意图说明不参与文字类型判断。
- 关闭本机默认值可将 `english_rap_default` 设为 `false`。已有工程不记录解释器、模型路径或服务地址，不需要迁移。

## 如何解读分数

模型用原始歌词加 BOS 计算完整词表的条件对数概率。如提供 `intent`，它作为单独一行放在歌词前。输入规范化为 NFC、直引号和三点省略号。每项最多 256 个正文 token，超限或无法确定替换边界时明确报错。每组 1 至 32 项。

`e2b.input_scores` 对应输入顺序。Gen 3 将每项证据保存在 `proposal.scores.e2b`。其中 `candidate` 只覆盖候选，`right` 覆盖右文，`joint` 汇总两个部分。没有右文时相应平均值为空。逐 token 记录的 `position` 从 BOS 所在位置 0 开始，字符位置是规范化完整文本的左闭右开区间。

只配第一轮 LoRA 时，排序使用 `joint.mean_logp`。需要第二轮时，在同一份宿主配置里同时提供 `preference`（本地 safetensors 文件）和 `preference_sha256`（文件的 SHA-256）。移除所有偏好和续写配置可回到第一轮，各版本的工程输入通用。缺少文件、哈希不符或与说唱 LoRA 不匹配时会报错。不要将这些路径放在创作请求里。

第二轮保留逐词概率。在每个输入的原始平均分上加 `context_adjustment` 得到 `ranking_score`，再加原有韵脚与音节对数权重计算 `adjusted_score`。`lm_mean_logprob` 和 `lm_sum_logprob` 保留模型实际给出的原始数值。`context_components` 拆开显示分值尺度校准、词元证据与上下文偏好三项。它们是排序分数，不能解读为词概率。`preference_scope` 为 `all`，表示无论是否有右文均可评分。Gen 3 把偏好权重的哈希纳入候选来源记录。

偏好分支读取第 18、25、31 层与最后一层的内部状态，学习适合当前语境的候选分数。第一轮说唱 LoRA 和基础语言模型均冻结。初版只使用合成对比题，后续候选还使用真实训练歌曲中词和短语的双向对换。训练目标是给同一组候选排序，硬约束、词典、生成与合成不变。

各份偏好权重需单独验证。合成题上的改进有时伴随真实歌词搭配的退化。复核时应分开查看直接选词、同一对候选在不同语境下能否换选，以及保留和移除后文时能否选回真实歌词中的原词。模型盲评不能替代真实听众的反馈。

不同模型分词不同，跨模型比较应看同一组候选的相对名次与选择变化。单次 CPU 批处理与逐条前向计算受 BF16 舍入影响，极小分差需要人工复核。常驻 MCP 可复用同一评分进程，空闲约一分钟后释放。独立 CLI 和调用 CLI 的 DSH 每次请求结束后释放。


## 第三轮续写

第三轮的公开接口、聚合复核数字和性能测量见[第三轮续写适配](e2b-third-round.md)。下面只说明请求和配置契约。

在第二轮配置上增加一对本机字段 `continuation` 和 `continuation_sha256`，分别指向第三轮权重及其 SHA-256。安装时保留原有的第一轮和第二轮权重。加载时会核对三者的绑定关系。移除这两个续写字段就回到第二轮，已有谱和工程无需迁移。

续写时提供 `left` 歌词，省略 `right` 或传空字符串。例如用 `{"left":"I still keep a spare key under the","candidates":["mat","rain"],"target":"night","strength":0}` 比较两种接法。只有指令、只有候选、前文全为空白或已有任何后文的请求沿用原有评分。用 `use_model: false` 或显式传入 `model_scores` 时不调用本地评分器。

启用后，`capabilities` 声明 `continuation_scope` 为 `left_only`。实际用到时，结果的 `e2b` 部分同时给出这个范围和 `continuation_sha256`，每个候选的 `context_components.continuation` 是额外的调分，已包含在 `context_adjustment` 中。逐词概率仍来自原始输入，押韵和音节权重仍在最后应用。续写模型读取候选结束时的内部状态和停顿概率，可与保留相同候选词元的短前文及无前文对比。它不会生成隐含后文，也不在输出中增加虚构词元。
