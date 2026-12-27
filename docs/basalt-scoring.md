# 本地 Basalt 歌词排序

Flow Score 的 `rank-candidates` 接受 `basalt-gemma4-12b`、`basalt-gemma4-26b` 和 `basalt-qwen4-35b-a3b-nvfp4`。在 `scoring_backend` 中显式选择，Basalt 给调用方已提供的文本逐 token 计分。省略该项时遵循[本机英文说唱评分配置](e2b-scoring.md)，未配置时沿用 Mumble Rhyme。`model_scores` 和纯语音排序仍可按原请求使用。选用 Basalt 时，请使用 `use_model: true`，省略 `model`、`quantization` 和预先提供的 `model_scores`。

## 配置本地运行时

在装好 Flow Score 的 Python 环境中添加可选依赖 `python -m pip install ".[basalt]"`。Gemma 使用本机 Basalt 0.6.1 发布目录和已有的 `.basalt` 模型文件。验证时的 Gemma 引擎修订为 `5d7ebe38f8`，Windows CUDA DLL 路径与发行版启动脚本一致。

配置文件放在 `~/.flow-score/basalt.json`，也可由 `FLOW_SCORE_BASALT_CONFIG` 指定。相对路径以配置文件所在目录为准。

```json
{
  "runtime_dir": "D:/local/basalt-v0.6.1-windows-x64",
  "cuda_bin": "D:/local/cuda-runtime/nvidia/cu13/bin/x86_64",
  "models": {
    "basalt-gemma4-12b": "D:/local/models/Gemma-4-12B-it-F8.basalt",
    "basalt-gemma4-26b": "D:/local/models/Gemma-4-26B-A4B-it-NVFP4-F8.basalt"
  },
  "scratch_dir": "D:/BuildScratch/FlowScore/basalt-runtime",
  "gpu": 0,
  "min_free_mib": 14000,
  "vram_reserve_26b_mib": 1024,
  "idle_seconds": 0
}
```

`runtime_dir` 指向包含 `bin`、`tools` 和 `serve` 的发行目录。`cuda_bin` 在系统已能找到 CUDA DLL 时可省略。CLI 与 MCP 若使用同一块卡，请使用同一个 `scratch_dir`。启动会检查可用显存和卡上已有的 Basalt/Python 任务，资源不足时返回错误。调用方可显式选另一后端。26B 使用自动专家分配和 1,024 MiB 显存预留，也可配置交接实测的 1,536 MiB。

Gemma 使用 1,024 token 上下文、FP16 KV、两个前缀缓存槽和 16 位置评分窗口。默认每批结束退出引擎。专用 MCP 进程可设 `idle_seconds: 8`，在短时间内复用同一引擎。空闲超时、MCP 断开或切换模型都会释放原生进程和 GPU 占用。

## Qwen4-35B-A3B NVFP4

