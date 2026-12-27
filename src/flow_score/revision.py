"""Immutable score alternatives, diffs and caller-owned constraints."""

from __future__ import annotations

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from .lyrics import (
    DictionaryOptions, LyricBackend, ModelSize, Quantization, WORDS, analysis_for, check, engine_for, get_line,
    proposals, rhyme_fact,
)
from .score import (
    TRACKS, Alignment, Data, FlowSlot, Id, Index, LyricLine, MelodyEvent, Score, Seconds, Track, Unit,
    canonical_hash, entity_key, next_score,
)


class LyricSpan(Data):
    line_id: Id
    start: Index | None = None
    end: Index | None = None

    def bounds(self, text: str) -> tuple[int, int]:
        start = 0 if self.start is None else self.start
        end = len(text) if self.end is None else self.end
        if not 0 <= start <= end <= len(text):
            raise ValueError("Lyric span must be a half-open Unicode character range within the line")
        return start, end


class ReplaceText(Data):
    op: Literal["replace_text"]
    span: LyricSpan
    text: str
    readings: dict[Index, Index] | None = None


class PutLyric(Data):
    op: Literal["put_lyric"]
    value: LyricLine


class PutFlow(Data):
    op: Literal["put_flow"]
    value: FlowSlot


class PutMelody(Data):
    op: Literal["put_melody"]
    value: MelodyEvent


class PutAlignment(Data):
    op: Literal["put_alignment"]
    value: Alignment


class TrackEdit(Data):
    track: Track
    id: Id


class Patch(TrackEdit):
    op: Literal["patch"]
    changes: dict


class Remove(TrackEdit):
    op: Literal["remove"]


Edit = Annotated[ReplaceText | PutLyric | PutFlow | PutMelody | PutAlignment | Patch | Remove,
                 Field(discriminator="op")]


class Alternative(Data):
    id: Id
    edits: list[Edit] = Field(default_factory=list)


class Rule(Data):
    id: Id


class Keep(Rule):
    kind: Literal["keep"]
    track: Track
    ids: list[Id] | None = None


class Count(Rule):
    kind: Literal["syllable_count"]
    line_id: Id
    count: Index


class Rhyme(Rule):
    kind: Literal["min_rhyme"]
    line_id: Id
    target: str = Field(min_length=1)
    min_weight: Unit


class SlotRule(Rule):
    slot_ids: list[Id] = Field(min_length=1)


class Stress(SlotRule):
    kind: Literal["stress_matches"]


class Vowel(SlotRule):
    kind: Literal["min_vowel_seconds"]
    seconds: Seconds


class Density(SlotRule):
    kind: Literal["max_consonants_per_second"]
    maximum: float = Field(ge=0)


class Bound(Rule):
    kind: Literal["require_line_alignment"]
    line_id: Id


Constraint = Annotated[Keep | Count | Rhyme | Stress | Vowel | Density | Bound,
                       Field(discriminator="kind")]


class Policy(Data):
    hard: list[Constraint] = Field(default_factory=list)
    preferences: list[Constraint] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_ids(self) -> Policy:
        ids = [rule.id for rule in self.hard + self.preferences]
        if len(set(ids)) != len(ids):
            raise ValueError("Constraint IDs must be unique across hard constraints and preferences")
        return self


def _maps(score: Score, track: Track) -> dict:
    return {entity_key(track, row): row.model_dump(mode="json") for row in getattr(score, track)}


