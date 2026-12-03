# Flow Score 歌曲制作（自主保护）

目标 Host 为 DeepSeek Harness 0.2.2-rc.1。这个外置 bundle 通过预设添加受保护的 Flow Score 与 FL Studio CLI 能力，源码和环境依赖独立安装。正常创作在同一会话里推进，每轮可以选择任意制作环节。

## 安装与选择

1. 使用已安装的 Flow Score 0.1.5 和可执行的 FL Studio CLI。编曲保存及混音需要受保护入口可调用的 FL Studio CLI 1.3.0.dev10 和本机 FL Studio 2026。包里有两份 scoped Skills。
2. 启动 DSH 前，为 Host 进程设置 FLOW_SCORE_EXECUTABLE，值为已安装的 Flow Score CLI 绝对路径。FL 默认使用用户 uv tools 的 flstudio-cli Python，Host 可在 production-workspace 子插件里配置 python 和 flowExecutable 两个绝对路径。这里的配置由维护者提供。
3. 在目标 profile 的插件管理器安装本地 tgz。CLI 可使用 dsh plugin --profile PROFILE add PATH_TO_TGZ。为自己准备新 profile 时可先用 dsh --profile PROFILE --from-default-profile web --dump-config 初始化。不要把已有 profile 名用作此初始化目标。
4. 新建会话，在 Agent 预设里选 **Flow Score 歌曲制作（自主保护）**。按需要启用该会话的 **workspace-write**，然后用 workspace_files status 验证任务根与权限。用 flow_score capabilities 核对 Flow Score，用 flstudio 的参数数组 ["--version"] 核对 FL 适配器。

## 使用

`flow_score` 的 `rank-candidates` 可通过 `request.scoring_backend` 显式选择 `basalt-gemma4-12b` 或 `basalt-gemma4-26b`。省略该字段走原有 Mumble Rhyme 评分。使用 `capabilities` 查看本机两份模型文件的配置状态。[配置及请求示例](https://github.com/LiweiDonVee/flow-score/blob/main/docs/basalt-scoring.md)

Flow Score 的演唱工具可直接读纯乐谱。`singing-plan` 从现有 Score 选已对齐的离散旋律音符，也可直接给 `singing-render` 一份整数 tick、MIDI 音高与英文音节的乐谱。介绍和本机 GPU 配置见 [SoulX-Singer](https://github.com/LiweiDonVee/flow-score/blob/main/docs/soulx-singer.md)。选择已配置的参考样例和连唱方式，保存新的干声 WAV 与回执。两种演唱设置由每次调用单独选择。


在新会话描述本轮目标并给出已放入工作区的源文件或地址。常见入口包括只有词、带抢拖拍的 Flow、旋律、录音、beat/stems 或已保存的 FLP。预设工具执行真实 Flow Score 操作或受保护的 FL CLI。默认 preview 是本机示意干声。曲风、接受的候选、流程与变化范围由本轮目标决定。

每个会话有独立任务根。可以继续用同一会话中的 Score、FLP、渲染与决策回执，使用新文件名保留前一版。源文件的独立导入与历史恢复遵循 workspace_files 的保护规则。读取范围和写入权限继承宿主当前工作区与会话授权。发布、上传音频和通用 shell 不属于这个预设的工具面。

受保护的调用不构成 Windows 或第三方 VST 进程的系统沙箱。工程中嵌入的第三方插件需由工作站维护者信任。词典和手写候选不依赖模型，模型相关命令要求本机已有相应依赖和权重。
如已单独安装带模型依赖的本地 Mumble Rhyme，可为 Host 设置 FLOW_SCORE_MUMBLE_EXECUTABLE（绝对路径）。可选模型命令使用本机已有权重。

若 DeepSeek Messages 返回的工具参数不是有效 JSON，预设在当前轮重试该模型步骤至多一次。工具收到的是通过宿主校验后的参数。
