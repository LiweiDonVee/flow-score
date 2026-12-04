"""Qwen4's native token-space format for text-only lyric scoring."""

from __future__ import annotations

import importlib.util
import json
from functools import lru_cache
from pathlib import Path

BACKEND = "basalt-qwen4-35b-a3b-nvfp4"
CONTEXT = 256
ENGINE_COMMIT = "bb75768bba9729f8977fd2ca254255a88312b45b"


def _tool(runtime_dir: Path, name: str):
    source = runtime_dir / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_flow_score_qwen4_{name}", source)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load Basalt Qwen4 tokenizer tool {source}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=1)
def load_tokenizer(runtime_dir: Path, model: Path, _model_mtime_ns: int):
    # These two standalone tools can be loaded under their own names even when
    # an MCP server already imported the Gemma release's modules.
    pack = _tool(runtime_dir, "model_file").ModelFile(str(model))
    if json.loads(pack.read("meta")).get("gguf_kv", {}).get("general.architecture") != "qwen4exp":
        raise ValueError("The Basalt Qwen4 option requires a qwen4exp model pack")
    try:
        fields = {name: pack.read("tokenizer/" + name) for name in
                  ("vocab.json", "merges.txt", "token_type.json", "tokenizer.json")}
        vocab = json.loads(fields["vocab.json"])
        tokens = [""] * len(vocab)
        for text, index in vocab.items():
            tokens[index] = text
        tokenizer = _tool(runtime_dir, "tokenizer").Tokenizer(
            tokens, fields["merges.txt"].decode("utf-8").split("\n"),
            json.loads(fields["token_type.json"]), pre=json.loads(fields["tokenizer.json"])["pre"],
        )
    except KeyError as exc:
        raise ValueError(f"The Qwen4 pack lacks a native tokenizer field: {exc}") from exc
    if tokenizer.encode("<think></think>", parse_special=True) != [248068, 248069]:
        raise ValueError("The model pack does not have the expected Qwen4 thinking control tokens")
    return tokenizer


def encode_text(tokenizer, text: str) -> list[int]:
    # In Basalt, parse_special=False still matches USER_DEFINED controls.
    return tokenizer.encode(text, parse_special=False, plain=[(0, len(text))])


def chat_prefix(tokenizer, messages: list[dict[str, str]]) -> tuple[str, list[int]]:
    """Encode the pinned Qwen4 text-only prompt with reasoning effort off."""
    segments = []
    for message in [{"role": "system", "content": "Reasoning effort is set to off."}, *messages]:
        role = message["role"]
        if role not in {"system", "user"}:
            raise ValueError("Qwen4 lyric scoring uses system and user text turns")
        segments.extend([
            (f"<|im_start|>{role}\n", True),
            (message["content"], False),
            ("<|im_end|>\n", True),
        ])
    segments.extend([("<|im_start|>assistant\n", True), ("<think>", True), ("</think>", True)])
    ids = []
    for text, control in segments:
        ids.extend(tokenizer.encode(text, parse_special=True) if control else encode_text(tokenizer, text))
    return "".join(text for text, _ in segments), ids
