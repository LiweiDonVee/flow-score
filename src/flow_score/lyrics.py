"""Mumble Rhyme integration and lyric-to-performance fit evidence."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import defaultdict, deque
from contextlib import contextmanager
from functools import lru_cache
from math import log
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import Field
from yaml import YAMLError

from mumble_rhyme.model import LocalModel
from mumble_rhyme.phonetics import VOWELS, RhymeEngine
from mumble_rhyme.profile import Profile
from mumble_rhyme.service import LyricService, validate_candidates, validate_preferences

from . import e2b
from .basalt import BasaltBackend, release_basalt, score_basalt
from .score import Alignment, Data, FlowSlot, Id, Index, LyricAnchor, LyricLine, Score, canonical_hash, next_score

WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)
DIPHTHONGS = frozenset({"AY", "AW", "OY", "EY", "OW"})
ModelSize = Literal["4b", "9b"]
Quantization = Literal["nf4", "none"]
LyricBackend = Literal["auto", "mumble-rhyme", "gemma4-e2b-rap"]
ScoringBackend = LyricBackend | BasaltBackend
_IN_PROCESS_LOCK = RLock()
_active_model: LocalModel | None = None


def model_selection(model: ModelSize | None = None, quantization: Quantization | None = None) -> tuple[str, str]:
    return (model or os.getenv("FLOW_SCORE_MUMBLE_MODEL", "9b"),
            quantization or os.getenv("FLOW_SCORE_MUMBLE_QUANTIZATION", "nf4"))


@lru_cache(maxsize=4)
def mumble(model: str, quantization: str) -> LyricService:
    return LyricService(model=LocalModel(model=model, quantization=quantization))


def get_mumble(model: ModelSize | None = None, quantization: Quantization | None = None) -> LyricService:
    return mumble(*model_selection(model, quantization))


@contextmanager
def _local_inference(model: ModelSize | None, quantization: Quantization | None):
    """Keep one active local model while allowing independent status and phonetic queries."""
    global _active_model
    with _IN_PROCESS_LOCK:
        e2b.release_e2b()
        service = get_mumble(model, quantization)
        if _active_model is not None and _active_model is not service.model:
            _active_model.unload()
        _active_model = service.model
        yield service


class DictionaryOptions(Data):
    mode: Literal["balanced", "phonetic"] = "balanced"
    commonness_strength: float = Field(default=0.65, ge=0)
    collapse_homophones: bool | None = None


def _with_profile(request: dict) -> dict:
    path = request.pop("profile_path", None)
    if path is not None:
        try:
            profile = Profile.load(path).overlay(request.get("profile"))
        except YAMLError as exc:
            raise ValueError(f"Invalid Mumble Rhyme YAML profile: {exc}") from exc
        request["profile"] = profile.model_dump(mode="json")
    return request


def _mumble_cli(operation: str, model: ModelSize | None, quantization: Quantization | None,
                request: dict | None = None, env_overrides: dict[str, str] | None = None) -> dict:
    executable = os.getenv("FLOW_SCORE_MUMBLE_EXECUTABLE")
    command = [executable] if executable else [sys.executable, "-m", "mumble_rhyme"]
    selected_model, selected_quantization = model_selection(model, quantization)
    command.extend(["--model", selected_model, "--quantization", selected_quantization, operation])
    # A requestless native command gets EOF instead of the MCP server's live stdin.
    body = b""
    if request is not None:
        command.extend(["--request", "-"])
        body = json.dumps(request, ensure_ascii=False).encode("utf-8")
    env = os.environ | {"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"} | (env_overrides or {})
    try:
        process = subprocess.run(
            command, input=body, capture_output=True, check=False,
            timeout=None if operation == "download" else 240, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"The configured Mumble Rhyme runtime timed out in {operation}") from exc
    if process.returncode:
        tail = process.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError(f"Mumble Rhyme {operation} failed: {tail[-1] if tail else process.returncode}")
    return json.loads(process.stdout)


def _model_query(operation: Literal["suggest", "rank", "search"], request: dict,
                 model: ModelSize | None, quantization: Quantization | None, *,
                 report_transport: bool = False) -> dict:
    if os.getenv("FLOW_SCORE_MUMBLE_EXECUTABLE"):
        e2b.release_e2b()
        result = _mumble_cli(operation, model, quantization, request)
        return result | {"model_transport": "local_mumble_rhyme_cli"} if report_transport else result
    with _local_inference(model, quantization) as service:
        return getattr(service, operation)(**request)


def model_status(model: ModelSize | None = None, quantization: Quantization | None = None) -> dict:
    """Read the selected runtime's own status without loading weights."""
    if os.getenv("FLOW_SCORE_MUMBLE_EXECUTABLE"):
        return _mumble_cli("status", model, quantization)
    with _IN_PROCESS_LOCK:
        return get_mumble(model, quantization).model.status()


