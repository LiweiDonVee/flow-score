"""Compile a song revision to a sample-aligned, inspectable vocal plan."""

from __future__ import annotations

import hashlib
import io
import json
import math
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
import soundfile as sf
from pydantic import Field, model_validator

from ..preview import (
    DEFAULT_GAIN, DEFAULT_PITCH_HZ, DEFAULT_VOWEL_FRACTION, FormantBackend, Phone,
    _GLIDES, _SUSTAINED_CONSONANTS, _VOICED_CONSONANTS, _VOWELS, _measure_pitch,
)
from ..score import Data, Hertz, Id, Index, Sha256, Unit, audio_asset, digest_file, write_new
from .document import (
    Alignment, FlowTarget, LyricWord, MelodyNote, SongRevision, Syllable, Timeline, document_hash, resolve_span,
)

Mode = Literal["performance", "score"]
Unbound = Literal["hum", "skip", "error"]
MidiPitch = Annotated[int, Field(ge=0, le=127, strict=True)]
VowelFraction = Annotated[float, Field(gt=0, le=1)]
SkipReason = Literal["unbound_syllable", "missing_score_notes", "missing_performance_flow"]
UnappliedControl = Literal["flow_timing", "accent", "articulation_tags"]

_VOWEL_SYMBOLS = frozenset(_VOWELS) | frozenset(_GLIDES)
_VOICED_SYMBOLS = _VOWEL_SYMBOLS | _VOICED_CONSONANTS
_CONSONANT_SYMBOLS = _VOICED_CONSONANTS | _SUSTAINED_CONSONANTS | frozenset({"CH", "K", "P", "T"})


class SampleSpan(Data):
    start_sample: int = Field(ge=0, strict=True)
    end_sample: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def ordered(self) -> SampleSpan:
        if self.end_sample <= self.start_sample:
            raise ValueError("A planned span must have a positive sample length")
        return self


class PitchSegment(SampleSpan):
    note_id: Id | None = None
    midi_pitch: MidiPitch | None = None
    hz: Hertz

    @model_validator(mode="after")
    def source(self) -> PitchSegment:
        if (self.note_id is None) != (self.midi_pitch is None):
            raise ValueError("A pitch segment needs both its note ID and MIDI pitch, or neither for fallback")
        if self.midi_pitch is not None and not math.isclose(self.hz, _midi_hz(self.midi_pitch), rel_tol=1e-12):
            raise ValueError("A planned note's frequency must match its MIDI pitch")
        return self


class PhoneSegment(SampleSpan):
    symbol: str
    nucleus: bool

    @model_validator(mode="after")
    def supported(self) -> PhoneSegment:
        allowed = _VOWEL_SYMBOLS | {"M"} if self.nucleus else _CONSONANT_SYMBOLS
        if self.symbol not in allowed:
            raise ValueError(f"Unsupported planned phone {self.symbol!r}")
        if self.end_sample - self.start_sample < 2:
            raise ValueError(f"Phone {self.symbol} needs at least two samples")
        return self


class UnitRequest(Data):
    phonemes: list[str] | None
    flow: FlowTarget | None
    flow_sample_range: tuple[int, int] | None
    flow_timing_issue: str | None = None
    pitches: list[PitchSegment]


