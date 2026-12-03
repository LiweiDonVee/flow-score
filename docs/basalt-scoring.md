# 本地 Basalt 歌词排序

Flow Score 的 `rank-candidates` 接受 `scoring_backend: "basalt-gemma4-12b"` 或 `"basalt-gemma4-26b"`。Basalt 给调用方已提供的文本逐 token 计分。省略该项时沿用原有 Mumble Rhyme 路径，`model_scores` 和纯语音排序仍可按原请求使用。选用 Basalt 时，请使用 `use_model: true`，省略 `model`、`quantization` 和预先提供的 `model_scores`。

## 配置本地运行时

在装好 Flow Score 的 Python 环境中添加可选依赖 `python -m pip install ".[basalt]"`。准备本机 Basalt 0.6.1 发布目录和已有的 `.basalt` 模型文件。验证时的原生引擎修订为 `5d7ebe38f8`，Windows CUDA DLL 路径与发行版启动脚本一致。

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

原生引擎使用 1,024 token 上下文、FP16 KV、两个前缀缓存槽和 16 位置评分窗口。默认每批结束退出引擎。专用 MCP 进程可设 `idle_seconds: 8`，在短时间内复用同一引擎和前缀。空闲超时、MCP 断开或切换模型都会释放原生进程和 GPU 占用。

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
