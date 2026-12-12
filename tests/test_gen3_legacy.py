import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from flow_score.analysis import analyze_recording, seed_flow
from flow_score.gen2.document import Alternative, BeatSpan, SongRevision, document_hash, revise_document
from flow_score.gen2.operations import TakeAnalysis
from flow_score.gen3.legacy import export_legacy, import_legacy, legacy_analyses
from flow_score.score import Score, canonical_hash, next_score


def _source():
    demo = Path(__file__).parents[1] / "examples" / "start.json"
    return next_score(
        Score.model_validate_json(demo.read_bytes()),
        lyrics=[dict(id="line", text="read zqzzz", readings={0: 1, 1: 0})],
        rhyme_profile={"pronunciations": {"zqzzz": ["Z UW1 Z"]}},
        melody=[dict(id="slide", start_sec=.240001, duration_sec=.17,
                     pitch=[dict(offset_sec=0, hz=220), dict(offset_sec=.15, hz=246.1)])],
        alignments=[dict(slot_id="first", lyric=dict(line_id="line", syllable_index=0), melody_ids=["slide"])],
    )


def test_edited_and_unedited_preserve_original_hz_and_selected_readings():
    original = _source()
    before = canonical_hash(original)
    doc, meta, issues = import_legacy(original)
    assert {i["code"] for i in issues} == {"legacy_sample_rounding", "legacy_pitch_approximation"}
    assert doc.melody[0].midi_pitch == 57 and not meta["pitch_curves"]["slide"]["exact"]
    assert doc.lyrics[0].words[0].syllables[0].phonemes == ["R", "IY1", "D"]
    assert doc.lyrics[0].words[1].syllables[0].phonemes == ["Z", "UW1", "Z"]
    assert meta["pronunciations"]["line:w1"] == {"source": "caller_selected", "reading_index": 1}
    doc = SongRevision.model_validate_json(doc.model_dump_json())
    meta = json.loads(json.dumps(meta, sort_keys=True))
    assert export_legacy(doc, meta) == {"score": original, "issues": []}
    move = doc.flow[0].model_copy(update={"gain": .8})
    edit = Alternative(id="shift", edits=[
        {"op": "put_flow", "value": move},
        {"op": "replace_text", "line_id": "line", "start": 0, "end": 0, "text": "city "},
    ])
    changed = revise_document(doc, document_hash(doc), [edit])["candidates"][0]["document"]
    exported = export_legacy(changed, meta)
    result = exported["score"]
    assert result.parent_sha256 == before and result.revision == original.revision + 1
    assert result.lyrics[0].readings == {1: 1, 2: 0}
    assert result.alignments[0].lyric.syllable_index == 2 and result.flow[0].gain == .8
    assert result.melody == original.melody and result.rhyme_profile == original.rhyme_profile
    assert canonical_hash(original) == before and export_legacy(doc, meta)["score"] == original
    assert exported["issues"][0]["code"] == "legacy_identity_scope"


def test_curve_edits_never_silently_crop_or_override_midi():
    doc, meta, _ = import_legacy(_source())
    note = doc.melody[0]
    note.timing.length_samples += 100
    assert export_legacy(doc, meta)["score"].melody[0].start_sec == .240001
    note.timing.length_samples = 500
    assert export_legacy(doc, meta)["issues"][0]["code"] == "legacy_curve_too_long"
    note.midi_pitch = 69
    assert export_legacy(doc, meta)["issues"][0]["code"] == "legacy_curve_conflict"
    del meta["pitch_curves"][note.id]
    assert export_legacy(doc, meta)["score"].melody[0].pitch[0].hz == 440
    assert meta["legacy_score"]["melody"][0]["pitch"][0]["hz"] == 220


def test_invalid_reading_does_not_pick_a_default_or_erase_other_words():
    old = Score(id="invalid", lyrics=[dict(id="line", text="read read", readings={0: 20, 1: 0})])
    doc, meta, issues = import_legacy(old)
    assert doc.lyrics[0].words[0].syllables is None
    assert doc.lyrics[0].words[1].syllables[0].phonemes == ["R", "EH1", "D"]
    assert issues[0]["reason"] == "invalid_reading"
    assert export_legacy(doc, meta)["score"] == old
    doc.clock.bpm = 90
    assert export_legacy(doc, meta)["issues"][0]["code"] == "legacy_invalid_reading"


