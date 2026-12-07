from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from flow_score import singing
from flow_score._soulx_worker import make_metadata
from flow_score.gen2.document import SongRevision
from flow_score.gen2.plan import compile_plan, plan_hash
from flow_score.gen2.soulx import SoulXOptions, _native_rows, render_soulx
from flow_score.score import audio_asset


def _span(start, end):
    return {"start_sample": start, "length_samples": end - start, "kind": "samples"}


def _revision(beat=None):
    clock = {"sample_rate_hz": 48000, "duration_samples": 48001}
    if beat is not None:
        clock["beat"] = beat.model_dump(mode="json")
    return {
        "id": "native-grid", "clock": clock,
        "lyrics": [{"id": "line", "text": "stay stay", "words": [
            {"id": "word-a", "start": 0, "end": 4, "text": "stay",
             "syllables": [{"id": "stay-a", "phonemes": ["S", "T", "EY1"]}]},
            {"id": "word-b", "start": 5, "end": 9, "text": "stay",
             "syllables": [{"id": "stay-b", "phonemes": ["S", "T", "EY1"]}]},
        ]}],
        "flow": [{"id": "expression", "timing": _span(4000, 17000), "accent": "strong", "gain": 0.3,
                  "vowel_fraction": 0.75, "tags": ["breathy"]}],
        "melody": [
            {"id": "a", "timing": _span(480, 7200), "midi_pitch": 65},
            {"id": "b", "timing": _span(7200, 13920), "midi_pitch": 72},
            {"id": "c", "timing": _span(13921, 21000), "midi_pitch": 67},
            {"id": "d", "timing": _span(21000, 29500), "midi_pitch": 69},
        ],
        "alignments": [
            {"id": "tie", "slot_id": "expression", "syllable_id": "stay-a", "note_ids": ["a", "b"]},
            {"id": "repeat", "syllable_id": "stay-a", "note_ids": ["c"]},
            {"id": "next", "syllable_id": "stay-b", "note_ids": ["d"]},
        ],
    }


def test_soulx_projects_unchanged_notes_and_writes_on_pinned_clock(tmp_path, monkeypatch):
    beat_path = tmp_path / "beat.wav"
    sf.write(beat_path, np.zeros((48001, 2)), 48000)
    beat = audio_asset(str(beat_path))
    compiled = compile_plan(SongRevision.model_validate(_revision(beat)), "score")
    plan = compiled["plan"]
    original_digest = compiled["plan_sha256"]

    monkeypatch.setattr(singing, "_runtime", lambda: (SimpleNamespace(max_window_sec=30), Path("ffmpeg")))
    execution = {"mode": "score", "input_notes": [
        {"id": note, "midi_pitch": pitch, "frames": count, "matching_frames": count}
        for note, pitch, count in [("a", 65, 8), ("b", 72, 6), ("c", 67, 7), ("d", 69, 9)]
    ]}

    def native_stub(runtime, ffmpeg, segments, reference, steps, cfg, seed, frames, *, preserve_note_frames):
        assert (reference, steps, cfg, seed) == ("en_target", 32, 3.0, 2407)
        assert preserve_note_frames
        assert frames == 24000
        assert len(segments) == 1
        segment = segments[0]
        assert (segment["start_frame"], segment["end_frame"]) == (0, 43)
        metadata = make_metadata(segment)
        assert metadata["note_pitch"] == "65 72 0 67 69 0"
        assert metadata["note_type"] == "2 3 1 2 2 1"
        assert metadata["phoneme"] == "en_S-T-EY1 en_S-T-EY1 <SP> en_S-T-EY1 en_S-T-EY1 <SP>"
        return np.full(frames, 0.1, dtype="float32"), execution

    monkeypatch.setattr(singing, "_render_native", native_stub)
    path = tmp_path / "soulx.wav"
    receipt = render_soulx(plan, original_digest, str(path))
    assert plan_hash(plan) == original_digest
    assert receipt["plan_sha256"] == original_digest
    assert receipt["revision_sha256"] == compiled["revision_sha256"]
    assert (receipt["mode"], receipt["backend"]) == ("score", "soulx-singer")
    assert receipt["settings"] == SoulXOptions().model_dump()
    assert receipt["execution"] == execution
    assert [(row["note_id"], row["unit_id"], row["syllable_id"], row["midi_pitch"], row["start_sample"], row["end_sample"])
            for row in receipt["requested"]] == [
        ("a", "slot:expression", "stay-a", 65, 480, 7200), ("b", "slot:expression", "stay-a", 72, 7200, 13920),
        ("c", "alignment:repeat", "stay-a", 67, 13921, 21000), ("d", "alignment:next", "stay-b", 69, 21000, 29500),
    ]
    assert all(row["phonemes"] == ["S", "T", "EY1"] for row in receipt["requested"])
    assert [(row["start_frame"], row["end_frame"], row["continuation"]) for row in receipt["compiled"]] == [
        (0, 8, False), (8, 14, True), (15, 22, False), (22, 31, False),
    ]
    assert [(row["start_rounding_ms"], row["end_rounding_ms"]) for row in receipt["compiled"][:2]] == [
        (-10.0, 10.0), (10.0, -10.0),
    ]
    assert receipt["unapplied_controls"][0] == {
        "unit_id": "slot:expression",
        "controls": ["flow_timing", "accent", "articulation_tags", "phoneme_timing", "gain", "vowel_fraction"],
    }
    written = audio_asset(str(path))
    assert {key: receipt["audio"][key] for key in written.model_dump()} == written.model_dump()
    assert receipt["audio"]["beat_sha256"] == beat.sha256
    assert (written.frames, written.sample_rate_hz, written.channels, receipt["audio"]["start_sample"]) == (48001, 48000, 1, 0)
    assert sf.info(path).subtype == "PCM_24"
    pcm, _ = sf.read(path)
    assert pcm[-1] == 0 and pcm[-2] != 0