def compare_scores(before: Score, after: Score) -> dict:
    """Compare meaningful data by stable ID, including order and exact changed fields."""
    tracks = {}
    for track in TRACKS:
        a, b = _maps(before, track), _maps(after, track)
        changes = []
        for key in dict.fromkeys([*a, *b]):
            old, new = a.get(key), b.get(key)
            if old != new:
                changes.append({"id": key, "before": old, "after": new, "fields": [
                    field for field in (old or new)
                    if (old or {}).get(field) != (new or {}).get(field)
                ]})
        if changes or list(a) != list(b):
            tracks[track] = {"changes": changes, "order_before": list(a), "order_after": list(b)}
    other = {}
    for key in ("id", "clock", "observations", "rhyme_profile"):
        a, b = getattr(before, key), getattr(after, key)
        if a != b:
            other[key] = {"before": a, "after": b}
    return {"before_sha256": canonical_hash(before), "after_sha256": canonical_hash(after),
            "tracks": tracks, "other": other}


def _replace_line(line: dict, edit: ReplaceText) -> tuple[dict, dict]:
    existing = line["text"]
    start, end = edit.span.bounds(existing)
    text = existing[:start] + edit.text + existing[end:]
    if edit.readings is None:
        # Preserve choices only for words with exactly the same text and span,
        # translated past the edit. Boundary joins get re-resolved.
        new_words = {(word.start(), word.end(), word.group()): index
                     for index, word in enumerate(WORDS.finditer(text))}
        readings = {}
        delta = len(edit.text) - (end - start)
        for index, word in enumerate(WORDS.finditer(existing)):
            chosen = line["readings"].get(str(index))
            shift = 0 if word.end() <= start else delta if word.start() >= end else None
            if chosen is not None and shift is not None:
                new_index = new_words.get((word.start() + shift, word.end() + shift, word.group()))
                if new_index is not None:
                    readings[str(new_index)] = chosen
    else:
        readings = edit.readings
    return line | {"text": text, "readings": readings}, {
        "line_id": line["id"], "before_range": [start, end], "after_range": [start, start + len(edit.text)],
        "before": existing[start:end], "after": edit.text,
    }


def apply_edits(score: Score, edits: list[Edit]) -> tuple[Score, list[dict]]:
    tracks = {track: _maps(score, track) for track in TRACKS}
    original = {track: mapping.copy() for track, mapping in tracks.items()}
    spans = []
    touched_alignments = set()
    track_by_put = {PutLyric: "lyrics", PutFlow: "flow", PutMelody: "melody", PutAlignment: "alignments"}
    for edit in edits:
        if isinstance(edit, ReplaceText):
            key = edit.span.line_id
            if key not in tracks["lyrics"]:
                raise ValueError(f"Unknown lyric line {key}")
            updated, span = _replace_line(tracks["lyrics"][key], edit)
            tracks["lyrics"][key] = updated
            spans.append(span)
            continue
        if isinstance(edit, (Patch, Remove)):
            track, key = edit.track, edit.id
            if key not in tracks[track]:
                raise ValueError(f"Unknown {track} entity {key}")
            if isinstance(edit, Remove):
                del tracks[track][key]
            else:
                if {"id", "slot_id"} & edit.changes.keys():
                    raise ValueError("Entity IDs stay fixed in patch; use remove and put to change identity")
                tracks[track][key] = tracks[track][key] | deepcopy(edit.changes)
        else:
            track = track_by_put[type(edit)]
            key = entity_key(track, edit.value)
            tracks[track][key] = edit.value.model_dump(mode="json")
        if track == "alignments":
            touched_alignments.add(key)
    updates = {track: list(mapping.values()) for track, mapping in tracks.items()}
    if all(original[track] == mapping and list(original[track]) == list(mapping)
           for track, mapping in tracks.items()):
        updated = score
    else:
        updated = next_score(score, **updates)

    lines = analysis_for(updated)
    current_lines = _maps(updated, "lyrics")
    previous_lines = original["lyrics"]
    previous_ties = {tie.slot_id: tie for tie in score.alignments}
    old_facts = None
    for tie in updated.alignments:
        if not tie.lyric:
            continue
        key, index = tie.lyric.line_id, tie.lyric.syllable_index
        count = lines[key]["syllable_count"]
        if count is None or index >= count:
            raise ValueError(f"Slot {tie.slot_id} needs a resolved syllable {index} in {key}")
        if (tie.slot_id not in touched_alignments and tie.slot_id in previous_ties
                and previous_lines.get(key) != current_lines[key]):
            if old_facts is None:
                old_facts = analysis_for(score)
            if old_facts[key]["syllable_count"] != count:
                raise ValueError(f"Update or remove alignment {tie.slot_id} after the syllable count change in {key}")
    return updated, spans


