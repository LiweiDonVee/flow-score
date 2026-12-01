from datetime import timedelta
import hashlib
import json
import subprocess
import sys

import anyio
import jsonschema
import numpy as np
import soundfile as sf
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mumble_rhyme.phonetics import RhymeEngine

from flow_score.core import execute
from freestyle_prosody.config import AnalysisConfig
from freestyle_prosody.pipeline import analyze_audio


def done(command, request):
    result = execute(command, request)
    assert result["ok"], result
    return result["result"]


def two_slots():
    score = done("new", {
        "id": "track", "clock": {"bpm": 120, "downbeat_sec": 0.25, "duration_sec": 2},
        "lyrics": [{"id": "line", "text": "Night light"}],
        "flow": [
            {"id": "a", "start_sec": 0.24, "duration_sec": 0.25, "accent": "strong", "vowel_fraction": 0.8},
            {"id": "b", "start_sec": 0.51, "duration_sec": 0.40, "vowel_fraction": 0.75},
        ],
        "melody": [{"id": "n", "start_sec": 0.51, "duration_sec": 0.40,
                    "pitch": [{"offset_sec": 0, "hz": 190}, {"offset_sec": 0.4, "hz": 195}]}],
        "alignments": [{"slot_id": "b", "melody_ids": ["n"]}],
    })["score"]
    return done("align", {"score": score, "line_id": "line", "slot_ids": ["a", "b"]})["score"]


def test_independent_inputs_and_grid():
    text = done("new", {"id": "words", "lyrics": [{"id": "line", "text": "Night light"}]})["score"]
    assert not text["flow"] and not text["melody"]
    assert done("check", {"score": text})["lines"][0]["syllable_count"] == 2
    melodic = done("new", {"id": "melody", "melody": two_slots()["melody"]})["score"]
    assert not melodic["flow"] and not melodic["lyrics"]
    seeded = done("seed-melody", {"score": melodic})["score"]
    assert seeded["alignments"][0]["melody_ids"] == ["n"]
    assert seeded["flow"][0]["duration_sec"] == 0.4
    score = two_slots()
    grid = done("grid", {"score": score, "subdivisions": 2})
    assert [item["offset_ms"] for item in grid["positions"]] == [-10, 10]
    schema = done("schema", {})["score"]
    jsonschema.validate(score, schema)


def test_lyrics_rewrite_preserves_flow_and_reports_rejections():
    score = two_slots()
    reply = done("write", {
        "score": score, "span": {"line_id": "line", "start": 6}, "texts": ["flight", "door", "qzxqzx"],
        "target": "night", "rhyme_strength": 1,
        "policy": {
            "hard": [{"id": "hold", "kind": "keep", "track": "flow"},
                     {"id": "rhyme", "kind": "min_rhyme", "line_id": "line", "target": "night", "min_weight": 0.99}],
            "preferences": [{"id": "long", "kind": "min_vowel_seconds", "slot_ids": ["b"], "seconds": 0.9}],
        },
    })
    wins = {row["proposal"]["text"]: row for row in reply["candidates"]}
    assert wins["flight"]["status"] == "eligible"
    assert wins["flight"]["score"]["flow"] == score["flow"]
    assert wins["flight"]["constraints"]["preferences"][0]["status"] == "fail"
    assert wins["flight"]["lyric_spans"] == [
        {"line_id": "line", "before_range": [6, 11], "after_range": [6, 12], "before": "light", "after": "flight"},
    ]
    assert wins["door"]["status"] == "rejected" and wins["door"]["score"] is None
    assert wins["qzxqzx"]["status"] == "invalid_edits"


