import pytest
from pydantic import ValidationError

from flow_score.gen2.document import (
    Alignment, Alternative, BeatSpan, FlowTarget, LyricInput, MelodyNote, SampleSpan,
    SongRevision, TakeRef, Timeline, document_hash, make_document, resolve_span, revise_document,
)
from flow_score.score import AudioAsset


def test_parent_coordinates_keep_encountered_word_id_and_support_continuation():
    asset = AudioAsset(path="test.wav", sample_rate_hz=48000, frames=96000, channels=1, sha256="0" * 64)
    slot = FlowTarget(id="slot", timing=SampleSpan(start_sample=24000, length_samples=4800),
                      source={"take_id": "take", "event_id": "peak"})
    baseline = make_document(
        "demo", clock=Timeline(bpm=120, downbeat_sample=4800),
        lyrics=[LyricInput(id="line", text="calm night away")], flow=[slot],
        melody=[MelodyNote(id="first", midi_pitch=60, timing=slot.timing),
                MelodyNote(id="second", midi_pitch=64, timing=BeatSpan(start_beat="1", length_beats="1/4"))],
        alignments=[Alignment(id="link", slot_id="slot", syllable_id="line:w2:s1", note_ids=["first", "second"])],
        takes=[TakeRef(id="take", audio=asset, zero_sample=120, analysis_sha256="1" * 64)],
    )
    parent, original_hash = baseline["document"], baseline["document_sha256"]
    moved_slot = slot.model_copy(update={"timing": SampleSpan(start_sample=27840, length_samples=4800)})
    replacements = [
        {"op": "replace_text", "line_id": "line", "start": 11, "end": 15, "text": "home"},
        {"op": "replace_text", "line_id": "line", "start": 0, "end": 4, "text": "easy"},
    ]
    move = {"op": "put_flow", "value": moved_slot}
    alternatives = [
        Alternative(id="words", edits=replacements, preserve=["flow", "melody", "alignments"]),
        Alternative(id="flow", edits=[move], preserve=["lyrics", "melody", "alignments"]),
        Alternative(id="both", edits=[move, *replacements], preserve=["melody", "alignments"]),
        Alternative(id="keep-both", edits=[move, *replacements], preserve=["lyrics", "flow"]),
    ]
    changed_words, changed_flow, changed_both, rejected = revise_document(parent, original_hash, alternatives)["candidates"]
    assert [row["status"] for row in (changed_words, changed_flow, changed_both)] == ["eligible"] * 3
    assert rejected == {"id": "keep-both", "status": "rejected", "code": "preserve_conflict",
                        "details": {"changed_tracks": ["lyrics", "flow"]}}
    first = changed_words["document"]
    assert first.lyrics[0].text == "easy night home"
    assert first.lyrics[0].words[1] == parent.lyrics[0].words[1]
    assert first.flow == parent.flow and first.alignments == parent.alignments
    assert first.melody == parent.melody and first.takes == parent.takes
    assert changed_flow["document"].lyrics == parent.lyrics
    assert changed_flow["document"].flow == [moved_slot]
    assert changed_both["document"].lyrics == first.lyrics and changed_both["document"].flow == [moved_slot]
    assert first.revision == 1 and first.parent_sha256 == original_hash == document_hash(parent)
    assert parent.revision == 0 and parent.lyrics[0].text == "calm night away"

    syllable_diff = changed_words["diff"]["lyrics"]["syllables"]
    assert syllable_diff["removed_ids"] == ["line:w1:s1", "line:w3:s1", "line:w3:s2"]
    assert syllable_diff["added_ids"] == [syllable.id for idx in (0, 2) for syllable in first.lyrics[0].words[idx].syllables]
    assert changed_flow["diff"]["flow"]["changed"][0]["fields"] == ["timing"]
    saved_and_read = SongRevision.model_validate_json(first.model_dump_json())
    assert document_hash(saved_and_read) == changed_words["document_sha256"]
    with pytest.raises(ValueError, match="base_sha256"):
        revise_document(saved_and_read, original_hash, alternatives)
    [followup] = revise_document(saved_and_read, changed_words["document_sha256"], [alternatives[1]])["candidates"]
    assert followup["document"].revision == 2
    assert followup["document"].parent_sha256 == changed_words["document_sha256"]
    assert followup["document"].lyrics == first.lyrics and followup["document"].flow == [moved_slot]


