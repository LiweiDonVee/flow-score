"""Local lyric alternatives. Only the revision engine applies edits or decides eligibility."""

from __future__ import annotations

from collections import defaultdict, deque
from math import log
from typing import Literal

from mumble_rhyme.service import validate_candidates
from pydantic import Field, model_validator

from .. import lyrics as upstream
from ..gen2.document import (
    LyricInput, LyricLine as DocumentLine, LyricWord, Rebind, ReplaceText, SongRevision, _new_line, _rhyme_engine,
)
from ..score import Data, Id, Index, LyricLine, Score, Sha256
from .store import digest


class ProposalOptions(Data):
    word_ids: list[Id] | None = Field(default=None, min_length=1, description="Contiguous IDs in lyric order.")
    line_id: Id | None = None
    start_word: Index | None = Field(default=None, description="Inclusive zero-based index in line_id.")
    end_word: Index | None = Field(default=None, description="Exclusive zero-based index in line_id.")
    source: Literal["supplied", "dictionary", "qwen"] = Field(
        default="supplied", description="Only qwen requests local model generation and its native ranking.")
    texts: list[str] | None = Field(default=None, min_length=1, max_length=32)
    limit: int = Field(default=8, ge=1, le=100)
    intent: str = ""
    target: str | None = None
    rhyme_strength: float | None = Field(default=None, ge=0)
    target_syllables: int | None = Field(default=None, ge=1, strict=True)
    dictionary_options: upstream.DictionaryOptions | None = None
    use_model_for_ranking: bool | None = Field(
        default=None, strict=True, description="Omit for the configured English rap default on supplied texts. False skips inference.")
    scoring_backend: upstream.ScoringBackend = "auto"
    model: upstream.ModelSize | None = None
    quantization: upstream.Quantization | None = None
    model_scores: list[float] | None = Field(
        default=None, description="One caller score per supplied text in input order, without running inference.")
    model_input_sha256: Sha256 | None = Field(default=None, description="Expected context and ordered texts digest.")
    rebind_equal_syllables: bool = False

    @model_validator(mode="after")
    def check_request(self) -> ProposalOptions:
        if self.word_ids is not None:
            if self.line_id is not None or self.start_word is not None or self.end_word is not None:
                raise ValueError("Use word_ids or a line range, not both")
        elif self.line_id is None:
            raise ValueError("Select word_ids or line_id")
        if (self.texts is not None) != (self.source == "supplied"):
            raise ValueError("Only the supplied source takes and requires texts")
        if self.texts is not None:
            validate_candidates(self.texts)
        if self.target is not None and not self.target.strip():
            raise ValueError("Omit target or supply a nonempty rhyme target")
        if self.target is None and (self.source == "dictionary" or self.rhyme_strength is not None):
            raise ValueError("Dictionary lookup and rhyme_strength require a target")
        if self.source != "dictionary" and self.dictionary_options is not None:
            raise ValueError("dictionary_options requires the dictionary source")
        if self.source == "qwen" and self.limit > 12:
            raise ValueError("Qwen generation supports up to 12 proposals")
        if self.model_scores is not None:
            if self.texts is None or len(self.texts) != len(self.model_scores) or self.use_model_for_ranking:
                raise ValueError("Provide one model_scores value per supplied text without enabling inference")
        if self.model_input_sha256 is not None and self.model_scores is None:
            raise ValueError("model_input_sha256 verifies supplied model_scores")
        selects_model = self.model is not None or self.quantization is not None
        if self.scoring_backend not in ("auto", "mumble-rhyme"):
            if (self.use_model_for_ranking is False or selects_model or self.source == "qwen"
                    or self.model_scores is not None):
                raise ValueError("Dedicated scoring needs supplied or dictionary texts without Qwen or caller scores")
            if self.scoring_backend != upstream.e2b.BACKEND and not self.use_model_for_ranking:
                raise ValueError("Basalt requires explicit ranking")
        elif selects_model and not (self.use_model_for_ranking or self.source == "qwen"
                                    or (self.scoring_backend == "mumble-rhyme" and self.use_model_for_ranking is None)):
            raise ValueError("Select a model only for explicit generation or ranking")
        if self.source == "dictionary" and self.rerank and self.limit > 32:
            raise ValueError("Dictionary reranking supports at most 32 candidates")
        return self

    @property
    def rerank(self) -> bool:
        return (bool(self.use_model_for_ranking) or self.rhyme_strength is not None or self.target_syllables is not None
                or (self.scoring_backend != "auto" and self.use_model_for_ranking is None))


