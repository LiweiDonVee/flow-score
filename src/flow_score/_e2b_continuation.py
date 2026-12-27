"""Optional prefix-only adjustment to a pinned Gemma R2 scorer. Loaded in the local worker."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import torch

_LAYERS = ("h", "h17", "h24", "h30")
_COLUMNS = (
    "lm", "entropy", "gap", "logit", "logrank", "first", "last", "worst", "log_length", "sum",
    "first_entropy", "last_entropy", "last_rank", "scale", "token_evidence", "preference", "r2",
    "after_entropy", "after_peak", "newline", "linebreaks", "punct", "break_ready",
)
# Line breaks and punctuation in the pinned tokenizer. Read probabilities only, never append text.
_STOPS = (107, 108, 236761, 236764, 236881, 236888, 1390)


def _views(rows):
    """Condition the same candidate token IDs on two preceding tokens and on BOS alone."""
    views = []
    for length in (2, 0):
        for row in rows:
            start = row["tokens"][0]["position"]
            pre = row["ids"][1:start][-length:] if length else []
            body = [token["id"] for token in row["tokens"]]
            views.append({
                "ids": [2, *pre, *body],
                "tokens": [{"id": token, "position": i, "section": "candidate"}
                           for i, token in enumerate(body, 1 + len(pre))],
            })
    return views


def _endings(core, states):
    cap = core.config.final_logit_softcapping
    parts = []
    for part in states.split(48):
        logits = core.lm_head(part)
        logp = (torch.tanh(logits / cap) * cap).float().log_softmax(-1)
        stop = logp[:, _STOPS]
        parts.append(torch.stack((
            -(logp.exp() * logp).sum(1), logp.amax(1), stop[:, 0], stop[:, :2].logsumexp(1),
            stop[:, 2:].logsumexp(1), stop.logsumexp(1),
        ), 1))
    return torch.cat(parts)


class Continuation:
    """A fixed residual score per candidate. No other candidate enters its calculation."""

    def __init__(self, core, config, branch, preference):
        from safetensors import safe_open

        path = Path(config["continuation"])
        if (path.stat().st_size > 1024 * 1024
                or hashlib.sha256(path.read_bytes()).hexdigest() != config["continuation_sha256"]):
            raise RuntimeError("Continuation SHA-256 mismatch")
        with safe_open(str(path), framework="pt", device="cpu") as data:
            cfg = json.loads(data.metadata()["continuation"])
            weights = {k: data.get_tensor(k) for k in data.keys()}
        channels = tuple(cfg["channels"])
        if (cfg["format"] != "flow-score-rap-continuation-v3" or cfg["scope"] != "left_only"
                or cfg["r2_sha"] != config["preference_sha256"] or cfg["lexical_sha"] != config["adapter_sha256"]
                or tuple(cfg["columns"]) != _COLUMNS or tuple(cfg["layers"]) != _LAYERS
                or channels not in (("full", "end", "avg"), ("full", "short", "bare", "end", "avg"))
                or not 0 < cfg["ratio"] < 10 or not math.isfinite(cfg["intercept"])):
            raise RuntimeError("Incompatible continuation model")
        shapes = {f"{key}_{suffix}": (6144 if key in ("end", "avg") else len(_COLUMNS),)
                  for key in channels for suffix in ("mu", "sd", "coef")}
        if (set(weights) != set(shapes)
                or any(w.shape != shapes[k] or w.dtype != torch.float32 or not torch.isfinite(w).all()
                       or (k.endswith("_sd") and (w <= 0).any()) for k, w in weights.items())):
            raise RuntimeError("Invalid continuation tensors")
        self.w = {k: w.to(core.device) for k, w in weights.items()}
        self.core, self.branch, self.preference = core, branch, preference
        self.ratio, self.intercept = cfg["ratio"], cfg["intercept"]

    def _summary(self, features, groups, changes):
        _, size, end = groups
        signals = features["s"]
        n = size[:, 0]
        start = end - n
        mean = self.branch._means(signals, groups)[:, 0]
        worst = self.branch._evidence(signals, groups)[1][:, 8]
        tail = _endings(self.core, features["h"][end - 1])
        return torch.cat((
            mean, torch.stack((signals[start, 0], signals[end-1, 0], worst, n.float().log(), mean[:, 0]*n,
                               signals[start, 1], signals[end-1, 1], signals[end-1, -1]), 1),
            changes, (mean[:, 0] + changes.sum(1))[:, None], tail,
        ), 1)

    def _project(self, key, features):
        z = (features.float() - self.w[key+"_mu"]) / self.w[key+"_sd"]
        return z.clamp(-5., 5.) @ self.w[key+"_coef"]

    def __call__(self, rows, features, groups, changes):
        full = self._summary(features, groups, changes)
        end = groups[2]
        last = torch.cat([features[k][end-1] for k in _LAYERS], 1)
        pool = torch.cat([self.branch._means(features[k].float(), groups)[:, 0] for k in _LAYERS], 1)
        delta = self._project("full", full) + self._project("end", last) + self._project("avg", pool)
        if "short_coef" in self.w:
            view, vg, vc, _ = self.branch.signals(self.core, _views(rows), self.preference)
            short, bare = self._summary(view, vg, vc).chunk(2)
            delta += self._project("short", short) + self._project("bare", bare)
        # Fixed training-set calibration preserves the scale used with meter and rhyme.
        adjustment = self.ratio * delta + (self.ratio - 1.) * full[:, _COLUMNS.index("r2")] + self.intercept
        if not torch.isfinite(adjustment).all():
            raise RuntimeError("Non-finite continuation adjustment")
        return adjustment
