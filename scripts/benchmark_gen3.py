"""Benchmark an equivalent single-note edit after verify_gen3.py, with fresh output branches."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
from time import perf_counter

import anyio

from flow_score.gen3.store import project
from verify_release import call, connect, digest, environment, launcher, run_cli


def read(file):
    return json.loads(file.read_bytes())


def document(portable):
    doc = portable["song"].copy()
    doc["schema_version"] = "2.0"
    doc["alignments"] = doc.pop("occurrences")
    return doc


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


async def measure(args):
    root = args.scratch.resolve()
    root.mkdir(parents=True, exist_ok=False)
    original = read(args.song / "v0.song.json")
    expected = read(args.song / "v1.song.json")
    previous = document(original)
    updated = document(expected)
    changed, = [n for n, old in zip(updated["melody"], previous["melody"]) if old != n]
    old_cli = args.old_bin / launcher("flow-score").name
    new_cli = launcher("flow-score")
    old_mcp = args.old_bin / launcher("flow-score-mcp").name
    new_mcp = launcher("flow-score-mcp")
    env = environment(root) | {"PYTHONPATH": "", "PYTHONUTF8": "1"}
    template = root / "base.flow.sqlite"
    installed = run_cli([new_cli], "gen3-import", {"project_path": str(template),
                        "source_path": str((args.song / "v0.song.json").resolve())}, env)
    assert installed["revision_sha256"] == original["revision_sha256"]
    rows = []
    async with connect([old_mcp], env) as old, connect([new_mcp], env) as new:
        versions = [(await call(client, "capabilities", {}))["version"] for client in (old, new)]

        async def run(generation, transport, trial):
            candidate = root / f"{transport}-{trial:02d}.flow.sqlite"
            modern = generation == 3
            if modern:
                # Prepared outside the timer, in a closed database with only the baseline.
                copyfile(template, candidate)
                req = {"project_path": str(candidate), "revision_sha256": original["revision_sha256"],
                       "alternatives": [{"id": "up", "edits": [{"op": "set_pitch", "note_id": changed["id"],
                                                                 "midi_pitch": changed["midi_pitch"]}]}]}
            else:
                req = {"document": previous, "base_sha256": digest(previous),
                       "alternatives": [{"id": "up", "edits": [{"op": "put_melody", "value": changed}]}]}
            command = f"gen{generation}-revise"
            start = perf_counter()
            if transport == "cli":
                response = run_cli([new_cli if modern else old_cli], command, req, env)
            else:
                response = await call(new if modern else old, command, req)
            elapsed = perf_counter() - start
            result, = response["candidates"]
            assert result["status"] == "eligible"
            if modern:
                assert result["revision_sha256"] == expected["revision_sha256"]
                with project(str(candidate)) as db:
                    assert db.history(0, 3)["total"] == 2
                    assert db.read(result["revision_sha256"]).portable() == expected
            else:
                assert result["document"] == updated
            if trial:
                rows.append(dict(generation=generation, transport=transport, trial=trial,
                                 seconds=round(elapsed, 6), request_json_bytes=size(req),
                                 result_json_bytes=size(response)))

        for g in (2, 3):
            await run(g, "mcp", 0)
        for transport in ("cli", "mcp"):
            for trial in range(1, args.rounds + 1):
                for g in ((2, 3) if trial % 2 else (3, 2)):
                    await run(g, transport, trial)
    summary = []
    for transport in ("cli", "mcp"):
        for g in (2, 3):
            sample = [r for r in rows if r["generation"] == g and r["transport"] == transport]
            summary.append(dict(generation=g, transport=transport, median_s=median(r["seconds"] for r in sample),
                                request_json_bytes=sample[0]["request_json_bytes"],
                                result_json_bytes=sample[0]["result_json_bytes"]))
    result = {"versions": versions, "rounds": args.rounds, "note_id": changed["id"], "summary": summary,
              "verified_document_sha256": digest(updated), "times": rows,
              "method": "Fresh CLI processes, warm MCP stdio, alternating order. One edit, no optional policy. "
                        "Gen 3 writes a fresh child on disk. Gen 2 returns the whole updated document. "
                        "Sizes are compact JSON payloads, excluding transport framing and status envelopes."}
    with args.output.open("x", encoding="utf-8") as report:
        json.dump(result, report, ensure_ascii=False, indent=2)
    print(json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("song", "scratch", "old-bin", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    config = parser.parse_args()
    if config.rounds < 1 or config.output.exists():
        parser.error("Require a positive trial count and a new report file")
    anyio.run(measure, config)