def _selection(document: SongRevision, options: ProposalOptions) -> tuple[DocumentLine, list[LyricWord]]:
    if options.word_ids:
        for line in document.lyrics:
            for start, word in enumerate(line.words):
                if word.id == options.word_ids[0]:
                    words = line.words[start:start + len(options.word_ids)]
                    if [w.id for w in words] != options.word_ids:
                        raise ValueError("word_ids must be contiguous in order on a single line")
                    return line, words
        raise ValueError(f"Unknown lyric word {options.word_ids[0]}")
    line = next((row for row in document.lyrics if row.id == options.line_id), None)
    if line is None:
        raise ValueError(f"Unknown lyric line {options.line_id}")
    start = options.start_word or 0
    end = len(line.words) if options.end_word is None else options.end_word
    if not 0 <= start < end <= len(line.words):
        raise ValueError("Select a nonempty word range within the line")
    return line, line.words[start:end]


def _rebind(document: SongRevision, words: list[LyricWord], edit: ReplaceText, profile=None) -> str:
    engine = upstream.engine_for(Score(id="replacement", rhyme_profile=profile)) if profile else _rhyme_engine()
    replacement = _new_line(LyricInput(id=edit.line_id, text=edit.text), engine=engine).words
    if not replacement or any(w.syllables is None for w in words + replacement):
        return "unresolved_syllables"
    if any(len(engine.readings(w.text.replace("’", "'"))) != 1 for w in replacement):
        return "ambiguous_reading"
    old = [s.id for word in words for s in word.syllables]
    new = [(i, j) for i, word in enumerate(replacement) for j in range(len(word.syllables))]
    if len(old) != len(new):
        return "syllable_count_mismatch"
    positions = dict(zip(old, new))
    for link in document.alignments:
        if link.syllable_id in positions:
            i, j = positions[link.syllable_id]
            edit.rebind.append(Rebind(alignment_id=link.id, word_index=i, syllable_index=j))
    return "by_syllable_order" if edit.rebind else "no_selected_links"


def _without_target(texts: list[str], options: ProposalOptions, context: dict, profile: dict | None) -> dict:
    """The upstream rank API requires a target. Use its underlying scorers without inventing one."""
    meta = {}
    scores = [{} for _ in texts]
    if options.model_scores is not None:
        scores = [{"lm_mean_logprob": value} for value in options.model_scores]
        mode = "supplied_scores"
    elif options.use_model_for_ranking or options.source == "qwen":
        if options.scoring_backend == "mumble-rhyme":
            with upstream._local_inference(options.model, options.quantization) as service:
                raw = service.model.score(texts, **context)
                meta["model"] = service.model.status()
            scores = [{"lm_mean_logprob": row["mean_logprob"], "lm_sum_logprob": row["sum_logprob"],
                       "scored_tokens": row["scored_tokens"]} for row in raw]
        else:
            key, native = upstream.score_alternatives(options.scoring_backend, texts, **context)
            meta[key] = native
            scores = [{"lm_mean_logprob": row["joint"]["mean_logp"],
                       **(upstream._preference(row) if key == "e2b" else {})} for row in native["input_scores"]]
        mode = "local_model"
    else:
        mode = "meter_only" if options.target_syllables is not None else "caller_order"

    engine = upstream.engine_for(Score(id="gap", rhyme_profile=profile or {})) if options.target_syllables else None
    rows = []
    for text, scores_for_text in zip(texts, scores, strict=True):
        row = {"text": text, **scores_for_text}
        adjusted = row.get("ranking_score", row.get("lm_mean_logprob"))
        if engine:
            count = upstream.pronounce(LyricLine(id="gap", text=text), engine)["syllable_count"]
            row["gap_syllable_count"] = count
            if count is not None:
                penalty = abs(count - options.target_syllables) * log(engine.profile.syllable_penalty)
                row["syllable_log_weight"] = penalty
                adjusted = (adjusted or 0.0) + penalty
        if adjusted is not None:
            row["adjusted_score"] = adjusted
        rows.append(row)
    rows.sort(key=lambda row: row.get("adjusted_score", float("-inf")), reverse=True)
    return meta | {"scoring_mode": mode, "candidates": rows}