def model_download(model: ModelSize | None = None, quantization: Quantization | None = None,
                   cache_only: bool = False, cache_dir: str | None = None) -> dict:
    """Invoke the native downloader in a process with its own Hub environment."""
    env = {"HF_HUB_OFFLINE": "1"} if cache_only else {}
    if cache_dir is not None:
        env["HF_HUB_CACHE"] = str(Path(cache_dir).resolve())
    return _mumble_cli("download", model, quantization, env_overrides=env)


def search_lyrics(*, model: ModelSize | None = None, quantization: Quantization | None = None, **request) -> dict:
    """Run the upstream finite token search and preserve its full result."""
    return _model_query("search", _with_profile(request), model, quantization)


def scoring_choice(backend: ScoringBackend, texts: list[str], left: str, right: str, *,
                   enabled: bool | None, model=None, quantization=None, supplied=None) -> tuple[str, bool]:
    """Resolve only inference. Caller scores and explicit off never open model files."""
    if backend != "auto":
        if backend != "mumble-rhyme" and (
            enabled is False or model is not None or quantization is not None or supplied is not None
        ):
            raise ValueError("A dedicated scorer needs inference without Qwen model options or supplied scores")
        return backend, enabled is not False and supplied is None
    if (enabled is not False and supplied is None and model is None and quantization is None
            and e2b.default_for(texts, left, right)):
        return e2b.BACKEND, True
    return "mumble-rhyme", bool(enabled) and supplied is None


def score_alternatives(backend: str, texts: list[str], left: str, right: str, intent: str) -> tuple[str, dict]:
    """Use one resident external model. The native rhyme and meter pipeline stays authoritative."""
    global _active_model
    with _IN_PROCESS_LOCK:
        if backend == e2b.BACKEND:
            release_basalt()
            if _active_model is not None:
                _active_model.unload()
                _active_model = None
            return "e2b", e2b.score_e2b(texts, left, right, intent)
        e2b.release_e2b()
        return "basalt", score_basalt(backend, texts, left, right, intent)


def _preference(row: dict) -> dict:
    if "context_adjustment" not in row:
        return {}
    delta = row["context_adjustment"]
    return {"context_adjustment": delta, "ranking_score": row["joint"]["mean_logp"] + delta}