def test_soulx_rejects_altered_plan_wrong_mode_or_changed_beat_before_runtime(tmp_path, monkeypatch):
    beat_path = tmp_path / "beat.wav"
    sf.write(beat_path, np.zeros((48001, 2)), 48000)
    beat = audio_asset(str(beat_path))
    document = SongRevision.model_validate(_revision(beat))
    score, performance = compile_plan(document, "score"), compile_plan(document, "performance")
    path = tmp_path / "result.wav"
    monkeypatch.setattr(singing, "_runtime", lambda: pytest.fail("invalid plans must fail before runtime config"))

    plan = score["plan"].model_copy(deep=True)
    plan.units[0].requested.flow.gain = 0.1
    with pytest.raises(ValueError, match="provided plan_sha256"):
        render_soulx(plan, score["plan_sha256"], str(path))
    with pytest.raises(ValueError, match="compiled in score mode"):
        render_soulx(performance["plan"], performance["plan_sha256"], str(path))

    wrong_metadata = score["plan"].model_copy(deep=True)
    wrong_metadata.clock.beat.channels = 1
    with pytest.raises(ValueError, match="beat does not match"):
        render_soulx(wrong_metadata, plan_hash(wrong_metadata), str(path))

    sf.write(beat_path, np.full((48001, 2), 0.1), 48000)
    with pytest.raises(ValueError, match="beat does not match"):
        render_soulx(score["plan"], score["plan_sha256"], str(path))
    assert not path.exists()
    path.write_bytes(b"previous dry stem")
    with pytest.raises(ValueError, match=r"new \.wav output path"):
        render_soulx(score["plan"], score["plan_sha256"], str(path))
    assert path.read_bytes() == b"previous dry stem"


def test_soulx_reports_overlaps_unbound_notes_and_frame_capacity(tmp_path, monkeypatch):
    monkeypatch.setattr(singing, "_runtime", lambda: pytest.fail("invalid notes must fail before runtime config"))
    path = tmp_path / "result.wav"

    overlapping = compile_plan(SongRevision.model_validate(_revision()), "score")["plan"]
    overlapping.units[1].pitches[0].start_sample = 13919
    overlapping.units[1].requested.pitches[0].start_sample = 13919
    with pytest.raises(ValueError, match="note c overlaps"):
        render_soulx(overlapping, plan_hash(overlapping), str(path))

    request = _revision()
    request["alignments"].pop(1)
    document = SongRevision.model_validate(request)
    compiled = compile_plan(document, "score", "hum")
    with pytest.raises(ValueError, match="resolved lyric syllable for note:c"):
        render_soulx(compiled["plan"], compiled["plan_sha256"], str(path))
    selected = compile_plan(document, "score", "skip")["plan"]
    assert selected.diagnostics.unused_note_ids == ["c"]
    assert [row["id"] for row in _native_rows(selected)] == ["a", "b", "d"]

    request = _revision()
    request["melody"][1]["timing"] = _span(7200, 12000)
    compiled = compile_plan(SongRevision.model_validate(request), "score")
    with pytest.raises(ValueError, match="Note b is too short.*20 ms grid"):
        render_soulx(compiled["plan"], compiled["plan_sha256"], str(path))

    request = _revision()
    request["melody"][0]["midi_pitch"] = 0
    compiled = compile_plan(SongRevision.model_validate(request), "score")
    with pytest.raises(ValueError, match="Note a.*MIDI 0 for rests"):
        render_soulx(compiled["plan"], compiled["plan_sha256"], str(path))
    assert not path.exists()
