import numpy as np
import pytest
import soundfile as sf

from flow_score.gen2.document import SongRevision, document_hash
from flow_score.gen2.plan import RenderPlan, compile_plan, plan_hash, render_plan
from flow_score.score import audio_asset


def sample_span(start: int, length: int) -> dict:
    return {"kind": "samples", "start_sample": start, "length_samples": length}


def song_request() -> dict:
    return {
        "id": "two-notes",
        "clock": {"sample_rate_hz": 16000, "duration_samples": 19200, "bpm": 120, "downbeat_sample": 800},
        "lyrics": [{"id": "line", "text": "go zflorp", "words": [
            {"id": "go", "start": 0, "end": 2, "text": "go",
             "syllables": [{"id": "go-syl", "phonemes": ["G", "OW1"]}]},
            {"id": "zflorp", "start": 3, "end": 9, "text": "zflorp", "syllables": None},
        ]}],
        "flow": [{"id": "first", "gain": 0.68, "accent": "strong", "tags": ["legato"],
                  "timing": {"kind": "beats", "start_beat": "9/10", "length_beats": "1/2"}}],
        "melody": [
            {"id": "a", "timing": sample_span(8000, 2000), "midi_pitch": 69},
            {"id": "b", "timing": sample_span(10000, 2000), "midi_pitch": 71},
        ],
        "alignments": [{"id": "link", "slot_id": "first", "syllable_id": "go-syl", "note_ids": ["a", "b"]}],
    }


def test_shifted_flow_moves_written_pcm_and_preserves_melisma(tmp_path):
    request = song_request()
    beat_path = tmp_path / "beat.wav"
    sf.write(beat_path, np.zeros((19200, 2)), 16000, subtype="PCM_16")
    beat = audio_asset(str(beat_path))
    request["clock"]["beat"] = beat.model_dump(mode="json")
    before = SongRevision.model_validate(request)
    request["revision"] = 1
    request["parent_sha256"] = document_hash(before)
    request["flow"][0]["timing"]["offset_samples"] = 1280
    after = SongRevision.model_validate(request)

    baseline = compile_plan(before, "performance")
    performance = compile_plan(after, "performance")
    score = compile_plan(after, "score")
    assert baseline["plan_sha256"] != performance["plan_sha256"] != score["plan_sha256"]
    assert score["revision_sha256"] == performance["revision_sha256"] == document_hash(after)
    assert plan_hash(RenderPlan.model_validate_json(performance["plan"].model_dump_json())) == performance["plan_sha256"]

    score_unit, performance_unit = score["plan"].units[0], performance["plan"].units[0]
    assert score_unit.unapplied_controls == ["flow_timing", "accent", "articulation_tags"]
    assert performance_unit.unapplied_controls == ["accent", "articulation_tags"]
    assert score_unit.requested.flow_sample_range == (9280, 13280)
    assert [item.word_id for item in score["plan"].diagnostics.unresolved_words] == ["zflorp"]
    assert [(p.start_sample, p.end_sample, p.midi_pitch) for p in score_unit.pitches] == [
        (8000, 10000, 69), (10000, 12000, 71),
    ]
    assert [(p.start_sample, p.end_sample, p.midi_pitch) for p in performance_unit.pitches] == [
        (9280, 11280, 69), (11280, 13280, 71),
    ]

    score_path, performance_path = tmp_path / "score.wav", tmp_path / "performance.wav"
    score_receipt = render_plan(score["plan"], score["plan_sha256"], str(score_path))
    receipt = render_plan(performance["plan"], performance["plan_sha256"], str(performance_path))
    assert receipt["audio"]["beat_sha256"] == beat.sha256
    assert receipt["audio"]["start_sample"] == 0
    assert receipt["audio"]["frames"] == 19200
    assert receipt["audio"]["channels"] == 1
    assert receipt["audio"]["sample_rate_hz"] == 16000
    assert receipt["audio"]["sha256"] == audio_asset(str(performance_path)).sha256

    score_pcm, _ = sf.read(score_path, dtype="int16")
    performance_pcm, _ = sf.read(performance_path, dtype="int16")
    assert np.count_nonzero(performance_pcm[:9280]) == 0
    assert np.array_equal(score_pcm[8000:12000], performance_pcm[9280:13280])
    score_activity = score_receipt["readback"][0]["pcm_activity_sample_range"]
    assert receipt["readback"][0]["pcm_activity_sample_range"] == [sample + 1280 for sample in score_activity]
    assert [pitch["note_id"] for pitch in receipt["readback"][0]["pitches"]] == ["a", "b"]
    assert all(abs(pitch["error_cents"]) < 15 for pitch in receipt["readback"][0]["pitches"])