def rank_candidates(*, model: ModelSize | None = None, quantization: Quantization | None = None,
                    use_model: bool = True, model_scores: list[float] | None = None,
                    scoring_backend: ScoringBackend = "auto", **request) -> dict:
    """Rank standalone text with the original scoring response."""
    request = _with_profile(request) | {"use_model": use_model, "model_scores": model_scores}
    candidates = request["candidates"]
    validate_candidates(candidates)
    scoring_backend, _ = scoring_choice(
        scoring_backend, candidates, request.get("left", ""), request.get("right", ""), enabled=use_model,
        model=model, quantization=quantization, supplied=model_scores,
    )
    if scoring_backend != "mumble-rhyme":
        validate_preferences(request["target"], request.get("strength", 2.0), request.get("target_syllables"))
        service = get_mumble()
        if request.get("profile"):
            service.profile.overlay(request["profile"])
        key, scored = score_alternatives(
            scoring_backend, candidates, request.get("left", ""), request.get("right", ""), request.get("intent", ""),
        )
        # Let Mumble apply its original penalties, stable sort and normalized weights.
        inputs = scored["input_scores"]
        request["model_scores"] = [row["joint"]["mean_logp"] for row in inputs]
        if key == "e2b":
            evidence = defaultdict(deque)
            for i, row in enumerate(inputs):
                preference = _preference(row)
                base = preference.get("ranking_score", row["joint"]["mean_logp"])
                request["model_scores"][i] = base
                evidence[row["text"], base].append((row["joint"], preference))
        result = service.rank(**request) | {"scoring_backend": scoring_backend, key: scored}
        if key == "e2b":
            result["scoring_mode"] = "local_model"
            result["model"] = {k: v for k, v in scored.items() if k != "input_scores"}
            for item in result["candidates"]:
                joint, preference = evidence[item["text"], item["lm_mean_logprob"]].popleft()
                item.update(lm_mean_logprob=joint["mean_logp"], lm_sum_logprob=joint["sum_logp"],
                            scored_tokens=joint["tokens"], **preference)
        return result
    if use_model and model_scores is None:
        return _model_query("rank", request, model, quantization)
    return get_mumble().rank(**request)


def suggest_lyrics(*, model: ModelSize | None = None, quantization: Quantization | None = None, **request) -> dict:
    """Generate standalone text and retain the upstream proposal record."""
    return _model_query("suggest", _with_profile(request), model, quantization)


def compare_rhyme(**request) -> dict:
    return get_mumble().compare(**_with_profile(request))


def find_rhymes(**request) -> dict:
    """Run upstream dictionary lookup with caller-selected ranking and grouping."""
    return get_mumble().find(**_with_profile(request))


def get_line(score: Score, line_id: str) -> LyricLine:
    for line in score.lyrics:
        if line.id == line_id:
            return line
    raise ValueError(f"Unknown lyric line {line_id}")


def is_vowel(phone: str) -> bool:
    return phone.rstrip("012") in VOWELS


def _split_phones(phones: list[str]) -> list[dict]:
    nuclei = [index for index, phone in enumerate(phones) if is_vowel(phone)]
    result = []
    start = 0
    for index, nucleus in enumerate(nuclei):
        following = nuclei[index + 1] if index + 1 < len(nuclei) else None
        # Approximate the word-internal boundary and keep the complete phone path.
        end = max(nucleus + 1, following - 1) if following is not None else len(phones)
        vowel = phones[nucleus]
        result.append({
            "phonemes": phones[start:end], "vowel_index": nucleus - start, "vowel": vowel.rstrip("012"),
            "lexical_stress": int(vowel[-1]) if vowel[-1] in "012" else None,
            "vowel_kind": "diphthong" if vowel.rstrip("012") in DIPHTHONGS else "single_nucleus",
            "consonant_count": end - start - 1,
        })
        start = end
    return result


