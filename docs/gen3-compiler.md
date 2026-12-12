# Gen 3 后端输入与改动核对

编译读取指定修订，输出两类信息。每个单元的 `target` 保留原始 Flow、解算出的采样位置、发音和关联音符。`backend_input` 记录后端实际使用的控制量，`unapplied_controls` 列出本次未采用的控制。用 `alignment_id` 追踪演唱实例，重复演唱同一音节时仍可分别检查。

| 后端与模式 | 时值 | 输入和限制 |
| --- | --- | --- |
| `formant`、`performance` | Flow 窗口，连音按原时值比例投影 | 每个音素的采样范围、音高和增益。没有关联音符时明确报告默认音高。 |
| `formant`、`score` | 旋律音符 | 仍采用关联 Flow 的增益和元音比例。仅改 Flow 位置不移动声音。 |
| `soulx-singer`、`score` | 旋律音符映射到 20 ms 整数帧 | 使用英文音素、MIDI 音高、延音关系和模型参数。模型自行生成音素时值与基频。忽略 Flow 位置、增益、元音比例、重音要求和发音标签。 |

未绑定音节默认报错。`unbound="skip"` 会记录跳过的单元。`hum` 只允许共振峰示意。SoulX 不会切换为共振峰或接受表演模式。

## 如何判断改动生效

使用 `gen3-compile`，传入 `project_path`、`revision_sha256`、`mode` 和 `backend`。附上同一工程的 `baseline_sha256` 以比较两个修订。默认返回摘要、问题和可用建议。加 `"detailed": true` 可看逐单元目标、输入和指纹。两个修订都能编译时，检查 `effect.changed` 和 `effect.changed_unit_ids`。若比较返回 `unavailable`，先处理编译问题。渲染时可将核对过的 `effect_sha256` 传入 `expected_effect_sha256`。

编译接口 `flow_score.gen3.compiler.compile_backend` 接收歌曲修订、`mode` 和 `backend`。例如先在副本上改变某个按拍定位的 Flow 的 `offset_samples`，分别检查两个模式的输入。

```python
from flow_score.gen3.compiler import compile_backend

candidate = document.model_copy(deep=True)
candidate.flow[0].timing.offset_samples -= 480
for mode in ("score", "performance"):
    a, b = [compile_backend(d, mode=mode, backend="formant") for d in (document, candidate)]
    changed = [key for key in a["unit_effects"].keys() | b["unit_effects"].keys()
               if a["unit_effects"].get(key) != b["unit_effects"].get(key)]
    print(mode, a["ready"], b["ready"], sorted(changed), b["issues"])
```

- `plan_sha256` 绑定 Gen 2 渲染计划及来源修订。SoulX 计划中的共振峰音素排程仅为传递兼容字段。编译器会复核从该计划读出的原生音符条件。
- `effect_sha256` 只比较送往同一后端的有效输入。它包含输出时钟、采样长度、实际的窗口和推理设置，不包含修订身份、歌词字符位置、路径或不生效的控制。共振峰合成含噪辅音时会从单元 ID 生成随机种子，种子属于有效输入。
- `unit_effects` 帮助定位单元自身的变化。窗口分组变化可能影响整段推理，即使单个音符没有变化。相同的输入指纹无法证明不同机器上的模型、运行时、音频字节和听感都相同。
- `ready` 表示已生成可传递的计划。若为假，先看 `issues`。此时仍可检查已投影的输入，缺少的单元不参与指纹。SoulX 的 `runtime_status` 另行说明路径检查结果。未配置时以默认窗口上限作诊断，无法核对已安装模型的音素表。编译不启动模型，不检查 GPU，伴奏文件在渲染时重新校验。

## 解读短音和窗口限制

Gen 3 在 `gen3-compile`、`gen3-assess`、`gen3-revise` 和 `gen3-render` 等入口共用这些选项。选择 `"mode": "score"`、`"backend": "soulx-singer"` 即可使用默认的 `auto` 分窗和 `compact` 短音处理。已有 Gen 2 和独立唱谱接口的规则保持原样。

```json
{
  "mode": "score",
  "backend": "soulx-singer",
  "soulx": {"reference": "en_target", "grouping": "auto", "short_notes": "compact"}
}
```

把这些字段放在请求内，与 `project_path` 和 `revision_sha256` 同级。渲染时加新的 `output_path`。在 DSH 中，`save_as` 和 `operation` 同级，保存完整回执供 `gen3-handoff` 读取。

音符起止各自舍入到最近的 20 ms 帧，正好半帧取偶数。`start_rounding_ms` 和 `end_rounding_ms` 为舍入后时间减原时间。原谱和实际观察仍保留在工程里。

* `short_notes="strict"` 要求音素数加 3 帧。原生处理器要放得下一整组音素和分隔符，否则可能只映射首尾标记，中间全是填充。
* 默认 `compact` 只处理少一帧或两帧、且含一个带重音数字元音的音节。文本编码器仍收到完整序列。展开到声学帧时依次保留起始标记和每个音素，剩一帧时再给结束标记。已足够长的音保持原生分组。没有移动音符、借用邻音、变速或移调。更短的音仍报 `note_too_short`。若实际模型的词表、标记位置或音素次序不符，渲染终止。
* `grouping="auto"` 优先使用最少的窗口，优先在休止、歌词行边界衔接，不拆同一延音。前后留白计入本机窗口上限。在共用切点两侧只对已有休止区做至多各 40 ms 的余弦淡出、淡入。窗口及处理帧数分别记录在 `windows` 和 `execution.windows`。无法按上述边界容纳的长段仍报 `window_too_long`。显式 `continuous` 保持整段，`phrases` 按行分开，两种模式都不会自动换成另一种分组。

检查 `summary.compact_note_count`、`compact_note_ids` 与 `summary.short_note_count`，分别核对已适配的数量、对应音符和仍被阻塞的数量。`detailed=true` 会返回 `native_required_frames` 和当前规则的 `required_frames`。渲染后 `execution.input_notes` 逐音记录有序音素数、MIDI 匹配帧数与省下的标记帧。它们验证模型输入。实际发声时间和基频要测量 WAV，咬字、自然度和音色仍需试听。

如要复现旧版预检，显式设置 `{"grouping":"continuous","short_notes":"strict"}`。查看 `note_too_short` 的 `deficit_frames` 与 `window_too_long` 的 `duration_sec`，两者独立检查。

`suggestions.frame_tolerance` 固定每行与休止两侧的最近帧，并保持连续音符的共用边界。先求所有音符满足容量所需的最小最大时间偏差，再尽量少移动边界。无法满足时报告 `feasible=false`。建议的 `start_sample` 和 `end_sample` 保留未移动端点原有的采样位置。只对比帧号后把整个音符重新吸附到帧中心，可能与没改的相邻音符重叠。

`suggestions.phrases` 单独估算按歌词行分组后的最长窗口。两类建议都不会改谱或改变渲染选项。若采纳，另建候选并重新检查约束和编译结果。
