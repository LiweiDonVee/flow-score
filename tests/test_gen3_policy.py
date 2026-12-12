import json

import pytest
from mumble_rhyme.phonetics import RhymeEngine
from pydantic import ValidationError

from flow_score.gen2.document import (
    Alignment, BeatSpan, FlowTarget, LyricInput, MelodyNote, SampleSpan, Timeline, make_document,
)
from flow_score.gen3.policy import Policy, assess, facts
from flow_score.revision import Policy as LegacyPolicy


def song():
    timings = [BeatSpan(start_beat="1", length_beats="1/4"),
               SampleSpan(start_sample=36000, length_samples=6000)]
    return make_document(
        "sample", clock=Timeline(bpm=120, downbeat_sample=0),
        lyrics=[LyricInput(id="verse", text="red read", readings={1: 1}),
                LyricInput(id="other", text="zzzyyqqww")],
        flow=[FlowTarget(id=f"f{i}", timing=t, accent="strong", vowel_fraction=.8) for i, t in enumerate(timings)],
        melody=[MelodyNote(id=f"n{i}", timing=t.model_copy(), midi_pitch=60 + i) for i, t in enumerate(timings)],
        alignments=[Alignment(id=f"a{i}", slot_id=f"f{i}", syllable_id=f"verse:w{i+1}:s1",
                              note_ids=[f"n{i}"]) for i in (0, 1)],
    )["document"]


def test_rhyme_scores_selected_phones_without_overriding_the_target():
    song_a = song()
    policy = LegacyPolicy(hard=[dict(id="r", kind="min_rhyme", line_id="verse", target="red", min_weight=.95)])
    assert RhymeEngine().compare("red read", "red")["weight"] == 1
    result = assess(song_a, Policy.model_validate(policy.model_dump()))
    assert not result["eligible"]
    assert result["hard"][0]["actual"] == pytest.approx(.772016002920944)
    assert result["hard"][0]["candidate_phones"] == ["R", "IY1", "D"]
    assert "red read" not in json.dumps(result, allow_nan=False)
    profile = {"vowel_rules": [{"sounds": ["IY", "EH"], "weight": .99}]}
    assert assess(song_a, policy, rhyme_profile=profile)["eligible"]
    song_a.lyrics[0].words[1].syllables[0].phonemes = ["R", "EH1", "D"]
    assert assess(song_a, policy)["hard"][0]["actual"] == 1
    unknown = Policy(hard=[dict(id="r", kind="min_rhyme", line_id="verse", target="zzzyyqqww", min_weight=0)])
    assert assess(song_a, unknown)["hard"][0]["status"] == "unknown"


def test_legacy_slot_and_line_rules_use_only_relevant_evidence():
    doc = song()
    slots = ["f0", "f1"]
    rules = [
        dict(id="n", kind="syllable_count", line_id="verse", count=2),
        dict(id="s", kind="stress_matches", slot_ids=slots),
        dict(id="d", kind="max_consonants_per_second", slot_ids=slots, maximum=16),
        dict(id="v", kind="min_vowel_seconds", slot_ids=slots, seconds=.1),
        dict(id="b", kind="require_line_alignment", line_id="verse"),
        dict(id="c", kind="count", track="words", count=3),
    ]
    prefs = [dict(id="u", kind="syllable_count", line_id="other", count=1)]
    result = assess(doc, Policy(hard=rules, preferences=prefs))
    assert result["eligible"]
    assert result["preferences"][0]["status"] == "unknown"
    assert not assess(doc, Policy(hard=prefs))["eligible"]
    doc.flow[0].accent, doc.flow[1].vowel_fraction = "weak", None
    doc.alignments[0].syllable_id = "verse:w2:s1"
    result = assess(doc, Policy(hard=rules))
    assert [row["status"] for row in result["hard"]] == ["pass", "fail", "pass", "unspecified", "fail", "pass"]
    assert result["hard"][4]["actual"] == ["verse:w1:s1"]


@pytest.mark.parametrize("mode", ["score", "performance"])
def test_bpm_only_edit_can_reverse_order_despite_raw_track_equality(mode):
    base = song()
    edit = base.model_copy(deep=True)
    edit.clock.bpm = 60
    policy = Policy(hard=[
        dict(id="raw", kind="keep", track="flow"),
        dict(id="lock", kind="keep_occurrences", fields=["order"], tolerance_samples=48000),
        dict(id="times", kind="keep_occurrences", fields=["start", "duration"]),
        dict(id="change", kind="require_effect", effect="order"),
    ])
    result = assess(edit, policy, baseline=base, mode=mode)
    assert not result["eligible"]
    assert [r["status"] for r in result["hard"]] == ["pass", "fail", "fail", "pass"]
    assert result["hard"][1]["actual"]["changes"][0]["after"] == [["a1"], ["a0"]]
    assert [r["field"] for r in result["hard"][2]["actual"]["changes"]] == ["start", "duration"]
    assert assess(edit, Policy(), baseline=base, mode=mode)["eligible"]


