"""Independent song tracks, stable lyric identities, and local alternatives."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from re import Match
from typing import Annotated, Literal

from mumble_rhyme.phonetics import RhymeEngine
from pydantic import Field, ValidationError, field_validator, model_validator

from ..lyrics import WORDS, _split_phones, is_vowel
from ..score import TRACKS, AudioAsset, Data, Id, Index, Sha256, Track, Unit


class Timeline(Data):
    sample_rate_hz: int = Field(default=48000, gt=0)
    duration_samples: int | None = Field(default=None, gt=0)
    bpm: float | None = Field(default=None, gt=0, description="Quarter notes per minute.")
    downbeat_sample: int | None = Field(default=None, description="Timeline position of beat zero.")
    meter_numerator: int = Field(default=4, gt=0)
    meter_denominator: Literal[1, 2, 4, 8, 16, 32] = 4
    beat: AudioAsset | None = None

    @model_validator(mode="after")
    def validate_beat(self) -> Timeline:
        if self.beat is not None:
            if self.beat.sample_rate_hz != self.sample_rate_hz:
                raise ValueError("The beat sample rate must match the timeline sample rate")
            if self.duration_samples not in (None, self.beat.frames):
                raise ValueError("duration_samples must match the attached beat's frame count")
        return self

    @property
    def end_samples(self) -> int | None:
        return self.beat.frames if self.beat is not None else self.duration_samples


class SampleSpan(Data):
    kind: Literal["samples"] = "samples"
    start_sample: int
    length_samples: int = Field(gt=0)


@lru_cache(maxsize=4096)
def _fraction(value: str) -> Fraction:
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as error:
        raise ValueError("Use an exact quarter-beat number, such as '3/2'") from error


class BeatSpan(Data):
    kind: Literal["beats"] = "beats"
    start_beat: str = Field(description="Rational quarter beats relative to the reference downbeat.")
    length_beats: str = Field(description="Positive rational quarter-beat length.")
    offset_samples: int = 0

    @field_validator("start_beat", "length_beats")
    @classmethod
    def normalize_beats(cls, value: str) -> str:
        return str(_fraction(value))

    @field_validator("length_beats")
    @classmethod
    def positive_length(cls, value: str) -> str:
        if Fraction(value) <= 0:
            raise ValueError("A beat span needs a positive length")
        return value


Span = Annotated[SampleSpan | BeatSpan, Field(discriminator="kind")]


def resolve_span(span: Span, clock: Timeline) -> tuple[int, int]:
    """Round both endpoints onto the timeline, then apply the performance offset."""
    if isinstance(span, SampleSpan):
        return span.start_sample, span.start_sample + span.length_samples
    if clock.bpm is None or clock.downbeat_sample is None:
        raise ValueError("Resolving a beat span requires both bpm and downbeat_sample")
    samples_per_beat = clock.sample_rate_hz * 60 / Fraction(str(clock.bpm))
    beat_start = Fraction(span.start_beat)
    beat_end = beat_start + Fraction(span.length_beats)
    shift = clock.downbeat_sample + span.offset_samples
    start = shift + round(beat_start * samples_per_beat)
    end = shift + round(beat_end * samples_per_beat)
    if end <= start:
        raise ValueError("Beat span rounds to less than one timeline sample")
    return start, end


class Syllable(Data):
    id: Id
    phonemes: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)


class LyricWord(Data):
    id: Id
    start: Index
    end: Index
    text: str = Field(min_length=1)
    syllables: list[Syllable] | None = Field(min_length=1)


class LyricLine(Data):
    id: Id
    text: str
    words: list[LyricWord]

    @model_validator(mode="after")
    def word_spans(self) -> LyricLine:
        expected = [(token.start(), token.end(), token.group()) for token in WORDS.finditer(self.text)]
        actual = [(word.start, word.end, word.text) for word in self.words]
        if actual != expected:
            raise ValueError(f"Lyric line {self.id} must store the exact ordered word spans in its text")
        return self


class LyricInput(Data):
    id: Id
    text: str
    readings: dict[Index, Index] = Field(default_factory=dict, description="Pronunciation by zero-based word index.")


class SourceAnchor(Data):
    take_id: Id
    event_id: Id
    anchor: Literal["estimated_acoustic_peak"] = "estimated_acoustic_peak"


class TakeRef(Data):
    id: Id
    audio: AudioAsset
    zero_sample: int
    analysis_sha256: Sha256


class FlowTarget(Data):
    id: Id
    timing: Span
    accent: Literal["strong", "weak"] | None = None
    gain: Unit | None = None
    vowel_fraction: float | None = Field(default=None, gt=0, le=1)
    tags: list[str] = Field(default_factory=list)
    source: SourceAnchor | None = None


class MelodyNote(Data):
    id: Id
    timing: Span
    midi_pitch: int = Field(ge=0, le=127)


class Alignment(Data):
    id: Id
    slot_id: Id | None = None
    syllable_id: Id | None = None
    note_ids: list[Id] = Field(default_factory=list)

    @model_validator(mode="after")
    def related_parts(self) -> Alignment:
        if sum((self.slot_id is not None, self.syllable_id is not None, bool(self.note_ids))) < 2:
            raise ValueError("An alignment needs references to at least two tracks")
        if len(set(self.note_ids)) != len(self.note_ids):
            raise ValueError("An alignment must list each note only once")
        return self


def _unique_ids(rows: list[Data], label: str) -> set[str]:
    ids = {row.id for row in rows}
    if len(ids) != len(rows):
        raise ValueError(f"Duplicate IDs in {label}")
    return ids


def _words(lines: list[LyricLine]) -> list[LyricWord]:
    return [word for line in lines for word in line.words]


def _syllables(words: list[LyricWord]) -> list[Syllable]:
    return [syllable for word in words for syllable in word.syllables or []]


class SongRevision(Data):
    schema_version: Literal["2.0"] = "2.0"
    id: Id
    revision: Index = 0
    parent_sha256: Sha256 | None = None
    clock: Timeline = Field(default_factory=Timeline)
    lyrics: list[LyricLine] = Field(default_factory=list)
    flow: list[FlowTarget] = Field(default_factory=list)
    melody: list[MelodyNote] = Field(default_factory=list)
    alignments: list[Alignment] = Field(default_factory=list)
    takes: list[TakeRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self) -> SongRevision:
        if (self.revision == 0) != (self.parent_sha256 is None):
            raise ValueError("Revision 0 has no parent and subsequent revisions require parent_sha256")
        ids = {track: _unique_ids(getattr(self, track), track) for track in TRACKS}
        take_ids = _unique_ids(self.takes, "takes")
        words = _words(self.lyrics)
        _unique_ids(words, "lyric words")
        syllable_ids = _unique_ids(_syllables(words), "lyric syllables")
        for slot in self.flow:
            if slot.source is not None and slot.source.take_id not in take_ids:
                raise ValueError(f"Flow target {slot.id} references unknown take {slot.source.take_id}")
        used_slots, used_notes = set(), set()
        for link in self.alignments:
            if link.syllable_id is not None and link.syllable_id not in syllable_ids:
                raise ValueError(f"Alignment {link.id} references unknown syllable {link.syllable_id}")
            if link.slot_id is not None:
                if link.slot_id not in ids["flow"] or link.slot_id in used_slots:
                    raise ValueError(f"Alignment {link.id} references an unknown or already aligned slot {link.slot_id}")
                used_slots.add(link.slot_id)
            for note in link.note_ids:
                if note not in ids["melody"] or note in used_notes:
                    raise ValueError(f"Alignment {link.id} references an unknown or already aligned note {note}")
                used_notes.add(note)
        return self


def _hash(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def document_hash(document: SongRevision | dict) -> str:
    if not isinstance(document, SongRevision):
        document = SongRevision.model_validate(document)
    return _hash(document.model_dump(mode="json"))


@lru_cache(maxsize=1)
def _rhyme_engine() -> RhymeEngine:
    return RhymeEngine()


def _make_word(line_id: str, token: Match[str], reading: int | None,
               word_index: int, parent_hash: str | None, engine: RhymeEngine | None = None) -> LyricWord:
    text = token.group()
    alternatives = (engine or _rhyme_engine()).readings(text.replace("’", "'"))
    phones = None
    if reading is not None:
        if reading >= len(alternatives):
            raise ValueError(f"Invalid pronunciation {reading} for {line_id} word {word_index} ({text})")
        phones = alternatives[reading]
    elif len({sum(is_vowel(phone) for phone in path) for path in alternatives}) == 1:
        phones = alternatives[0]
    start, end = token.span()
    if parent_hash is None:
        word_id = f"{line_id}:w{word_index + 1}"
    else:
        identity = _hash([parent_hash, line_id, start, end, text, phones])[:24]
        word_id = f"{line_id}:w{identity}"
    syllables = None
    if phones:
        syllables = [Syllable(id=f"{word_id}:s{idx + 1}", phonemes=row["phonemes"])
                     for idx, row in enumerate(_split_phones(phones))] or None
    return LyricWord(id=word_id, start=start, end=end, text=text, syllables=syllables)


def _new_line(source: LyricInput, parent_hash: str | None = None, engine: RhymeEngine | None = None) -> LyricLine:
    tokens = list(WORDS.finditer(source.text))
    missing = source.readings.keys() - set(range(len(tokens)))
    if missing:
        raise ValueError(f"Line {source.id} has pronunciation choices for missing word indices {sorted(missing)}")
    words = [_make_word(source.id, token, source.readings.get(idx), idx, parent_hash, engine)
             for idx, token in enumerate(tokens)]
    return LyricLine(id=source.id, text=source.text, words=words)


def make_document(
    id: Id, clock: Timeline | None = None, lyrics: list[LyricInput] | None = None,
    flow: list[FlowTarget] | None = None, melody: list[MelodyNote] | None = None,
    alignments: list[Alignment] | None = None, takes: list[TakeRef] | None = None,
    *, engine: RhymeEngine | None = None,
) -> dict:
    document = SongRevision(id=id, clock=clock or Timeline(), lyrics=[_new_line(line, engine=engine) for line in lyrics or []],
                            flow=flow or [], melody=melody or [], alignments=alignments or [], takes=takes or [])
    return {"document": document, "document_sha256": document_hash(document)}


class Rebind(Data):
    alignment_id: Id
    word_index: Index = Field(description="Zero-based word index inside the replacement text.")
    syllable_index: Index = Field(description="Zero-based syllable index inside the selected word.")


class ReplaceText(Data):
    op: Literal["replace_text"]
    line_id: Id
    start: Index = Field(description="Inclusive character position in the parent line.")
    end: Index = Field(description="Exclusive character position in the parent line.")
    text: str
    readings: dict[Index, Index] = Field(default_factory=dict)
    rebind: list[Rebind] = Field(default_factory=list)


class AddLyric(Data):
    op: Literal["add_lyric"]
    value: LyricInput


class PutFlow(Data):
    op: Literal["put_flow"]
    value: FlowTarget


class PutMelody(Data):
    op: Literal["put_melody"]
    value: MelodyNote


class PutAlignment(Data):
    op: Literal["put_alignment"]
    value: Alignment


class SetClock(Data):
    op: Literal["set_clock"]
    value: Timeline


class Remove(Data):
    op: Literal["remove"]
    track: Track
    id: Id


Edit = Annotated[ReplaceText | AddLyric | PutFlow | PutMelody | PutAlignment | SetClock | Remove,
                 Field(discriminator="op")]
Preserved = Track | Literal["clock"]


class Alternative(Data):
    id: Id
    edits: list[Edit] = Field(default_factory=list)
    preserve: list[Preserved] = Field(default_factory=list,
                                     description="Tracks or clock that must stay exactly equal to the parent.")


def _edit_line(line: LyricLine, edits: list[ReplaceText], parent_hash: str,
               engine: RhymeEngine | None = None) -> tuple[LyricLine, list[tuple[Rebind, str]]]:
    pieces, unchanged_ranges = [], []
    reading_spans, rebind_spans = {}, []
    position, shift = 0, 0
    previous = None
    for edit in sorted(edits, key=lambda item: (item.start, item.end)):
        if not 0 <= edit.start <= edit.end <= len(line.text):
            raise ValueError(f"Replace range for {line.id} must be within the parent line")
        if previous is not None and edit.start < previous.end:
            raise ValueError(f"Replace ranges for {line.id} overlap in the parent line")
        previous = edit
        if line.text[edit.start:edit.end] == edit.text and not (edit.readings or edit.rebind):
            continue
        unchanged_ranges.append((position, edit.start, shift))
        pieces.extend((line.text[position:edit.start], edit.text))
        start = edit.start + shift
        token_spans = [(start + token.start(), start + token.end()) for token in WORDS.finditer(edit.text)]
        requested = edit.readings.keys() | {link.word_index for link in edit.rebind}
        missing = requested - set(range(len(token_spans)))
        if missing:
            raise ValueError(f"Replacement for {line.id} refers to missing word indices {sorted(missing)}")
        reading_spans.update({token_spans[idx]: reading for idx, reading in edit.readings.items()})
        rebind_spans.extend((link, token_spans[link.word_index]) for link in edit.rebind)
        position = edit.end
        shift += len(edit.text) - (edit.end - edit.start)
    pieces.append(line.text[position:])
    unchanged_ranges.append((position, len(line.text), shift))

    # Only words contained in unchanged slices can keep their IDs. Tokens
    # joined by an edit must also pass the exact span check in the new text.
    stable = {}
    old_index = 0
    for left, right, shift in unchanged_ranges:
        while old_index < len(line.words) and line.words[old_index].end <= right:
            word = line.words[old_index]
            if word.start >= left:
                stable[word.start + shift, word.end + shift] = word
            old_index += 1

    text = "".join(pieces)
    tokens = list(WORDS.finditer(text))
    if (reading_spans.keys() | {span for _, span in rebind_spans}) - {token.span() for token in tokens}:
        raise ValueError(f"A pronunciation or rebind in {line.id} targets a word joined across a replacement boundary")
    words = {}
    for index, token in enumerate(tokens):
        span = token.span()
        previous_word = stable.get(span)
        if previous_word is not None and previous_word.text == token.group():
            word = previous_word.model_copy(update={"start": span[0], "end": span[1]})
        else:
            word = _make_word(line.id, token, reading_spans.get(span), index, parent_hash, engine)
        words[span] = word

    rebinds = []
    for link, span in rebind_spans:
        word = words[span]
        if word.syllables is None or link.syllable_index >= len(word.syllables):
            raise ValueError(f"Alignment {link.alignment_id} needs a resolved replacement syllable in {word.text!r}")
        rebinds.append((link, word.syllables[link.syllable_index].id))
    return LyricLine(id=line.id, text=text, words=list(words.values())), rebinds


class _EditConflict(ValueError):
    def __init__(self, code: str, details: dict):
        super().__init__(code)
        self.code = code
        self.details = details


_PUT_TRACK: dict[type, Track] = {PutFlow: "flow", PutMelody: "melody", PutAlignment: "alignments"}


def _apply(document: SongRevision, base_hash: str, edits: list[Edit], *,
           engine: RhymeEngine | None = None, share_validated_rows: bool = False) -> SongRevision:
    tracks = {track: {row.id: row for row in getattr(document, track)} for track in TRACKS}
    clock = document.clock
    original_lines = tracks["lyrics"].copy()
    original_links = tracks["alignments"].copy()
    text_edits = defaultdict(list)
    explicit_links = set()
    for edit in edits:
        if isinstance(edit, ReplaceText):
            text_edits[edit.line_id].append(edit)
        elif isinstance(edit, Remove):
            if edit.id not in tracks[edit.track]:
                raise ValueError(f"Unknown {edit.track} ID {edit.id}")
            del tracks[edit.track][edit.id]
            if edit.track == "alignments":
                explicit_links.add(edit.id)
        elif isinstance(edit, AddLyric):
            if edit.value.id in original_lines or edit.value.id in tracks["lyrics"]:
                raise ValueError(f"Lyric line {edit.value.id} already exists")
            tracks["lyrics"][edit.value.id] = _new_line(edit.value, base_hash, engine)
        elif isinstance(edit, SetClock):
            if edit.value.sample_rate_hz != document.clock.sample_rate_hz:
                raise ValueError(f"set_clock must keep the project sample rate at {document.clock.sample_rate_hz} Hz")
            clock = edit.value
        else:
            track = _PUT_TRACK[type(edit)]
            tracks[track][edit.value.id] = edit.value
            if track == "alignments":
                explicit_links.add(edit.value.id)

    rebinds = []
    for line_id, changes in text_edits.items():
        if line_id not in original_lines or line_id not in tracks["lyrics"]:
            raise ValueError(f"No retained parent lyric line {line_id} to edit")
        tracks["lyrics"][line_id], replacements = _edit_line(original_lines[line_id], changes, base_hash, engine)
        rebinds.extend(replacements)

    new_syllables = {syllable.id for syllable in _syllables(_words(list(tracks["lyrics"].values())))}
    for rebind, new_id in rebinds:
        previous_link = original_links.get(rebind.alignment_id)
        if previous_link is None or previous_link.syllable_id is None or previous_link.syllable_id in new_syllables:
            raise ValueError(f"Rebind {rebind.alignment_id} requires a removed parent syllable")
        if rebind.alignment_id in explicit_links:
            raise ValueError(f"Multiple edits for alignment {rebind.alignment_id}")
        tracks["alignments"][rebind.alignment_id] = previous_link.model_copy(update={"syllable_id": new_id})
        explicit_links.add(rebind.alignment_id)

    broken = [{"alignment_id": link.id, "syllable_id": link.syllable_id}
              for link in tracks["alignments"].values()
              if link.syllable_id is not None and link.syllable_id not in new_syllables]
    if broken:
        raise _EditConflict("unresolved_lyric_anchors", {"affected": broken})

    if share_validated_rows:
        # Gen 3 treats validated rows as immutable. Re-run whole-song reference
        # checks while retaining the existing word, timing and note instances.
        updates = {track: list(items.values()) for track, items in tracks.items()}
        updates["clock"] = clock
        if all(getattr(document, field) == value for field, value in updates.items()):
            return document
        return SongRevision.model_validate({
            "id": document.id, "revision": document.revision + 1, "parent_sha256": base_hash,
            "takes": document.takes, **updates,
        })
    parent = document.model_dump(mode="json")
    updated = {track: [row.model_dump(mode="json") for row in items.values()] for track, items in tracks.items()}
    updated["clock"] = clock.model_dump(mode="json")
    if any(parent[field] != value for field, value in updated.items()):
        updated.update(revision=document.revision + 1, parent_sha256=base_hash)
    return SongRevision.model_validate(parent | updated)


def _row_diff(before: list[Data], after: list[Data], exclude: set[str] | None = None) -> dict:
    a = {row.id: row.model_dump(mode="json", exclude=exclude) for row in before}
    b = {row.id: row.model_dump(mode="json", exclude=exclude) for row in after}
    changed = []
    for key in a.keys() & b.keys():
        fields = [field for field in a[key] if a[key][field] != b[key][field]]
        if fields:
            changed.append({"id": key, "fields": fields,
                            "before": {field: a[key][field] for field in fields},
                            "after": {field: b[key][field] for field in fields}})
    return {"added_ids": [key for key in b if key not in a],
            "removed_ids": [key for key in a if key not in b],
            "changed": sorted(changed, key=lambda item: item["id"]),
            "order_before": list(a), "order_after": list(b)}


def _diff(before: SongRevision, after: SongRevision) -> dict:
    result = {}
    for track in TRACKS:
        a, b = getattr(before, track), getattr(after, track)
        if a != b:
            result[track] = _row_diff(a, b, {"words"} if track == "lyrics" else None)
    if "lyrics" in result:
        a, b = _words(before.lyrics), _words(after.lyrics)
        result["lyrics"]["words"] = _row_diff(a, b, {"syllables"})
        result["lyrics"]["syllables"] = _row_diff(_syllables(a), _syllables(b))
    if before.clock != after.clock:
        a, b = before.clock.model_dump(mode="json"), after.clock.model_dump(mode="json")
        fields = [field for field in a if a[field] != b[field]]
        result["clock"] = {"fields": fields, "before": {field: a[field] for field in fields},
                           "after": {field: b[field] for field in fields}}
    return result


def revise_document(document: SongRevision, base_sha256: Sha256, alternatives: list[Alternative]) -> dict:
    """Evaluate each alternative against one baseline and return new eligible revisions."""
    document = SongRevision.model_validate(document)
    if document_hash(document) != base_sha256:
        raise ValueError("base_sha256 does not match the supplied document")
    if not alternatives or len({alt.id for alt in alternatives}) != len(alternatives):
        raise ValueError("Provide one or more alternatives with unique IDs")
    candidates = []
    for alternative in alternatives:
        try:
            candidate = _apply(document, base_sha256, alternative.edits)
            diff = _diff(document, candidate)
            changed = [track for track in dict.fromkeys(alternative.preserve) if track in diff]
            if changed:
                raise _EditConflict("preserve_conflict", {"changed_tracks": changed})
        except _EditConflict as error:
            row = {"status": "rejected", "code": error.code, "details": error.details}
        except ValidationError as error:
            row = {"status": "rejected", "code": "invalid_edits", "details": {"issues": [
                {"location": list(issue["loc"]), "message": issue["msg"]}
                for issue in error.errors(include_url=False, include_context=False, include_input=False)
            ]}}
        except ValueError as error:
            row = {"status": "rejected", "code": "invalid_edits", "details": {"message": str(error)}}
        else:
            row = {"status": "eligible", "document": candidate,
                   "document_sha256": document_hash(candidate), "diff": diff}
        candidates.append({"id": alternative.id} | row)
    return {"base_sha256": base_sha256, "candidates": candidates}
