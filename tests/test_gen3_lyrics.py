import pytest

from flow_score import lyrics
from flow_score.gen2.document import (
    Alignment, Alternative, FlowTarget, LyricInput, SampleSpan, document_hash, make_document, revise_document,
)
from flow_score.gen3.lyrics import ProposalOptions, propose


@pytest.fixture
def song():
    return make_document(
        "demo", lyrics=[LyricInput(id="v", text="Stay, deep blue sky!"), LyricInput(id="h", text="rain")],
        flow=[FlowTarget(id=f"f{i}", timing=SampleSpan(start_sample=i * 5000, length_samples=4500))
              for i in range(4)],
        alignments=[Alignment(id=f"a{i}", slot_id=f"f{i}", syllable_id=f"v:w{n}:s1")
                    for i, n in enumerate((3, 2, 3, 4))],
    )["document"]


def test_local_rebinding_keeps_all_repeated_instances_and_defers_conflicts(song):
    base = document_hash(song)
    rows = propose(song, ProposalOptions(
        word_ids=["v:w2", "v:w3"], texts=["water", "light", "fire", "record", "deep blue"],
        rebind_equal_syllables=True, use_model_for_ranking=False,
    ))
    assert rows[0]["proposal"]["context"] == {"left": "Stay, ", "right": " sky!", "intent": ""}
    assert [row["proposal"]["rebind"] for row in rows] == [
        "by_syllable_order", "syllable_count_mismatch", "unresolved_syllables", "ambiguous_reading", "unchanged",
    ]
    assert all(not row["edits"][0]["rebind"] for row in rows[1:])
    edits = [Alternative(id=row["id"], edits=row["edits"]) for row in rows]
    first, *rejected, last = revise_document(song, base, edits)["candidates"]
    assert all(row["code"] == "unresolved_lyric_anchors" for row in rejected)
    updated = first["document"]
    assert updated.lyrics[0].text == "Stay, water sky!"
    a, b = updated.lyrics[0].words[1].syllables
    assert [link.syllable_id for link in updated.alignments] == [b.id, a.id, b.id, "v:w4:s1"]
    assert document_hash(song) == base == last["document_sha256"]


