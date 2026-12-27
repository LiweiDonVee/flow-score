"""Private offline worker for a pinned text-only Gemma 4 E2B + PEFT adapter."""

from __future__ import annotations

import hashlib
import json
import math
import sys
import unicodedata
from pathlib import Path

MODEL = "google/gemma-4-E2B"
REVISION = "433813a669639fd7eaa83155828e9000ed357d53"
TOKENIZER_SHA = "9cad58a1ba9824a35574be51e8c9dcc2164a662cdfe56b1b008e06a231f80f0b"


def _digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def _normalize(text):
    return unicodedata.normalize("NFC", text).translate(str.maketrans({
        "’": "'", "‘": "'", "´": "'", "“": '"', "”": '"', "…": "...",
    }))


def _encode(tokenizer, item, limit):
    lo, hi, raw = item["start"], item["end"], item["full"]
    left, text, right = map(_normalize, (raw[:lo], raw[lo:hi], raw[hi:]))
    start, end = len(left), len(left) + len(text)
    full = left + text + right
    encoded = tokenizer.encode(full, add_special_tokens=False)
    if len(encoded.ids) > limit:
        raise ValueError(f"Completion has {len(encoded.ids)} text tokens, maximum {limit}. Shorten the context.")
    tokens = []
    for position, (token, (a, b)) in enumerate(zip(encoded.ids, encoded.offsets), 1):
        if b <= start or a == b:
            continue
        if (a < start and full[a:start].strip()) or (a < end < b and full[end:b].strip()):
            raise ValueError("A token spans the replacement boundary. Select a complete word or phrase.")
        tokens.append({"id": token, "position": position, "section": "candidate" if b <= end else "right",
                       "start": a, "end": b})
    if not tokens or tokens[0]["section"] != "candidate":
        raise ValueError("Candidate has no scoreable tokens")
    return {"ids": [2] + encoded.ids, "tokens": tokens, "span": [start, end]}


def _load(config):
    import torch
    from peft import PeftModel, get_peft_model_state_dict
    from safetensors import safe_open
    from safetensors.torch import load_file
    from transformers import Gemma4ForCausalLM, Gemma4TextConfig

    torch.set_num_threads(config["threads"])
    device = config["device"]
    if device == "cuda" and (not torch.cuda.is_available() or not torch.cuda.is_bf16_supported()
                             or torch.cuda.mem_get_info()[0] < 11000 * 2**20):
        raise RuntimeError("CUDA BF16 needs 11000 MiB free. Use device=cpu or free GPU memory.")
    base, adapter = Path(config["base"]), Path(config["adapter"])
    meta = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8"))
    if (meta.get("base_model_name_or_path"), meta.get("revision"), meta.get("r")) != (MODEL, REVISION, 8):
        raise RuntimeError("This adapter does not match the pinned Gemma 4 E2B base revision and rank")
    weights = adapter / "adapter_model.safetensors"
    if _digest(weights) != config["adapter_sha256"]:
        raise RuntimeError("Rap adapter SHA-256 mismatch")
    source = base / "model.safetensors"
    if source.stat().st_size != 10246621918:
        raise RuntimeError("Unexpected Gemma 4 E2B checkpoint size")
    # Keep the 4.7 GB per-layer embedding table file-backed on CPU. Windows HF
    # otherwise materializes it even when scoring only a handful of word IDs.
    prefix = "model.language_model."
    with safe_open(str(source), framework="pt", device="cpu", backend="mmap") as reader:
        state = {"model." + k[len(prefix):]: reader.get_tensor(k) for k in reader.keys() if k.startswith(prefix)}
    core, info = Gemma4ForCausalLM.from_pretrained(
        None, state_dict=state, config=Gemma4TextConfig.from_pretrained(str(base), local_files_only=True),
        dtype=torch.bfloat16, device_map={"": device}, attn_implementation="sdpa", output_loading_info=True,
    )
    del state
    for name in ("missing_keys", "mismatched_keys", "error_msgs", "conversion_errors"):
        if info.get(name):
            raise RuntimeError(f"Invalid Gemma text weights: {name}")
    redundant = {f"model.layers.{i}.self_attn.{key}.weight"
                 for i, layer in enumerate(core.model.layers) if layer.self_attn.is_kv_shared_layer
                 for key in ("k_norm", "k_proj", "v_proj")}
    if (set(info.get("unexpected_keys", ())) - redundant or len(core.model.state_dict()) != 540
            or core.config.vocab_size != 262144 or core.config.final_logit_softcapping != 30.0
            or core.lm_head.weight is not core.model.embed_tokens.weight):
        raise RuntimeError("Invalid Gemma 4 E2B text tower, vocabulary or tied head")
    core.requires_grad_(False)
    core.config.use_cache = False
    net = PeftModel.from_pretrained(core, str(adapter), is_trainable=False, local_files_only=True).eval()
    expected = load_file(str(weights), device="cpu")
    actual = get_peft_model_state_dict(net, save_embedding_layers=False)
    if len(actual) != 410 or set(actual) != set(expected) or not all(
        torch.equal(v.cpu(), expected[k]) for k, v in actual.items()
    ):
        raise RuntimeError("Loaded adapter does not match the 410 trained LoRA matrices")
    return net