def test_timing_only_then_joint_revision_preserves_lineage():
    score = two_slots()
    change = {"op": "patch", "track": "flow", "id": "b", "changes": {"start_sec": 0.54}}
    one = done("revise", {
        "score": score, "alternatives": [{"id": "move", "edits": [change]}],
        "policy": {"hard": [{"id": "same", "kind": "keep", "track": "lyrics"}]},
    })["candidates"][0]
    assert list(one["diff"]["tracks"]) == ["flow"]
    assert one["score"]["lyrics"] == score["lyrics"]
    two = done("revise", {"score": one["score"], "alternatives": [{"id": "both", "edits": [
        {"op": "replace_text", "span": {"line_id": "line"}, "text": "Bright sky"},
        {"op": "patch", "track": "flow", "id": "a", "changes": {"duration_sec": 0.2}},
    ]}]})["candidates"][0]
    assert sorted(two["diff"]["tracks"]) == ["flow", "lyrics"]
    assert two["score"]["parent_sha256"] == one["diff"]["after_sha256"]
    assert two["score"]["flow"][1]["start_sec"] == 0.54


def test_constraints_and_counterpart_distinguish_unknown_evidence():
    zero = done("new", {"id": "constraint", "lyrics": [{"id": "unknown", "text": "qzxqzx"}]})["score"]
    assessed = done("check", {"score": zero, "policy": {
        "hard": [{"id": "count", "kind": "syllable_count", "line_id": "unknown", "count": 1}],
        "preferences": [{"id": "baseline-absent", "kind": "keep", "track": "flow"}],
    }})["constraints"]
    assert not assessed["eligible"]
    assert assessed["hard"][0]["status"] == "unresolved"
    assert assessed["preferences"][0]["status"] == "unresolved"
    score = two_slots()
    facts = done("check", {"score": score, "rhyme_targets": {"line": "flight"}})
    assert facts["slots"][0]["syllable"]["phonemes"] == ["N", "AY1", "T"]
    assert facts["slots"][0]["consonants_per_second"] == 8
    assert facts["rhymes"]["line"]["weight"] == 1


def test_changed_count_requires_explicit_alignment_repair():
    score = two_slots()
    base_edits = [{"op": "replace_text", "span": {"line_id": "line"}, "text": "City night"}]
    reply = done("revise", {"score": score, "alternatives": [
        {"id": "stale", "edits": base_edits},
        {"id": "reset", "edits": base_edits + [
            {"op": "put_alignment", "value": {"slot_id": "a", "lyric": {"line_id": "line", "syllable_index": 1}}},
            {"op": "put_alignment", "value": {"slot_id": "b", "lyric": {"line_id": "line", "syllable_index": 2},
                                              "melody_ids": ["n"]}},
        ]},
    ]})
    assert [row["status"] for row in reply["candidates"]] == ["invalid_edits", "eligible"]


def test_audition_controls_and_diffsinger_export(tmp_path):
    score = two_slots()
    wav = tmp_path / "preview.wav"
    rendered = done("render", {"score": score, "output_path": str(wav)})
    signal, rate = sf.read(wav)
    assert (len(signal), rate) == (88200, 44100)
    assert not signal[:int(.24 * rate)].any()
    assert np.max(np.abs(signal)) > .05
    assert abs(rendered["readback"][1]["vowel_midpoint_error_cents"]) < 35
    assert not execute("render", {"score": score, "output_path": str(wav)})["ok"]
    compiled = done("diffsinger-input", {"score": score, "phone_map": {"N": "n", "AY": "ay", "T": "t", "L": "l"}})
    segment = compiled["segments"][0]
    assert segment["ph_seq"].split() == ["SP", "n", "ay", "t", "SP", "l", "ay", "t", "SP"]
    assert sum(map(float, segment["ph_dur"].split())) == 2
    assert len(segment["f0_seq"].split()) == 200
    assert compiled["output_measurement"] is None