def test_only_selected_changes_count_and_flow_onset_depends_on_projection():
    base = song()
    edit = base.model_copy(deep=True)
    edit.flow[1].timing.start_sample += 24
    policy = Policy(hard=[
        dict(id="local", kind="keep", track="flow", ids=["f0"]),
        dict(id="others", kind="keep_occurrences", exclude_ids=["a1"],
             fields=["start", "duration", "pitch", "binding", "pronunciation"]),
        dict(id="tolerance", kind="keep_occurrences", fields=["start"], tolerance_samples=24),
        dict(id="change", kind="require_effect", effect="onset", occurrence_ids=["a1"], tolerance_samples=23),
    ])
    assert assess(edit, policy, baseline=base, mode="performance")["eligible"]
    assert assess(edit, policy, baseline=base, mode="score")["hard"][-1]["status"] == "fail"
    edit.melody[0].midi_pitch += 1
    result = assess(edit, policy, baseline=base, mode="performance")
    assert not result["eligible"]
    assert result["hard"][1]["actual"]["changes"] == [{"id": "a0", "field": "pitch"}]


def test_repeated_syllables_and_reverse_lyrics_need_no_implicit_lock():
    base = song()
    edited = base.model_copy(deep=True)
    edited.alignments[0].syllable_id = "verse:w2:s1"
    assert assess(edited, Policy(), baseline=base)["eligible"]
    changes = Policy(hard=[dict(id="lock", kind="keep_occurrences", fields=["binding", "pronunciation"])])
    result = assess(edited, changes, baseline=base)
    assert [c["field"] for c in result["hard"][0]["actual"]["changes"]] == ["binding", "pronunciation"]
    edited.alignments[1].syllable_id = "verse:w1:s1"
    assert assess(edited, Policy(hard=[dict(id="all", kind="require_line_alignment", line_id="verse")]),
                  baseline=base)["eligible"]
    edited.alignments.pop()
    assert not assess(edited, changes, baseline=base)["eligible"]


def test_unsupported_and_absent_evidence_do_not_become_success():
    base = song()
    edited = base.model_copy(deep=True)
    edited.clock.bpm = None
    edited.flow[0].accent = None
    policy = Policy(hard=[
        dict(id="gain", kind="require_effect", effect="gain"),
        dict(id="accent", kind="stress_matches", slot_ids=["f0"]),
        dict(id="time", kind="keep_occurrences", fields=["start"]),
        dict(id="pitch", kind="keep_occurrences", fields=["pitch"]),
        dict(id="other", kind="keep_occurrences", fields=["start"], occurrence_ids=["a1"]),
    ])
    result = assess(edited, policy, baseline=base)
    assert not result["eligible"]
    assert [r["status"] for r in result["hard"]] == ["unsupported", "unspecified", "unknown", "pass", "pass"]
    assert assess(edited, policy)["hard"][3]["status"] == "unknown"
    with pytest.raises(ValidationError, match="unique"):
        Policy(hard=[policy.hard[0]], preferences=[policy.hard[0]])


def test_split_unison_is_a_binding_change_without_a_pitch_change():
    base = song()
    edited = base.model_copy(deep=True)
    note = edited.melody[1]
    note.timing.length_samples //= 2
    part = note.model_copy(update={"id": "continuation"}, deep=True)
    part.timing.start_sample += note.timing.length_samples
    edited.melody.append(part)
    edited.alignments[1].note_ids.insert(0, part.id)
    policy = Policy(hard=[
        dict(id="pitch", kind="require_effect", effect="pitch"),
        dict(id="binding", kind="keep_occurrences", fields=["binding"]),
        dict(id="time", kind="keep_occurrences", fields=["start", "duration"]),
    ])
    result = assess(edited, policy, baseline=base)
    assert [r["status"] for r in result["hard"]] == ["fail", "fail", "pass"]
    part.midi_pitch += 1
    assert assess(edited, policy, baseline=base)["hard"][0]["status"] == "pass"


def test_malformed_saved_rhyme_profile_only_affects_rhyme():
    policy = Policy(hard=[dict(id="n", kind="syllable_count", line_id="verse", count=2)],
                    preferences=[dict(id="r", kind="min_rhyme", line_id="verse", target="red", min_weight=.95)])
    result = assess(song(), policy, rhyme_profile={"pronunciations": {"red": ["NOTAPHONE"]}})
    assert result["eligible"]
    assert result["preferences"][0]["status"] == "unsupported"


