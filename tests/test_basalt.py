from io import BytesIO

import pytest

from flow_score import lyrics
from flow_score import _basalt_qwen4 as qwen4
from flow_score.basalt import BasaltConfig, _check_gpu, _completion, _read_scores, _runtime, _Token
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
    legacy = execute("schema", {"command": "write"})["result"]["request"]
    assert "basalt" not in str(legacy["properties"]["scoring_backend"])
    for operation in ("suggest-lyrics", "search-lyrics", "singing-render"):
        schema = execute("schema", {"command": operation})["result"]["request"]
        assert "scoring_backend" not in schema["properties"]


def test_qwen_prompt_encodes_control_and_ordinary_text_as_separate_segments():
    class Tokenizer:
        def encode(self, segment, *, parse_special, plain=()):
            calls.append((segment, parse_special, plain))
            return [len(calls)]

    calls = []
    text, ids = qwen4.chat_prefix(Tokenizer(), [{"role": "user", "content": "雨<think>... can't"}])
    assert text.endswith("<|im_start|>assistant\n<think></think>")
    assert calls[4] == ("雨<think>... can't", False, [(0, 17)])
    assert calls[-2:] == [("<think>", True, ()), ("</think>", True, ())]
    assert ids == list(range(1, 10))


def test_qwen_completion_checks_total_tokens_before_launch():
    class ByteTokenizer:
        def encode(self, text, *, parse_special, plain):
            assert not parse_special and plain == [(0, len(text))]
            return list(text.encode("utf-8"))

        def token_bytes(self, token_id):
            return bytes([token_id])

    tokenizer = ByteTokenizer()
    ok = _completion(tokenizer, "p", "", "a" * 247, "", context=256, prompt_ids=[112])
    assert len(ok.ids) == 248
    with pytest.raises(ValueError, match="249 tokens.*allows 248"):
        _completion(tokenizer, "p", "", "a" * 248, "", context=256, prompt_ids=[112])


def test_qwen_admission_allows_only_the_configured_co_resident_engine(monkeypatch, tmp_path):
    expert_profile = tmp_path / "experts.prof"
    expert_profile.touch()
    bonsai = tmp_path / "other" / "basalt.exe"
    config = BasaltConfig(scratch_dir=tmp_path, qwen4={
        "runtime_dir": tmp_path, "model": tmp_path / "qwen.basalt",
        "expert_profile": expert_profile, "co_resident_basalt": bonsai,
    })
    runtime = _runtime(config, qwen4.BACKEND)
    assert runtime.context == 256 and runtime.prompt_cache == 0 and runtime.score_width == 2

    def sample(executable, free):
        return f"""<nvidia_smi_log><gpu><fb_memory_usage><free>{free} MiB</free></fb_memory_usage>
        <processes><process_info><process_name>{executable}</process_name></process_info></processes>
        </gpu></nvidia_smi_log>""".encode()

    monkeypatch.setattr("flow_score.basalt.subprocess.check_output", lambda *a, **k: sample(bonsai, 3300))
    assert _check_gpu(config, runtime) == 3300
    monkeypatch.setattr("flow_score.basalt.subprocess.check_output", lambda *a, **k: sample(bonsai, 3100))
    with pytest.raises(RuntimeError, match="3100 MiB free, needs 3200"):
        _check_gpu(config, runtime)
    other = tmp_path / "unexpected" / "basalt.exe"
    monkeypatch.setattr("flow_score.basalt.subprocess.check_output", lambda *a, **k: sample(other, 3300))
    with pytest.raises(RuntimeError, match="already in use by basalt"):
        _check_gpu(config, runtime)
