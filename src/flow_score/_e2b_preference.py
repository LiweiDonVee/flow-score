"""Local Gemma 4 E2B preference head. Frozen next-token scores and context rewards are separate."""

from __future__ import annotations

import hashlib
import json
import math

import torch

_LAYERS = (17, 24, 30)
_COLUMNS = (
    "candidate", "right_scaled", "joint", "right", "cand_entropy", "right_entropy_scaled",
    "cand_rank", "right_rank", "worst_cand", "worst_right", "cand_first", "cand_last",
    "right_first", "right_last", "cand_gap", "right_gap", "cand_logit", "right_logit",
)


def load_preference(core, path, expected_sha, adapter_sha):
    """Validate the whole file and the binding to the first-round lexical model."""
    from safetensors import safe_open

    if path.stat().st_size > 1024 * 1024 or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
        raise RuntimeError("Context preference SHA-256 mismatch")
    with safe_open(str(path), framework="pt", device="cpu") as data:
        cfg = json.loads(data.metadata()["context"])
        weights = {k: data.get_tensor(k).to(core.device) for k in data.keys()}
    if (cfg["format"] != "flow-score-gemma4-rap-preference-v2" or cfg["base_sha"] != adapter_sha
            or cfg["model"] != "google/gemma-4-E2B" or cfg["revision"] != "433813a669639fd7eaa83155828e9000ed357d53"
            or tuple(cfg["columns"]) != _COLUMNS or cfg["layers"] != [*_LAYERS, 34]
            or cfg["rank"] != 0 or cfg["use_left"] is not True or len(core.model.layers) != 35):
        raise RuntimeError("Incompatible context preference model")
    sizes = {name: (len(_COLUMNS),) for name in ("coef", "center", "scale")}
    sizes["calibration"] = (2, 2)
    for layer in ("h", "h17", "h24", "h30"):
        sizes.update({f"{layer}_{suffix}": (4608,) for suffix in ("mu", "sd", "weight")})
    if (set(sizes) != set(weights)
            or any(v.shape != sizes[k] or v.dtype != torch.float32 or not torch.isfinite(v).all()
                   for k, v in weights.items())
            or any((v <= 0).any() for k, v in weights.items() if k.endswith("_sd") or k == "scale")):
        raise RuntimeError("Invalid Gemma context preference tensors")
    return cfg, weights


def capture(core, indices):
    """Keep just the completed candidate and continuation positions, not a copy of every layer."""
    states = {}

    def save(layer):
        def take(_, inputs, output):
            states[f"h{layer}"] = output[indices]
        return take

    return states, [core.model.layers[i].register_forward_hook(save(i)) for i in _LAYERS]


def token_signals(logits, targets, logps):
    chosen = logits.gather(1, targets[:, None]).flatten()
    ranks = (1 + (logits > chosen[:, None]).sum(-1).float()
             + ((logits == chosen[:, None]).sum(-1).float() - 1) * .5)
    actual = logps.gather(1, targets[:, None]).flatten()
    entropy = -(logps.exp() * logps).sum(-1)
    return torch.stack((actual, entropy, chosen - logits.amax(-1), chosen, ranks.log()), 1)


def counts(owner, section, n):
    # Interleaved slots [candidate0, right0, candidate1, right1, ...]. Blank continuations remain zero.
    index = 2 * owner + section
    sizes = torch.bincount(index, minlength=2*n).reshape(n, 2)
    return index, sizes, sizes.sum(-1).cumsum(0)


def _means(x, groups):
    index, sizes, _ = groups
    total = x.new_zeros((sizes.numel(), x.shape[1])).index_add_(0, index, x)
    return (total / sizes.flatten().clamp_min(1)[:, None]).reshape(len(sizes), 2, -1)


def _evidence(signals, groups):
    index, sizes, end = groups
    c, r = sizes.unbind(1)
    start = end - c - r
    u, v = _means(signals, groups).unbind(1)
    joint = (c*u[:, 0] + r*v[:, 0]) / (c+r)
    worst = signals.new_full((sizes.numel(),), torch.inf)
    worst.scatter_reduce_(0, index, signals[:, 0], reduce="amin")
    wc, wr = worst.reshape(-1, 2).nan_to_num(posinf=0.).unbind(1)
    first_right = signals[(end-r).minimum(end-1), 0] * (r > 0)
    features = torch.stack((
        u[:, 0], v[:, 0]*r.sqrt(), joint, v[:, 0], u[:, 1], v[:, 1]*r.sqrt(),
        u[:, 4], v[:, 4], wc, wr, signals[start, 0], signals[start+c-1, 0],
        first_right, signals[end-1, 0], u[:, 2], v[:, 2], u[:, 3], v[:, 3],
    ), 1)
    return joint, features