def _report_rule(rule: Constraint, candidate: Score, baseline: Score | None, facts: dict, mode: str) -> dict:
    lines = {line["line_id"]: line for line in facts["lines"]}
    slots = {slot["slot_id"]: slot for slot in facts["slots"]}
    value = None
    if isinstance(rule, Keep):
        expected = rule.model_dump(exclude={"id", "kind"})
        if baseline is not None:
            a, b = _maps(baseline, rule.track), _maps(candidate, rule.track)
            if rule.ids is not None:
                a = {key: a[key] for key in a if key in rule.ids}
                b = {key: b[key] for key in b if key in rule.ids}
            value = {"changed_ids": [key for key in dict.fromkeys([*a, *b]) if a.get(key) != b.get(key)],
                     "order_changed": list(a) != list(b), "missing_baseline_ids": sorted(set(rule.ids or []) - a.keys())}
        passed = None if value is None or value["missing_baseline_ids"] else (
            not value["changed_ids"] and not value["order_changed"]
        )
    elif isinstance(rule, Count):
        value = lines.get(rule.line_id, {}).get("syllable_count")
        expected = rule.count
        passed = None if value is None else value == expected
    elif isinstance(rule, Rhyme):
        rhyme = facts["rhymes"].get(rule.id)
        expected = {"target": rule.target, "minimum_weight": rule.min_weight,
                    "scope": "best_available_pronunciation_in_profile"}
        if rhyme and rhyme["status"] == "scored":
            value = rhyme["weight"]
        passed = None if value is None or (value < rule.min_weight and rhyme["pronunciation_search_truncated"]) else (
            value >= rule.min_weight
        )
    elif isinstance(rule, Bound):
        line = lines.get(rule.line_id, {})
        count = line.get("syllable_count")
        expected = "each syllable has one or more Flow links"
        value = None if count is None else [row["syllable_index"] for row in facts["unbound_syllables"]
                                             if row["line_id"] == rule.line_id]
        passed = None if value is None else not value
    else:
        if isinstance(rule, Stress):
            field, expected = "stress_matches_target", True
            predicate = bool
        elif isinstance(rule, Vowel):
            field, expected = "vowel_target_sec", rule.seconds
            predicate = lambda actual: actual >= expected
        else:
            field, expected = "consonants_per_second", rule.maximum
            predicate = lambda actual: actual <= expected
        value = {}
        for key in rule.slot_ids:
            row = slots.get(key, {})
            syllable = row.get("syllable") or {}
            ambiguous = (isinstance(rule, (Stress, Density)) and syllable.get("reading_ambiguous"))
            value[key] = None if ambiguous else row.get(field)
        outcomes = [predicate(item) if item is not None else None for item in value.values()]
        passed = False if False in outcomes else None if None in outcomes else True
    state = "pass" if passed is True else "fail" if passed is False else "unresolved"
    return {"id": rule.id, "kind": rule.kind, "mode": mode, "status": state,
            "reason": {"fail": "requirement_not_met", "unresolved": "missing_or_ambiguous_evidence",
                       "pass": None}[state], "actual": value, "expected": expected}


