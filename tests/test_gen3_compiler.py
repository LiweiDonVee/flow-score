"""Backend-native conditioning tests. No inference, model fixture, or audio files."""

import pytest

from flow_score.gen2.document import SongRevision, SampleSpan, document_hash
from flow_score.gen2.plan import plan_hash
from flow_score.gen2.soulx import SoulXOptions, _native_rows
from flow_score.gen3.compiler import compile_backend


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOW_SCORE_SOULX_CONFIG", str(tmp_path / "unconfigured.json"))


def _song(ranges=((480, 7200), (7200, 13920)), duration=48000):
    words, flow, melody, links = [], [], [], []
    for i, (start, end) in enumerate(ranges):
        words.append(dict(id=f"w{i}", text="stay", start=5*i, end=5*i+4,
                          syllables=[dict(id=f"s{i}", phonemes=["S", "T", "EY1"])]))
        timing = dict(kind="samples", start_sample=start, length_samples=end-start)
        flow.append(dict(id=f"f{i}", timing=timing))
        melody.append(dict(id=f"m{i}", timing=timing, midi_pitch=60+i))
        links.append(dict(id=f"a{i}", syllable_id=f"s{i}", slot_id=f"f{i}", note_ids=[f"m{i}"]))
    return SongRevision.model_validate(dict(
        id="song", clock=dict(sample_rate_hz=48000, duration_samples=duration),
        lyrics=[dict(id="line", text=" ".join("stay" for _ in words), words=words)],
        melody=melody, flow=flow, alignments=links,
    ))


def _singer(song, **kwargs):
    return compile_backend(song, mode="score", backend="soulx-singer", **kwargs)


def test_singer_conditions_only_on_supported_inputs():
    original = _song()
    alternate = original.model_copy(deep=True)
    alternate.id = "changed-identity"
    alternate.flow[0].gain = .1
    alternate.flow[0].vowel_fraction = 1
    alternate.flow[0].accent = "strong"
    alternate.flow[0].tags = ["soft"]
    alternate.flow[0].timing.start_sample -= 100
    alternate.melody[0].timing.start_sample -= 1  # rounds to the same start and end
    alternate.melody[0].timing.length_samples += 1
    before = document_hash(alternate)
    a, b = _singer(original), _singer(alternate)
    assert b["ready"] and b["runtime_status"] == "unconfigured"
    assert document_hash(alternate) == b["revision_sha256"] == b["plan"].revision_sha256 == before
    assert plan_hash(b["plan"]) == b["plan_sha256"] != a["plan_sha256"]
    assert b["effect_sha256"] == a["effect_sha256"]
    assert b["unit_effects"] == a["unit_effects"]
    assert b["plan"].units[0].requested.flow == alternate.flow[0]
    assert set(b["unapplied_controls"][0]["controls"]) == {
        "flow_timing", "phoneme_timing", "gain", "vowel_fraction", "accent", "articulation_tags",
    }
    notes = _native_rows(a["plan"])
    assert [(n["start_frame"], n["end_frame"]) for n in notes] == [(0, 8), (8, 14)]
    first = a["units"][0]["backend_input"]["notes"][0]
    assert (first["start_rounding_ms"], first["end_rounding_ms"]) == (-10, 10)
    assert _singer(original, soulx=SoulXOptions(grouping="phrases"))["effect_sha256"] == a["effect_sha256"]
    assert _singer(original, soulx=SoulXOptions(seed=9))["effect_sha256"] != a["effect_sha256"]
    assert not compile_backend(alternate, mode="score", backend="formant")["ready"]


def test_singer_reports_all_blockers_and_never_changes_timing():
    song = _song(((0, 3800), (3800, 8000), (1800000, 1810000)), duration=1900000)
    song.melody[1].midi_pitch = 0
    before = document_hash(song)
    result = _singer(song)
    assert not result["ready"] and result["plan"] is result["plan_sha256"] is None
    assert [i["note_id"] for i in result["issues"] if i["code"] == "note_too_short"] == ["m0", "m1"]
    assert {"window_too_long", "reserved_pitch"} <= {i["code"] for i in result["issues"]}
    assert result["summary"]["error_count"] == 4
    assert not result["suggestions"]["frame_tolerance"]["applied"]
    assert document_hash(song) == before
    assert not compile_backend(song, mode="performance", backend="soulx-singer")["ready"]


def test_integer_frame_suggestion_preserves_unsnapped_boundaries():
    song = _song(((960, 7201), (7201, 12481), (12481, 19001), (19001, 26001)))
    report = _singer(song)
    advice = report["suggestions"]["frame_tolerance"]
    assert advice["suggested_max_shift_frames"] == advice["moved_boundary_count"] == 1
    assert advice["minimum_max_error_samples"] == 481
    assert not advice["applied"] and not report["ready"]
    notes = {note.id: note for note in song.melody}
    for proposal in advice["suggested_changes"]:
        a, b = proposal["start_sample"], proposal["end_sample"]
        notes[proposal["note_id"]].timing = SampleSpan(start_sample=a, length_samples=b-a)
    assert _singer(song)["ready"]
    impossible = _singer(_song(((0, 1000),), duration=1000))
    assert not impossible["suggestions"]["frame_tolerance"]["feasible"]


def test_effect_is_scoped_to_backend_and_timing():
    song = _song()
    changed = song.model_copy(deep=True)
    changed.flow[0].timing.start_sample -= 100
    for mode in ("score", "performance"):
        a, b = [compile_backend(d, mode=mode, backend="formant") for d in (song, changed)]
        assert a["ready"] and b["ready"]
        assert (a["effect_sha256"] == b["effect_sha256"]) == (mode == "score")
        assert a["unit_effects"]["slot:f1"] == b["unit_effects"]["slot:f1"]
    changed.flow[0].gain = .2
    assert compile_backend(changed, mode="score", backend="formant")["effect_sha256"] != a["effect_sha256"]
    assert _singer(song)["effect_sha256"] == _singer(changed)["effect_sha256"]


def test_unbound_does_not_silently_use_a_guide():
    song = _song()
    song.alignments.pop()
    assert not _singer(song)["ready"]
    assert not _singer(song, unbound="hum")["ready"]
    skipped = _singer(song, unbound="skip")
    assert skipped["ready"] and skipped["plan"].diagnostics.unused_note_ids == ["m1"]
    assert any(i["code"] == "unbound_syllable" and i["severity"] == "warning" for i in skipped["issues"])


def test_high_note_and_real_phrase_boundaries_are_backend_specific():
    song = _song(((0, 10000), (1500000, 1510000)), duration=1600000)
    song.melody[1].midi_pitch = 92
    assert not compile_backend(song, mode="score", backend="formant")["ready"]
    before = _singer(song)
    assert before["summary"]["overlong_window_count"] == 1
    assert not before["suggestions"]["phrases"]["fits_window_limit"]
    raw = song.model_dump()
    first, second = raw["lyrics"][0]["words"]
    raw["lyrics"] = [
        dict(id="line-a", text="stay", words=[first]),
        dict(id="line-b", text="stay", words=[second | {"start": 0, "end": 4}]),
    ]
    split = SongRevision.model_validate(raw)
    continuous = _singer(split)
    phrases = _singer(split, soulx=SoulXOptions(grouping="phrases"))
    assert before["effect_sha256"] == continuous["effect_sha256"] != phrases["effect_sha256"]
    assert continuous["suggestions"]["phrases"]["fits_window_limit"]
    assert phrases["ready"] and phrases["summary"]["window_count"] == 2
    assert _native_rows(phrases["plan"])[1]["midi_pitch"] == 92
