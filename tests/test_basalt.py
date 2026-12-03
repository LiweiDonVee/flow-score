from io import BytesIO

import pytest

from flow_score import lyrics
from flow_score.basalt import _completion, _read_scores, _Token
from flow_score.core import execute


def test_joint_basalt_input_keeps_crossing_tokens_and_utf8_offsets():
    class Tokenizer:
        pieces = [b"P", "hé".encode(), b" x.", b" ", "é".encode()]

        def encode(self, text, parse_special):
            assert parse_special and text.encode() == b"".join(self.pieces)
            return list(range(len(self.pieces)))

        def token_bytes(self, token_id):
            return self.pieces[token_id]

    completion = _completion(Tokenizer(), "P", "hé", "x", ". é")
    assert (completion.start_byte, completion.end_byte) == (5, 6)
    assert completion.targets == [
        _Token(2, 2, 4, 7, "candidate"),
        _Token(3, 3, 7, 8, "right"),
        _Token(4, 4, 8, 10, "right"),
    ]


def test_target_tsv_retains_an_unlikely_token():
    token = _Token(8, 224, 12, 16, "candidate")
    row, = _read_scores(BytesIO(b"7 224 -32.750000 4 -0.410000\n"), [token])
    assert row["logp"] == -32.75


@pytest.mark.parametrize(
    "data",
    [b"", b"7 998 -3.75 4 -0.41\n", b"7 224 nan 4 -0.41\n", b"7 224 -3.75 4 -0.41\nextra"],
)
def test_native_target_mismatches_fail_instead_of_receiving_zero(data):
    with pytest.raises(RuntimeError):
        _read_scores(BytesIO(data), [_Token(8, 224, 12, 16, "right")])


def test_basalt_ranking_reuses_original_weights_and_preserves_duplicate_input_indices(monkeypatch):
    request = {"candidates": ["light", "door", "light"], "target": "night", "target_syllables": 1}
    joint = [-3.0, -1.0, -0.5]
    expected = execute("rank-candidates", request | {"model_scores": joint})["result"]

    def score(backend, candidates, left, right, intent):
        assert backend == "basalt-gemma4-26b"
        assert candidates == request["candidates"]
        return {"input_scores": [
            {"input_index": index, "text": candidate, "joint": {"mean_logp": mean}}
            for index, (candidate, mean) in enumerate(zip(candidates, joint))
        ]}

    monkeypatch.setattr(lyrics, "score_basalt", score)
    response = execute("rank-candidates", request | {"scoring_backend": "basalt-gemma4-26b"})
    assert response["ok"], response
    result = response["result"]
    assert result.pop("scoring_backend") == "basalt-gemma4-26b"
    assert [row["input_index"] for row in result.pop("basalt")["input_scores"]] == [0, 1, 2]
    assert result == expected


def test_explicit_backend_rejects_conflicting_controls_and_reports_missing_config(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOW_SCORE_BASALT_CONFIG", str(tmp_path / "missing.json"))
    request = {"candidates": ["light"], "target": "night"}
    assert execute("rank-candidates", request | {"use_model": False})["result"]["scoring_mode"] == "phonetic_only"
    baseline = request | {"scoring_backend": "basalt-gemma4-12b"}
    for conflict in ({"use_model": False}, {"model_scores": [0]}, {"model": "4b"}, {"quantization": "nf4"}):
        assert execute("rank-candidates", baseline | conflict)["error"]["code"] == "invalid_request"
    missing = execute("rank-candidates", baseline)["error"]
    assert missing["code"] == "operation_failed" and "FLOW_SCORE_BASALT_CONFIG" in missing["message"]
    for operation in ("write", "suggest-lyrics", "search-lyrics", "singing-render"):
        schema = execute("schema", {"command": operation})["result"]["request"]
        assert "scoring_backend" not in schema["properties"]