def _collect(options: ProposalOptions, context: dict, profile: dict | None) -> tuple[list[str], dict]:
    texts = options.texts
    lookup = None
    ranking = dict(target=options.target, strength=options.rhyme_strength or 0, profile=profile,
                   target_syllables=options.target_syllables, model=options.model, quantization=options.quantization)
    if options.source == "dictionary":
        lookup = upstream.find_rhymes(target=options.target, limit=options.limit, profile=profile,
                                      **(options.dictionary_options or upstream.DictionaryOptions()).model_dump())
        texts = [row["text"] for row in lookup["candidates"]]
        if not texts or not options.rerank:
            return texts, lookup | {"scoring_mode": "dictionary"}
    elif options.source == "qwen":
        if options.target is not None:
            result = upstream.suggest_lyrics(count=options.limit, **ranking, **context)
            result.pop("proposal_raw_output", None)
            return [row["text"] for row in result["candidates"]], result
        with upstream._local_inference(options.model, options.quantization) as service:
            texts, _ = service.model.generate(**context, target="", count=options.limit)
        validate_candidates(texts)

    if options.target is None:
        return texts, _without_target(texts, options, context, profile)
    result = upstream.rank_candidates(candidates=texts, use_model=options.use_model_for_ranking,
                                      model_scores=options.model_scores, scoring_backend=options.scoring_backend,
                                      **context, **ranking)
    if lookup:
        native = {row["text"]: row for row in lookup.pop("candidates")}
        result["dictionary"] = lookup
        for row in result["candidates"]:
            row["dictionary"] = native[row["text"]]
    return texts, result


def _ranked_inputs(texts: list[str], result: dict, supplied: list[float] | None):
    rows = result.pop("candidates")
    source = "e2b" if "e2b" in result else "basalt"
    native = result.get(source, {}).pop("input_scores", [])
    if len(rows) != len(texts) or (source in result and len(native) != len(texts)):
        raise ValueError("Ranking changed the candidate count")
    means = [s["joint"]["mean_logp"] for s in native] if native else supplied
    # Upstream sorts by adjusted score. Equal spellings can carry different caller log probabilities.
    indices = defaultdict(deque)
    for index, text in enumerate(texts):
        delta = native[index].get("context_adjustment") if source == "e2b" else None
        indices[text, means[index] if means is not None else None, delta].append(index)
    for row in rows:
        text = row.pop("text")
        key = (text, row.get("lm_mean_logprob") if means is not None else None, row.get("context_adjustment"))
        if not indices[key]:
            raise ValueError("Ranking lost the association between a candidate and its input score")
        index = indices[key].popleft()
        if native:
            score = native[index]
            if (score["input_index"], score["text"]) != (index, text):
                raise ValueError(f"{source} returned scores for a different candidate order")
            row[source] = score
            row.update(lm_sum_logprob=score["joint"].get("sum_logp"),
                       scored_tokens=score["joint"].get("tokens"))
        yield index, text, row