def test_explicit_scores_track_duplicate_indices_and_context_without_inference(song, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("supplied scores must never load a model")

    for name in ("_local_inference", "_model_query", "score_basalt"):
        monkeypatch.setattr(lyrics, name, forbidden)
    request = dict(line_id="v", start_word=2, end_word=3, texts=["light", "green", "light"])
    unscored = propose(song, ProposalOptions(**request, use_model_for_ranking=False))[0]["proposal"]
    assert unscored["scores"] == {} and "lm_mean_logprob" in unscored["missing"]
    assert unscored["score_scope"] is None
    request.update(model_scores=[-3, -2, -1], model_input_sha256=unscored["model_input_sha256"])
    for target in (None, "night"):
        proposals = [item["proposal"] for item in propose(song, ProposalOptions(**request, target=target))]
        assert [p["input_index"] for p in proposals] == [2, 1, 0]
        assert [p["scores"]["lm_mean_logprob"] for p in proposals] == [-1, -2, -3]
        assert all(("rhyme" in p["missing"]) == (target is None) for p in proposals)
        assert len({p["input_sha256"] for p in proposals}) == 3
        assert all(p["score_scope"] == "caller_defined" for p in proposals)
    with pytest.raises(ValueError, match="model_input_sha256"):
        propose(song, ProposalOptions(**request, intent="a different meaning"))
    song.lyrics[0].text += "?"
    with pytest.raises(ValueError, match="model_input_sha256"):
        propose(song, ProposalOptions(**request))


def test_meter_does_not_require_rhyme_or_invent_pronunciation(song):
    opts = ProposalOptions(word_ids=["v:w2"], texts=["water", "green", "fire"], target_syllables=1,
                           use_model_for_ranking=False)
    items = [row["proposal"] for row in propose(song, opts)]
    assert [p["text"] for p in items] == ["green", "water", "fire"]
    assert all("rhyme" in p["missing"] and p["target"] is None for p in items)
    assert "gap_syllable_count" in items[-1]["missing"]
    assert "adjusted_score" not in items[-1]["scores"]


def test_real_dictionary_keeps_native_lookup_and_line_context(song):
    options = ProposalOptions(line_id="v", start_word=3, source="dictionary", target="night",
                              dictionary_options={"mode": "phonetic", "collapse_homophones": False}, limit=2)
    items = [row["proposal"] for row in propose(song, options)]
    assert len(items) == 2
    assert all(p["context"]["right"] == "!" and p["context"]["left"] == "Stay, deep blue " for p in items)
    assert all(p["upstream"]["mode"] == "phonetic" and p["upstream"]["vocabulary_evaluated"] > 0 for p in items)
    assert all(p["scores"]["lookup_score"] == p["scores"]["rhyme"]["weight"] for p in items)


@pytest.mark.parametrize("target", [None, "night"])
def test_basalt_contract_preserves_native_token_sections_after_sorting(song, monkeypatch, target):
    def fixture_scores(backend, candidates, left, right, intent):
        assert backend == "basalt-gemma4-12b"
        assert (left, right, intent) == ("Stay, deep ", " sky!", "dusk")
        return {"input_scores": [
            {"input_index": i, "text": text, "joint": {"mean_logp": mean, "sum_logp": 2 * mean, "tokens": 2},
             "candidate": {"mean_logp": mean - .5}, "right": {"mean_logp": mean + .5},
             "tokens": [{"section": "candidate", "logp": mean - .5}, {"section": "right", "logp": mean + .5}]}
            for i, (text, mean) in enumerate(zip(candidates, [-4, -1]))
        ]}

    monkeypatch.setattr(lyrics, "score_basalt", fixture_scores)
    options = ProposalOptions(word_ids=["v:w3"], texts=["red", "light"], target=target, intent="dusk",
                              scoring_backend="basalt-gemma4-12b", use_model_for_ranking=True)
    first, second = [row["proposal"] for row in propose(song, options)]
    assert first["text"] == "light" and first["input_index"] == 1
    assert first["score_scope"] == "candidate_and_right"
    assert first["scores"]["lm_sum_logprob"] == -2
    assert first["scores"]["scored_tokens"] == 2
    assert "lm_sum_logprob" not in first["missing"]
    assert first["scores"]["basalt"]["tokens"][1] == {"section": "right", "logp": -.5}
    assert second["scores"]["basalt"]["candidate"]["mean_logp"] == -4.5
    assert "input_scores" not in first["upstream"]["basalt"]


def test_unknown_pronunciation_keeps_upstream_fallback_separate_from_evidence(song):
    options = ProposalOptions(word_ids=["v:w3"], texts=["zzxxyyqq"], target="night")
    row = propose(song, options)[0]["proposal"]
    assert row["scores"]["rhyme"]["status"] == "unknown_pronunciation"
    assert "rhyme" in row["missing"]
    assert row["upstream"]["warnings"]


def test_explicit_qwen_uses_the_existing_proposer_with_the_local_gap(song, monkeypatch):
    def suggest(**request):
        assert (request["left"], request["right"], request["intent"]) == ("Stay, ", " sky!", "ocean")
        assert (request["model"], request["target"], request["count"]) == ("4b", "true", 1)
        return {"candidates": [{"text": "blue", "lm_mean_logprob": -2, "lm_sum_logprob": -6, "scored_tokens": 3}],
                "scoring_mode": "local_model", "proposal_raw_output": '["blue"]'}

    monkeypatch.setattr(lyrics, "suggest_lyrics", suggest)
    options = ProposalOptions(line_id="v", start_word=1, end_word=3, source="qwen", intent="ocean",
                              target="true", limit=1, model="4b")
    row = propose(song, options)[0]["proposal"]
    assert row["scores"]["lm_sum_logprob"] == -6 and row["score_scope"] == "candidate_and_right"
    assert "candidate_mean_logprob" in row["missing"] and "proposal_raw_output" not in row["upstream"]


@pytest.mark.parametrize("options", [
    {"word_ids": ["v:w1", "v:w3"]}, {"word_ids": ["v:w4", "h:w1"]}, {"word_ids": ["v:w3", "v:w2"]},
    {"line_id": "v", "end_word": 8}, {"line_id": "v", "start_word": 1, "end_word": 1},
    {"line_id": "v", "word_ids": ["v:w1"]}, {"line_id": "v", "rhyme_strength": 1.5},
    {"line_id": "v", "model_scores": [0, 1]}, {"line_id": "v", "model_scores": [0], "use_model_for_ranking": True},
    {"line_id": "v", "scoring_backend": "basalt-gemma4-12b"},
])
def test_invalid_ranges_and_inference_options_fail_closed(song, options):
    with pytest.raises(ValueError):
        propose(song, ProposalOptions(texts=["blue"], **options))
