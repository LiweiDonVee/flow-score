"""Routing and evidence checks. Actual weight and transport runs live in the local acceptance report."""

import json

import pytest

from flow_score import e2b
from flow_score.core import execute
from flow_score.gen2.document import LyricInput, make_document
from flow_score.gen3.lyrics import ProposalOptions, propose


@pytest.fixture
def host(monkeypatch, tmp_path):
    path = tmp_path / "scoring.json"
    path.write_text(json.dumps({"english_rap_default": True}))
    monkeypatch.setenv("FLOW_SCORE_SCORING_CONFIG", str(path))
    return path


def fixture_scores(texts, left, right, intent):
    assert (left, right, intent) == ("I catch the ", " before dawn", "")
    return {"adapter_sha256": "a" * 64, "input_scores": [
        {"input_index": i, "text": text, "candidate": {"mean_logp": -3.0},
         "right": {"mean_logp": -1.0}, "joint": {"mean_logp": value, "sum_logp": 3 * value, "tokens": 3}}
        for i, (text, value) in enumerate(zip(texts, [-3.0, -1.0, -3.0]))
    ]}


def test_implicit_scorer_and_conflicts(host, monkeypatch):
    request = {"left": "I catch the ", "right": " before dawn", "target": "night",
               "strength": 1.2, "target_syllables": 1, "candidates": ["flight", "light", "flight"]}
    missing = execute("rank-candidates", request)
    assert missing["error"]["code"] == "operation_failed" and "No substitute" in missing["error"]["message"]
    assert execute("rank-candidates", request | {"use_model": False})["result"]["scoring_mode"] == "phonetic_only"
    expected = execute("rank-candidates", request | {"model_scores": [-3, -1, -3]})["result"]
    monkeypatch.setattr(e2b, "score_e2b", fixture_scores)
    got = execute("rank-candidates", request)["result"]
    assert got["scoring_backend"] == e2b.BACKEND and got["scoring_mode"] == "local_model"
    assert got == execute("rank-candidates", request | {"scoring_backend": e2b.BACKEND})["result"]
    for actual, reference in zip(got["candidates"], expected["candidates"]):
        assert all(actual[k] == reference[k] for k in ("text", "lm_mean_logprob", "adjusted_score",
                                                        "rank_weight", "syllable_weight", "rhyme"))
    for controls in ({"use_model": False}, {"model_scores": [-1, -2, -3]}, {"model": "9b"}, {"quantization": "nf4"}):
        result = execute("rank-candidates", request | controls | {"scoring_backend": e2b.BACKEND})
        assert result["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("target", [None, "night"])
def test_edits_take_local_default_and_preserve_input_order_evidence(target, host, monkeypatch):
    monkeypatch.setattr(e2b, "score_e2b", fixture_scores)
    line = {"id": "v", "text": "I catch the train before dawn"}
    texts = ["flight", "light", "flight"]
    song = make_document("demo", lyrics=[LyricInput(**line)])["document"]
    selection = dict(line_id="v", start_word=3, end_word=4, target=target)
    proposals = [row["proposal"] for row in propose(song, ProposalOptions(**selection, texts=texts))]
    assert [p["input_index"] for p in proposals] == [1, 0, 2]
    for p in proposals:
        assert p["scoring_backend"] == e2b.BACKEND and p["score_scope"] == "candidate_and_right"
        assert p["scores"]["e2b"]["input_index"] == p["input_index"]
        assert "right_mean_logprob" not in p["missing"] and p["scores"]["scored_tokens"] == 3
    for disabled in ({"use_model_for_ranking": False}, {"model_scores": [-1, -2, -3]}):
        result = propose(song, ProposalOptions(**selection, texts=texts, **disabled))
        assert result[0]["proposal"]["scoring_backend"] is None
    legacy = {"score": {"id": "s", "lyrics": [line]}, "span": {"line_id": "v", "start": 12, "end": 17},
              "texts": texts, "target": target}
    result = execute("write", legacy)["result"]
    assert result["upstream"]["scoring_backend"] == e2b.BACKEND
    assert result["candidates"][0]["proposal"]["text"] == "light"
    off = execute("write", legacy | {"use_model_for_ranking": False})["result"]
    assert "e2b" not in off["upstream"]


def test_do_not_infer_on_bypass_or_mixed_script(host):
    from flow_score.lyrics import scoring_choice
    assert scoring_choice("auto", ["don't", "ain’t"], "I", "know", enabled=None) == (e2b.BACKEND, True)
    for args in ({"enabled": True, "model": "4b"}, {"enabled": True, "quantization": "none"}):
        assert scoring_choice("auto", ["a"], "b", "c", **args) == ("mumble-rhyme", True)
    assert scoring_choice("mumble-rhyme", ["rap"], "", "", enabled=None) == ("mumble-rhyme", True)
    assert scoring_choice("auto", ["街头"], "", "", enabled=None) == ("mumble-rhyme", False)
    assert scoring_choice("auto", ["rap"], "中文", "", enabled=None) == ("mumble-rhyme", False)
    host.write_text("{")
    assert scoring_choice("auto", ["a"], "", "", enabled=False) == ("mumble-rhyme", False)
    with pytest.raises(RuntimeError, match="configuration"):
        scoring_choice("auto", ["a"], "", "", enabled=True)