def test_performance_proportions_and_score_without_a_flow_slot():
    request = song_request()
    request["flow"][0]["timing"] |= {"length_beats": "3/5", "offset_samples": 1280}
    shifted = compile_plan(SongRevision.model_validate(request), "performance")["plan"]
    assert [(row.start_sample, row.end_sample) for row in shifted.units[0].pitches] == [(9280, 11680), (11680, 14080)]

    request["flow"] = []
    request["alignments"][0].pop("slot_id")
    normal = compile_plan(SongRevision.model_validate(request), "score")["plan"]
    assert normal.units[0].slot_id is None
    assert normal.units[0].syllable_id == "go-syl"
    assert [pitch.note_id for pitch in normal.units[0].pitches] == ["a", "b"]


def test_tracks_can_be_independent_and_unbound_is_explicit():
    document = SongRevision.model_validate({
        "id": "bare",
        "flow": [{"id": "free", "timing": sample_span(4000, 2000)}],
        "melody": [{"id": "note", "timing": sample_span(600, 2500), "midi_pitch": 64}],
    })
    score = compile_plan(document, "score")["plan"]
    assert score.units[0].phones[0].symbol == "M"
    assert score.units[0].pitches[0].note_id == "note"
    assert score.diagnostics.unused_flow_ids == ["free"]
    assert score.duration_samples == 3100
    performance = compile_plan(document, "performance")["plan"]
    assert performance.units[0].pitches[0].hz == 150
    assert performance.units[0].pitches[0].note_id is None
    assert performance.diagnostics.unused_note_ids == ["note"]
    for mode in ("score", "performance"):
        with pytest.raises(ValueError, match="no lyric syllable alignment"):
            compile_plan(document, mode, "error")
        with pytest.raises(ValueError, match="No renderable"):
            compile_plan(document, mode, "skip")

    request = document.model_dump(mode="json")
    request["alignments"] = [{"id": "pitch-only", "slot_id": "free", "note_ids": ["note"]}]
    projected = compile_plan(SongRevision.model_validate(request), "performance")["plan"].units[0]
    assert projected.pitches[0].note_id == "note"
    assert (projected.pitches[0].start_sample, projected.pitches[0].end_sample) == (4000, 6000)


def test_reject_wrong_plan_or_beat_and_unsupported_overlaps(tmp_path):
    request = song_request()
    beat_path = tmp_path / "beat.wav"
    sf.write(beat_path, np.zeros(19200), 16000, subtype="PCM_16")
    request["clock"]["beat"] = audio_asset(str(beat_path)).model_dump(mode="json")
    song = SongRevision.model_validate(request)
    performance = compile_plan(song, "performance")
    score = compile_plan(song, "score")
    destination = tmp_path / "dry.wav"
    with pytest.raises(ValueError, match="provided plan_sha256"):
        render_plan(performance["plan"], score["plan_sha256"], str(destination))
    sf.write(beat_path, np.full(19200, 0.1), 16000, subtype="PCM_16")
    with pytest.raises(ValueError, match="beat does not match"):
        render_plan(performance["plan"], performance["plan_sha256"], str(destination))
    assert not destination.exists()

    request["flow"].append({"id": "overlap", "timing": sample_span(9000, 2000)})
    with pytest.raises(ValueError, match="overlaps another unit"):
        compile_plan(SongRevision.model_validate(request), "performance")
    request["melody"][1]["timing"] = sample_span(10200, 1600)
    with pytest.raises(ValueError, match="have a gap"):
        compile_plan(SongRevision.model_validate(request), "score")
    request["melody"][1]["timing"] = sample_span(10000, 10000)
    with pytest.raises(ValueError, match="outside the sample timeline"):
        compile_plan(SongRevision.model_validate(request), "score")
