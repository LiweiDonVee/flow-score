"""Exercise both Gen 2 creation routes with the installed CLI launchers and MCP stdio."""

from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path

import anyio
import numpy as np
import soundfile as sf

from verify_release import call, connect, digest, environment, launcher, run_cli, save


RATE = 48000
BPM = 96
QUARTER = 30000
FRAMES = 9 * QUARTER
DOWNBEAT = QUARTER
TAKE_ZERO = 18000
MOVE_SAMPLES = 3840
CLOCK = {"sample_rate_hz": RATE, "bpm": BPM, "downbeat_sample": DOWNBEAT, "meter_numerator": 2}
TEXT = "slow night falls"


def write_beat(path: Path) -> None:
    """Create an original kick, backbeat and hat part with an audible pickup."""
    beat = np.zeros(FRAMES, dtype=float)
    rng = np.random.default_rng(32)
    short = np.arange(round(.09 * RATE)) / RATE
    kick_time = np.arange(round(.19 * RATE)) / RATE
    kick = .3 * np.sin(2 * np.pi * (48 * kick_time + 2.3 * (1 - np.exp(-28 * kick_time))))
    kick *= np.exp(-22 * kick_time)
    snare = .11 * rng.standard_normal(short.size) * np.exp(-52 * short)
    hat = .04 * np.diff(rng.standard_normal(short.size + 1)) * np.exp(-100 * short)
    for index in range(18):
        start = index * QUARTER // 2
        beat[start:start + hat.size] += hat
        if index % 4 == 2:
            beat[start:start + kick.size] += kick
        if index % 4 == 0:
            beat[start:start + snare.size] += snare
    sf.write(path, beat, RATE, subtype="PCM_24")


def beats(start: str, length: str) -> dict:
    return {"kind": "beats", "start_beat": start, "length_beats": length}


def alternative(identifier: str, edits: list[dict], preserve: list[str] | None = None) -> dict:
    return {"id": identifier, "edits": edits, "preserve": preserve or []}


def revision_request(base: dict, *choices: dict) -> dict:
    return {"document": base["document"], "base_sha256": base["document_sha256"], "alternatives": list(choices)}


def chosen(result: dict) -> dict:
    row, = result["candidates"]
    assert row["status"] == "eligible", row
    return row


def change_word(line: dict, word_index: int, replacement: str, link_id: str) -> dict:
    word = line["words"][word_index]
    return {"op": "replace_text", "line_id": line["id"], "start": word["start"], "end": word["end"],
            "text": replacement, "rebind": [{"alignment_id": link_id, "word_index": 0, "syllable_index": 0}]}


def move_slot(slot: dict) -> dict:
    updated = deepcopy(slot)
    span = updated["timing"]
    key = "start_sample" if span["kind"] == "samples" else "offset_samples"
    span[key] = span.get(key, 0) + MOVE_SAMPLES
    return {"op": "put_flow", "value": updated}


def take_candidates(analysis: dict) -> list[str]:
    selected, end = [], 0
    for candidate in analysis["candidates"]:
        start, stop = candidate["project_peak_sample"], candidate["project_offset_sample"]
        if stop and start >= end and stop <= FRAMES and stop - start >= round(.12 * RATE):
            selected.append(candidate["id"])
            end = stop
            if len(selected) == 3:
                return selected
    raise ValueError("The demo needs three non-overlapping recording candidates of at least 120 ms")