def test_deleting_first_duplicate_keeps_second_identity_with_unknown_neighbor():
    slot = FlowTarget(id="slot", timing=SampleSpan(start_sample=0, length_samples=100))
    baseline = make_document(
        "duplicate", lyrics=[LyricInput(id="line", text="go go zzzqwbe")], flow=[slot],
        alignments=[Alignment(id="link", slot_id="slot", syllable_id="line:w2:s1")],
    )
    parent = baseline["document"]
    assert parent.lyrics[0].words[2].syllables is None
    edit = Alternative(id="delete-first", edits=[{"op": "replace_text", "line_id": "line", "start": 0, "end": 3, "text": ""}])
    [candidate] = revise_document(parent, baseline["document_sha256"], [edit])["candidates"]
    assert candidate["status"] == "eligible"
    line = candidate["document"].lyrics[0]
    assert line.text == "go zzzqwbe"
    assert [(w.id, w.start, w.end) for w in line.words] == [("line:w2", 0, 2), ("line:w3", 3, 10)]
    assert line.words[0].syllables == parent.lyrics[0].words[1].syllables
    assert candidate["document"].alignments == parent.alignments
    assert candidate["diff"]["lyrics"]["words"]["removed_ids"] == ["line:w1"]


def test_changed_anchor_requires_explicit_resolution_even_when_flow_can_move():
    timing = SampleSpan(start_sample=0, length_samples=100)
    baseline = make_document(
        "combined", lyrics=[LyricInput(id="line", text="calm night")],
        flow=[FlowTarget(id="slot", timing=timing)],
        alignments=[Alignment(id="link", slot_id="slot", syllable_id="line:w1:s1")],
    )
    replace = {"op": "replace_text", "line_id": "line", "start": 0, "end": 4, "text": "easy"}
    rebind = {"alignment_id": "link", "word_index": 0, "syllable_index": 1}
    moved_slot = FlowTarget(id="slot", timing=SampleSpan(start_sample=70, length_samples=100))
    move = {"op": "put_flow", "value": moved_slot}
    alternatives = [
        Alternative(id="conflict", edits=[replace, move]),
        Alternative(id="explicit", edits=[replace | {"rebind": [rebind]}, move]),
        Alternative(id="remove-link", edits=[replace, {"op": "remove", "track": "alignments", "id": "link"}],
                    preserve=["flow"]),
        Alternative(id="overlap", edits=[replace, replace | {"start": 2, "end": 6}]),
    ]
    conflict, combined, removed, invalid = revise_document(
        baseline["document"], baseline["document_sha256"], alternatives,
    )["candidates"]
    assert conflict["code"] == "unresolved_lyric_anchors"
    assert conflict["details"]["affected"] == [{"alignment_id": "link", "syllable_id": "line:w1:s1"}]
    assert combined["status"] == "eligible"
    changed = combined["document"]
    assert changed.alignments[0].syllable_id == changed.lyrics[0].words[0].syllables[1].id
    assert changed.alignments[0].slot_id == "slot" and changed.flow == [moved_slot]
    assert set(combined["diff"]) == {"lyrics", "flow", "alignments"}
    assert removed["document"].alignments == []
    assert invalid["code"] == "invalid_edits" and "overlap" in invalid["details"]["message"]


