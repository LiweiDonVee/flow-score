"""Cross-transport acceptance on a real 243-note song. No model or DAW required.

Use a fresh output directory. Source JSON and optional original dry WAV are only read.
The selected note is located by index; no private text or absolute source path is embedded.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import anyio
import numpy as np
import soundfile as sf

from verify_release import call, connect, digest, environment, launcher, run_cli, save


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def require(value, message):
    if not value:
        raise ValueError(message)


def compact_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def local_request(pin, note, key, pitch, other=None):
    alternatives = [{"id": "pitch-" + str(pitch),
                     "edits": [{"op": "set_pitch", "note_id": note, "midi_pitch": pitch}]}]
    if other:
        alternatives.append({"id": "out-of-scope", "edits": [
            *alternatives[0]["edits"], {"op": "set_pitch", "note_id": other["id"],
                                       "midi_pitch": (other["midi_pitch"] + 1) % 128}]})
    return {"revision_sha256": pin, "scope": [key], "alternatives": alternatives,
            "mode": "score", "backend": "formant", "require_renderable": True, "require_backend_change": True,
            "policy": {"hard": [
                {"id": "shape", "kind": "keep_occurrences",
                 "fields": ["start", "duration", "order", "pronunciation", "binding"]},
                {"id": "others", "kind": "keep_occurrences", "exclude_ids": [key], "fields": ["pitch"]},
                {"id": "one", "kind": "require_effect", "occurrence_ids": [key], "effect": "pitch"},
                {"id": "size", "kind": "count", "track": "melody", "count": 243},
                {"id": "coverage", "kind": "require_sung_coverage"},
                {"id": "order", "kind": "require_sung_order"},
                {"id": "syllables", "kind": "count", "track": "syllables", "count": 243},
                {"id": "once-each", "kind": "sung_count", "count": 1},
            ]}}


async def verify(args):
    args.output.mkdir(parents=True, exist_ok=False)
    args.scratch.mkdir(parents=True, exist_ok=False)
    env = environment(args.scratch) | {"PYTHONPATH": "", "PYTHONUTF8": "1"}
    project = args.output / "song.flow.sqlite"
    base_file = file_hash(args.source)
    original = json.loads(args.source.read_text(encoding="utf-8-sig"))
    original = original.get("result", original)
    doc = original.get("document", original)
    require(len(doc["melody"]) == 243 and len(doc["alignments"]) == 243, "Need the complete 243 note document")
    note = doc["melody"][args.index]
    link, = [link for link in doc["alignments"] if note["id"] in link["note_ids"]]
    score_pin = digest(doc)
    timings = []
    matches = []
    report = {"input_sha256": base_file, "index_one_based": args.index+1, "note_id": note["id"],
              "occurrence_id": link["id"], "cli_mcp_equal": matches, "calls": timings, "versions": [],
              "listening_review": "pending", "native_fl_render": "not_run"}
    cli = [launcher("flow-score")]
    async with connect([launcher("flow-score-mcp")], env) as session:
        tools = await session.list_tools()
        names = {tool.name for tool in tools.tools}
        report["gen3_tools"] = sorted(t for t in names if t.startswith("flow_score_gen3_"))
        require("flow_score_gen3_revise" in names and "flow_score_gen2_revise" in names and
                "flow_score_write" in names, "Missing generation or compatibility routes")

        async def invoke(transport, op, request):
            payload = {"project_path": str(project), **request}
            start = perf_counter()
            command = "gen3-" + op
            if transport == "cli":
                result = run_cli(cli, command, payload, env)
            else:
                result = await call(session, command, payload)
            timings.append({"transport": transport, "operation": command, "request_bytes": compact_size(payload),
                            "result_bytes": compact_size(result), "seconds": round(perf_counter() - start, 5)})
            print(transport, command, timings[-1]["seconds"], flush=True)
            return result

        async def both(op, request, first="cli"):
            first_result = await invoke(first, op, request)
            second = await invoke("mcp" if first == "cli" else "cli", op, request)
            require(first_result == second, f"CLI/MCP mismatch on {op}")
            matches.append({"operation": op, "result_sha256": digest(first_result)})
            return first_result

        imported = await invoke("cli", "import", {"source_path": str(args.source), "source_sha256": base_file})
        require(imported["document_sha256"] == score_pin, "Import changed the Gen 2 document")
        report["counts"] = imported["counts"]
        root = imported["revision_sha256"]
        item, = (await both("inspect", {"revision_sha256": root, "occurrence_ids": [link["id"]]}))["occurrences"]
        first = item["notes"][0]["start_sample"]
        last = item["notes"][0]["end_sample"]
        report["sample_range"] = [first, last]
        pitch = note["midi_pitch"]
        step = 1 if pitch <= 80 else -1
        versions = [root]
        for index, value in enumerate([pitch+step, pitch+2*step], start=1):
            op = local_request(versions[-1], note["id"], link["id"], value, doc["melody"][0] if index == 1 else None)
            response = await both("revise", op, first="cli" if index == 1 else "mcp")
            save(args.output / f"round-{index}.json", {"request": op, "result": response})
            accepted = response["candidates"][0]
            require(accepted["status"] == "eligible", "Edit unexpectedly rejected")
            require(accepted["scope"]["outside_before"] == accepted["scope"]["outside_after"], "Scope violated")
            require(accepted["effect"]["changed_unit_ids"] == ["slot:" + link["slot_id"]], "Other inputs changed")
            require(accepted["diff"]["unchanged_counts"]["melody"] == 242, "Expected 242 untouched notes")
            if index == 1:
                rejected = response["candidates"][1]
                require(rejected["status"] == "rejected" and "outside_scope" in rejected["failures"]
                        and "revision_sha256" not in rejected, "Off-scope control was not blocked")
                report["negative_control"] = rejected["failures"]
            versions.append(accepted["revision_sha256"])

        history = await both("history", {})
        require(history["total"] == 3, "A rejected or repeated candidate was persisted")
        require([r["revision_sha256"] for r in history["revisions"]] == versions[::-1], "Unstable lineage")
        require([r["parent_revision_sha256"] for r in history["revisions"]] == [versions[1], root, None],
                "Continuation did not use the selected parent")
        save(args.output / "history.json", history)
        review = await both("compare", {"revision_sha256": versions[2], "baseline_sha256": root,
            **{k: v for k, v in op.items() if k not in ("revision_sha256", "alternatives")}})
        require(review["eligible"], "Root to final invariants failed")
        save(args.output / "final-vs-original.json", review)
        checked = await both("assess", {"revision_sha256": versions[2], "baseline_sha256": root,
            "occurrence_ids": [link["id"]],
            **{k: v for k, v in op.items() if k not in ("revision_sha256", "alternatives")}})
        require(all(checked[k] == review[k] for k in review), "Assessment and comparison decisions disagree")
        coverage = checked["facts"]["coverage"]
        require(coverage["known_syllables"] == coverage["covered_syllables"]
                == coverage["projected_occurrences"] == 243 and not coverage["repeated_syllables"]
                and not coverage["order_inversions"], "Incomplete or reordered vocal projection")
        save(args.output / "assessment.json", checked)
        report["coverage"] = coverage
        vocal = {"revision_sha256": root, "mode": "score", "backend": "soulx-singer"}
        singer = await both("compile", vocal | {"soulx": {"grouping": "continuous", "short_notes": "strict"}})
        require(singer["summary"]["short_note_count"] == 28 and not singer["ready"], "Missing short notes")
        report["soulx_strict"] = singer["summary"]
        save(args.output / "soulx-preflight.json", singer)
        adapted = await both("compile", vocal)
        require(adapted["ready"] and adapted["summary"]["note_count"] == 243
                and set(adapted["compact_note_ids"]) == {x["note_id"] for x in singer["issues"]
                                                       if x["code"] == "note_too_short"},
                "Default SoulX projection did not preserve every short note")
        report["soulx_preflight"] = adapted["summary"]
        save(args.output / "soulx-adapted.json", adapted)
        original_pcm = previous_pcm = None
        previous_doc = doc
        for i, pin in enumerate(versions):
            ref = {"revision_sha256": pin}
            version = {"revision_sha256": pin, "midi_pitch": pitch + i*step}
            json_path = args.output / f"v{i}.song.json"
            await invoke("mcp", "export", ref | {"output_path": str(json_path)})
            current = json.loads(json_path.read_bytes())
            reconstructed = current["song"]
            reconstructed["schema_version"] = "2.0"
            reconstructed["alignments"] = reconstructed.pop("occurrences")
            expected = deepcopy(doc)
            expected["melody"][args.index]["midi_pitch"] = pitch + i*step
            if i:
                expected["revision"] = doc["revision"] + i
                expected["parent_sha256"] = digest(previous_doc)
            require(expected == reconstructed, "Independent full song comparison failed")
            previous_doc = reconstructed
            if i == 0:
                base_meta = current["metadata"]
            require(current["metadata"] == base_meta, "Sidecar evidence changed")
            version["song_export_sha256"] = file_hash(json_path)
            wav_path = args.output / f"v{i}-guide.wav"
            render = await invoke("cli" if i == 1 else "mcp", "render", ref | {
                "mode": "score", "backend": "formant", "output_path": str(wav_path)})
            receipt = args.output / f"v{i}-render.json"
            save(receipt, render)
            placement = await invoke("mcp", "handoff", ref | {"receipt_path": str(receipt), "ppq": 96})
            require(placement["status"] == "assets_verified" and placement["dry"]["start_tick"] == 0,
                    "Dry timeline changed")
            signal, rate = sf.read(wav_path, dtype="int16")
            require(signal.ndim == 1 and rate == doc["clock"]["sample_rate_hz"] and
                    len(signal) == doc["clock"]["duration_samples"], "Dry audio clock mismatch")
            version.update(wav_sha256=file_hash(wav_path), frames=len(signal), rate=rate,
                           dry_ticks=placement["dry"]["length_tick"], target_sample_zero=placement["dry"]["start_tick"])
            if i == 0:
                original_pcm = signal
                if args.original_wav:
                    require(version["wav_sha256"] == file_hash(args.original_wav), "Original reference guide mismatch")
                    report["original_guide_byte_identical"] = True
            else:
                for key, base in (("vs_root", original_pcm), ("vs_parent", previous_pcm)):
                    changed = np.flatnonzero(signal != base)
                    require(len(changed) and first <= changed[0] <= changed[-1] < last,
                            f"Unexpected PCM changes {key}")
                    version[key] = {"changed_samples": len(changed), "outside_changed": 0,
                                    "first_changed": int(changed[0]), "last_changed": int(changed[-1])}
            previous_pcm = signal
            report["versions"].append(version)
        reopened = await invoke("cli", "inspect", {"revision_sha256": root, "occurrence_ids": [link["id"]]})
        require(reopened["occurrences"][0] == item and file_hash(args.source) == base_file, "Original changed")
        report["source_unchanged"] = True
        report["result"] = "passed"
        save(args.output / "verification.json", report)
        print("passed", report["note_id"], report["sample_range"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--original-wav", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--index", type=int, default=121)
    anyio.run(verify, parser.parse_args())
