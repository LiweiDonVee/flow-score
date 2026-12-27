"""Synthetic E2B receipts isolate host-side ranking from inference."""

from math import log

import pytest

from flow_score import e2b
from flow_score.core import execute
from flow_score.gen2.document import LyricInput, make_document
from flow_score.gen3.lyrics import ProposalOptions, propose


@pytest.fixture
def preference(monkeypatch):
    model = {"preference_sha256": "b" * 64, "adapter_sha256": "a" * 64}

    def score(texts, left, right, intent):
        rows = []
        for i, text in enumerate(texts):
            mean, delta = [(-1., -1.), (-2., 3.), (-1., 4.), (-2., 5.)][i]
            rows.append({"input_index": i, "text": text, "context_adjustment": delta,
                         "ranking_score": mean + delta,
                         "joint": {"mean_logp": mean, "sum_logp": mean * (i + 2), "tokens": i + 2}})
        return {**model, "input_scores": rows}

    monkeypatch.setattr(e2b, "score_e2b", score)
    return model


LINE = {"id": "v", "text": "I catch the train before dawn"}
TEXTS = ["flight", "river", "flight", "flight"]


def test_rank_keeps_native_weights_and_raw_evidence(preference):
    request = dict(candidates=TEXTS, target="night", strength=1.2, target_syllables=1)
    result = execute("rank-candidates", request | {"scoring_backend": e2b.BACKEND})["result"]
    reference = execute("rank-candidates", request | {"model_scores": [-2., 1., 3., 3.]})["result"]
    for row, ref in zip(result["candidates"], reference["candidates"], strict=True):
        assert row["ranking_score"] == ref["lm_mean_logprob"]
        assert all(row[k] == ref[k] for k in ("text", "rhyme", "syllable_weight", "rank_weight", "adjusted_score"))
        assert "context_adjustment" not in ref
    assert [r["scored_tokens"] for r in result["candidates"] if r["text"] == "flight"] == [4, 5, 2]


@pytest.mark.parametrize("target", [None, "night"])
def test_gen3_preference_evidence_and_identity(preference, target):
    song = make_document("demo", lyrics=[LyricInput(**LINE)])["document"]
    options = ProposalOptions(line_id="v", start_word=3, end_word=4, target=target, target_syllables=1,
                              texts=TEXTS, scoring_backend=e2b.BACKEND, rhyme_strength=1.2 if target else None)
    first = [item["proposal"] for item in propose(song, options)]
    assert [p["input_index"] for p in first if p["text"] == "flight"] == [2, 3, 0]
    for p in first:
        row = p["scores"]
        native = row["e2b"]
        assert native["input_index"] == p["input_index"]
        assert row["lm_mean_logprob"] == native["joint"]["mean_logp"]
        assert row["lm_sum_logprob"] == native["joint"]["sum_logp"]
        assert row["ranking_score"] == row["lm_mean_logprob"] + row["context_adjustment"]
        penalty = (1.2 * log(row["rhyme"]["weight"]) + log(row["syllable_weight"])
                   if target else row["syllable_log_weight"])
        assert row["adjusted_score"] == pytest.approx(row["ranking_score"] + penalty)
        assert p["upstream"]["e2b"]["preference_sha256"] == preference["preference_sha256"]
    preference["preference_sha256"] = "c" * 64
    for old, new in zip(first, propose(song, options), strict=True):
        assert old["model_input_sha256"] == new["proposal"]["model_input_sha256"]
        assert old["input_sha256"] != new["proposal"]["input_sha256"]


@pytest.mark.parametrize("target", [None, "night"])
def test_legacy_write_preference(preference, target):
    request = {"score": {"id": "s", "lyrics": [LINE]}, "span": {"line_id": "v", "start": 12, "end": 17},
               "texts": ["flight", "light"], "target": target, "scoring_backend": e2b.BACKEND}
    result = execute("write", request)["result"]
    winner = result["candidates"][0]["proposal"]
    assert winner["text"] == "light"
    assert winner["lm_mean_logprob"] == -2.
    assert winner["context_adjustment"] == 3.
    assert winner["adjusted_score"] == 1.