def _missing(row: dict) -> list[str]:
    missing = [k for k in ("lm_mean_logprob", "lm_sum_logprob", "scored_tokens") if row.get(k) is None]
    if row.get("rhyme", {}).get("status") != "scored":
        missing.append("rhyme")
    for part in ("candidate", "right"):
        if row.get("e2b", row.get("basalt", {})).get(part, {}).get("mean_logp") is None:
            missing.append(f"{part}_mean_logprob")
    if "gap_syllable_count" in row and row["gap_syllable_count"] is None:
        missing.append("gap_syllable_count")
    return missing


def propose(document: SongRevision, options: ProposalOptions, *, rhyme_profile: dict | None = None) -> list[dict]:
    line, words = _selection(document, options)
    start, end = words[0].start, words[-1].end
    context = {"left": line.text[:start], "right": line.text[end:], "intent": options.intent}
    if options.source == "qwen":
        backend, enabled = "mumble-rhyme", True
    elif options.source == "dictionary" and options.use_model_for_ranking is None and options.scoring_backend == "auto":
        backend, enabled = "mumble-rhyme", False
    else:
        backend, enabled = upstream.scoring_choice(
            options.scoring_backend, options.texts or [options.target], context["left"], context["right"],
            enabled=options.use_model_for_ranking, model=options.model, quantization=options.quantization,
            supplied=options.model_scores,
        )
    options = options.model_copy(update={"scoring_backend": backend, "use_model_for_ranking": enabled})
    texts, result = _collect(options, context, rhyme_profile)
    model_input = digest({**context, "texts": texts})
    if options.model_input_sha256 is not None and options.model_input_sha256 != model_input:
        raise ValueError("model_input_sha256 does not match this context and ordered candidate list")
    selection = {"line_id": line.id, "word_ids": [w.id for w in words], "start": start, "end": end,
                 "original": line.text[start:end]}
    model = result.get("model") or {}
    common = digest({
        "selection": selection, "model_input_sha256": model_input, "profile": rhyme_profile,
        "options": options.model_dump(mode="json", exclude={"model_input_sha256"}),
        "model": {k: model.get(k) for k in ("model_id", "revision", "tokenizer_revision", "quantization")},
        "model_file": result.get("basalt", {}).get("model_file"),
        "adapter_sha256": result.get("e2b", {}).get("adapter_sha256"),
        **({"preference_sha256": result["e2b"]["preference_sha256"]}
           if "preference_sha256" in result.get("e2b", {}) else {}),
        **({"continuation_sha256": result["e2b"]["continuation_sha256"]}
           if "continuation_sha256" in result.get("e2b", {}) else {}),
    })
    inferred = options.use_model_for_ranking or options.source == "qwen"
    scope = "candidate_and_right" if inferred else "caller_defined" if options.model_scores is not None else None
    alternatives = []
    ranked = _ranked_inputs(texts, result, options.model_scores)
    for rank, (index, text, row) in enumerate(ranked, 1):
        edit = ReplaceText(op="replace_text", line_id=line.id, start=start, end=end, text=text)
        rebind = "not_requested"
        if options.rebind_equal_syllables:
            rebind = "unchanged" if text == selection["original"] else _rebind(document, words, edit, rhyme_profile)
        proposal = {
            "source": options.source, "text": text, "selection": selection, "context": context,
            "target": options.target, "target_syllables": options.target_syllables,
            "input_index": index, "model_input_sha256": model_input,
            "input_sha256": digest([common, index, text]), "score_scope": scope,
            "scoring_backend": options.scoring_backend if inferred else None,
            "scores": row, "missing": _missing(row), "upstream": result, "rebind": rebind,
        }
        alternatives.append({"id": f"candidate-{rank}", "edits": [edit.model_dump(mode="json")], "proposal": proposal})
    return alternatives
