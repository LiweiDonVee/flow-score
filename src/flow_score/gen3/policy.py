"""Evaluate selected lyric readings and projected performance constraints, without rendering."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from itertools import groupby
from typing import Annotated, Literal

from mumble_rhyme.phonetics import CONSONANTS, RhymeEngine, VOWELS
from mumble_rhyme.profile import Profile
from pydantic import Field, model_validator

from ..gen2.document import FlowTarget, LyricLine, MelodyNote, SongRevision, resolve_span
from ..lyrics import rhyme_fact
from ..revision import Bound, Count, Density, Policy as LegacyPolicy, Rhyme, Rule, Stress, Vowel
from ..score import Id, Index, Track

TrackName = Track | Literal["words", "syllables"]
TimeField = Literal["start", "onset", "duration"]
Effect = TimeField | Literal["pitch", "order", "pronunciation"]


class Keep(Rule):
    kind: Literal["keep"]
    track: TrackName
    ids: list[Id] | None = Field(default=None, min_length=1)


class TrackCount(Rule):
    kind: Literal["count"]
    track: TrackName
    count: Index = Field(description="Total number of objects on the selected track.")


class SungRule(Rule):
    line_id: Id | None = None


class SungCoverage(SungRule):
    """Every known written syllable must have at least one projected occurrence."""

    kind: Literal["require_sung_coverage"]


class SungOrder(SungRule):
    """Projected occurrences must follow lyric order. Use coverage to also require all syllables."""

    kind: Literal["require_sung_order"]


class SungCount(SungRule):
    kind: Literal["sung_count"]
    count: Index = Field(description="Exact number of performances PER written syllable, e.g. 1 for each once. "
                                     "For a song total use kind=count with track=syllables or alignments.")


class VowelDuration(Vowel):
    timing: Literal["flow", "projected"] = "flow"


class ConsonantDensity(Density):
    timing: Literal["flow", "projected"] = "flow"


class Scope(Rule):
    occurrence_ids: list[Id] | None = Field(default=None, min_length=1)
    exclude_ids: list[Id] = Field(default_factory=list)
    tolerance_samples: Index = 0

    @model_validator(mode="after")
    def unique_scope(self) -> Scope:
        ids = (self.occurrence_ids or []) + self.exclude_ids
        if len(set(ids)) != len(ids):
            raise ValueError("Use unique, disjoint occurrence_ids and exclude_ids")
        return self


class KeepOccurrences(Scope):
    kind: Literal["keep_occurrences"]
    fields: list[Effect | Literal["binding"]] = Field(min_length=1)


class RequireEffect(Scope):
    kind: Literal["require_effect"]
    effect: Effect | Literal["gain", "accent", "articulation_tags", "vowel_fraction"]


Constraint = Annotated[
    Keep | TrackCount | Count | Rhyme | Stress | VowelDuration | ConsonantDensity | Bound |
    KeepOccurrences | RequireEffect | SungCoverage | SungOrder | SungCount,
    Field(discriminator="kind"),
]


class Policy(LegacyPolicy):
    hard: list[Constraint] = Field(default_factory=list)
    preferences: list[Constraint] = Field(default_factory=list)


class _Unavailable(Exception):
    def __init__(self, status: str, reason: str):
        self.status = status
        self.reason = reason


def _status(states: list[str]) -> str:
    return next((s for s in ("fail", "unsupported", "unknown", "unspecified") if s in states), "pass")


def _outcome(passed: bool) -> str:
    return "pass" if passed else "fail"


def _nucleus(phones: list[str]) -> str:
    vowels = [p for p in phones if p not in CONSONANTS]
    if len(vowels) != 1 or (vowels[0] not in VOWELS and
                            not (vowels[0][-1] in "012" and vowels[0][:-1] in VOWELS)):
        raise _Unavailable("unsupported", "invalid_arpabet_syllable")
    return vowels[0]


class _View:
    """Indexes only. A missing clock or reading must not invalidate unrelated rules."""

    def __init__(self, document: SongRevision):
        self.clock = document.clock
        self.lyrics = {line.id: line for line in document.lyrics}
        self.words = {word.id: word for line in document.lyrics for word in line.words}
        self.syllables = {s.id: s for word in self.words.values() for s in word.syllables or ()}
        self.flow = {slot.id: slot for slot in document.flow}
        self.melody = {note.id: note for note in document.melody}
        self.alignments = {link.id: link for link in document.alignments}
        self.by_slot = {link.slot_id: link for link in document.alignments if link.slot_id is not None}
        self.locations = {s.id: (line.id, word.id) for line in document.lyrics
                          for word in line.words for s in word.syllables or ()}

    def track(self, name: TrackName, ids: list[str] | None = None) -> dict:
        if name == "syllables" and ids is None and any(w.syllables is None for w in self.words.values()):
            raise _Unavailable("unknown", "unresolved_word")
        rows = getattr(self, name)
        if ids is not None:
            selected = set(ids)
            rows = {key: row for key, row in rows.items() if key in selected}
        if name == "words":
            return {key: (row.text, row.syllables) for key, row in rows.items()}
        return rows

    def span(self, row: FlowTarget | MelodyNote) -> tuple[int, int]:
        try:
            return resolve_span(row.timing, self.clock)
        except ValueError as error:
            raise _Unavailable("unknown", "unresolved_timing") from error

    def project(self, key: str, field: str, mode: str):
        link = self.alignments[key]
        if field == "binding":
            return link.slot_id, link.syllable_id, frozenset(link.note_ids)
        if field == "pronunciation":
            if link.syllable_id is None:
                raise _Unavailable("unspecified", "no_selected_syllable")
            phones = self.syllables[link.syllable_id].phonemes
            _nucleus(phones)
            return phones
        if field == "pitch":
            if not link.note_ids:
                raise _Unavailable("unspecified", "no_pitch")
            notes = [self.melody[nid] for nid in link.note_ids]
            if len(notes) > 1:
                notes.sort(key=lambda note: self.span(note)[0])
            # Splitting a sustained pitch without changing its value is not a pitch edit.
            return [pitch for pitch, _ in groupby(note.midi_pitch for note in notes)]
        start, end = self.window(key, mode)
        return Fraction(end - start if field == "duration" else start, self.clock.sample_rate_hz)

    def window(self, key: str, mode: str) -> tuple[int, int]:
        link = self.alignments[key]
        if mode == "score":
            if not link.note_ids:
                raise _Unavailable("unsupported", "missing_score_notes")
            spans = sorted(self.span(self.melody[nid]) for nid in link.note_ids)
            if any(a[1] != b[0] for a, b in zip(spans, spans[1:])):
                raise _Unavailable("unknown", "discontinuous_score_notes")
            return spans[0][0], spans[-1][1]
        if link.slot_id is None:
            raise _Unavailable("unsupported", "missing_performance_flow")
        return self.span(self.flow[link.slot_id])


def _rhyme(line: LyricLine, rule: Rhyme, profile: dict | None) -> dict:
    try:
        settings = Profile.model_validate(profile or {})
    except ValueError as error:
        raise _Unavailable("unsupported", "invalid_rhyme_profile") from error
    # One isolated dictionary entry fixes the candidate path, including repeated
    # spellings with different readings. Leave the target's own variants intact.
    ending = []
    for word in reversed(line.words):
        if word.syllables is None:
            raise _Unavailable("unknown", "unresolved_rhyme_ending")
        for syllable in reversed(word.syllables):
            _nucleus(syllable.phonemes)
            ending.append(syllable.phonemes)
            if len(ending) == settings.syllables:
                break
        if len(ending) == settings.syllables:
            break
    if not ending:
        raise _Unavailable("unknown", "no_rhyme_ending")
    phones = [p for group in reversed(ending) for p in group]
    token = "flowscoreselected"
    reserved = {word.lower() for word in settings.pronunciations}
    while token in rule.target.lower() or token in reserved:
        token += "x"
    try:
        engine = RhymeEngine(settings.overlay({"pronunciations": {token: [" ".join(phones)]}}))
    except ValueError as error:
        raise _Unavailable("unsupported", "invalid_rhyme_profile") from error
    fact = rhyme_fact(token, rule.target, engine)
    if fact["status"] != "scored":
        raise _Unavailable("unknown", "unresolved_rhyme_target")
    passed = fact["weight"] >= rule.min_weight
    truncated = fact["pronunciation_search_truncated"]
    return {"status": "unknown" if truncated and not passed else _outcome(passed),
            "actual": fact["weight"], "expected": rule.min_weight, "candidate_phones": phones,
            "target_search_truncated": truncated, "scope": "selected_candidate_phones"}


def _slot(view: _View, key: str, rule: Stress | Vowel | Density, mode: str) -> tuple[str, float | bool]:
    link = view.by_slot.get(key)
    if link is None or link.syllable_id is None:
        raise _Unavailable("unknown", "no_linked_syllable")
    slot = view.flow[key]
    phones = view.syllables[link.syllable_id].phonemes
    nucleus = _nucleus(phones)
    if isinstance(rule, Stress):
        if slot.accent is None:
            raise _Unavailable("unspecified", "no_accent_target")
        if nucleus[-1] not in "012":
            raise _Unavailable("unknown", "no_stress_evidence")
        matches = (nucleus[-1] != "0") == (slot.accent == "strong")
        return _outcome(matches), matches
    start, end = view.window(link.id, mode) if getattr(rule, "timing", "flow") == "projected" else view.span(slot)
    seconds = (end - start) / view.clock.sample_rate_hz
    if isinstance(rule, Vowel):
        if slot.vowel_fraction is None:
            raise _Unavailable("unspecified", "no_vowel_fraction")
        value = slot.vowel_fraction * seconds
        return _outcome(value >= rule.seconds), value
    value = (len(phones) - 1) / seconds
    return _outcome(value <= rule.maximum), value


class _Singing:
    """A projected occurrence counts once, regardless of its number of notes."""

    def __init__(self, view: _View, mode: str, line_id: str | None = None):
        if line_id is not None and line_id not in view.lyrics:
            raise _Unavailable("unknown", "missing_line")
        lines = [view.lyrics[line_id]] if line_id is not None else view.lyrics.values()
        self.unresolved = [w.id for line in lines for w in line.words if w.syllables is None]
        self.ids = [s.id for line in lines for w in line.words for s in w.syllables or ()]
        rank = {key: i for i, key in enumerate(self.ids)}
        self.counts, self.pending = Counter(), Counter()
        self.skipped = []
        timeline = []
        for key, link in view.alignments.items():
            syllable = link.syllable_id
            if syllable not in rank:
                continue
            try:
                start, _ = view.window(key, mode)
            except _Unavailable as error:
                if error.status == "unsupported":
                    self.skipped.append(key)
                else:
                    self.pending[syllable] += 1
                continue
            self.counts[syllable] += 1
            timeline.append((start, rank[syllable], key))
        self.missing = [key for key in self.ids if not self.counts[key] and not self.pending[key]]
        self.repeated = [key for key in self.ids if self.counts[key] > 1]
        timeline.sort()
        self.inversions = []
        self.tied = False
        for a, b in zip(timeline, timeline[1:]):
            if a[0] == b[0] and a[1] != b[1]:
                self.tied = True
            elif a[1] > b[1]:
                self.inversions.append([a[2], b[2]])

    def summary(self) -> dict:
        return {"known_syllables": len(self.ids), "unresolved_words": len(self.unresolved),
                "projected_occurrences": sum(self.counts.values()), "covered_syllables": len(self.counts),
                "missing_syllables": len(self.missing), "repeated_syllables": len(self.repeated),
                "skipped_occurrences": len(self.skipped), "unresolved_occurrences": sum(self.pending.values()),
                "order_inversions": len(self.inversions), "ambiguous_order": self.tied,
                "examples": {"unresolved_word_ids": self.unresolved[:4], "missing_syllable_ids": self.missing[:4],
                             "repeated_syllable_ids": self.repeated[:4], "skipped_occurrence_ids": self.skipped[:4],
                             "inverted_occurrence_pairs": self.inversions[:4]}}


def _sung(rule: SungRule, view: _View, mode: str) -> dict:
    sequence = _Singing(view, mode, rule.line_id)
    result = {"projection": mode, "actual": sequence.summary()}
    uncertain = bool(sequence.unresolved or sequence.pending)
    if isinstance(rule, SungCount):
        mismatches = {key: sequence.counts[key] for key in sequence.ids
                      if sequence.counts[key] > rule.count or
                      sequence.counts[key] + sequence.pending[key] < rule.count}
        result.update(expected=rule.count, mismatches=len(mismatches),
                      example_counts=dict(list(mismatches.items())[:8]))
        failed = bool(mismatches)
    elif isinstance(rule, SungOrder):
        failed = bool(sequence.inversions)
        uncertain |= sequence.tied
    else:
        failed = bool(sequence.missing)
        uncertain = bool(sequence.unresolved or sequence.pending.keys() - sequence.counts.keys())
    if failed:
        return result | {"status": "fail"}
    if uncertain:
        return result | {"status": "unknown", "reason": "incomplete_sung_evidence"}
    if not sequence.ids or (isinstance(rule, SungOrder) and not sequence.counts):
        return result | {"status": "unspecified", "reason": "no_syllables_in_scope"}
    return result | {"status": "pass"}


def _diagnostic(view: _View, key: str, mode: str) -> dict:
    link = view.alignments[key]
    syllable = view.syllables.get(link.syllable_id)
    line_id, word_id = view.locations.get(link.syllable_id, (None, None))
    slot = view.flow.get(link.slot_id)
    accent = slot.accent if slot else None
    fraction = slot.vowel_fraction if slot else None
    issues = {}
    vowel = stress = consonants = duration = start = None
    if syllable:
        try:
            nucleus = _nucleus(syllable.phonemes)
            vowel = nucleus.rstrip("012")
            consonants = len(syllable.phonemes) - 1
            if nucleus[-1] in "012":
                stress = int(nucleus[-1])
            else:
                issues["lexical_stress"] = "no_stress_evidence"
        except _Unavailable as error:
            issues["pronunciation"] = error.reason
    else:
        issues["pronunciation"] = "no_selected_syllable"
    try:
        start, end = view.window(key, mode)
        duration = (end - start) / view.clock.sample_rate_hz
    except _Unavailable as error:
        issues["timing"] = error.reason
    if accent is None:
        issues["accent_target"] = "no_accent_target"
    if fraction is None:
        issues["vowel_fraction"] = "no_vowel_fraction"
    return {"occurrence_id": key, "line_id": line_id, "word_id": word_id, "syllable_id": link.syllable_id,
            "slot_id": link.slot_id, "phonemes": list(syllable.phonemes) if syllable else None,
            "lexical_stress": stress, "accent_target": accent,
            "stress_matches_target": (stress > 0) == (accent == "strong")
            if stress is not None and accent is not None else None,
            "start_sample": start, "duration_sec": duration, "vowel": vowel, "vowel_fraction": fraction,
            "vowel_target_sec": duration * fraction if vowel and duration and fraction else None,
            "consonant_count": consonants,
            "consonants_per_second": consonants / duration if consonants is not None and duration else None,
            "issues": issues}


def facts(document: SongRevision, *, mode: str = "score", occurrence_ids: list[str] | None = None,
          limit: int = 16, offset: int = 0) -> dict:
    """Summarize full-song coverage and page selected observations without requiring a policy."""
    if mode not in ("performance", "score"):
        raise ValueError("Choose performance or score timing explicitly")
    if not 1 <= limit <= 512 or offset < 0:
        raise ValueError("Use a limit from 1 to 512 and a nonnegative offset")
    view = _View(document)
    selected = set(occurrence_ids) if occurrence_ids is not None else view.alignments.keys()
    unknown = selected - view.alignments.keys()
    if unknown:
        raise ValueError(f"Unknown occurrence IDs: {sorted(unknown)}")
    keys = [key for key in view.alignments if key in selected]
    stop = offset + limit
    coverage = _Singing(view, mode).summary()
    coverage["unbound_occurrences"] = sum(link.syllable_id is None for link in view.alignments.values())
    coverage["unaligned_flow_slots"] = len(view.flow) - len(view.by_slot)
    return {"mode": mode, "sample_rate_hz": view.clock.sample_rate_hz, "coverage": coverage,
            "selected_count": len(keys), "next_offset": stop if stop < len(keys) else None,
            "occurrences": [_diagnostic(view, key, mode) for key in keys[offset:stop]]}


def _order(view: _View, ids: list[str], mode: str) -> list[list[str]]:
    positions = sorted((view.project(key, "start", mode), key) for key in ids)
    return [[key for _, key in group] for _, group in groupby(positions, key=lambda row: row[0])]


def _occurrences(rule: KeepOccurrences | RequireEffect, before: _View, after: _View, mode: str) -> dict:
    effect = isinstance(rule, RequireEffect)
    fields = [rule.effect] if effect else rule.fields
    if effect and rule.effect in {"gain", "accent", "articulation_tags", "vowel_fraction"}:
        raise _Unavailable("unsupported", "effect_needs_backend_evidence")
    all_ids = dict.fromkeys([*before.alignments, *after.alignments])
    excluded = set(rule.exclude_ids)
    ids = [key for key in rule.occurrence_ids or all_ids if key not in excluded]
    if not ids:
        raise _Unavailable("unspecified", "empty_occurrence_scope")
    added = [key for key in ids if key not in before.alignments and key in after.alignments]
    removed = [key for key in ids if key in before.alignments and key not in after.alignments]
    absent = [key for key in ids if key not in all_ids]
    shared = [key for key in ids if key in before.alignments and key in after.alignments]
    changes, issues = [], []
    missing = absent + (added if rule.occurrence_ids else [])
    if missing:
        issues.append({"status": "unknown", "reason": "missing_baseline_occurrence",
                       "ids": missing})
    if effect and (added or removed):
        issues.append({"status": "unknown", "reason": "no_paired_occurrence", "ids": added + removed})
    tolerance = Fraction(rule.tolerance_samples, before.clock.sample_rate_hz)
    for field in fields:
        if field == "order":
            try:
                a, b = _order(before, shared, mode), _order(after, shared, mode)
                if a != b:
                    changes.append({"field": field, "before": a, "after": b})
            except _Unavailable as error:
                issues.append({"field": field, "status": error.status, "reason": error.reason})
            continue
        for key in shared:
            try:
                if effect and field in ("pitch", "pronunciation"):
                    # A desired pitch on a skipped link is not a projected change.
                    before.project(key, "start", mode)
                    after.project(key, "start", mode)
                a, b = before.project(key, field, mode), after.project(key, field, mode)
            except _Unavailable as error:
                issues.append({"id": key, "field": field, "status": error.status, "reason": error.reason})
                continue
            if field in ("start", "onset", "duration"):
                if abs(a - b) > tolerance:
                    changes.append({"id": key, "field": field, "before_sec": float(a), "after_sec": float(b)})
            elif a != b:
                changes.append({"id": key, "field": field})
    if changes:
        status = _outcome(effect)
    elif not effect and (removed or (added and rule.occurrence_ids is None)):
        status = "fail"
    elif issues:
        status = _status([issue["status"] for issue in issues])
    else:
        status = _outcome(not effect)
    return {"status": status, "projection": mode, "tolerance_samples": rule.tolerance_samples,
            "actual": {"selected": len(ids), "changes": changes, "added_ids": added,
                       "removed_ids": removed, "issues": issues}}


def _evaluate(rule: Constraint, view: _View, base: _View | None, mode: str, profile: dict | None) -> dict:
    if isinstance(rule, SungRule):
        return _sung(rule, view, mode)
    if rule.kind in ("keep", "keep_occurrences", "require_effect"):
        if base is None:
            raise _Unavailable("unknown", "baseline_required")
        if isinstance(rule, Scope):
            return _occurrences(rule, base, view, mode)
        old, new = base.track(rule.track, rule.ids), view.track(rule.track, rule.ids)
        missing = sorted(set(rule.ids or []) - old.keys())
        changed = [key for key in dict.fromkeys([*old, *new]) if old.get(key) != new.get(key)]
        order_changed = list(old) != list(new)
        return {"status": "unknown" if missing else _outcome(not changed and not order_changed),
                "actual": {"changed_ids": changed, "order_changed": order_changed, "missing_baseline_ids": missing}}
    if isinstance(rule, TrackCount):
        count = len(view.track(rule.track))
        return {"status": _outcome(count == rule.count), "actual": count, "expected": rule.count}
    if isinstance(rule, (Count, Rhyme, Bound)):
        line = view.lyrics.get(rule.line_id)
        if not line:
            raise _Unavailable("unknown", "missing_line")
        if isinstance(rule, Rhyme):
            return _rhyme(line, rule, profile)
        if any(w.syllables is None for w in line.words):
            raise _Unavailable("unknown", "unresolved_word")
        syllables = [s.id for w in line.words for s in w.syllables]
        if isinstance(rule, Count):
            return {"status": _outcome(len(syllables) == rule.count), "actual": len(syllables),
                    "expected": rule.count}
        linked = {link.syllable_id for link in view.by_slot.values()}
        unbound = [key for key in syllables if key not in linked]
        return {"status": _outcome(not unbound), "actual": unbound, "expected": []}
    values, states, issues = {}, [], {}
    for key in rule.slot_ids:
        try:
            state, values[key] = _slot(view, key, rule, mode)
        except _Unavailable as error:
            state, values[key] = error.status, None
            issues[key] = {"status": state, "reason": error.reason}
        states.append(state)
    expected = True if isinstance(rule, Stress) else rule.seconds if isinstance(rule, Vowel) else rule.maximum
    source = mode if getattr(rule, "timing", "flow") == "projected" else "flow"
    return {"status": _status(states), "actual": values, "expected": expected, "issues": issues,
            "timing_source": source}


def assess(document: SongRevision, policy: Policy, *, baseline: SongRevision | None = None,
           mode: str = "score", rhyme_profile: dict | None = None) -> dict:
    """Return per-rule receipts. Only explicit hard rules gate eligibility."""
    if mode not in ("performance", "score"):
        raise ValueError("Choose performance or score timing explicitly")
    view = _View(document)
    base = _View(baseline) if baseline is not None else None

    def report(rule: Constraint) -> dict:
        try:
            evidence = _evaluate(rule, view, base, mode, rhyme_profile)
        except _Unavailable as error:
            evidence = {"status": error.status, "reason": error.reason}
        return {"id": rule.id, "kind": rule.kind, **evidence}

    hard = [report(rule) for rule in policy.hard]
    return {"eligible": all(row["status"] == "pass" for row in hard),
            "hard": hard, "preferences": [report(rule) for rule in policy.preferences]}