def test_observation_clock_and_human_reference_matching(tmp_path):
    rate = 16000
    wave = np.zeros(rate)
    for start in (0.15, 0.47):
        at = round(rate * start)
        width = round(rate * 0.12)
        wave[at:at + width] = np.hanning(width) * np.sin(2 * np.pi * 180 * np.arange(width) / rate) / 2
    path = tmp_path / "test.wav"
    sf.write(path, wave, rate)
    base = {"id": "audio", "clock": {"bpm": 120, "downbeat_sec": 0.25}}
    request = {"score": base, "audio_path": str(path), "recording_zero_sec": 0.1}
    analyzed = done("analyze", request)
    result = analyzed["score"]
    assert analyzed["candidate_count"] == 2
    take = result["observations"][0]
    native = analyze_audio(path, AnalysisConfig(bpm=120, beat_zero_seconds=0.15))
    assert take["native_prosody"] == {"grid_basis": "score_clock", "document": native}
    exported = tmp_path / "native.prosody.json"
    reply = done("export-prosody", {"score": result, "take_id": take["id"], "output_path": str(exported)})
    assert reply["prosody"] == json.loads(exported.read_text(encoding="utf-8")) == native
    grid = done("grid", {"score": result, "subdivisions": 2, "take_id": take["id"]})
    assert grid["positions"][0]["time_sec"] == take["events"][0]["peak_sec"] + 0.1
    report = done("evaluate", {
        "score": result, "take_id": take["id"], "references": [
            {"label": "one", "time_sec": 0.27}, {"label": "two", "time_sec": 0.59},
            {"label": "miss", "time_sec": 0.9},
        ], "window_start_sec": 0.1, "window_end_sec": 1.1, "tolerance_ms": 80,
        "anchor": "manual_acoustic_peak", "reference_source": "synthetic test reference",
    })
    assert report["matched_count"] == 2 and len(report["missed_references"]) == 1
    seeded = done("seed-flow", {"score": result, "take_id": take["id"]})["score"]
    assert len(seeded["flow"]) == 2 and seeded["observations"][0]["native_prosody"] == take["native_prosody"]


def test_native_placeholder_and_legacy_hash(tmp_path):
    path = tmp_path / "silence.wav"
    sf.write(path, np.zeros(2400), 16000)
    score = done("analyze", {"score": {"id": "partial-clock", "clock": {"bpm": 96}},
                             "audio_path": str(path)})["score"]
    take = score["observations"][0]
    read = {"score": score, "take_id": take["id"]}
    result = done("export-prosody", read)
    assert take["grid"] is None
    assert result["grid_basis"] == "internal_placeholder"
    assert result["prosody"]["source"]["bpm"] == 120
    assert result["prosody"]["summary"]["status"] == "silent"
    target = tmp_path / "silent.prosody.json"
    assert not execute("export-prosody", read | {"output_path": str(target)})["ok"]
    assert not target.exists()
    done("export-prosody", read | {"output_path": str(target), "allow_placeholder_grid": True})
    assert json.loads(target.read_text(encoding="utf-8")) == result["prosody"]

    del take["native_prosody"]
    old_bytes = json.dumps(score, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    old_hash = hashlib.sha256(old_bytes).hexdigest()
    validated = done("validate", {"score": score})
    assert validated["score_sha256"] == old_hash and validated["score"] == score
    assert not execute("export-prosody", read)["ok"]
    changed_clock = done("set-clock", {"score": score, "clock": {"bpm": 96, "downbeat_sec": 0}})["score"]
    assert changed_clock["parent_sha256"] == old_hash


def test_search_and_dictionary_preserve_upstream_contracts(monkeypatch):
    class Upstream:
        engine = RhymeEngine()
        model = object()

        def search(self, **params):
            assert params["beam_width"] == 3 and params["length_normalization"] == 0.25
            return {"candidates": [{"token_ids": [4, 81], "sequence_logprob": -2.5,
                                    "rhyme": {"weight": 0.8}, "rank_weight": 1.0}]}

        def find(self, **params):
            assert params["mode"] == "phonetic" and params["collapse_homophones"] is False
            assert params["commonness_strength"] == 0.3
            return {"candidates": [{"text": "flight", "lookup_score": 0.99}],
                    "homophones_collapsed": False}

    upstream = Upstream()
    monkeypatch.setattr("flow_score.lyrics.get_mumble", lambda *_: upstream)
    monkeypatch.setattr("flow_score.lyrics._active_model", None)
    monkeypatch.delenv("FLOW_SCORE_MUMBLE_EXECUTABLE", raising=False)
    search = done("search-lyrics", {"target": "light", "beam_width": 3, "length_normalization": 0.25})
    assert search["candidates"][0]["sequence_logprob"] == -2.5
    assert search["candidates"][0]["token_ids"] == [4, 81]
    assert not execute("search-lyrics", {"target": "light", "max_new_tokens": 1})["ok"]
    params = {"mode": "phonetic", "collapse_homophones": False, "commonness_strength": 0.3}
    found = done("find-rhymes", params | {"target": "night"})
    assert found["homophones_collapsed"] is False
    written = done("write", {"score": {"id": "look-up", "lyrics": [{"id": "line", "text": "Night"}]},
                             "span": {"line_id": "line"}, "source": "dictionary", "target": "night",
                             "dictionary_options": params})
    assert written["candidates"][0]["proposal"] == found["candidates"][0]


def test_model_options_forward_to_native_cli_and_cache_only_is_local(monkeypatch, tmp_path):
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout=b'{"proposal_raw_output": ["fixture"]}', stderr=b"")

    monkeypatch.setattr("flow_score.lyrics.subprocess.run", run)
    monkeypatch.setenv("FLOW_SCORE_MUMBLE_EXECUTABLE", "configured-mumble.exe")
    monkeypatch.setenv("FLOW_SCORE_MUMBLE_MODEL", "4b")
    monkeypatch.setenv("FLOW_SCORE_MUMBLE_QUANTIZATION", "nf4")
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    alternate = {"model": "9b", "quantization": "none"}
    done("model-status", alternate)
    done("model-download", alternate | {"cache_only": True, "cache_dir": str(tmp_path)})
    done("search-lyrics", alternate | {"target": "night"})
    done("rank-candidates", alternate | {"target": "night", "candidates": ["light"]})
    suggested = done("suggest-lyrics", alternate | {"target": "night", "count": 1})
    assert suggested == {"proposal_raw_output": ["fixture"]}
    assert [cmd[5] for cmd, _ in calls] == ["status", "download", "search", "rank", "suggest"]
    assert all(cmd[1:5] == ["--model", "9b", "--quantization", "none"] for cmd, _ in calls)
    assert all(len(cmd) == 6 and settings["input"] == b"" for cmd, settings in calls[:2])
    assert calls[1][1]["env"]["HF_HUB_OFFLINE"] == "1"
    assert calls[1][1]["env"]["HF_HUB_CACHE"] == str(tmp_path.resolve())
    assert calls[0][1]["env"]["HF_HUB_OFFLINE"] == "0"
    for cmd, settings in calls[2:]:
        assert cmd[6:] == ["--request", "-"]
        assert set(json.loads(settings["input"])).isdisjoint(alternate)