def test_missing_intervals_unknown_anchors_and_shared_notes_are_not_guessed():
    old = Score(id="unresolved", lyrics=[dict(id="l", text="fire read")],
                flow=[dict(id="a", start_sec=0), dict(id="b", start_sec=.1, duration_sec=.1),
                      dict(id="c", start_sec=.3, duration_sec=.000001)],
                melody=[dict(id=name, start_sec=.1, duration_sec=.2, pitch=[dict(offset_sec=0, hz=hz)])
                        for name, hz in (("shared", 440), ("low", 2))],
                alignments=[dict(slot_id="a", melody_ids=["shared"]),
                            dict(slot_id="b", lyric=dict(line_id="l", syllable_index=0), melody_ids=["shared", "low"])])
    doc, meta, issues = import_legacy(old)
    assert meta["unprojected_flow_ids"] == ["a", "c"] and meta["pitch_curves"]["low"]["midi_pitch"] is None
    assert not doc.alignments and doc.lyrics[0].words[0].syllables is None
    assert doc.lyrics[0].words[1].syllables and [s.id for s in doc.flow] == ["b"]
    assert {"legacy_missing_duration", "legacy_subsample_span", "legacy_pitch_out_of_range",
            "legacy_partial_alignment", "legacy_unresolved_pronunciation"} <= {i["code"] for i in issues}
    assert export_legacy(doc, meta)["score"] == old
    doc.flow[0].gain = .1
    blocked = export_legacy(doc, meta)
    assert blocked["score"] is None and blocked["issues"][0]["code"] == "legacy_incomplete_flow"


def test_gen2_analysis_and_embedded_native_take_retain_verified_evidence(tmp_path):
    path = tmp_path / "synthetic.wav"
    signal = np.zeros(16000)
    signal[2400:4320] = np.hanning(1920) * np.sin(2 * np.pi * 180 * np.arange(1920) / 16000) / 2
    sf.write(path, signal, 16000)
    take_score = analyze_recording(Score(id="take"), str(path), "demo", .1, None, False)["score"]
    old = seed_flow(take_score, "demo")["score"]
    doc, meta, _ = import_legacy(old, sample_rate_hz=44100)
    blob = legacy_analyses(json.loads(json.dumps(meta, sort_keys=True)))["demo"]
    assert sha256(blob).hexdigest() == doc.takes[0].analysis_sha256
    assert doc.takes[0].zero_sample == 4410
    attachment = TakeAnalysis.model_validate_json(blob)
    assert attachment.observation == old.observations[0] and attachment.observation.native_prosody
    assert doc.flow[0].source.event_id == old.observations[0].events[0].id
    doc.flow[0].accent = "weak"
    assert export_legacy(doc, meta)["score"].observations == old.observations
    assert export_legacy(doc, {})["issues"][0]["code"] == "legacy_missing_evidence"
    # A separately supplied Gen 2 attachment must retain the original bytes, BOM included.
    with_bom = "\ufeff" + blob.decode("utf-8")
    doc.takes[0].analysis_sha256 = sha256(with_bom.encode("utf-8")).hexdigest()
    native = {"analysis_blobs": {"demo": with_bom}}
    assert export_legacy(doc, native)["score"].observations == old.observations
    native["analysis_blobs"]["demo"] += " "
    assert export_legacy(doc, native)["score"] is None


def test_clock_sampling_and_export_boundaries():
    beat = dict(path="beat.wav", channels=2, sha256="0" * 64, sample_rate_hz=44100, frames=44100)
    original = Score(id="beat", clock=dict(beat=beat, downbeat_sec=-.5),
                     flow=[dict(id="s", start_sec=0, duration_sec=.4)])
    with pytest.raises(ValueError, match="sample rate"):
        import_legacy(original, sample_rate_hz=48000)
    doc, meta, _ = import_legacy(original)
    assert doc.clock.sample_rate_hz == 44100 and doc.clock.downbeat_sample == -22050
    assert export_legacy(doc, {})["score"].flow == original.flow
    doc.flow[0].timing = BeatSpan(start_beat="1/2", length_beats="1")
    assert export_legacy(doc, meta)["issues"][0]["code"] == "legacy_beat_span"
    meta["legacy_score"]["id"] = "corrupted"
    assert export_legacy(doc, meta)["score"] is None
