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

音符的起点和终点分别舍入到最近帧，正好半帧时取偶数。`start_rounding_ms` 和 `end_rounding_ms` 为舍入后时间减原时间。每个音符至少需要音素个数加 3 帧。查看 `note_too_short` 的 `deficit_frames` 与 `window_too_long` 的 `duration_sec`，两者独立检查。窗口包含模型前后的留白。

`suggestions.frame_tolerance` 固定每行与休止两侧的最近帧，并保持连续音符的共用边界。先求所有音符满足容量所需的最小最大时间偏差，再尽量少移动边界。无法满足时报告 `feasible=false`。建议的 `start_sample` 和 `end_sample` 保留未移动端点原有的采样位置。只对比帧号后把整个音符重新吸附到帧中心，可能与没改的相邻音符重叠。

`suggestions.phrases` 单独估算按歌词行分组后的最长窗口。两类建议都不会改谱或改变渲染选项。若采纳，另建候选并重新检查约束和编译结果。