def test_in_process_selection_and_probe_do_not_switch_active_model(monkeypatch):
    from flow_score import lyrics

    class Adapter:
        def __init__(self, model, quantization):
            self.model = model
            self.quantization = quantization
            self.loaded = False
            self.unloads = 0

        def unload(self):
            self.loaded = False
            self.unloads += 1

        def status(self):
            return {"model_id": self.model, "quantization": self.quantization, "loaded": self.loaded}

        def score(self, candidates, *_):
            self.loaded = True
            return [{"mean_logprob": -1.0} for _ in candidates]

        def generate(self, *_):
            self.loaded = True
            return ["light"], '["light"]'

    class Service:
        engine = RhymeEngine()

        def __init__(self, model, quantization):
            self.model = Adapter(model, quantization)

        def search(self, **_):
            self.model.loaded = True
            return {"model": self.model.status()}

    first, second = Service("4b", "nf4"), Service("4b", "none")
    monkeypatch.setattr(lyrics, "_active_model", None)
    monkeypatch.setattr(lyrics, "get_mumble",
                        lambda _model=None, quantization=None: second if quantization == "none" else first)
    monkeypatch.delenv("FLOW_SCORE_MUMBLE_EXECUTABLE", raising=False)
    assert done("search-lyrics", {"target": "night", "model": "4b"})["model"]["loaded"]
    assert not done("model-status", {"model": "4b", "quantization": "none"})["loaded"]
    assert first.model.loaded and first.model.unloads == 0
    written = done("write", {
        "score": {"id": "targetless", "lyrics": [{"id": "line", "text": "Night"}]},
        "span": {"line_id": "line"}, "source": "qwen", "model": "4b", "quantization": "none",
    })
    assert written["upstream"]["model"]["quantization"] == "none"
    assert not first.model.loaded and first.model.unloads == 1 and second.model.loaded


