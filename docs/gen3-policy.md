# Gen 3 歌曲约束

在请求的 `policy` 中列出这次要保护的部分和想验证的变化。规则 ID 在 `hard` 和 `preferences` 中须全局唯一。省略规则即不要求这项约束，允许重复演唱同一个音节、按不同于书面歌词的顺序演唱，或只编辑单条轨道。

## 只把一句中的一个起音提前

假设演唱实例 `a2` 链接到 Flow 槽 `f2`。将 `mode` 设为 `performance`，编辑 `f2` 的时间，再用以下策略检查候选。第一条保护其他实例。第二条保留所有实例的时长、音高、顺序、发音和绑定。第三条要求 `a2` 起点变化超过 24 个采样。在 48 kHz 下，24 个采样等于 0.5 ms。检查 `actual.changes` 中的 `before_sec` 和 `after_sec` 可核对方向，规则本身允许提前或推迟。

```json
{
  "hard": [
    {"id":"outside","kind":"keep_occurrences","exclude_ids":["a2"],"fields":["start"]},
    {"id":"structure","kind":"keep_occurrences","fields":["duration","pitch","order","pronunciation","binding"]},
    {"id":"move","kind":"require_effect","occurrence_ids":["a2"],"effect":"start","tolerance_samples":24}
  ],
  "preferences": [
    {"id":"clarity","kind":"min_vowel_seconds","slot_ids":["f2"],"seconds":0.08}
  ]
}
```

如果改用 `score`，只移动 Flow 槽不会移动按音符投影的起点，`move` 返回 `fail`。这些规则只核对模式投影，具体后端是否采用了某项控制还需检查编译结果，真人听感需另行判断。

## 演唱实例

`occurrence_ids` 用对齐记录的稳定 `id`。同一音节唱三次可有三个不同的实例。省略该参数时检查基线和候选的所有实例，可用 `exclude_ids` 排除局部。全选保护能发现添加和删除，显式选区仅约束列出的实例。空范围返回 `unspecified`。

`keep_occurrences.fields` 要求所列字段全部保持。 `require_effect.effect` 要求选区内至少有一个可配对的实例在该字段上发生变化。仅新增或删掉记录无法证明变化。两类规则都需要基线。

| 字段 | 比较依据 |
| --- | --- |
| `start` 或 `onset`、`duration` | `score` 取相连音符最早起点到最晚终点，`performance` 取 Flow 窗口。分别按各自时间线解算拍位、速度、下拍和偏移，按秒比较。允许差值不超过基线采样率下的 `tolerance_samples`，默认 0。 |
| `order` | 比较选区内实例按实际起点排列的相对顺序，同一采样起点视为并列。顺序不使用时间容差。改变 BPM 可能让按拍和按采样定位的两次演唱互换先后。 |
| `pitch` | 按音符时序排列的 MIDI 音高序列，连续同音合并。音符内部换音的精确时刻可另用 `keep` 保护旋律轨。 |
| `pronunciation` | 链接音节所存的 ARPAbet 音素与重音。 |
| `binding` | 仅供保留规则使用，比较 Flow 槽、音节和音符集合的 ID。 |

要求 `gain`、`accent`、`articulation_tags` 或 `vowel_fraction` 在后端生效超出模式投影的范围，`require_effect` 将返回 `unsupported`。

## 检查漏唱、倒序和次数

写下 `stay here` 后，可以只检查这一行的投影。省略 `line_id` 时按全稿的书面顺序检查。每个演唱实例按当前模式投影一次，一次演唱中连到多个音符仍只计一次。

```json
{
  "hard": [
    {"id":"covered","kind":"require_sung_coverage","line_id":"verse"},
    {"id":"sequence","kind":"require_sung_order","line_id":"verse"},
    {"id":"once","kind":"sung_count","line_id":"verse","count":1}
  ]
}
```

| 投影后的音节顺序 | 每个音节至少唱一次 | 按书面顺序唱 | 每个音节恰好唱一次 |
| --- | --- | --- | --- |
| stay here | 通过 | 通过 | 通过 |
| here stay | 通过 | 失败 | 通过 |
| stay stay | 失败 | 通过 | 失败 |