def pronounce(line: LyricLine, engine: RhymeEngine) -> dict:
    """Resolve full phone paths while retaining the word spans and every dictionary alternative."""
    tokens = list(WORDS.finditer(line.text))
    invalid = set(line.readings) - set(range(len(tokens)))
    if invalid:
        raise ValueError(f"Line {line.id} refers to nonexistent pronunciation word indices {sorted(invalid)}")
    rows, syllables, unknown = [], [], []
    ambiguous_count = False
    for index, token in enumerate(tokens):
        word = token.group()
        lookup = word.replace("’", "'")
        readings = [list(phones) for phones in engine.readings(lookup)]
        counts = {sum(is_vowel(phone) for phone in phones) for phones in readings}
        explicit = line.readings.get(index)
        if explicit is not None and explicit >= len(readings):
            raise ValueError(f"Invalid pronunciation {explicit} for {line.id} word {index} ({word})")
        if explicit is not None:
            selected, source = explicit, "caller_selected"
        elif not readings:
            selected, source = None, "unknown_pronunciation"
            unknown.append(word)
        elif len(counts) != 1:
            selected, source = None, "selection_needed_for_syllable_count"
            ambiguous_count = True
        else:
            selected, source = 0, "dictionary_first" if len(readings) > 1 else "only_reading"
        rows.append({"word_index": index, "text": word, "span": list(token.span()),
                     "alternatives": readings, "selected_index": selected, "selection": source})
        if selected is not None:
            variants = [_split_phones(phones) for phones in readings]
            chosen = variants[selected]
            for local_index, syllable in enumerate(chosen):
                facts_are_explicit = explicit is not None or all(
                    variant[local_index] == syllable for variant in variants
                )
                syllables.append(syllable | {
                    "word": word, "word_index": index, "word_syllable_index": local_index,
                    "syllable_index": len(syllables), "reading_ambiguous": not facts_are_explicit,
                })
    complete = not unknown and not ambiguous_count
    return {"line_id": line.id, "text": line.text, "words": rows, "unknown_words": unknown,
            "syllable_count": len(syllables) if complete else None,
            "syllables": syllables if complete else None, "boundary_method": "approximate_preserves_all_phones"}


def engine_for(score: Score) -> RhymeEngine:
    return get_mumble().engine if not score.rhyme_profile else RhymeEngine(Profile().overlay(score.rhyme_profile))


def analysis_for(score: Score, engine: RhymeEngine | None = None) -> dict[str, dict]:
    engine = engine if engine is not None else engine_for(score)
    return {line.id: pronounce(line, engine) for line in score.lyrics}


def validate_lyric_anchors(score: Score, lines: dict[str, dict]) -> None:
    for tie in score.alignments:
        if tie.lyric:
            line = lines[tie.lyric.line_id]
            count = line["syllable_count"]
            if count is None or tie.lyric.syllable_index >= count:
                raise ValueError(
                    f"Slot {tie.slot_id} needs a resolved syllable {tie.lyric.syllable_index} in {tie.lyric.line_id}"
                )


def bind_line(
    score: Score, line_id: Id, slot_ids: list[Id], syllable_indices: list[Index] | None = None,
) -> dict:
    """Bind ordered flow slots to a whole lyric line or explicit syllable indices."""
    line = pronounce(get_line(score, line_id), engine_for(score))
    count = line["syllable_count"]
    indices = list(range(count)) if syllable_indices is None and count is not None else syllable_indices
    if count is None:
        return {"status": "unresolved", "reason": "pronunciation_unresolved", "line": line}
    if not slot_ids or len(set(slot_ids)) != len(slot_ids) or set(slot_ids) - {slot.id for slot in score.flow}:
        raise ValueError("slot_ids must be unique existing Flow slots")
    if len(slot_ids) != len(indices):
        return {"status": "unresolved", "reason": "slot_syllable_count_mismatch",
                "slot_count": len(slot_ids), "requested_syllables": len(indices)}
    if any(index >= count for index in indices):
        raise ValueError("Syllable index exceeds the line's resolved syllables")
    previous = {link.slot_id: link for link in score.alignments}
    for slot_id, index in zip(slot_ids, indices):
        previous[slot_id] = Alignment(slot_id=slot_id, lyric=LyricAnchor(line_id=line_id, syllable_index=index),
                                      melody_ids=previous[slot_id].melody_ids if slot_id in previous else [])
    result = next_score(score, alignments=list(previous.values()))
    return {"status": "bound", "score": result, "score_sha256": canonical_hash(result), "bound_slots": slot_ids}


def seed_melody(score: Score, melody_ids: list[Id] | None = None) -> dict:
    """Copy chosen melody intervals into Flow while retaining independent pitch tracks."""
    notes = {note.id: note for note in score.melody}
    ids = list(notes) if melody_ids is None else melody_ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - notes.keys():
        raise ValueError("Select one or more unique melody event IDs")
    slots = [FlowSlot(id=f"{key}:flow", start_sec=notes[key].start_sec,
                      duration_sec=notes[key].duration_sec) for key in ids]
    ties = [Alignment(slot_id=slot.id, melody_ids=[key]) for slot, key in zip(slots, ids)]
    result = next_score(score, flow=[*score.flow, *slots], alignments=[*score.alignments, *ties])
    return {"score": result, "score_sha256": canonical_hash(result), "created_slot_ids": [s.id for s in slots]}