async def verify(args):
    root = args.output
    setup = environment(args.scratch)
    setup["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    cli = [launcher("flow-score")]
    steps = {}
    beat = root / "beat.wav"
    write_beat(beat)

    def run(operation: str, request: dict) -> dict:
        return run_cli(cli, operation, request, setup)

    async with connect([launcher("flow-score-mcp")], setup) as mcp:
        async def both(label: str, operation: str, request: dict, mcp_request: dict | None = None) -> dict:
            first = run(operation, request)
            second = await call(mcp, operation, mcp_request or request)
            if mcp_request:
                second["audio"]["path"] = first["audio"]["path"]
            assert first == second, label
            steps[label] = digest(first)
            return first

        def handoff_request(planned: dict, rendered: dict) -> dict:
            return {**planned, "render_receipt": rendered, "ppq": 96, "zero_tick": 96}

        async def render(directory: Path, name: str, document: dict, mode: str = "performance",
                         parity: bool = False) -> tuple[dict, dict]:
            request = {"document": document, "mode": mode, "unbound": "error"}
            planned = await both(directory.name + "-" + name, "gen2-plan", request) if parity else run("gen2-plan", request)
            render_request = {"plan": planned["plan"], "plan_sha256": planned["plan_sha256"],
                              "output_path": str(directory / f"{name}.wav")}
            if parity:
                other = render_request | {"output_path": str(args.scratch / f"{directory.name}-mcp.wav")}
                rendered = await both(directory.name + "-wav", "gen2-render", render_request, other)
                assert Path(render_request["output_path"]).read_bytes() == Path(other["output_path"]).read_bytes()
            else:
                rendered = run("gen2-render", render_request)
            assert rendered["audio"]["start_sample"] == 0 and rendered["audio"]["frames"] == FRAMES
            save(directory / f"{name}.plan.json", planned)
            save(directory / f"{name}.render.json", rendered)
            return planned, rendered

        async def exercise(directory: Path, draft: dict) -> dict:
            doc = draft["document"]
            doc_links = {edge["slot_id"]: edge for edge in doc["alignments"]}
            line = doc["lyrics"][0]
            if doc["flow"][0]["id"] not in doc_links:
                doc_links = {slot["id"]: {"id": f"link-{index}", "slot_id": slot["id"],
                                          "note_ids": [doc["melody"][index]["id"]]}
                             for index, slot in enumerate(doc["flow"])}
            bound = [doc_links[slot["id"]] | {"syllable_id": word["syllables"][0]["id"]}
                     for slot, word in zip(doc["flow"], line["words"], strict=True)]
            base = chosen(run("gen2-revise", revision_request(draft, alternative(
                "align", [{"op": "put_alignment", "value": link} for link in bound], ["lyrics", "flow", "melody"],
            ))))
            save(directory / "draft.json", draft)
            save(directory / "baseline.json", base)
            doc = base["document"]
            line = doc["lyrics"][0]
            first = change_word(line, 0, "still", bound[0]["id"])
            moved = move_slot(doc["flow"][1])
            decisions = await both(directory.name + "-edits", "gen2-revise", revision_request(
                base, alternative("lyrics-only", [first], ["flow", "melody"]),
                alternative("flow-only", [moved], ["lyrics", "melody", "alignments"]),
                alternative("reject-rebind-omission", [first | {"rebind": []}], ["flow"]),
            ))
            text_only, flow_only, rejected = decisions["candidates"]
            assert rejected["status"] == "rejected" and rejected["code"] == "unresolved_lyric_anchors"
            edited_line = text_only["document"]["lyrics"][0]
            combined = chosen(run("gen2-revise", revision_request(text_only, alternative(
                "lyrics-and-flow", [change_word(edited_line, 2, "calls", bound[2]["id"]), moved], ["melody"],
            ))))
            assert combined["document"]["parent_sha256"] == text_only["document_sha256"]
            for candidate in (text_only, flow_only, combined):
                assert candidate["status"] == "eligible"
                updated = candidate["document"]
                assert updated["lyrics"][0]["words"][1]["syllables"] == line["words"][1]["syllables"]
                same_link = next(link for link in updated["alignments"] if link["id"] == bound[1]["id"])
                assert same_link["syllable_id"] == bound[1]["syllable_id"]
                assert updated["takes"] == doc["takes"]
            assert text_only["document"]["flow"] == doc["flow"]
            assert flow_only["document"]["lyrics"] == doc["lyrics"]
            save(directory / "candidates.json", decisions)
            save(directory / "continuation.json", combined)

            _, original = await render(directory, "baseline", doc)
            _, text_render = await render(directory, "lyrics-only", text_only["document"])
            await render(directory, "flow-only", flow_only["document"])
            plan, final = await render(directory, "combined", combined["document"], parity=directory.name == "design")
            score, _ = await render(directory, "combined-score", combined["document"], "score")
            performance_unit = next(unit for unit in plan["plan"]["units"] if unit["syllable_id"] == bound[1]["syllable_id"])
            score_unit = next(unit for unit in score["plan"]["units"] if unit["syllable_id"] == bound[1]["syllable_id"])
            assert performance_unit["start_sample"] - score_unit["start_sample"] == MOVE_SAMPLES
            assert performance_unit["pitches"] and performance_unit["pitches"][0]["start_sample"] == performance_unit["start_sample"]
            old_pcm_start, new_pcm_start = (
                next(row for row in receipt["readback"] if row["syllable_id"] == bound[1]["syllable_id"])
                ["pcm_activity_sample_range"][0] for receipt in (text_render, final)
            )
            assert new_pcm_start - old_pcm_start == MOVE_SAMPLES

            request = handoff_request(plan, final)
            placement = await both(directory.name + "-handoff", "gen2-handoff", request)
            assert placement["sample_zero_tick"] == 96 and placement["reference_downbeat_tick"] == 192
            stale = await mcp.call_tool("flow_score_gen2_handoff", {"request": request | {"render_receipt": original}})
            assert not stale.structuredContent["ok"]
            assert "different document revision" in stale.structuredContent["error"]["message"]
            save(directory / "stale-handoff.json", stale.structuredContent)
            save(directory / "handoff.json", placement)
            return {"final_document_sha256": combined["document_sha256"], "parent_sha256": combined["document"]["parent_sha256"],
                    "sample_zero_tick": 96, "reference_downbeat_tick": 192,
                    "plan_sha256": plan["plan_sha256"], "wav_sha256": final["audio"]["sha256"],
                    "preserved_syllable_id": bound[1]["syllable_id"],
                    "performance_note_sample": performance_unit["start_sample"],
                    "score_note_sample": score_unit["start_sample"], "pcm_shift_samples": new_pcm_start - old_pcm_start}

        new = {"clock": CLOCK, "beat_path": str(beat)}
        hummed = root / "humming"
        hummed.mkdir()
        untitled = run("gen2-new", new | {"id": "hummed-song"})
        analysis = run("gen2-analyze", {"document": untitled["document"], "audio_path": str(args.hum),
                                       "analysis_path": str(hummed / "take-analysis.json"), "take_id": "hum",
                                       "recording_zero_sample": TAKE_ZERO, "include_pitch": True})
        save(hummed / "extraction.json", analysis)
        seeded = run("gen2-adopt", {"document": untitled["document"], "base_sha256": untitled["document_sha256"],
                                    "analysis_path": analysis["analysis_path"], "analysis_sha256": analysis["analysis_sha256"],
                                    "event_ids": take_candidates(analysis), "pitch_projection": "median-midi"})
        assert len(seeded["document"]["melody"]) == 3, seeded["adopted"]
        save(hummed / "adoption.json", seeded)
        draft = chosen(run("gen2-revise", revision_request(seeded, alternative("add-lyrics", [
            {"op": "add_lyric", "value": {"id": "line", "text": TEXT}},
        ]))))
        humming = await exercise(hummed, draft)

        designed = root / "design"
        designed.mkdir()
        spans = [beats("0", "2/5"), beats("1/2", "2/5"), beats("5/4", "2/5")]
        draft = run("gen2-new", new | {"id": "designed-song", "lyrics": [{"id": "line", "text": TEXT}],
                                      "flow": [{"id": f"slot-{i}", "timing": span} for i, span in enumerate(spans)],
                                      "melody": [{"id": f"note-{i}", "timing": span, "midi_pitch": pitch}
                                                 for i, (span, pitch) in enumerate(zip(spans, [62, 65, 67], strict=True))]})
        design = await exercise(designed, draft)

    save(root / "verification.json", {"humming": humming, "design": design, "equal_cli_mcp_results": steps,
                                     "same_beat": str(beat), "sample_rate_hz": RATE, "frames": FRAMES,
                                     "tempo_bpm": BPM, "meter": [2, 4], "listening_review": "pending"})
    print(f"Two real CLI/MCP routes verified in {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hum", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    settings = parser.parse_args()
    settings.hum = settings.hum.resolve(strict=True)
    settings.output = settings.output.resolve()
    settings.scratch = settings.scratch.resolve()
    settings.output.mkdir(parents=True, exist_ok=False)
    settings.scratch.mkdir(parents=True, exist_ok=False)
    anyio.run(verify, settings)
