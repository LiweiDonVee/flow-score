"""Verify one real-audio editing and audition path or time seed-flow across two wheels."""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import os
from statistics import median
import subprocess
import sys
from time import perf_counter
import zipfile

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def launcher(program):
    return Path(sys.executable).with_name(program + (".exe" if os.name == "nt" else ""))


def run_cli(command, operation, request, environment):
    proc = subprocess.run([*map(str, command), operation, "--input", "-"],
                          input=json.dumps(request).encode(), capture_output=True,
                          env=os.environ | environment, timeout=140)
    if proc.returncode:
        raise RuntimeError(proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace"))
    response = json.loads(proc.stdout)
    assert response["ok"], response
    return response["result"]


@asynccontextmanager
async def connect(command, environment):
    params = StdioServerParameters(command=str(command[0]), args=list(command[1:]), env=environment)
    async with stdio_client(params) as streams:
        async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=120)) as client:
            await client.initialize()
            yield client


async def call(client, operation, request):
    reply = await client.call_tool("flow_score_" + operation.replace("-", "_"), {"request": request})
    assert not reply.isError and reply.structuredContent["ok"], reply
    return reply.structuredContent["result"]


def environment(scratch):
    temp = scratch / "tmp"
    temp.mkdir()
    return {"TEMP": str(temp), "TMP": str(temp), "NUMBA_CACHE_DIR": str(scratch / "numba"),
            "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1"}


async def smoke(args):
    out = args.scratch
    env = environment(out)
    cli = [launcher("flow-score")]
    steps = {}
    async with connect([launcher("flow-score-mcp")], env) as mcp:
        async def both(operation, request, other=None):
            first = run_cli(cli, operation, request, env)
            second = await call(mcp, operation, other if other is not None else request)
            if other:
                second["audio"]["path"] = first["audio"]["path"]
            assert first == second, operation
            steps[operation] = digest(first)
            return first

        version = (await both("capabilities", {}))["version"]
        clock = {"bpm": 120, "downbeat_sec": 0}
        new_request = {"id": "released-public-voice", "clock": clock}
        if args.beat is not None:
            new_request["beat_path"] = str(args.beat)
        blank = (await both("new", new_request))["score"]
        heard = (await both("analyze", {"score": blank, "audio_path": str(args.wav),
                                       "include_pitch": True, "take_id": "public-voice"}))["score"]
        take, = heard["observations"]
        ends = 0.0
        selected = []
        for item in take["events"]:
            start, stop = item["peak_sec"], item["offset_sec"]
            if stop is not None and stop - start > .03 and start >= ends:
                selected.append(item["id"])
                ends = stop
            if len(selected) == 4:
                break
        assert len(selected) >= 2
        seeded = await both("seed-flow", {"score": heard, "take_id": take["id"], "event_ids": selected,
                                         "include_melody": True})
        assert seeded["score"]["melody"]
        patch = {"op": "patch", "track": "flow", "id": seeded["created_slot_ids"][0], "changes": {"gain": .62}}
        edited = await both("revise", {"score": seeded["score"], "alternatives": [{"id": "preview-level", "edits": [patch]}]})
        candidate, = edited["candidates"]
        score = candidate["score"]
        assert candidate["status"] == "eligible" and score["parent_sha256"] == seeded["score_sha256"]
        assert score["observations"][0]["native_prosody"] == take["native_prosody"]
        cli_path, mcp_path = out / "preview.wav", out / "preview.mcp.wav"
        preview = await both("render", {"score": score, "output_path": str(cli_path)},
                             {"score": score, "output_path": str(mcp_path)})
        assert preview["audio"]["peak_linear"] > 0 and preview["audio"]["start_sec"] == 0
        assert cli_path.read_bytes() == mcp_path.read_bytes()
    save(out / "score.json", score)
    save(out / "receipt.json", {
        "version": version, "wav_sha256": take["audio"]["sha256"], "selected_event_ids": selected,
        "pitch_frames": len(take["pitch"]), "melody_events": len(score["melody"]),
        "parent_score_sha256": score["parent_sha256"], "score_sha256": preview["score_sha256"],
        "render_sha256": preview["audio"]["sha256"], "audio_frames": preview["audio"]["frames"],
        "equal_cli_mcp_results": steps, "listening_review": "pending",
    })
    print(f"{version} real WAV → editable Score → byte-identical CLI/MCP dry WAV", flush=True)


