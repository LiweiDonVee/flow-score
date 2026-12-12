# Gen 3 作品与修订

一个本地 `.flow.sqlite` 文件可以保存同一首歌的原稿、分支和续稿。歌词、Flow、旋律和观察资料可以分别存在。用 `gen3-inspect` 查当前要改的范围，再把所选版本的 `revision_sha256` 传给操作。一次请求中每个候选都从给定父版本出发，工具不替创作者选择胜者。

## 先试一个音

在新的工作目录中用 CLI 创建 [两音示例](../examples/gen3-new.json)。下面的 PowerShell 代码从仓库根目录运行，产物写到当前目录。第一次调用会创建 `dawn.flow.sqlite`，重试练习时选新文件名或使用原工程的 `gen3-history`。

```powershell
$initial = (flow-score gen3-new --input examples/gen3-new.json | ConvertFrom-Json).result
$edit = @{
    project_path = $initial.project_path
    revision_sha256 = $initial.revision_sha256
    scope = @('a2')
    mode = 'score'
    backend = 'formant'
    require_backend_change = $true
    policy = @{hard = @(
        @{id='other';kind='keep_occurrences';exclude_ids=@('a2');fields=@('pitch')}
        @{id='shape';kind='keep_occurrences';fields=@('start','duration','order','pronunciation','binding')}
    )}
    alternatives = @(@{id='up';edits=@(@{op='set_pitch';note_id='n2';midi_pitch=63})})
}
$r1 = ($edit | ConvertTo-Json -Depth 12 -Compress | flow-score gen3-revise --input - | ConvertFrom-Json).result
if ($r1.candidates[0].status -ne 'eligible') { throw 'Inspect the rejected candidate' }
$edit.revision_sha256 = $r1.candidates[0].revision_sha256
$edit.alternatives[0].edits[0].midi_pitch = 64
$r2 = ($edit | ConvertTo-Json -Depth 12 -Compress | flow-score gen3-revise --input - | ConvertFrom-Json).result
$r2.candidates[0]
```

`scope` 保护所选演唱实例以外的对象，连未对齐的独立音符也包括在内。只改音高时，还可以用 `keep_occurrences` 保护选区内的时间、顺序、发音与绑定。要核对源文件中哪些字段变化，查看 `diff.tracks`。`scope.outside_before` 和 `outside_after` 核对选区外内容，`effect.changed_unit_ids` 核对哪些后端输入发生变化。后端输入有变化并不能保证人耳听出差异。

## 调用入口

CLI 用 `flow-score gen3-revise --input request.json`。MCP 调 `flow_score_gen3_revise`，参数为 `{"request": ...}`。在 DSH 的普通预设和歌曲制作预设中，均使用 `flow_score` 工具，例如 `{"operation":"gen3-history","request":{"project_path":"dawn.flow.sqlite"}}`。专门限制可用工具的预设仍受原权限约束。用 `schema` 的 `command` 字段查询具体操作的输入。创建、改稿和导出需要工作区写权限。

| 目标 | 操作 | 关键输入与返回值 |
| --- | --- | --- |
| 从空白或已有素材起步 | `gen3-new`、`gen3-import` | 新的 `project_path`。新作提供 `id`，旧稿提供 `source_path`，可按 `source_sha256` 固定输入文件。旧候选列表需选择 `candidate` 下标。 |
| 定位、重开作品 | `gen3-history`、`gen3-inspect`、`gen3-assets` | 历史给出版本及父版本。按句、词、音符、Flow 槽或演唱实例 ID 定位。`include_tracks` 取出独立轨道，用 `next_offset` 翻页。素材查询只列引用。 |
| 改词、节奏、音高或读音 | `gen3-revise`、`gen3-propose` | 原稿哈希加候选列表或提词选项。支持 `set_pitch`、`shift`、`set_pronunciation`、`replace_text`，以及按 ID 增删歌词、槽、音符和对齐。见 [歌词候选](gen3-lyrics.md)。 |
| 统一检查 | `gen3-assess`、`gen3-compare` | 使用同一份 [约束](gen3-policy.md)。前者还给出可分页的事实与全曲覆盖，后者必须提供 `baseline_sha256`。 |
| 录音与采纳 | `gen3-analyze`、`gen3-adopt` | 新建分析文件后按文件哈希、事件 ID 采纳。原声观测、拍位解释和编辑目标保持独立。未知来源可以随旧稿读入，用 `require_verified_sources` 收紧要求。 |
| 编译与试听 | `gen3-compile`、`gen3-render`、`gen3-handoff` | 显式选择 `mode`、`backend`。核对后可用 `expected_effect_sha256` 固定后端输入。保存渲染回执，再用 `receipt_path`、`ppq`、`zero_tick` 计算交接位置。见 [演绎与后端](gen3-compiler.md)。 |
| 交换与备份 | `gen3-export` | 新建 JSON。`gen3` 保留一份指定修订与来源，`gen2` 为投影，`legacy` 尝试导出 [Score 1.0](gen3-legacy.md)，检查 `exported` 及 `issues`。 |