class RenderUnit(SampleSpan):
    id: Id
    alignment_id: Id | None
    slot_id: Id | None
    syllable_id: Id | None
    line_id: Id | None
    word_id: Id | None
    requested: UnitRequest
    timing_projection: Literal["flow", "flow_preserving_note_proportions", "score_notes"]
    unapplied_controls: list[UnappliedControl]
    gain: Unit
    vowel_fraction: VowelFraction
    phones: list[PhoneSegment] = Field(min_length=1)
    pitches: list[PitchSegment] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_schedule(self) -> RenderUnit:
        cursor = self.start_sample
        for phone in self.phones:
            if phone.start_sample != cursor or phone.end_sample > self.end_sample:
                raise ValueError(f"Phones must be contiguous within {self.id}")
            cursor = phone.end_sample
        if len(self.phones) > 1 and cursor != self.end_sample:
            raise ValueError(f"Phones must fill the consonant and vowel schedule of {self.id}")
        if sum(phone.nucleus for phone in self.phones) != 1:
            raise ValueError(f"Expected one nucleus in {self.id}")

        cursor = self.start_sample
        for pitch in self.pitches:
            if pitch.start_sample != cursor:
                raise ValueError(f"Pitch segments must be contiguous within {self.id}")
            cursor = pitch.end_sample
        if cursor != self.end_sample:
            raise ValueError(f"Pitch segments must fill {self.id}")
        requested = [(pitch.note_id, pitch.midi_pitch) for pitch in self.requested.pitches]
        compiled = [(pitch.note_id, pitch.midi_pitch) for pitch in self.pitches]
        if requested and (requested != compiled or any(note_id is None for note_id, _ in compiled)):
            raise ValueError(f"The plan must preserve every requested pitch in {self.id}")
        if not requested and (compiled != [(None, None)] or self.pitches[0].hz != DEFAULT_PITCH_HZ):
            raise ValueError(f"Only an unpitched unit may use the fallback pitch in {self.id}")
        return self


class WordReference(Data):
    line_id: Id
    word_id: Id
    text: str


class SyllableReference(WordReference):
    syllable_id: Id


class SkippedUnit(Data):
    id: Id
    alignment_id: Id | None
    slot_id: Id | None
    note_ids: list[Id]
    reason: SkipReason


class PlanDiagnostics(Data):
    duration_source: Literal["beat", "clock", "last_unit"]
    skipped_units: list[SkippedUnit]
    unused_flow_ids: list[Id]
    unused_note_ids: list[Id]
    unrendered_syllables: list[SyllableReference]
    unresolved_words: list[WordReference]


class RenderPlan(Data):
    schema_version: Literal["2.0"] = "2.0"
    revision_id: Id
    revision: Index
    revision_sha256: Sha256
    mode: Mode
    unbound: Unbound
    clock: Timeline
    duration_samples: int = Field(gt=0, strict=True)
    units: list[RenderUnit] = Field(min_length=1)
    diagnostics: PlanDiagnostics

    @model_validator(mode="after")
    def validate_timeline(self) -> RenderPlan:
        cursor = 0
        seen = set()
        for unit in self.units:
            if unit.id in seen:
                raise ValueError(f"Duplicate planned unit {unit.id}")
            if unit.start_sample < cursor:
                raise ValueError(f"Unit {unit.id} overlaps another unit or is out of sample order")
            seen.add(unit.id)
            cursor = unit.end_sample
        expected_duration = self.clock.end_samples if self.clock.end_samples is not None else cursor
        if self.duration_samples != expected_duration or cursor > self.duration_samples:
            raise ValueError("Plan duration must fit the sample clock and contain every unit")
        return self


