# Flow Score 歌曲制作（自主保护）

适用于 DeepSeek Harness `0.2.2-rc.5`。安装同一个包即可在普通预设中使用受保护的 `flow_score`，也可选择 **Flow Score 歌曲制作（自主保护）** 使用 Flow Score、FL Studio CLI 和两份制作 Skills。其他预设已有的工具白名单继续生效。

## 安装与选择

1. 使用本机带 `gen3-*`、`gen3-assets` 和 `FLOW_SCORE_ALLOWED_INPUTS` 文件校验的 Flow Score 0.3 运行时。保存或混音 FL 工程还需要受保护入口可调用的 FL Studio CLI 1.3.0.dev10 与本机 FL Studio 2026。FL 默认使用用户通过 uv tools 安装的 `flstudio-cli` Python，也可由维护者在 `production-workspace` 配置 `python` 的绝对路径。
2. 在 DSH home 的 `flow-score-production/runtime.json` 写入本机 Flow Score CLI 的绝对路径。DSH home 默认是 `%USERPROFILE%\.dsh`，也可由启动环境的 `DSH_HOME` 指定。按需在同一文件中添加 `mumbleExecutable` 的绝对路径。两个入口都读取这份本机配置。包内插件可显式覆盖 `flowExecutable`、`mumbleExecutable` 或 `storageRoot`。每项 CLI 路径依次采用插件配置、`runtime.json` 和环境变量 `FLOW_SCORE_EXECUTABLE` 或 `FLOW_SCORE_MUMBLE_EXECUTABLE`。使用自定义 `storageRoot` 时，在两个入口配置相同位置并将 `runtime.json` 放在那里。
3. 在目标 profile 安装本地 tgz。使用 `dsh plugin --profile PROFILE add PATH_TO_TGZ` 首次安装或直接升级同名包。歌曲制作预设 ID 仍为 `flow-score-production`，重开该预设的会话可继续使用已有作品文件。
4. 新建或重开会话，调用 `flow_score` 的 `capabilities` 确认 CLI。使用普通预设时，工具回执的 `task_root` 和 `mode` 显示会话输出目录与权限。使用歌曲制作预设时，也可用 `workspace_files` 的 `status` 查任务根，再用 `flstudio` 的参数数组 `["--version"]` 核对 FL 适配器。需要生成文件时选择该会话的 **workspace-write**。

`runtime.json` 示例中的路径应替换为实际安装路径。

```json
{"flowExecutable":"D:/Tools/flow-score/Scripts/flow-score.exe"}
```

## 使用

在 DSH 中通过 `flow_score` 的 `operation` 选择命令，通过 `request` 传入参数。新作默认从 Gen 3 开始。相对路径从会话任务根解析。用 `schema` 与 `request.command` 查看每个命令的请求结构。

```json
{"operation":"gen3-new","request":{"project_path":"song.flow.sqlite","id":"song","lyrics":[{"id":"line","text":"Still the night calls"}]}}
```

Gen 3 会把工程保存在当前任务的 `.flow.sqlite` 文件中。同一会话切换到允许 `flow_score` 的其他预设后可继续用这个路径。用 `gen3-history` 查询版本。把所选的 `revision_sha256` 和 `project_path` 放入 `request`，可用 `gen3-inspect` 检查、`gen3-revise` 局部修改、`gen3-assess` 评估或 `gen3-compare` 对比。修改后用符合条件的 `result.candidates[].revision_sha256` 续作，保留原版。

试听时给 `gen3-render` 新的 `request.output_path`（WAV），在外层设 `save_as`（JSON）。用同一修订调用 `gen3-handoff`，把该 JSON 路径填入 `request.receipt_path`，按工程填写 `ppq`、`zero_tick`。交接前核对 BPM、拍号、下拍和音频起点。要跨工程带走单个版本时可用 `gen3-export` 输出 JSON，在新工程用 `gen3-import` 读取 `source_path`。关联音频需在当前工作区可读。SQLite 只允许当前会话输出树内的独立文件，存在日志旁文件时先关闭占用或恢复数据库。

### 本地英文说唱评分

普通会话和歌曲制作预设共用 `flow_score`，省略 `scoring_backend` 或传 `auto` 会遵循本机配置。启用英文说唱默认评分后，独立排序、Gen 3 的自备候选（`supplied`）和旧稿的自备候选（`provided`）默认使用本机 `gemma4-e2b-rap`（Gemma 4 E2B 英文说唱 LoRA）。只对已有候选评分。通过 `capabilities` 检查运行时，通过 `schema` 查询实际 CLI 支持的参数。安装预设不会安装模型。