def rhyme_fact(text: str, target: str, engine: RhymeEngine) -> dict:
    # Upstream tokenization is ASCII. Preserve unsupported words as unresolved
    # instead of silently scoring an ASCII fragment of the final word.
    normalized = text.replace("’", "'")
    normalized_target = target.replace("’", "'")
    for source in (normalized, normalized_target):
        words = list(WORDS.finditer(source))
        if not words or not re.fullmatch(r"[a-z]+(?:'[a-z]+)*", words[-1].group(), re.I | re.ASCII):
            return {"status": "unknown_pronunciation", "candidate": text, "target": target,
                    "weight": None, "alignment": [], "reason": "unsupported_or_empty_rhyme_ending"}
    return engine.compare(normalized, normalized_target) | {"pronunciation_scope": "best_in_profile"}


def check(score: Score, rhyme_targets: dict[Id, str] | None = None) -> dict:
    """Report pronunciation, performance accents, vowels, consonant density and rhyme evidence."""
    engine = engine_for(score)
    lines = analysis_for(score, engine)
    links = {link.slot_id: link for link in score.alignments}
    rows = []
    for slot in score.flow:
        link = links.get(slot.id)
        lyric = link.lyric if link else None
        syllable = None
        if lyric:
            syllables = lines[lyric.line_id]["syllables"]
            if syllables is not None and lyric.syllable_index < len(syllables):
                syllable = syllables[lyric.syllable_index]
        stress = syllable["lexical_stress"] if syllable else None
        strong = slot.accent == "strong"
        fit = None if stress is None or slot.accent is None else (stress > 0) == strong
        consonants = syllable["consonant_count"] if syllable else None
        vowel_seconds = (slot.vowel_fraction * slot.duration_sec
                         if syllable and slot.vowel_fraction is not None and slot.duration_sec else None)
        rows.append({
            "slot_id": slot.id, "start_sec": slot.start_sec, "duration_sec": slot.duration_sec,
            "lyric": lyric, "melody_ids": link.melody_ids if link else [],
            "syllable": syllable, "accent_target": slot.accent, "stress_matches_target": fit,
            "vowel_target_sec": vowel_seconds, "consonant_count": consonants,
            "consonants_per_second": consonants / slot.duration_sec
            if consonants is not None and slot.duration_sec else None,
        })
    rhymes = {key: rhyme_fact(get_line(score, key).text, ref, engine) for key, ref in (rhyme_targets or {}).items()}
    bound = {(row["lyric"].line_id, row["lyric"].syllable_index) for row in rows if row["syllable"]}
    return {"score_sha256": canonical_hash(score), "lines": list(lines.values()), "slots": rows, "rhymes": rhymes,
            "unbound_slots": [row["slot_id"] for row in rows if row["lyric"] is None],
            "unbound_syllables": [{"line_id": key, "syllable_index": index}
                                 for key, line in lines.items() for index in range(line["syllable_count"] or 0)
                                 if (key, index) not in bound]}