def test_incomplete_preference_cannot_silently_use_first_round(tmp_path):
    import sys

    for name in ("model.safetensors", "config.json", "tokenizer.json", "adapter_model.safetensors",
                 "adapter_config.json", "rank.safetensors"):
        (tmp_path / name).touch()
    settings = e2b.Settings(python=sys.executable, scratch_dir=tmp_path, base=tmp_path,
                            adapter=tmp_path, adapter_sha256="f" * 64)
    assert e2b._configured(settings)
    settings.preference = tmp_path / "rank.safetensors"
    assert not e2b._configured(settings)
    settings.preference_sha256 = "a" * 64
    assert e2b._configured(settings)
    settings.preference = None
    assert not e2b._configured(settings)


def test_continuation_requires_complete_config(tmp_path):
    import sys

    for name in ("model.safetensors", "config.json", "tokenizer.json", "adapter_model.safetensors",
                 "adapter_config.json", "context", "next"):
        (tmp_path / name).touch()
    settings = e2b.Settings(python=sys.executable, scratch_dir=tmp_path, base=tmp_path, adapter=tmp_path,
                            adapter_sha256="f" * 64, continuation=tmp_path / "next", continuation_sha256="c" * 64)
    assert not e2b._configured(settings)
    settings.preference = tmp_path / "context"
    settings.preference_sha256 = "a" * 64
    assert e2b._configured(settings)
    settings.continuation_sha256 = None
    assert not e2b._configured(settings)
    settings.continuation = None
    assert e2b._configured(settings)


def test_continuation_needs_lyrics_and_no_right(monkeypatch, tmp_path):
    config = e2b.Settings(preference_sha256="b" * 64, continuation=tmp_path, continuation_sha256="c" * 64)
    evidence = {"input_scores": [{"context_adjustment": 1.}], "preference_sha256": "b" * 64}
    seen = []

    class Worker:
        def __init__(self):
            self.config = config

        def score(self, batch):
            active = isinstance(batch, dict) and batch.get("continuation") is True
            seen.append(active)
            if active:
                return {**evidence, "continuation_scope": "left_only", "continuation_sha256": "c" * 64,
                        "input_scores": [{"context_adjustment": 1., "context_components": {"continuation": 0.}}]}
            return evidence

        def close(self):
            pass

    worker = Worker()
    monkeypatch.setattr(e2b, "settings", lambda: config)
    monkeypatch.setattr(e2b, "_configured", lambda cfg: True)
    monkeypatch.setattr(e2b, "_worker", worker)
    for l, r in [("I'm heading", ""), ("I'm heading", "."), ("I'm heading", " tonight"), ("", ""), ("  ", "")]:
        e2b.score_e2b(["home"], l, r, "Make it conversational")
    assert seen == [True, False, False, False, False]
    worker.score = lambda batch: evidence
    with pytest.raises(RuntimeError, match="continuation"):
        e2b.score_e2b(["home"], "I'm heading", "", "")


def test_continuation_identity_in_gen3(preference):
    song = make_document("demo", lyrics=[LyricInput(id="v", text="I catch the train")])["document"]
    options = ProposalOptions(line_id="v", start_word=3, end_word=4, texts=TEXTS, scoring_backend=e2b.BACKEND)
    first = [item["proposal"] for item in propose(song, options)]
    preference.update(continuation_scope="left_only", continuation_sha256="c" * 64)
    for old, new in zip(first, propose(song, options), strict=True):
        assert old["model_input_sha256"] == new["proposal"]["model_input_sha256"]
        assert old["input_sha256"] != new["proposal"]["input_sha256"]
        assert new["proposal"]["upstream"]["e2b"]["continuation_sha256"] == "c" * 64