def test_standalone_prosody_and_config_match_native(tmp_path):
    audio = tmp_path / "silence.wav"
    sf.write(audio, np.zeros(2400), 16000)
    options = {"bpm": 111, "beat_zero_seconds": -0.137, "grid": "1/8T", "profile": "config-probe",
               "vocal_gate": "none", "pyin_min_probability": .43}
    config = AnalysisConfig(**options)
    assert done("prosody-config", options) == config.to_dict()
    file = tmp_path / "standalone.prosody.json"
    expected = analyze_audio(audio, config)
    assert done("analyze-prosody", options | {"audio_path": str(audio), "output_path": str(file)}) == expected
    assert json.loads(file.read_bytes()) == expected
    assert not execute("prosody-config", options | {"grid": "unexpected"})["ok"]


def test_seed_flow_preserves_pitch_boundaries_and_imported_frame_order():
    frames = [{"time_sec": sec, "hz": hz, "voiced_probability": None} for sec, hz in [
        (.125, 120), (.1875, 121), (.25, None), (.3125, 130), (.375, 131), (.5, 132), (.625, 900),
    ]]
    events = [{"id": key, "phrase_id": "line", "peak_sec": start, "offset_sec": end,
               "prominence": "moderate", "confidence": "high", "flags": []} for key, start, end in [
        ("a", .125, .5), ("b", .3125, .625),
    ]]
    take = {"id": "take", "audio": {"path": "fixture.wav", "sha256": "0" * 64,
                                   "sample_rate_hz": 8000, "frames": 8000, "channels": 1},
            "recording_zero_sec": 0, "tool": {}, "diagnostics": {}, "warnings": [],
            "events": events, "pitch": frames}
    request = {"score": {"id": "pitch-windows", "observations": [take]}, "take_id": "take",
               "event_ids": ["b", "a"], "include_melody": True}
    ordered = done("seed-flow", request)
    melody = ordered["score"]["melody"]
    assert ordered["created_slot_ids"] == ["b:flow", "a:flow"]
    assert [item["start_sec"] for item in melody] == [.3125, .125, .3125]
    assert [[p["hz"] for p in item["pitch"]] for item in melody] == [[130, 131, 132], [120, 121], [130, 131]]

    take["pitch"] = frames[3:5] + [frames[2]] + frames[:2] + frames[5:]
    melody = done("seed-flow", request)["score"]["melody"]
    assert [item["start_sec"] for item in melody] == [.3125, .3125, .125]
    assert [[p["hz"] for p in item["pitch"]] for item in melody] == [[130, 131, 132], [130, 131], [120, 121]]


def test_mcp_cli_structured_results_match(tmp_path):
    request = {"score": two_slots(), "rhyme_targets": {"line": "flight"}}
    wav = tmp_path / "input.wav"
    sf.write(wav, np.zeros(2400), 16000)

    def cli(command, payload):
        process = subprocess.run([sys.executable, "-B", "-m", "flow_score", command],
                                 input=json.dumps(payload).encode(), capture_output=True, check=False)
        return json.loads(process.stdout), process.returncode

    async def compare_transports():
        params = StdioServerParameters(command=sys.executable, args=["-B", "-m", "flow_score.server"])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=30)) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert "flow_score_check" in {tool.name for tool in tools.tools}
                audio_request = {"score": {"id": "wav"}, "audio_path": str(wav)}
                audio_result = await session.call_tool("flow_score_analyze", {"request": audio_request})
                assert not audio_result.isError
                assert (audio_result.structuredContent, 0) == cli("analyze", audio_request)
                result = await session.call_tool("flow_score_check", {"request": request})
                assert not result.isError
                assert (result.structuredContent, 0) == cli("check", request)
                same_bad_input = {"score": request["score"], "subdivisions": 4, "take_id": "not-a-take"}
                bad = await session.call_tool("flow_score_grid", {"request": same_bad_input})
                assert (bad.structuredContent, 2) == cli("grid", same_bad_input)

    anyio.run(compare_transports)
