# Flow Score

Flow Score 是面向 Agent 的本地说唱创作工具集。歌词、旋律、Flow 与录音观测可以各自编辑，按需在一个 Score 里对齐。CLI 与 MCP stdio 共用同一套核心和 JSON 请求。

在 Gen 3 中，整首歌保存在本地 `.flow.sqlite` 工程。用修订哈希选定原稿或任意候选，再按 ID 改一个字、一个落点或一个音符。导入旧稿会新建工程。参见 [Gen 3 使用与复现](docs/gen3.md)、[DSH 歌曲制作预设](integrations/dsh-flow-score-preset/README.md) 和 [Gen 2 兼容说明](docs/gen2.md)。

## 安装

使用 Python 3.10 或更新版本和 Git。从仓库根目录激活虚拟环境后执行：

    python -m pip install "mumble-rhyme @ git+https://github.com/LiweiDonVee/mumble-rhyme.git@addeb95e87b46f66241524b62b648169cfcffe1e" ./third_party/freestyle-prosody-extractor ".[pitch]"

    flow-score capabilities
    flow-score gen3-new --input examples/gen3-new.json
    flow-score schema

每条 CLI 命令接受 UTF-8 JSON 文件或标准输入。MCP 的操作名带 flow_score_ 前缀，连字符换成下划线，请求对象放在 request 下。[MCP 配置示例](examples/mcp.windows.json)

两条启动命令和 MCP 配置使用安装环境里的 flow-score 与 flow-score-mcp。MCP 客户端未继承该环境时，将 command 改成可执行文件的绝对路径。

## 操作

新作优先用 `gen3-new` 或 `gen3-import`。用 `gen3-inspect` 查局部，`gen3-revise`、`gen3-propose`、`gen3-assess` 和 `gen3-compare` 共用约束检查。有关录音、演绎、试听和交接的完整入口见 [Gen 3 操作表](docs/gen3.md)。以下接口继续支持旧数据和独立工具调用。

| 能力 | 接口 |
|---|---|
| 建立、检查、对齐和分支编辑 Score | new、validate、set-clock、align、check、compare、revise |
| 从本地 WAV 提取，再选择观测作为目标 | analyze、grid、seed-flow、seed-melody |
| 取回上游 WAV 分析原文 | analyze-prosody、prosody-config、export-prosody |
| 查音、找韵、排序、生成和真实 token 路径搜索 | compare-rhyme、find-rhymes、rank-candidates、suggest-lyrics、search-lyrics、write |
| 查看或配置固定修订模型 | model-status、model-download |
| 输出与 beat 同起点的干声和声学模型输入 | render、diffsinger-input |
| 编译标准乐谱、用本地 SoulX-Singer 演唱 | singing-plan、singing-render |
| 对照人工标注检查观测 | evaluate |

Score 分别保存源录音时钟、声学峰、拍格解释和演唱目标。grid 的 offset_ms 为负表示抢拍，为正表示拖拍。analyze 保存完整的原生提取器 JSON，包含乐句边界、逐候选拍格和分析状态。录音时钟不齐全时，上游解析的占位拍格带有明确标记。

revise 和 write 的候选含改动范围、硬约束结果、软偏好以及相对基线的差异。选择保留的 Score 即可继续编辑。渲染输出从伴奏 sample 0 对齐，附时长和音高的测量回执。formant 提供本地示意音色，其他后端可以注册。


## 标准乐谱演唱

`singing-plan` 将选中的歌词对齐旋律编成整数 tick 和 MIDI 音高的唱谱。`singing-render` 也接受独立乐谱，由本机 SoulX-Singer 输出干声。参考音色和连唱设置可独立选择，回执分别列出谱面控制、模型实际接收的帧，以及 WAV 的实测音高。[CLI/MCP 样例与本机配置](docs/soulx-singer.md) · [DSH 自主保护预设](integrations/dsh-flow-score-preset/README.md)

## 模型与代码来源

[英文说唱评分](docs/e2b-scoring.md)可以把本机微调的 Gemma 4 E2B 用作候选默认后端。[第三轮续写适配与公开复核摘要](docs/e2b-third-round.md)说明了只给前文的评分分支和本轮性能调整。`capabilities` 的 `lyrics_scoring` 会报告本机选择。独立排序、Gen 3 局部改词与旧稿自备候选共用这一设置。词典查询、搜索、生成和人声合成保留各自的入口。

词典能力可本地使用。需要 Qwen 时配置与 [Mumble Rhyme 模型说明](https://github.com/LiweiDonVee/mumble-rhyme/blob/addeb95e87b46f66241524b62b648169cfcffe1e/docs/installation.md) 相符的可选依赖和缓存。独立安装的 Mumble Rhyme 可以通过 FLOW_SCORE_MUMBLE_EXECUTABLE 提供。模型选择可在请求里指定 model 和 quantization。model-download 的 cache_only 选项可以显式使用已有快照。

`rank-candidates` 可显式选用本地 Basalt Gemma 4 或 Qwen4-35B-A3B NVFP4，为已有候选的文本与右侧上下文计分。押韵和音节权重由 Mumble Rhyme 计算。[Basalt 配置与复测](docs/basalt-scoring.md)

仓库提供源代码、测试与本地验证脚本。[Gen 3 发布范围与模型资产说明](docs/release-0.3.0-gen3.md)说明了 GitHub Release 的内容和为什么不随包分发本轮适配器。

## 开源许可

Copyright (C) 2026 Flow Score contributors.

Flow Score 贡献者将本仓库中的自有软件按 GNU 通用公共许可证第 3 版或任何后续版本（GPL-3.0-or-later）授权。这项授权也适用于 v0.1.3（df2106e47aa9fbc78a73afd35a476340841ccb01）中的 Flow Score 自有软件。[许可证全文](LICENSE)

Mumble Rhyme、Freestyle Prosody Extractor 及其改编的 librosa 代码适用各自的上游条款。[第三方声明与再分发条款](THIRD_PARTY_NOTICES.md)