## 使用边界

- `project_path` 是工程位置，`revision_sha256` 是版本身份，`document_sha256` 是对应的 Gen 2 文档摘要。`source_sha256` 是文件字节摘要。它们用途不同。导入一份便携 JSON 可接着原版本再改，历史列表仅含导入后的修订。需要所有分支时备份已关闭的整个 SQLite 文件。音频仍由本地文件引用。
- 修订按父版本、完整乐谱和来源计算身份。相同父版本重复应用同一结果只记录一次。拒绝的候选不入库，同一请求的合格候选在一个短事务中写入。每 32 级保存完整检查点，中间保存按轨道和 ID 区分的改动。读取会重算版本哈希。哈希用于一致性检查。
- `policy.hard` 需全部通过，`preferences` 只报告偏好。缺少依据会标记未知或未指定。`sung_count` 表示每个书面音节需演唱几次。全曲音节总数用 `count` 与 `track: syllables`。检查书面数量、演唱覆盖、顺序和是否重复可以分别选择。
- `score` 采用音符时值，`performance` 采用 Flow 时值。拍位用相对参考下拍的有理数四分音符，`offset_samples` 可正可负。不同采样率下的落点按时间比较。`require_backend_change` 要求后端的实际输入有变化。`require_renderable` 还检查编译和本机后端配置，GPU 推理、音质和实唱误差仍需要实际渲染验收。
- 共振峰 WAV 用于定位和对照。英文标准谱面可选 `soulx-singer`，Gen 3 在原拍位内容纳短音的完整音素，按休止和歌词行边界切分长段。参见[适用范围和严格模式](gen3-compiler.md#解读短音和窗口限制)。调整建议不会自动写回。FL 交接回执只证明文件和预期位置，实际 FLP 需独立读回。
- DSH 只允许在本会话授权的输出目录内操作工程。将旧 JSON 或便携快照放在可读取的工作区，令 `gen3-import` 以新相对路径创建工程。不移动旧稿，不会自动迁移会话、外部素材或全局配置。

## 复现完整工程验收

使用已安装当前分支的解释器。准备完整 243 音 Gen 2 文档、对应导唱 WAV 和 FLP，输出和临时目录都用新路径。命令中的路径是示例。私有素材和本机模型不会随仓库分发。

```text
python scripts/verify_gen3.py --source song.json --original-wav guide.wav --output results --scratch work
python scripts/verify_gen3_fl.py --cli flstudio.exe --project song.flp --song results --scratch work-fl
python scripts/benchmark_gen3.py --old-bin OLD_ENV/Scripts --song results --scratch work-speed --output speed.json --rounds 6
```

演练以完整工程中第 122 音的两次修订为例，并包含越界对照。CLI 与 MCP 比较结构化结果，独立重建前后乐谱，逐样本比较导唱。FL 验收使用指定 Vocal 通道，核对持久化的 Pattern、Playlist 和混音设置，再验证路径恢复后原工程可逐字节还原。性能脚本交错运行两个环境，记录新 CLI 进程与预热 MCP 的时间、紧凑请求和返回值大小。三者的验收脚本都不启动模型或 FL 图形界面。DSH 的安装与续稿演练见 [隔离测试](../integrations/dsh-flow-score-preset/verification/gen3/README.md)。

### 用同一份原稿验收实唱

从上一步的 `results/verification.json` 取首版修订哈希。`gen3-compile` 和 `gen3-render` 传同一组字段。渲染另加 `output_path` 和预检返回的 `expected_effect_sha256`。选择 `score` 和 `soulx-singer` 后，默认的处理范围、严格模式与回执说明见[后端输入](gen3-compiler.md#解读短音和窗口限制)。拿到 WAV 和完整回执后，可用以下命令复查。

```text
python scripts/measure_gen3_singing.py --song results/v0.song.json --preflight results/soulx-preflight.json --wav dry.wav --receipt render.json --out measured.json
python scripts/verify_gen3_soulx_ab.py --cli flstudio.exe --project song.flp --stems STEMS --song results --previous OLD_EXCERPT --candidate dry.wav --receipt render.json --output audition --scratch scratch-ab
```

首个命令在干声上测量 F0，以严格预检的 `note_too_short` 定义原短音组。测量窗必须完整落入原音符，连续四帧达到置信阈值才计入主要统计。目标音高的进入、离开和连续换音分开计数，无法判别时保留空值。谱面窗内出现邻音拖尾也可能导致较大的音分偏差。基频不能验证字词身份。

第二个命令用于这份特定的 48 秒验收素材。它需要对应 B 版 FLP、带原生导出回执的 B 版分轨目录、旧版 20 音实唱及其来源记录，并校验匹配关系。全曲对照采用原共振峰导唱，旧 SoulX 只在实际有录音的共同区间参与对照。各组混音扣除干声后检查每个 PCM24 采样是否还原同一伴奏。脚本另存并读回 FLP，不驱动正在使用的 FL 实例。
