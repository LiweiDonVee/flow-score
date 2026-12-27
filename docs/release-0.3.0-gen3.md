# Flow Score 0.3 Gen 3 发布范围

本版本把 Gen 3 作品内核、局部修订、统一约束检查、第三轮英文说唱续写评分和 DSH 生产预设放在同一公开源码分支中。CLI、MCP 和 DSH 预设调用同一个 Flow Score 核心。

## 模型资产范围

GitHub Release 附带源码归档和一个单独的 E2B 适配器压缩包。压缩包只含三份 Flow Score 适配器、校验清单和资产说明，不含 Gemma 基座、本机配置、音频或盲测原始语料。

Gemma 4 E2B 基座可以从 [Google 的 Gemma 4 E2B 模型卡](https://huggingface.co/google/gemma-4-E2B)按其 [Apache-2.0 条款](https://gemma.ai/resources/apache-2/)获取。Release 中的适配器是本项目的模型资产，包含 rap、preference 和 continuation 三个文件以及 SHA-256 清单。它们在本项目中用于候选评分，训练材料包含歌词衍生内容，发布物不包含这些材料，也不授予它们的权利。用户仍需自行确认其使用场景、基座条款和训练材料相关义务。

这并不否定适配器的工程价值。独立 CPU/GPU 复测中，第三轮在固定候选排序任务上相对第二轮提高约 3.7–3.9 个百分点，接口也保留了禁用或切回 Mumble Rhyme 的路径。它仍是评分器，不能生成歌词，复测也不足以代表所有作者、语言、曲风或商业听感。

## 安装与复现

安装源码后按 [英文说唱评分配置](e2b-scoring.md) 指向有权使用的本机基座、适配器和隔离 scratch 目录。没有这些本机文件时，Flow Score 会保留原有 Mumble Rhyme 默认路径，不会下载替代模型或静默回退到另一套 Gemma。

本次发布的仓库内容由 `LICENSE`、`THIRD_PARTY_NOTICES.md` 和源码组成。模型、数据和其他外部资产继续适用其各自上游或权利人的条款。