def _stats(tokens):
    total = math.fsum(t["logp"] for t in tokens)
    return {"tokens": len(tokens), "sum_logp": total, "mean_logp": total / len(tokens) if tokens else None}


def _score(net, rows):
    import torch

    core = net.get_base_model()
    width = max(len(row["ids"]) - 1 for row in rows)
    # Right padding cannot affect earlier tokens in causal text attention.
    # Gather only scored states and bound the much wider vocabulary projection.
    with torch.inference_mode():
        ids = torch.tensor([row["ids"][:-1] + [0] * (width - len(row["ids"]) + 1) for row in rows],
                           device=core.device, dtype=torch.long)
        states = core.model(input_ids=ids, use_cache=False).last_hidden_state
        refs = [(i, token) for i, row in enumerate(rows) for token in row["tokens"]]
        for offset in range(0, len(refs), 64):
            section = refs[offset:offset + 64]
            h = states[[i for i, _ in section], [t["position"] - 1 for _, t in section]]
            logits = core.lm_head(h)
            cap = core.config.final_logit_softcapping
            logits = torch.tanh(logits / cap) * cap
            targets = torch.tensor([t["id"] for _, t in section], device=core.device)
            logps = logits.float().log_softmax(-1).gather(-1, targets[:, None]).flatten().tolist()
            for (_, token), score in zip(section, logps):
                if not math.isfinite(score):
                    raise RuntimeError("Non-finite Gemma token score")
                token["logp"] = score
    for row in rows:
        row["input_tokens_with_bos"] = len(row.pop("ids"))
        for key in ("candidate", "right"):
            row[key] = _stats([t for t in row["tokens"] if t["section"] == key])
        row["joint"] = _stats(row["tokens"])
    return rows


def run(config):
    if config.get("dependencies"):
        sys.path.insert(0, config["dependencies"])
    from tokenizers import Tokenizer

    tokenizer_path = Path(config["base"]) / "tokenizer.json"
    if _digest(tokenizer_path) != TOKENIZER_SHA:
        raise RuntimeError("Gemma tokenizer SHA-256 mismatch")
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    if tokenizer.token_to_id("<bos>") != 2 or tokenizer.token_to_id("<pad>") != 0:
        raise RuntimeError("Unexpected Gemma special tokens")
    net = None
    preference = None
    continuation = None
    extra = {}
    if config.get("preference"):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_e2b_preference", Path(__file__).with_name("_e2b_preference.py"),
        )
        branch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(branch)
    for line in sys.stdin:
        try:
            payload = json.loads(line)
            active = isinstance(payload, dict) and payload.get("continuation") is True
            items = payload["items"] if active else payload
            rows = [_encode(tokenizer, item, config["max_tokens"]) for item in items]
            if active and (not config.get("continuation") or any(
                row["tokens"][0]["position"] < 2 or any(t["section"] == "right" for t in row["tokens"])
                for row in rows
            )):
                raise ValueError("Continuation needs a configured model, preceding text and no right tokens")
        except ValueError as exc:
            print(json.dumps({"error": str(exc), "invalid_request": True}), flush=True)
            continue
        if net is None:
            net = _load(config)
            if config.get("preference"):
                preference = branch.load_preference(
                    net.get_base_model(), Path(config["preference"]), config["preference_sha256"],
                    config["adapter_sha256"],
                )
                extra = {"preference_sha256": config["preference_sha256"],
                         "preference_scope": "all",
                         "ranking_formula": "joint.mean_logp + context_adjustment before rhyme and meter"}
        receipt = {}
        if active:
            if continuation is None:
                spec = importlib.util.spec_from_file_location(
                    "_e2b_continuation", Path(__file__).with_name("_e2b_continuation.py"),
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                continuation = module.Continuation(net.get_base_model(), config, branch, preference)
            receipt = {"continuation_sha256": config["continuation_sha256"], "continuation_scope": "left_only"}
        limit = max(1, 512 // max(len(row["ids"]) - 1 for row in rows))
        for start in range(0, len(rows), limit):
            batch = rows[start:start + limit]
            if preference is None:
                _score(net, batch)
            else:
                branch.score(net, batch, preference, _stats, continuation if active else None)
        print(json.dumps({
            "model_id": MODEL, "revision": REVISION, "adapter_sha256": config["adapter_sha256"],
            "tokenizer_sha256": TOKENIZER_SHA, "device": config["device"], "dtype": "bfloat16",
            "template": "bos_plain_lyrics", "offsets": "NFC, straight quotes and expanded ellipses, zero-based",
            "input_scores": rows, **extra, **receipt,
        }, allow_nan=False, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    try:
        run(json.loads(sys.stdin.readline()))
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {str(exc)[:500]}"}), flush=True)