def proposals(
    score: Score, source: Literal["provided", "dictionary", "qwen"], target: str | None,
    texts: list[str] | None, left: str, right: str, intent: str, limit: int,
    rhyme_strength: float | None, target_syllables: int | None, use_model_for_ranking: bool | None,
    dictionary_options: DictionaryOptions | None = None,
    model: ModelSize | None = None, quantization: Quantization | None = None,
    scoring_backend: LyricBackend = "auto",
) -> tuple[list[dict], dict]:
    service = get_mumble()
    if target is not None and not target.strip():
        raise ValueError("Omit the rhyme target or provide a nonempty target")
    if source != "provided" and scoring_backend != "auto":
        raise ValueError("write only supports scoring_backend for provided texts")
    if source != "provided" and texts is not None:
        raise ValueError("texts is only used with the provided source")
    if source == "provided":
        validate_candidates(texts)
        alternatives = list(dict.fromkeys(texts))
        scoring_backend, use_model_for_ranking = scoring_choice(
            scoring_backend, alternatives, left, right, enabled=use_model_for_ranking,
            model=model, quantization=quantization,
        )
    elif source == "dictionary":
        if target is None:
            raise ValueError("Dictionary search needs a rhyme target")
        result = service.find(target=target, limit=limit, profile=score.rhyme_profile or None,
                              **(dictionary_options or DictionaryOptions()).model_dump())
        return result["candidates"], {k: v for k, v in result.items() if k != "candidates"}
    elif target is not None:
        result = _model_query("suggest", {
            "target": target, "left": left, "right": right, "intent": intent, "count": limit,
            "strength": rhyme_strength or 0, "target_syllables": target_syllables, "profile": score.rhyme_profile or None,
        }, model, quantization, report_transport=True)
        return result["candidates"], {k: v for k, v in result.items()
                                       if k not in {"candidates", "proposal_raw_output"}}
    else:
        with _local_inference(model, quantization) as local_service:
            alternatives, _ = local_service.model.generate(left, right, intent, "", limit)
        validate_candidates(alternatives)
        use_model_for_ranking = True

    if target is not None:
        request = {"candidates": alternatives, "target": target, "left": left, "right": right, "intent": intent,
                   "strength": rhyme_strength or 0, "target_syllables": target_syllables,
                   "use_model": use_model_for_ranking, "profile": score.rhyme_profile or None}
        if scoring_backend == e2b.BACKEND:
            result = rank_candidates(scoring_backend=scoring_backend, **request)
        elif use_model_for_ranking:
            result = _model_query("rank", request, model, quantization, report_transport=True)
        else:
            result = service.rank(**request)
        return result["candidates"], {k: v for k, v in result.items() if k != "candidates"}
    if not use_model_for_ranking and target_syllables is None:
        return [{"text": text} for text in alternatives], {"scoring_mode": "caller_order"}
    selected_status = None
    extra = {}
    if scoring_backend == e2b.BACKEND:
        key, scored = score_alternatives(scoring_backend, alternatives, left, right, intent)
        extra = {"scoring_backend": scoring_backend, key: scored}
        selected_status = {k: v for k, v in scored.items() if k != "input_scores"}
        likelihoods = [{"mean_logprob": row["joint"]["mean_logp"]} for row in scored["input_scores"]]
    elif use_model_for_ranking:
        with _local_inference(model, quantization) as local_service:
            likelihoods = local_service.model.score(alternatives, left, right, intent)
            selected_status = local_service.model.status()
    else:
        likelihoods = [{"mean_logprob": None} for _ in alternatives]
    engine = engine_for(score) if target_syllables is not None else None
    items = []
    for index, (text, likelihood) in enumerate(zip(alternatives, likelihoods)):
        count = pronounce(LyricLine(id="gap", text=text), engine)["syllable_count"] if engine else None
        penalty = (abs(count - target_syllables) * log(engine.profile.syllable_penalty)
                   if count is not None else 0.0)
        mean = likelihood["mean_logprob"]
        preference = _preference(scored["input_scores"][index]) if scoring_backend == e2b.BACKEND else {}
        base = preference.get("ranking_score", mean or 0.0)
        items.append({"text": text, "lm_mean_logprob": mean, "gap_syllable_count": count, **preference,
                      "syllable_log_weight": penalty, "adjusted_score": base + penalty})
    items.sort(key=lambda item: item["adjusted_score"], reverse=True)
    mode = "model_and_meter" if target_syllables is not None else "local_model_only"
    return items, {"scoring_mode": mode if use_model_for_ranking else "meter_only",
                   "model": selected_status, **extra}