def assess(score: Score, policy: Policy | None = None, baseline: Score | None = None,
           rhyme_targets: dict[Id, str] | None = None) -> dict:
    facts = check(score, rhyme_targets)
    if policy is None:
        return facts
    engine = None
    rule_rhymes = {}
    for rule in policy.hard + policy.preferences:
        if isinstance(rule, Rhyme) and any(line.id == rule.line_id for line in score.lyrics):
            if engine is None:
                engine = engine_for(score)
            rule_rhymes[rule.id] = rhyme_fact(get_line(score, rule.line_id).text, rule.target, engine)
    rule_facts = facts | {"rhymes": rule_rhymes}
    hard = [_report_rule(rule, score, baseline, rule_facts, "hard") for rule in policy.hard]
    preferences = [_report_rule(rule, score, baseline, rule_facts, "preference") for rule in policy.preferences]
    return facts | {"constraints": {"hard": hard, "preferences": preferences,
                                    "eligible": all(rule["status"] == "pass" for rule in hard)}}


def revise(score: Score, alternatives: list[Alternative], policy: Policy | None = None) -> dict:
    """Evaluate independent edits of the same parent and return eligible scores."""
    if not alternatives or len({item.id for item in alternatives}) != len(alternatives):
        raise ValueError("Provide one or more alternatives with unique IDs")
    policy = policy or Policy()
    rows = []
    for alternative in alternatives:
        row = {"id": alternative.id, "requested_edits": alternative.edits}
        try:
            candidate, spans = apply_edits(score, alternative.edits)
        except ValidationError as error:
            rows.append(row | {"status": "invalid_edits", "errors": [
                {"code": item["type"], "location": list(item["loc"]), "message": item["msg"]}
                for item in error.errors(include_url=False, include_input=False, include_context=False)
            ]})
            continue
        except ValueError as error:
            rows.append(row | {"status": "invalid_edits", "errors": [{"message": str(error)}]})
            continue
        diff = compare_scores(score, candidate)
        review = assess(candidate, policy, baseline=score)
        constraints = review["constraints"]
        eligible = constraints["eligible"]
        rows.append(row | {"status": "eligible" if eligible else "rejected", "diff": diff, "lyric_spans": spans,
                           "constraints": constraints, "check": review,
                           "score": candidate if eligible else None})
    return {"base_sha256": canonical_hash(score), "candidates": rows}


def write(
    score: Score, span: LyricSpan, source: Literal["provided", "dictionary", "qwen"] = "provided",
    texts: list[str] | None = None, target: str | None = None, intent: str = "",
    limit: int = 8, rhyme_strength: float | None = None, target_syllables: int | None = None,
    use_model_for_ranking: bool | None = None, policy: Policy | None = None,
    companion_edits: list[Edit] | None = None,
    dictionary_options: DictionaryOptions | None = None,
    model: ModelSize | None = None, quantization: Quantization | None = None,
    scoring_backend: LyricBackend = "auto",
) -> dict:
    """Get upstream proposals, apply each to a span and assess it with explicit policy."""
    line = get_line(score, span.line_id)
    start, end = span.bounds(line.text)
    if dictionary_options is not None and source != "dictionary":
        raise ValueError("dictionary_options requires the dictionary source")
    if source == "dictionary" and (rhyme_strength is not None or target_syllables is not None or use_model_for_ranking):
        raise ValueError("Dictionary proposals use upstream dictionary ranking; fit constraints apply via policy")
    if target is None and rhyme_strength is not None:
        raise ValueError("rhyme_strength requires a rhyme target")
    items, provenance = proposals(score, source, target, texts, line.text[:start], line.text[end:], intent,
                                  limit, rhyme_strength, target_syllables, use_model_for_ranking, dictionary_options,
                                  model=model, quantization=quantization, scoring_backend=scoring_backend)
    alternatives = [Alternative(id=f"candidate-{i + 1}", edits=[
        ReplaceText(op="replace_text", span=span, text=item["text"]), *(companion_edits or []),
    ]) for i, item in enumerate(items)]
    result = revise(score, alternatives, policy)
    for row, upstream in zip(result["candidates"], items):
        row["proposal"] = upstream
    return result | {"source": source, "upstream": provenance, "span": span}