def test_flow_first_revision_can_add_new_unbound_lyrics():
    flow = FlowTarget(id="slot", timing=BeatSpan(start_beat="1/4", length_beats="1/4"))
    baseline = make_document("start-flow", flow=[flow])
    add = Alternative(id="add", edits=[{"op": "add_lyric", "value": {"id": "line", "text": "hello"}}],
                      preserve=["flow"])
    [candidate] = revise_document(baseline["document"], baseline["document_sha256"], [add])["candidates"]
    assert candidate["status"] == "eligible"
    assert candidate["document"].flow == [flow] and candidate["diff"]["lyrics"]["added_ids"] == ["line"]
    syllable = candidate["document"].lyrics[0].words[0].syllables[0]
    alignment = Alignment(id="link", slot_id=flow.id, syllable_id=syllable.id)
    bind = Alternative(id="bind", edits=[{"op": "put_alignment", "value": alignment}], preserve=["lyrics", "flow"])
    [bound] = revise_document(candidate["document"], candidate["document_sha256"], [bind])["candidates"]
    assert bound["status"] == "eligible" and bound["document"].alignments == [alignment]


def test_exact_beat_resolution_is_deferred_until_planning():
    beat = BeatSpan(start_beat="-2/8", length_beats="1/3", offset_samples=96)
    assert beat.start_beat == "-1/4"
    assert resolve_span(beat, Timeline(bpm=120, downbeat_sample=9600)) == (3696, 11696)
    with pytest.raises(ValueError, match="both bpm and downbeat_sample"):
        resolve_span(beat, Timeline(bpm=120))
    with pytest.raises(ValidationError, match="positive length"):
        BeatSpan(start_beat="0", length_beats="0")
    assert resolve_span(SampleSpan(start_sample=-25, length_samples=100), Timeline()) == (-25, 75)
    audio = AudioAsset(path="beat.wav", sha256="0" * 64, sample_rate_hz=48000, frames=48000, channels=2)
    assert Timeline(beat=audio).end_samples == 48000
    with pytest.raises(ValidationError, match="sample rate"):
        Timeline(beat=audio, sample_rate_hz=44100)
    with pytest.raises(ValidationError, match="frame count"):
        Timeline(beat=audio, duration_samples=47999)


def test_clock_revision_resolves_beat_draft_without_rewriting_targets():
    audio = AudioAsset(path="clock-test.wav", sha256="0" * 64, sample_rate_hz=44100, frames=88200, channels=1)
    baseline = make_document(
        "clock-draft", clock=Timeline(sample_rate_hz=44100),
        flow=[FlowTarget(id="beat-slot", timing=BeatSpan(start_beat="1/2", length_beats="1/4", offset_samples=120)),
              FlowTarget(id="take-slot", timing=SampleSpan(start_sample=0, length_samples=200),
                         source={"take_id": "recording", "event_id": "peak"})],
        takes=[TakeRef(id="recording", audio=audio, zero_sample=100, analysis_sha256="1" * 64)],
    )
    parent, base_hash = baseline["document"], baseline["document_sha256"]
    with pytest.raises(ValueError, match="both bpm and downbeat_sample"):
        resolve_span(parent.flow[0].timing, parent.clock)

    clock_edit = {"op": "set_clock", "value": {"sample_rate_hz": 44100, "bpm": 90,
                                             "downbeat_sample": 2205, "beat": audio}}
    add_tempo = Alternative(id="add-tempo", edits=[clock_edit], preserve=["flow"])
    keep_clock = Alternative(id="keep-clock", edits=[clock_edit], preserve=["clock"])
    change_rate = Alternative(id="change-rate", edits=[{"op": "set_clock", "value": {"sample_rate_hz": 48000}}])
    candidate, kept, refused = revise_document(parent, base_hash, [add_tempo, keep_clock, change_rate])["candidates"]
    resolved = candidate["document"]
    assert candidate["status"] == "eligible" and resolved.parent_sha256 == base_hash and resolved.revision == 1
    assert resolved.flow == parent.flow and resolved.takes == parent.takes
    assert resolved.clock.end_samples == audio.frames
    assert resolve_span(resolved.flow[0].timing, resolved.clock) == (17025, 24375)
    assert set(candidate["diff"]) == {"clock"}
    assert candidate["diff"]["clock"]["fields"] == ["bpm", "downbeat_sample", "beat"]
    assert kept["code"] == "preserve_conflict" and kept["details"]["changed_tracks"] == ["clock"]
    assert refused["code"] == "invalid_edits" and "44100 Hz" in refused["details"]["message"]
