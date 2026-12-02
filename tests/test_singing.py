from copy import deepcopy
from pathlib import Path
import json

from flow_score.core import execute
from flow_score.singing import SingingScore, _note_rows, _segments


def source_score():
    return {
        "id": "singing-fixture",
        "clock": {"bpm": 120, "meter_numerator": 3, "downbeat_sec": 0, "duration_sec": 1.5},
        "lyrics": [{"id": "line", "text": "hold the light"}],
        "melody": [
            {"id": "n1", "start_sec": 0, "duration_sec": .4, "pitch": [{"offset_sec": 0, "hz": 369.9944}]},
            {"id": "n2", "start_sec": .5, "duration_sec": .4, "pitch": [{"offset_sec": 0, "hz": 440}]},
            {"id": "n3", "start_sec": 1, "duration_sec": .5, "pitch": [{"offset_sec": 0, "hz": 554.3653}]},
        ],
        "flow": [{"id": f"slot{i}", "start_sec": .08 + (i-1)*.5, "duration_sec": .08} for i in range(1, 4)],
        "alignments": [{"slot_id": f"slot{i}", "melody_ids": [f"n{i}"],
                        "lyric": {"line_id": "line", "syllable_index": i-1}} for i in range(1, 4)],
    }


def test_singing_plan_uses_melody_and_links_without_flow_timing():
    original = source_score()
    result = execute("singing-plan", {"score": original})
    assert result["ok"], result
    compiled = result["result"]["singing_score"]
    assert [(n["start_tick"], n["length_tick"], n["midi_pitch"]) for n in compiled["notes"]] == [
        (0, 384, 66), (480, 384, 69), (960, 480, 73),
    ]
    assert compiled["clock"]["meter_numerator"] == 3
    altered = deepcopy(original)
    altered["flow"][0]["start_sec"] = .25
    altered["flow"][0]["tags"] = ["ad-lib"]
    assert execute("singing-plan", {"score": altered})["result"]["singing_score"] == compiled


def test_singing_plan_rejects_curves_and_ambiguous_melody():
    score = source_score()
    score["melody"][0]["pitch"].append({"offset_sec": .2, "hz": 377.0})
    result = execute("singing-plan", {"score": score})
    assert result["error"]["code"] == "invalid_request"
    assert "constant semitone" in result["error"]["message"]
    projected = execute("singing-plan", {"score": score, "pitch_projection": "initial-midi"})["result"]
    assert projected["singing_score"]["notes"][0]["midi_pitch"] == 66
    assert projected["projected_melodies"][0]["id"] == "n1"
    assert projected["projected_melodies"][0]["original_pitch_points"] == 2
    selected = execute("singing-plan", {"score": score, "melody_ids": ["n2", "n3"]})
    assert [n["id"] for n in selected["result"]["singing_score"]["notes"]] == ["n2", "n3"]
    score["alignments"][0]["melody_ids"].append("n2")
    assert not execute("singing-plan", {"score": score, "melody_ids": ["n2"]})["ok"]


def test_standalone_score_keeps_clock_boundaries_and_refuses_existing_output(tmp_path, monkeypatch):
    example = Path(__file__).parents[1]/"examples"/"singing-render.json"
    data = json.loads(example.read_text(encoding="utf-8"))
    score = SingingScore.model_validate(data["singing_score"])
    rows = _note_rows(score)
    assert [(row["start_frame"], row["end_frame"]) for row in rows] == [(0, 20), (25, 45), (50, 75)]
    assert [(s["start_frame"], s["end_frame"]) for s in _segments(rows, 75, "phrases", 30)] == [(0, 47), (47, 75)]
    monkeypatch.setenv("FLOW_SCORE_SOULX_CONFIG", str(tmp_path/"missing.json"))
    wav = tmp_path/"preview.wav"
    data["output_path"] = str(wav)
    assert execute("capabilities", {})["result"]["singing"]["status"] == "unconfigured"
    assert execute("singing-render", data)["error"]["code"] == "operation_failed"
    assert not wav.exists()
    wav.write_bytes(b"prior candidate")
    assert execute("singing-render", data)["error"]["code"] == "invalid_request"
    assert wav.read_bytes() == b"prior candidate"
