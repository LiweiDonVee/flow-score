"""Exercise the public CLI and MCP against the original Basalt tuning fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import contextmanager
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


@contextmanager
def gpu_trace(path: Path, gpu: int):
    with path.open("x", encoding="utf-8") as handle:
        monitor = subprocess.Popen(
            ["nvidia-smi", "-i", str(gpu), "--query-gpu=memory.used", "--format=csv,noheader,nounits", "-lms", "150"],
            stdout=handle,
        )
        try:
            yield
        finally:
            monitor.terminate()
            monitor.wait(timeout=10)


def peak_mib(path: Path) -> int:
    return max(int(line) for line in path.read_text().splitlines() if line.strip().isdigit())


def cli(request: dict, env: dict) -> dict:
    started = perf_counter()
    result = subprocess.run(
        [sys.executable, "-B", "-m", "flow_score", "rank-candidates", "--input", "-"],
        input=json.dumps(request).encode("utf-8"), capture_output=True, timeout=160, env=env,
    )
    response = json.loads(result.stdout)
    if result.returncode != (0 if response["ok"] else 2):
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return {"wall_ms": (perf_counter() - started) * 1000, "response": response}


async def mcp(request: dict, env: dict) -> dict:
    server = StdioServerParameters(
        command=sys.executable, args=["-B", "-m", "flow_score.server"], env=env,
    )
    async with stdio_client(server) as (source, sink):
        async with ClientSession(source, sink) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert any(tool.name == "flow_score_rank_candidates" for tool in tools.tools)

            async def rank(body):
                started = perf_counter()
                result = await session.call_tool("flow_score_rank_candidates", {"request": body})
                assert not result.isError, result
                return {"wall_ms": (perf_counter() - started) * 1000, "response": result.structuredContent}

            first = await rank(request)
            assert first["response"]["ok"], first
            hot = [await rank(request) for _ in range(3)]
            context = []
            for right in (" to read.", " to fly."):
                context.append({"right": right} | await rank(request | {"right": right}))
            return {"first": first, "hot": hot, "context_only": context}


def result(call: dict) -> dict:
    assert call["response"]["ok"], call["response"]
    return call["response"]["result"]


def meter_and_rhyme(response: dict) -> dict:
    return {row["text"]: (row["rhyme"], row["syllable_weight"]) for row in response["candidates"]}


def check(results: list[dict], handoff: dict, reference: dict) -> dict:
    flow_cases = [row for row in handoff["cases"] if row["fixture"] == "flow"]
    order = [row["text"] for row in reference["flow_ranking"]]
    max_adjusted_delta = 0.0
    for call in results:
        ranked = result(call)
        assert [row["text"] for row in ranked["candidates"]] == order
        max_adjusted_delta = max(
            max_adjusted_delta,
            *(abs(a["adjusted_score"] - b["adjusted_score"])
              for a, b in zip(ranked["candidates"], reference["flow_ranking"])),
        )
        for native, fixture in zip(ranked["basalt"]["input_scores"], flow_cases, strict=True):
            assert native["text"] == fixture["variant"]
            assert native["input_token_count"] == len(fixture["ids"])
            assert [[t["position"], t["token_id"], t["section"]] for t in native["tokens"]] == fixture["spans"]
    return {"order": order, "max_adjusted_logp_delta_vs_handoff": max_adjusted_delta}


def run(args):
    handoff = read_json(args.handoff / "fixtures.json")
    comparison = read_json(args.handoff / "comparison.json")
    fixture = handoff["flow_request"]
    request = {
        "candidates": fixture["texts"], "target": fixture["target"], "intent": fixture["intent"],
        "left": handoff["flow_prefix"], "right": handoff["flow_suffix"],
        "strength": fixture["rhyme_strength"], "target_syllables": fixture["target_syllables"],
    }
    config = read_json(args.config)
    gpu = config.get("gpu", 0)
    scratch = Path(config["scratch_dir"]).expanduser()
    if not scratch.is_absolute():
        scratch = args.config.resolve().parent / scratch
    scratch.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=False)
    env = os.environ | {"FLOW_SCORE_BASALT_CONFIG": str(args.config.resolve())}
    report = {"input": request, "models": {}}
    with TemporaryDirectory(prefix="verify-", dir=scratch) as scratch_test:
        # Keep relative path resolution identical in the production and warm-test configs.
        for field in ("runtime_dir", "cuda_bin", "scratch_dir"):
            if config.get(field) is not None:
                config[field] = str((args.config.resolve().parent / Path(config[field]).expanduser()).resolve())
        config["models"] = {
            name: str((args.config.resolve().parent / Path(path).expanduser()).resolve())
            for name, path in config["models"].items()
        }
        warm = Path(scratch_test) / "warm.json"
        denied = Path(scratch_test) / "denied.json"
        write_json(warm, config | {"idle_seconds": 8})
        write_json(denied, config | {"min_free_mib": 1000000})
        for short in args.model or ("12b", "26b"):
            body = request | {"scoring_backend": f"basalt-gemma4-{short}"}
            print(f"{short}: running cold CLI and warm MCP in sequence", flush=True)
            cli_trace = args.out / f"gpu-cli-{short}.txt"
            with gpu_trace(cli_trace, gpu):
                cold_cli = cli(body, env)
            assert cold_cli["response"]["ok"], cold_cli["response"]
            mcp_trace = args.out / f"gpu-mcp-{short}.txt"
            with gpu_trace(mcp_trace, gpu):
                calls = asyncio.run(mcp(body, env | {"FLOW_SCORE_BASALT_CONFIG": str(warm)}))
            reference = comparison["models"][short]["flow"]["optimized"]
            parity = check([cold_cli, calls["first"], *calls["hot"]], handoff, reference)
            assert not result(cold_cli)["basalt"]["runtime"]["warm"]
            assert not result(calls["first"])["basalt"]["runtime"]["warm"]
            hot = [result(call)["basalt"] for call in calls["hot"]]
            assert all(evidence["runtime"]["warm"] for evidence in hot)
            assert all(row["prefix_tokens_reused"] == 71 for evidence in hot for row in evidence["input_scores"])
            left_context, right_context = map(result, calls["context_only"])
            assert meter_and_rhyme(left_context) == meter_and_rhyme(right_context) == meter_and_rhyme(result(cold_cli))
            left_scores, right_scores = (response["basalt"]["input_scores"] for response in (left_context, right_context))
            assert all(a["right"]["tokens"] and b["right"]["tokens"] for a, b in zip(left_scores, right_scores))
            assert any(a["right"]["mean_logp"] != b["right"]["mean_logp"] for a, b in zip(left_scores, right_scores))
            report["models"][short] = {
                **parity, "cli": cold_cli, "mcp": calls,
                "mcp_hot_wall_median_ms": median(call["wall_ms"] for call in calls["hot"]),
                "mcp_hot_score_median_ms": median(row["runtime"]["score_batch_ms"] for row in hot),
                "gpu_mib_sampled_peak": {"cli": peak_mib(cli_trace), "mcp": peak_mib(mcp_trace)},
            }
            write_json(args.out / f"{short}.json", report["models"][short])
        guard_model = "26b" if "26b" in report["models"] else "12b"
        report["failure"] = cli(
            request | {"scoring_backend": f"basalt-gemma4-{guard_model}"},
            env | {"FLOW_SCORE_BASALT_CONFIG": str(denied)},
        )
        error = report["failure"]["response"].get("error", {})
        assert error.get("code") == "operation_failed" and "MiB free" in error["message"], error
    write_json(args.out / "integration.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", choices=("12b", "26b"), action="append", help="Check only the specified model.")
    run(parser.parse_args())