def rank_signals(package, feature, groups):
    """An individual candidate's score never depends on the other options in its batch."""
    _, w = package
    joint, x = _evidence(feature["s"], groups)
    linear = ((x - w["center"]) / w["scale"]).clamp(-5., 5.) @ w["coef"]
    hidden = torch.zeros_like(linear)
    _, sizes, end = groups
    for k in ("h", "h17", "h24", "h30"):
        y = feature[k].float()
        pooled = torch.cat((_means(y, groups).flatten(1), y[end-1]), dim=1)
        normalized = ((pooled - w[k+"_mu"]) / w[k+"_sd"]).clamp(-5., 5.)
        hidden += normalized @ w[k+"_weight"]
    # Fixed training-set calibration keeps reward spreads comparable with the original meter/rhyme terms.
    n_right = sizes[:, 1]
    ratio, center = w["calibration"][(n_right > 0).long()].unbind(1)
    multiplier = ratio / (n_right.float()+2.).sqrt()
    shifts = torch.stack(((joint-center)*(ratio-1), linear*multiplier, hidden*multiplier), 1)
    if not torch.isfinite(shifts).all():
        raise RuntimeError("Non-finite Gemma context preference")
    return shifts


def signals(core, rows, package):
    width = max(len(r["ids"]) for r in rows)
    ids = torch.tensor([r["ids"] + [0] * (width-len(r["ids"])) for r in rows],
                       device=core.device, dtype=torch.long)
    refs = [(i, t) for i, r in enumerate(rows) for t in r["tokens"]]
    owner = torch.tensor([i for i, t in refs], device=core.device)
    positions = torch.tensor([t["position"] for i, t in refs], device=core.device)
    section = torch.tensor([int(t["section"] == "right") for i, t in refs], device=core.device)
    targets = torch.tensor([t["id"] for i, t in refs], device=core.device)
    groups = counts(owner, section, len(rows))
    feature, handles = capture(core, (owner, positions))
    try:
        states = core.model(input_ids=ids, use_cache=False).last_hidden_state
        feature["h"] = states[owner, positions]
    finally:
        for handle in handles:
            handle.remove()
    cap = core.config.final_logit_softcapping
    evidence = []
    for start in range(0, len(refs), 40):
        ix = slice(start, start+40)
        # Use the preceding state for each causal LM probability. Only the reward sees the completed text.
        logits = core.lm_head(states[owner[ix], positions[ix]-1])
        logits = (torch.tanh(logits / cap) * cap).float()
        evidence.append(token_signals(logits, targets[ix], logits.log_softmax(-1)))
    feature["s"] = torch.cat(evidence)
    return feature, groups, rank_signals(package, feature, groups), refs


@torch.inference_mode()
def score(net, rows, package, stats, continuation=None):
    feature, groups, changes, refs = signals(net.get_base_model(), rows, package)
    for (_, token), logp in zip(refs, feature["s"][:, 0].tolist()):
        token["logp"] = logp
    names = ("scale", "token_evidence", "preference")
    if continuation is not None:
        # Keep the unaltered causal pass and R2 components observable.
        bonus = continuation(rows, feature, groups, changes)
        changes = torch.cat((changes, bonus[:, None]), 1)
        names += ("continuation",)
    for row, shifts in zip(rows, changes.tolist()):
        row["input_tokens_with_bos"] = len(row.pop("ids"))
        for key in ("candidate", "right"):
            row[key] = stats([t for t in row["tokens"] if t["section"] == key])
        row["joint"] = stats(row["tokens"])
        row["context_components"] = dict(zip(names, shifts))
        row["context_adjustment"] = math.fsum(shifts)
        row["ranking_score"] = row["joint"]["mean_logp"] + row["context_adjustment"]
    return rows