def _sung_policy(**scope):
    return Policy(hard=[
        dict(id="coverage", kind="require_sung_coverage", **scope),
        dict(id="order", kind="require_sung_order", **scope),
        dict(id="once", kind="sung_count", count=1, **scope),
    ])


def test_stay_here_order_coverage_and_count_are_independently_opt_in():
    base = song()
    doc = make_document("stay", clock=base.clock, flow=base.flow, melody=base.melody,
                        alignments=base.alignments, lyrics=[LyricInput(id="verse", text="stay here"),
                                                          LyricInput(id="other", text="zzzyyqqww")])["document"]
    local = _sung_policy(line_id="verse")
    assert assess(doc, local)["eligible"]
    assert [r["status"] for r in assess(doc, _sung_policy())["hard"]] == ["unknown"] * 3
    doc.alignments[0].syllable_id, doc.alignments[1].syllable_id = "verse:w2:s1", "verse:w1:s1"
    assert assess(doc, Policy())["eligible"]
    assert [r["status"] for r in assess(doc, local)["hard"]] == ["pass", "fail", "pass"]
    assert facts(doc)["coverage"]["examples"]["inverted_occurrence_pairs"] == [["a0", "a1"]]
    doc.alignments[0].syllable_id = "verse:w1:s1"
    assert assess(doc, Policy())["eligible"]
    rows = assess(doc, local)["hard"]
    assert [r["status"] for r in rows] == ["fail", "pass", "fail"]
    assert rows[2]["example_counts"] == {"verse:w1:s1": 2, "verse:w2:s1": 0}
    assert facts(doc)["coverage"]["repeated_syllables"] == 1
    assert facts(doc)["coverage"]["missing_syllables"] == 1


def test_diagnostics_page_does_not_change_coverage_or_invent_targets():
    doc = song()
    doc.flow[1].accent = doc.flow[1].vowel_fraction = None
    first = facts(doc, limit=1)
    assert first["next_offset"] == 1 and first["selected_count"] == 2
    assert first["coverage"]["covered_syllables"] == 2
    assert first["coverage"]["unresolved_words"] == 1
    assert first["occurrences"][0]["stress_matches_target"] is True
    second = facts(doc, offset=first["next_offset"])
    assert second["next_offset"] is None
    row = second["occurrences"][0]
    assert row["phonemes"] == ["R", "IY1", "D"] and row["vowel"] == "IY"
    assert row["lexical_stress"] == 1 and row["stress_matches_target"] is None
    assert row["consonants_per_second"] == 16 and row["vowel_target_sec"] is None
    assert row["issues"] == {"accent_target": "no_accent_target", "vowel_fraction": "no_vowel_fraction"}
    selected = facts(doc, occurrence_ids=["a1"])
    assert selected["coverage"] == first["coverage"] and selected["occurrences"] == [row]
    assert "eligible" not in selected and "red read" not in json.dumps(selected, allow_nan=False)
    with pytest.raises(ValueError, match="Unknown occurrence"):
        facts(doc, occurrence_ids=["wrong"])


def test_projected_vowel_and_density_use_note_duration_in_score_mode():
    doc = song()
    doc.melody[1].timing.length_samples = 3000
    rules = [dict(id="v", kind="min_vowel_seconds", seconds=.08, slot_ids=["f1"]),
             dict(id="d", kind="max_consonants_per_second", maximum=20, slot_ids=["f1"])]
    projected = Policy(hard=[r | {"timing": "projected"} for r in rules])
    assert assess(doc, Policy(hard=rules))["eligible"]
    assert assess(doc, projected, mode="performance")["eligible"]
    rows = assess(doc, projected, mode="score")["hard"]
    assert [r["status"] for r in rows] == ["fail", "fail"]
    assert [r["timing_source"] for r in rows] == ["score", "score"]
    row = facts(doc, mode="score", occurrence_ids=["a1"])["occurrences"][0]
    assert rows[0]["actual"]["f1"] == row["vowel_target_sec"] == .05
    assert rows[1]["actual"]["f1"] == row["consonants_per_second"] == 32


def test_sung_projection_distinguishes_skipped_and_unresolved():
    doc = song()
    local = _sung_policy(line_id="verse")
    doc.clock.bpm = None
    assert [r["status"] for r in assess(doc, local)["hard"]] == ["unknown"] * 3
    assert facts(doc)["occurrences"][0]["issues"]["timing"] == "unresolved_timing"
    doc.clock.bpm = 120
    doc.alignments[0].note_ids.clear()
    assert assess(doc, local, mode="performance")["eligible"]
    assert [r["status"] for r in assess(doc, local)["hard"]] == ["fail", "pass", "fail"]
    assert facts(doc)["coverage"]["skipped_occurrences"] == 1