在同一份配置中添加下面的 `qwen4` 节。本机需要已构建的 Basalt **0.6.2**，对应 Qwen4 原生适配提交 `bb75768bba9729f8977fd2ca254255a88312b45b`。使用已有的 [RadixArk NVFP4 权重](https://huggingface.co/RadixArk/Qwen4-35B-A3B-NVFP4/tree/7d83fac3c8f038eebf69d6373e332853fb5001a7) 所生成的 Basalt 包，以及对应的 40×256 专家配置。只配置 Qwen4 时可省略 Gemma 的 `runtime_dir`、`models` 和 `cuda_bin`，并保留共用的 `scratch_dir`。

```json
{
  "qwen4": {
    "runtime_dir": "D:/local/basalt-qwen4/src",
    "model": "D:/local/models/Qwen4-35B-A3B-NVFP4.basalt",
    "expert_profile": "D:/local/qwen4-40x256-balanced.prof",
    "cuda_bins": ["D:/local/cuda-runtime/bin"],
    "min_free_mib": 3200
  }
}
```

本机已实测某个 Basalt 进程共存时，可在 Qwen4 节中将其可执行文件绝对路径设为 `co_resident_basalt`。准入仍检查可用显存，并拒绝其他正在使用 GPU 的 Basalt/Python 进程。CLI 使用本批独立原生 stdin 进程和 `--ppl-out`，每次运行均按同一块卡和暂存目录协调。Qwen4 的专家权重是 NVFP4，短 CUDA 路径使用 Q8_1 激活，非专家张量保留各自精度。

固定上下文配置为 256，预留 8 个位置，因此单条完整输入最多为 248 token，含模板、左文、候选和右文。超限会在载入权重前返回明确的计数。模板控制符和正文按 [Qwen4 原生编码器](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/c06f0c19d9411aba77f8d5948f69ae825c7161cb/encoding_qwen4.py) 的文本分段规则编码，正文中的字面 `<think>` 会按普通字符计分。Qwen4 使用 8 个 GPU 专家槽、SSD 映射专家、直接 PLE 读入、2 位置评分窗口和零前缀缓存槽。MCP 可复用热进程，回执分别记录进程状态和前缀复用数。

```powershell
$env:FLOW_SCORE_BASALT_CONFIG = 'D:/local/basalt.json'
flow-score capabilities
flow-score rank-candidates --input examples/basalt-qwen4-rank.json
flow-score-mcp
```

CLI 默认在结束时释放本次进程。MCP 的本次进程可通过客户端断开或等待配置的空闲超时回收。可用示例检查缩写、省略号、中文和字面控制符在候选与后文中的分项得分。

Windows RTX 5080 实测的冷启动 CLI 和冷启动 MCP 在同一批混合文本上逐 token 一致。以相同顺序重放该批时，指定目标列和 top-20 审计的 45 个目标分数一致。热进程重复该批时，候选段和右文的逐 token 最大差分别为 1.780 和 4.540 nats，候选顺序相同，前缀复用仍为 0。需要每批使用新原生进程时，保持 `idle_seconds: 0`。

## 读取分数

```powershell
flow-score rank-candidates --input examples/basalt-rank.json
```

对应的 MCP 工具是 `flow_score_rank_candidates`，将相同 JSON 放在 `request` 中。将 `scoring_backend` 改成 26B 对应值即可切换。

DSH 的 Flow Score 歌曲制作预设使用同一请求。在 `flow_score` 工具中指定 `operation: "rank-candidates"`，将 JSON 放在 `request`，使用新工作区文件名 `save_as` 可选保存回执。Basalt 配置由主机上安装的 Flow Score 读取。

- `candidates` 是 Mumble Rhyme 排序记录。打分沿用候选和右文联合平均 logP、押韵权重和音节偏好的计算方式。
- `basalt.input_scores` 按请求顺序保留输入索引及候选段、右文、联合三个统计值。空右文的 token 数为 0，logP 为 `null`。
- `tokens` 列出完整模板输入上的 token 序号、ID、UTF-8 字节范围以及原生目标 logP。跨候选边界的 token 归入候选段。输出使用 Basalt 的六位小数目标分数，其中包括词表排名较低的目标。
- `runtime` 记录冷启动、分词、评分耗时、引擎信息和启动前可用显存。每项候选还记录前缀复用 token 数。

## 复测交接夹具

使用原调优目录中的 `fixtures.json` 与 `comparison.json`，在已配置的环境中从仓库根目录运行。将 `out` 指向一个新目录。

```powershell
python scripts/verify_basalt.py --config D:/local/basalt.json --handoff D:/local/tuning --out D:/BuildScratch/FlowScore/basalt-check
```

脚本串行运行两款模型，为每款调用一次冷 CLI、一次 MCP 首批、三次 MCP 热批和两次上下文对照。它对照交接的目标 token 和候选顺序，验证热批的前缀复用，保留 GPU 的 150 ms 采样。对照只将右文从 ` to read.` 换成 ` to fly.`，保留候选、左文、意图和韵律参数。最后提高验证专用配置的显存准入值，检查启动前拒绝行为。绝对分数和候选顺序只描述这里的夹具。