async def benchmark(args):
    out = args.scratch
    base = environment(out)
    setups = {}
    for label, wheel in (("before", args.before), ("after", args.after)):
        source = out / label
        with zipfile.ZipFile(wheel) as package:
            package.extractall(source)
        setups[label] = base | {"PYTHONPATH": str(source)}
    cli = [sys.executable, "-B", "-m", "flow_score"]
    server = [sys.executable, "-B", "-m", "flow_score.server"]
    versions = {label: run_cli(cli, "capabilities", {}, env)["version"] for label, env in setups.items()}
    assert versions["before"] != versions["after"], versions
    source = run_cli(cli, "analyze", {"score": {"id": "pitch-timing-benchmark"}, "audio_path": str(args.wav),
                                     "take_id": "public", "include_pitch": True}, setups["before"])["score"]
    take, = source["observations"]
    request = {"score": source, "take_id": take["id"], "include_melody": True}
    old = run_cli(cli, "seed-flow", request, setups["before"])
    new = run_cli(cli, "seed-flow", request, setups["after"])
    assert old == new
    expected = digest(old)
    times = {"before": [], "after": []}
    async with connect(server, setups["before"]) as before, connect(server, setups["after"]) as after:
        clients = {"before": before, "after": after}
        for i in range(args.samples + 1):
            order = ("before", "after") if i % 2 == 0 else ("after", "before")
            for label in order:
                start = perf_counter()
                result = await call(clients[label], "seed-flow", request)
                elapsed_ms = (perf_counter() - start) * 1000
                assert digest(result) == expected
                if i:
                    times[label].append(elapsed_ms)
    before_ms, after_ms = median(times["before"]), median(times["after"])
    save(out / "timing.json", {
        "operation": "seed-flow(include_melody=true)",
        "route": "warm MCP stdio round trip, one discarded warm-up per version, alternating order",
        "before_wheel": args.before.name, "after_wheel": args.after.name,
        "versions": versions,
        "fixture_audio_sha256": take["audio"]["sha256"], "observed_events": len(take["events"]),
        "observed_pitch_frames": len(take["pitch"]), "created_melody_events": len(new["score"]["melody"]),
        "request_sha256": digest(request), "identical_result_sha256": expected,
        "exact_equal_on_cli_and_every_mcp_call": True,
        "before_median_ms": before_ms, "after_median_ms": after_ms, "speedup": before_ms / after_ms,
        "samples_ms": times,
    })
    print(f"Same CLI/MCP result on {len(take['events'])} events and {len(take['pitch'])} frames; "
          f"median {before_ms:.2f} → {after_ms:.2f} ms", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_subparsers(dest="mode", required=True)
    for name in ("smoke", "benchmark"):
        route = mode.add_parser(name)
        route.add_argument("--scratch", type=Path, required=True)
        route.add_argument("--wav", type=Path, required=True)
        if name == "smoke":
            route.add_argument("--beat", type=Path)
        else:
            route.add_argument("--before", type=Path, required=True)
            route.add_argument("--after", type=Path, required=True)
            route.add_argument("--samples", type=int, choices=range(3, 12), default=7)
    args = parser.parse_args()
    for field in ("scratch", "wav", "beat", "before", "after"):
        value = getattr(args, field, None)
        if value is not None:
            setattr(args, field, value.resolve())
    args.scratch.mkdir(parents=True, exist_ok=False)
    anyio.run(smoke if args.mode == "smoke" else benchmark, args)