三项可独立使用。顺序规则只检查起点先后是否与书面位置一致，允许原地重复。不同音节同时起唱时，先后关系未决。改绑音节但保留实例 ID 和起点也可能改变唱词顺序，因此该规则和 `keep_occurrences` 中的 `order` 各有用途。缺少当前模式所需轨道的实例会被跳过。时钟无法解算或读音未知时，对缺少足够证据的结论返回 `unknown`。这些统计来自文稿投影，不验证录音里实际唱出的内容。

## 无策略诊断

`facts(document, mode="score", occurrence_ids=None, limit=16, offset=0)` 返回全曲 `coverage`，包括已知、已覆盖、漏唱及重复音节数，未决词数、跳过和时间未决的演唱实例数，相邻逆序数和少量相关 ID。选择 `occurrence_ids` 只缩小 `occurrences` 明细范围，按文稿存储顺序分页。每页允许 1 至 512 条，`next_offset` 为空表示读完。

明细包含所选音素、词汇重音、槽的重音目标、匹配情况、投影起点和时长、元音种类与目标时长、辅音数量和每秒密度。未知字段返回空值，`issues` 说明缺少的依据。诊断不会自行设定硬阈值。例如乐谱音符长 62.5 ms，Flow 槽长 125 ms，元音比例 0.8，两个辅音，按 `score` 得到 50 ms 元音目标和每秒 32 个辅音，按 `performance` 得到 100 ms 和每秒 16 个辅音。

## 单轨与歌词

| 规则 | 参数和取值 |
| --- | --- |
| `keep` | `track` 取 `lyrics`、`words`、`syllables`、`flow`、`melody` 或 `alignments`。可用 `ids` 只保留部分实体。比较内容与选中实体的相对存储顺序。单词允许因前文增删发生字符偏移。对齐轨按对齐记录的 ID 选择。 |
| `count` | 上述任一 `track` 的实体总数应等于 `count`。 |
| `syllable_count` | `line_id` 的书面歌词音节数等于 `count`，重复演唱不重复计数。 |
| `require_line_alignment` | `line_id` 每个音节至少链接一个 Flow 槽。 |
| `min_rhyme` | `line_id` 与 `target` 的押韵权重至少为 `min_weight`。按配置所需的尾部音节取候选的已选音素，由 Mumble Rhyme 对目标读音搜索打分。默认配置下 `read` 选 `R IY1 D` 与 `red` 约为 0.772，选 `R EH1 D` 得 1。搜索被截断且未达阈值时返回 `unknown`。 |
| `stress_matches` | `slot_ids` 中各槽的重音目标应与已选音节一致，主重音和次重音均视为强。 |
| `min_vowel_seconds` | `slot_ids` 每个已链接槽的时长乘以显式元音比例，结果至少为 `seconds`。 |
| `max_consonants_per_second` | `slot_ids` 每个已链接槽的辅音数除以槽时长，结果不超过 `maximum`。 |

后两条规则默认沿用 `timing: "flow"`，即便 `mode` 为 `score` 也检查 Flow 槽时长。指定 `timing: "projected"` 即采用与诊断相同的当前模式时长。回执的 `timing_source` 标明实际采用的依据。元音目标不代表合成器或真人最终唱出的元音时长。

## 读回结果

`eligible` 只在所有硬规则均为 `pass` 时成立。偏好项会单独报告，不影响资格。已知不满足记为 `fail`，缺少基线、读音或可解算时刻等证据记为 `unknown`，当前模式或评估器不支持记为 `unsupported`，没有指定重音、音高或元音比例等目标记为 `unspecified`。缺失证据仅影响依赖该证据的规则。

Python 可直接调用 `flow_score.gen3.policy.assess(document, policy, baseline=base, mode="performance", rhyme_profile=profile)`。文稿和基线为 `SongRevision` 投影，策略由 `Policy.model_validate(...)` 解析。评估不运行语言模型或渲染器。