```json
{"operation":"rank-candidates","request":{"left":"I catch the ","right":" before dawn","target":"night","candidates":["flight","light","door"],"strength":1.2,"target_syllables":1}}
```

在上例工程的 `Still the night calls` 中试换第三个词。把下例中的哈希替换为该工程返回的 `revision_sha256`，由工程提供左右文。

```json
{"operation":"gen3-propose","request":{"project_path":"song.flow.sqlite","revision_sha256":"<revision_sha256>","options":{"line_id":"line","start_word":2,"end_word":3,"source":"supplied","texts":["light","sky"]}}}
```

| 用途 | `rank-candidates` 的 `request` | `gen3-propose` 的 `request.options` |
| --- | --- | --- |
| 旧版模型评分 | `"scoring_backend":"mumble-rhyme"` | `"use_model_for_ranking":true,"scoring_backend":"mumble-rhyme"` |
| 只用规则 | `"use_model":false` | `"use_model_for_ranking":false` |

旧稿 `write` 仅在 `source:"provided"` 时使用表中 Gen 3 的开关，参数直接放在 `request` 下。它支持 `auto`、`gemma4-e2b-rap` 和 `mumble-rhyme`。词典、搜索、生成的默认行为保持不变。

只用规则时省略 `scoring_backend` 和 `model_scores`。模型不可用时检查错误和配置，显式选择规则或其他已配置的后端。提案能否继续编辑仍以硬约束检查为准。

### 继续使用旧稿

已有 Gen 2 和旧 Score 可原样使用，按需通过 `gen3-import` 另建工程。Gen 2 仍使用 JSON 保存和接续。

```json
{"operation":"gen2-new","request":{"id":"first-draft","lyrics":[{"id":"line","text":"Still the night calls"}]},"save_as":"first-draft.json"}
```

按当前创作需要使用 `gen2-analyze` 保存本机录音的观察文件，再用 `gen2-adopt` 采纳选定的候选。用 `gen2-revise` 修改时间线、词、Flow、音符或对齐关系。把前一回合保存的响应填入顶层 `score_file`，有多个修订候选时通过 `candidate` 选择从零开始的下标。用 `gen2-plan` 编译 `score` 或 `performance` 计划，经 `gen2-render` 保存干声与回执，再用 `gen2-handoff` 读取已保存的计划和 `receipt_file`，计算 FL 时间轴位置。为各阶段的 `save_as` 选新文件名，可保留各版及签名散列。旧 Score 可继续使用 `new`、`revise`、`render` 与歌曲制作预设中的 `flow_handoff`。

`flow_score` 的 `rank-candidates` 可通过 `request.scoring_backend` 显式选择本机已配置的 Basalt Gemma 或 Qwen4。使用 `capabilities` 查看模型文件的配置状态。[配置及请求示例](https://github.com/LiweiDonVee/flow-score/blob/main/docs/basalt-scoring.md)

Flow Score 的演唱工具可直接读纯乐谱。`singing-plan` 从现有 Score 选已对齐的离散旋律音符，也可直接给 `singing-render` 一份整数 tick、MIDI 音高与英文音节的乐谱。介绍和本机 GPU 配置见 [SoulX-Singer](https://github.com/LiweiDonVee/flow-score/blob/main/docs/soulx-singer.md)。选择已配置的参考样例和连唱方式，保存新的干声 WAV 与回执。两种演唱设置由每次调用单独选择。


在新会话描述本轮目标并给出已放入工作区的源文件或地址。常见入口包括只有词、带抢拖拍的 Flow、旋律、录音、beat/stems 或已保存的 FLP。预设工具执行真实 Flow Score 操作或受保护的 FL CLI。默认 preview 是本机示意干声。曲风、接受的候选、流程与变化范围由本轮目标决定。

每个会话有独立任务根。可以继续用同一会话中的 Score、FLP、渲染与决策回执，使用新文件名保留前一版。源文件的独立导入与历史恢复遵循 workspace_files 的保护规则。读取范围和写入权限继承宿主当前工作区与会话授权。发布、上传音频和通用 shell 不属于这个预设的工具面。

工作站维护者负责信任 Windows、第三方 VST 与本机安装的 CLI。词典与手写候选可直接使用。可选模型命令使用本机已有的依赖和权重。

若 DeepSeek Messages 返回的工具参数不是有效 JSON，预设在当前轮重试该模型步骤至多一次。工具收到的是通过宿主校验后的参数。