def plan_hash(plan: RenderPlan) -> str:
    payload = json.dumps(plan.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                         allow_nan=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class _SourceUnit:
    id: str
    slot: FlowTarget | None
    alignment: Alignment | None
    notes: tuple[MelodyNote, ...]

    def skipped(self, reason: SkipReason) -> SkippedUnit:
        return SkippedUnit(id=self.id, alignment_id=self.alignment.id if self.alignment else None,
                           slot_id=self.slot.id if self.slot else None, note_ids=[note.id for note in self.notes],
                           reason=reason)


def _source_units(document: SongRevision, mode: Mode) -> tuple[list[_SourceUnit], list[SkippedUnit]]:
    slots = {slot.id: slot for slot in document.flow}
    notes = {note.id: note for note in document.melody}
    by_slot = {link.slot_id: link for link in document.alignments if link.slot_id is not None}
    aligned_notes = {key for link in document.alignments for key in link.note_ids}
    sources, skipped = [], []
    if mode == "performance":
        for slot in document.flow:
            link = by_slot.get(slot.id)
            sources.append(_SourceUnit(f"slot:{slot.id}", slot, link,
                                       tuple(notes[key] for key in link.note_ids) if link else ()))
        skipped.extend(_SourceUnit(f"alignment:{link.id}", None, link,
                                   tuple(notes[key] for key in link.note_ids)).skipped("missing_performance_flow")
                       for link in document.alignments if link.slot_id is None)
    else:
        for link in document.alignments:
            slot = slots.get(link.slot_id) if link.slot_id is not None else None
            unit_id = f"slot:{slot.id}" if slot else f"alignment:{link.id}"
            unit = _SourceUnit(unit_id, slot, link, tuple(notes[note_id] for note_id in link.note_ids))
            if unit.notes:
                sources.append(unit)
            else:
                skipped.append(unit.skipped("missing_score_notes"))
        sources.extend(_SourceUnit(f"note:{note.id}", None, None, (note,)) for note in document.melody
                       if note.id not in aligned_notes)
        skipped.extend(_SourceUnit(f"slot:{slot.id}", slot, None, ()).skipped("missing_score_notes")
                       for slot in document.flow if slot.id not in by_slot)
    return sources, skipped


def _midi_hz(pitch: int) -> float:
    return 440.0 * 2.0 ** ((pitch - 69) / 12.0)


def _require_clock_bounds(start: int, end: int, clock: Timeline, label: str) -> None:
    if start < 0 or end <= start or (clock.end_samples is not None and end > clock.end_samples):
        raise ValueError(f"{label} falls outside the sample timeline: [{start}, {end})")


def _requested_pitches(source: _SourceUnit, clock: Timeline) -> list[PitchSegment]:
    pitches = []
    for note in source.notes:
        start, end = resolve_span(note.timing, clock)
        _require_clock_bounds(start, end, clock, f"Note {note.id}")
        pitches.append(PitchSegment(note_id=note.id, midi_pitch=note.midi_pitch, hz=_midi_hz(note.midi_pitch),
                                    start_sample=start, end_sample=end))
    pitches.sort(key=lambda pitch: pitch.start_sample)
    for prev, item in zip(pitches, pitches[1:]):
        if prev.end_sample != item.start_sample:
            conflict = "overlap" if prev.end_sample > item.start_sample else "have a gap"
            raise ValueError(f"Notes {prev.note_id} and {item.note_id} {conflict} within {source.id}")
    return pitches


def _flow_span(source: _SourceUnit, mode: Mode, clock: Timeline) -> tuple[tuple[int, int] | None, str | None]:
    if source.slot is None:
        return None, None
    try:
        result = resolve_span(source.slot.timing, clock)
    except ValueError as exc:
        if mode == "performance":
            raise ValueError(f"Cannot resolve timing for Flow slot {source.slot.id}: {exc}") from exc
        return None, str(exc)
    if mode == "performance":
        _require_clock_bounds(*result, clock, f"Flow slot {source.slot.id}")
    return result, None


def _project_pitches(pitches: list[PitchSegment], start: int, end: int, unit_id: str) -> list[PitchSegment]:
    if not pitches:
        return [PitchSegment(hz=DEFAULT_PITCH_HZ, start_sample=start, end_sample=end)]
    origin = pitches[0].start_sample
    ratio = Fraction(end - start, pitches[-1].end_sample - origin)
    cursor, result = start, []
    for pitch in pitches:
        stop = start + round((pitch.end_sample - origin) * ratio)
        if stop == cursor:
            raise ValueError(f"Flow window of {unit_id} is too short to preserve note {pitch.note_id}")
        result.append(PitchSegment(note_id=pitch.note_id, midi_pitch=pitch.midi_pitch, hz=pitch.hz,
                                   start_sample=cursor, end_sample=stop))
        cursor = stop
    return result


def _schedule_phones(phonemes: list[str] | None, fraction: float | None, start: int, end: int,
                     label: str) -> tuple[list[PhoneSegment], float]:
    if phonemes is None:
        symbols, nucleus = ["M"], 0
    else:
        symbols = [phone[:-1] if phone[-1] in "012" else phone for phone in phonemes]
        nuclei = [index for index, symbol in enumerate(symbols) if symbol in _VOWEL_SYMBOLS]
        if len(nuclei) != 1:
            raise ValueError(f"Syllable {label} needs one supported ARPAbet vowel")
        nucleus = nuclei[0]
        for index, (symbol, original) in enumerate(zip(symbols, phonemes)):
            if index != nucleus and (symbol not in _CONSONANT_SYMBOLS or original != symbol):
                raise ValueError(f"Unsupported ARPAbet phone {original!r} in {label}")

    if fraction is None:
        fraction = 1.0 if len(symbols) == 1 else DEFAULT_VOWEL_FRACTION
    vowel_size = Fraction(str(fraction)) * (end - start)
    weights = [7 if symbol in _SUSTAINED_CONSONANTS else 5 for symbol in symbols]
    consonant_weight = sum(weights) - weights[nucleus]
    if consonant_weight and fraction == 1:
        raise ValueError(f"Unit {label} leaves no time for its consonants")
    consonant_size = Fraction(end - start) - vowel_size

    phones, cursor, offset = [], start, Fraction(0)
    for idx, symbol in enumerate(symbols):
        if idx == nucleus:
            offset += vowel_size
        else:
            offset += consonant_size * weights[idx] / consonant_weight
        stop = start + round(offset)
        if stop - cursor < 2:
            raise ValueError(f"Phone {symbol} in {label} is shorter than two samples")
        phones.append(PhoneSegment(symbol=symbol, nucleus=idx == nucleus, start_sample=cursor, end_sample=stop))
        cursor = stop
    return phones, (phones[nucleus].end_sample - phones[nucleus].start_sample) / (end - start)


def _compile_unit(source: _SourceUnit, clock: Timeline, mode: Mode,
                  lexical: tuple[str, LyricWord, Syllable] | None) -> RenderUnit:
    requested_pitches = _requested_pitches(source, clock)
    flow_range, flow_issue = _flow_span(source, mode, clock)
    slot = source.slot
    unapplied: list[UnappliedControl] = []
    if mode == "score":
        start, end = requested_pitches[0].start_sample, requested_pitches[-1].end_sample
        projection = "score_notes"
        pitches = requested_pitches
        if slot and flow_range != (start, end):
            unapplied.append("flow_timing")
    else:
        assert flow_range is not None
        start, end = flow_range
        projection = "flow_preserving_note_proportions" if requested_pitches else "flow"
        pitches = _project_pitches(requested_pitches, start, end, source.id)
    if slot and slot.accent is not None:
        unapplied.append("accent")
    if slot and slot.tags:
        unapplied.append("articulation_tags")

    line_id, word, syllable = lexical if lexical is not None else (None, None, None)
    phonemes = list(syllable.phonemes) if syllable else None
    phones, fraction = _schedule_phones(phonemes, slot.vowel_fraction if slot else None, start, end, source.id)
    return RenderUnit(
        id=source.id, alignment_id=source.alignment.id if source.alignment else None, slot_id=slot.id if slot else None,
        syllable_id=syllable.id if syllable else None, line_id=line_id, word_id=word.id if word else None,
        requested=UnitRequest(phonemes=phonemes, flow=slot.model_copy(deep=True) if slot else None,
                              flow_sample_range=flow_range, flow_timing_issue=flow_issue, pitches=requested_pitches),
        start_sample=start, end_sample=end, timing_projection=projection, unapplied_controls=unapplied,
        gain=slot.gain if slot and slot.gain is not None else DEFAULT_GAIN, vowel_fraction=fraction,
        phones=phones, pitches=pitches,
    )


def compile_plan(document: SongRevision, mode: Mode, unbound: Unbound = "hum") -> dict:
    """Schedule note times in score mode or project note proportions onto each Flow window."""
    if mode not in ("performance", "score"):
        raise ValueError("Choose performance or score timing explicitly")
    if unbound not in ("hum", "skip", "error"):
        raise ValueError("Choose hum, skip, or error for unbound audio units")

    words = [(line.id, word) for line in document.lyrics for word in line.words]
    syllables = {syllable.id: (line_id, word, syllable) for line_id, word in words for syllable in word.syllables or ()}
    sources, skipped = _source_units(document, mode)
    units = []
    for source in sources:
        syllable_id = source.alignment.syllable_id if source.alignment else None
        lexical = syllables[syllable_id] if syllable_id is not None else None
        if lexical is None and unbound == "skip":
            skipped.append(source.skipped("unbound_syllable"))
            continue
        if lexical is None and unbound == "error":
            raise ValueError(f"Unit {source.id} has no lyric syllable alignment")
        units.append(_compile_unit(source, document.clock, mode, lexical))
    if not units:
        target = "Flow targets" if mode == "performance" else "melody notes"
        raise ValueError(f"No renderable {target} with unbound={unbound!r}")

    units.sort(key=lambda unit: (unit.start_sample, unit.id))
    bound_syllables = {unit.syllable_id for unit in units}
    used_slots = {unit.slot_id for unit in units}
    used_notes = {pitch.note_id for unit in units for pitch in unit.pitches}
    clock = document.clock.model_copy(deep=True)
    revision_sha = document_hash(document)
    duration = clock.end_samples if clock.end_samples is not None else units[-1].end_sample
    plan = RenderPlan(
        revision_id=document.id, revision=document.revision, revision_sha256=revision_sha,
        mode=mode, unbound=unbound, clock=clock, duration_samples=duration, units=units,
        diagnostics=PlanDiagnostics(
            duration_source="beat" if clock.beat else "last_unit" if clock.end_samples is None else "clock",
            skipped_units=skipped,
            unused_flow_ids=[slot.id for slot in document.flow if slot.id not in used_slots],
            unused_note_ids=[note.id for note in document.melody if note.id not in used_notes],
            unrendered_syllables=[SyllableReference(line_id=line_id, word_id=word.id, text=word.text, syllable_id=key)
                                  for key, (line_id, word, _) in syllables.items() if key not in bound_syllables],
            unresolved_words=[WordReference(line_id=line_id, word_id=word.id, text=word.text)
                              for line_id, word in words if word.syllables is None],
        ),
    )
    return {"plan": plan, "plan_sha256": plan_hash(plan), "revision_sha256": revision_sha}


class _FormantInput:
    """Adapt sample-domain phones and pitches to the existing formant synth."""

    def __init__(self, plan: RenderPlan):
        self.rate = plan.clock.sample_rate_hz
        self.duration_sec = plan.duration_samples / self.rate
        self.phones = tuple(Phone(unit.id, phone.symbol, phone.start_sample / self.rate,
                                  phone.end_sample / self.rate, phone.nucleus, unit.gain)
                            for unit in plan.units for phone in unit.phones)
        self.pitches = {unit.id: (np.array([pitch.end_sample for pitch in unit.pitches]),
                                  np.array([pitch.hz for pitch in unit.pitches])) for unit in plan.units}

    def f0(self, slot_id: str, timeline: np.ndarray) -> np.ndarray:
        ends, frequencies = self.pitches[slot_id]
        samples = np.rint(timeline * self.rate).astype(np.int64)
        return frequencies[np.searchsorted(ends, samples, side="right")]


def _measure_segment(unit: RenderUnit, pitch: PitchSegment, pcm: np.ndarray, rate: int) -> dict:
    windows = []
    for phone in unit.phones:
        start = max(phone.start_sample, pitch.start_sample)
        end = min(phone.end_sample, pitch.end_sample)
        if phone.symbol in _VOICED_SYMBOLS and start < end:
            windows.append((start, end, phone.nucleus))
    sample_range, measured = None, None
    if windows:
        # Prefer the nucleus among windows that can support the pitch estimator.
        start, end, _ = max(windows, key=lambda row: (row[1] - row[0] >= rate * 0.025, row[2], row[1] - row[0]))
        size = min(end - start, round(rate * 0.05))
        midpoint_window_start = start + (end - start - size) // 2
        sample_range = [midpoint_window_start, midpoint_window_start + size]
        measured = _measure_pitch(pcm[sample_range[0]:sample_range[1]], rate)
    return {
        "note_id": pitch.note_id, "target_hz": pitch.hz,
        "target_sample_range": [pitch.start_sample, pitch.end_sample],
        "measurement_sample_range": sample_range, "measured_hz": measured,
        "error_cents": float(1200 * np.log2(measured / pitch.hz)) if measured is not None else None,
    }


def _readback(plan: RenderPlan, pcm: np.ndarray) -> list[dict]:
    rows = []
    for unit in plan.units:
        samples = pcm[unit.start_sample:unit.end_sample]
        peak = float(np.max(np.abs(samples)))
        gate = max(2 / 32768, peak * 0.01)
        active = np.flatnonzero(np.abs(samples) >= gate)
        activity = [unit.start_sample + int(active[0]), unit.start_sample + int(active[-1]) + 1] if len(active) else None
        rows.append({
            "unit_id": unit.id, "slot_id": unit.slot_id, "syllable_id": unit.syllable_id,
            "scheduled_sample_range": [unit.start_sample, unit.end_sample],
            "pcm_activity_sample_range": activity, "pcm_gate_absolute": gate, "peak_linear": peak,
            "pitches": [_measure_segment(unit, pitch, pcm, plan.clock.sample_rate_hz) for pitch in unit.pitches],
        })
    return rows


def render_plan(plan: RenderPlan, plan_sha256: str, output_path: str,
                backend: Literal["formant"] = "formant") -> dict:
    """Write a dry mono WAV on the unchanged clock and measure the written PCM."""
    if plan_hash(plan) != plan_sha256:
        raise ValueError("Render plan has changed or does not match the provided plan_sha256")
    if backend != "formant":
        raise ValueError(f"Unsupported Gen 2 render backend {backend!r}")
    path = Path(output_path)
    if path.suffix.lower() != ".wav" or path.exists():
        raise ValueError("Provide a new .wav output path")
    beat = plan.clock.beat
    if beat and audio_asset(beat.path) != beat:
        raise ValueError("Attached beat does not match the plan's WAV hash or metadata")

    synthesizer = FormantBackend()
    rate = plan.clock.sample_rate_hz
    if not 8000 <= rate <= 192000:
        raise ValueError("The formant backend requires a sample rate between 8000 and 192000 Hz")
    audio = synthesizer.synthesize(_FormantInput(plan), rate)
    if audio.shape != (plan.duration_samples,) or not np.all(np.isfinite(audio)):
        raise ValueError("Formant did not return one finite mono sample per planned frame")
    stream = io.BytesIO()
    sf.write(stream, audio, rate, format="WAV", subtype="PCM_16")
    write_new(path, stream.getvalue())
    with sf.SoundFile(path) as written:
        read_rate, frames, channels, subtype = written.samplerate, written.frames, written.channels, written.subtype
        pcm = written.read()
    if (read_rate, frames, channels, subtype) != (rate, plan.duration_samples, 1, "PCM_16"):
        raise ValueError("The written WAV does not match the planned clock or mono PCM16 format")
    return {
        "revision_sha256": plan.revision_sha256, "plan_sha256": plan_sha256, "mode": plan.mode, "backend": backend,
        "requested": [{"unit_id": unit.id, **unit.requested.model_dump(mode="json")} for unit in plan.units],
        "compiled": [unit.model_dump(mode="json", exclude={"requested"}) for unit in plan.units],
        "supported": synthesizer.capabilities(), "diagnostics": plan.diagnostics.model_dump(mode="json"),
        "readback": _readback(plan, pcm),
        "measurement_method": "PCM activity gate and short-window autocorrelation on written WAV samples",
        "audio": {
            "path": str(path.resolve()), "sha256": digest_file(path), "sample_rate_hz": read_rate,
            "frames": frames, "channels": channels, "subtype": subtype, "start_sample": 0,
            "beat_sha256": beat.sha256 if beat else None, "duration_sec": frames / read_rate,
            "peak_linear": float(np.max(np.abs(pcm))), "rms_linear": float(np.sqrt(np.mean(pcm ** 2))),
        },
        "listening_review": "pending",
    }
