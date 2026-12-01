"""Phrase grouping and relative acoustic emphasis."""

from __future__ import annotations

from dataclasses import dataclass
import statistics

from .syllable_detection import SyllableCandidate


@dataclass(frozen=True)
class Phrase:
    start_seconds: float
    end_seconds: float
    syllables: tuple[SyllableCandidate, ...]


def segment_phrases(candidates: tuple[SyllableCandidate, ...], phrase_gap_seconds: float) -> tuple[Phrase, ...]:
    if not candidates:
        return ()
    groups: list[list[SyllableCandidate]] = [[candidates[0]]]
    for candidate in candidates[1:]:
        previous = groups[-1][-1]
        previous_end = previous.offset_seconds if previous.offset_seconds is not None else previous.onset_seconds
        if candidate.onset_seconds - previous_end > phrase_gap_seconds:
            groups.append([candidate])
        else:
            groups[-1].append(candidate)
    return tuple(
        Phrase(group[0].onset_seconds, (group[-1].offset_seconds or group[-1].onset_seconds), tuple(group))
        for group in groups
    )


def stress_for_phrase(phrase: Phrase) -> tuple[str, ...]:
    strengths = [item.strength for item in phrase.syllables]
    median = statistics.median(strengths) if strengths else 0.0
    if median <= 0:
        return tuple("unknown" for _ in strengths)
    return tuple(
        "strong" if strength >= median * 1.25 else "weak" if strength <= median * 0.78 else "neutral"
        for strength in strengths
    )
