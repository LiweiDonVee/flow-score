# Gen 3 局部改词

以下 JSON 是 `gen3-propose` 的提案选项。先在指定父稿中找到要修改的词。用 `word_ids` 按原顺序列出同一行中连续的词，或用 `line_id` 配合零基、右端不含的 `start_word`、`end_word`。只传 `line_id` 选中这一行的全部词。选区两侧的空格、标点及其他词会保留，并作为同一行的左右文。

例如原句为 `Stay, deep blue sky!`，可把 `deep blue` 换成其他两音节词组。

```json
{
  "word_ids": ["v:w2", "v:w3"],
  "texts": ["water", "dark red"],
  "rebind_equal_syllables": true
}
```

默认 `source` 为 `supplied`，接收 1 至 32 项 `texts`。未指定评分条件时保留输入顺序及重复项。默认不重绑。开启 `rebind_equal_syllables` 后，只有原音节可用、替换读音唯一且两侧总音节数相同，才按音节顺序迁移选区中的每个对齐实例。同一音节出现多次时，各实例仍关联同一个新音节。无法重绑时查看 `proposal.rebind` 和修订冲突，必要时在显式修订里指定读音和对齐。提案排名不决定修订能否通过约束。

## 词典与模型

下面只用 CMUdict 查韵，把句中的 `blue` 作为替换范围。保留词典的同音项和原始权重。

```json
{
  "line_id": "v",
  "start_word": 2,
  "end_word": 3,
  "source": "dictionary",
  "target": "night",
  "limit": 5,
  "dictionary_options": {"mode": "phonetic", "collapse_homophones": false}
}
```

- 只有词典查询和 `rhyme_strength` 需要 `target`。无目标时可独立给出 `target_syllables`。词典默认使用原生排序，显式指定音节偏好、韵权重或模型评分后再对返回的词打分，重排最多 32 项。与旧版写词入口一致，重排中的 `rhyme_strength` 默认为零。
- 自备候选省略 `use_model_for_ranking` 时遵循[本机英文说唱配置](e2b-scoring.md)。启用后默认由 `gemma4-e2b-rap` 评分，未配置时沿用原来的免推理行为。设为 `false` 并省略后端可关闭推理。指定 `scoring_backend: "mumble-rhyme"` 可切回原模型。要选择[已配置的 Basalt 后端](basalt-scoring.md)，请明确开启 `use_model_for_ranking`。独立评分器不与生成选项或 Qwen 的 `model`、`quantization` 混用。
- `source: "qwen"` 显式请求 Mumble Rhyme 生成和原生打分，最多 12 项。可传 `intent`、`model`、`quantization`。无押韵目标时，Mumble 的生成和打分使用当前 Python 环境里的本地模型。
- 复用外部分数时，按 `texts` 原顺序传 `model_scores`，不要开启推理。可将上次返回的 `proposal.model_input_sha256` 一并传入，左右文、意图或有序候选列表发生变化即拒绝复用。没有传入旧指纹时，调用方负责确认分数来源。

## 读懂候选回执

`proposal.selection` 记录原文和区间，`context` 记录左右文和意图。每个候选有独立的 `input_sha256`，涵盖选区、评分输入、配置、候选序号和文本。`input_index` 从零开始，指向重排前的候选列表。带韵脚的 Qwen 生成接口只提供已排名的列表，此时索引指向上游返回顺序。

`scores` 保留原始评分，`missing` 列出没有实证的字段。Mumble 的 `lm_mean_logprob` 覆盖候选与右文。E2B 在 `scores.e2b`、Basalt 在 `scores.basalt` 中额外给出 `candidate`、`right`、`joint` 和逐 token 边界。外部分数的范围为 `caller_defined`。有 `rank_weight` 时，它只表示本批候选之间的相对权重。未知读音可能带有上游回退权重，此时 `missing` 仍会列出 `rhyme`。
