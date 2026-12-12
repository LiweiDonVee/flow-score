"""Local edits over a pinned song. The occurrence ID survives replacement of its lyric."""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Literal

from mumble_rhyme.phonetics import RhymeEngine
from mumble_rhyme.profile import Profile
from pydantic import Field, model_validator

from ..gen2 import document as g2
from ..lyrics import WORDS, _split_phones, is_vowel
from ..score import Data, Id, Index
from .query import IndexView
from .song import dictionary, selected
from .store import State, digest


class SetPitch(Data):
    op: Literal["set_pitch"]
    note_id: Id
    midi_pitch: int = Field(ge=0, le=127, strict=True)


class Shift(Data):
    op: Literal["shift"]
    track: Literal["flow", "melody"]
    id: Id
    samples: int = Field(strict=True)


class SetPronunciation(Data):
    op: Literal["set_pronunciation"]
    word_id: Id
    reading_index: Index | None = None
    syllables: list[list[str]] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def one(self):
        if (self.reading_index is None) == (self.syllables is None):
            raise ValueError("Specify one dictionary index or explicit syllables of phones")
        if self.syllables and any(not phones or not all(p.strip() for p in phones)
                                  or sum(map(is_vowel, phones)) != 1 for phones in self.syllables):
            raise ValueError("Each supplied syllable must contain one vowel nucleus")
        return self


Edit = Annotated[g2.ReplaceText | g2.AddLyric | g2.PutFlow | g2.PutMelody | g2.PutAlignment | g2.SetClock |
                 g2.Remove | SetPitch | Shift | SetPronunciation, Field(discriminator="op")]


class Alternative(Data):
    id: Id
    edits: list[Edit] = Field(min_length=1)
    preserve: list[g2.Preserved] = Field(default_factory=list)


def _expand(doc: g2.SongRevision, edits: list[Edit]):
    """Fold pitch and timing edits for the same row without resetting other attributes."""
    view = {"flow": {v.id: v for v in doc.flow}, "melody": {v.id: v for v in doc.melody}}
    touched, explicit, kinds = {}, set(), set()
    regular, phonetic = [], {}
    for edit in edits:
        if isinstance(edit, SetPronunciation):
            if edit.word_id in phonetic:
                raise ValueError(f"Duplicate pronunciation edit for {edit.word_id}")
            phonetic[edit.word_id] = edit
            continue
        if isinstance(edit, (SetPitch, Shift)):
            key = ("melody", edit.note_id) if isinstance(edit, SetPitch) else (edit.track, edit.id)
            row = view[key[0]].get(key[1])
            if row is None:
                raise ValueError(f"Unknown {key[0]} ID {key[1]}")
            if (key, edit.op) in kinds:
                raise ValueError(f"Duplicate {edit.op} for {key[1]}")
            kinds.add((key, edit.op))
            if isinstance(edit, SetPitch):
                row = row.model_copy(update={"midi_pitch": edit.midi_pitch})
            else:
                field = "start_sample" if row.timing.kind == "samples" else "offset_samples"
                timing = row.timing.model_copy(update={field: getattr(row.timing, field) + edit.samples})
                row = row.model_copy(update={"timing": timing})
            view[key[0]][key[1]] = touched[key] = row
            continue
        target = None
        if isinstance(edit, (g2.PutFlow, g2.PutMelody, g2.PutAlignment)):
            target = (g2._PUT_TRACK[type(edit)], edit.value.id)
        elif isinstance(edit, g2.Remove):
            target = (edit.track, edit.id)
        elif isinstance(edit, g2.SetClock):
            target = ("clock", "clock")
        if target:
            if target in explicit:
                raise ValueError(f"Conflicting edits for {target[1]}")
            explicit.add(target)
        regular.append(edit)
    if explicit.intersection(touched):
        raise ValueError("Cannot combine a replacement or removal with a partial edit of the same object")
    for (track, _), row in touched.items():
        regular.append(g2.PutFlow(op="put_flow", value=row) if track == "flow"
                       else g2.PutMelody(op="put_melody", value=row))
    return regular, phonetic


def _new_readings(before, doc, regular, engine):
    """Record explicit choices in original edit coordinates, including an explicit index 0."""
    specs = {}
    replacements = defaultdict(list)
    for edit in regular:
        if isinstance(edit, g2.AddLyric):
            for index, choice in edit.value.readings.items():
                specs[edit.value.id, index] = choice
        if isinstance(edit, g2.ReplaceText):
            replacements[edit.line_id].append(edit)
    choices = {}
    old = before.metadata.get("pronunciations", {})
    for line in doc.lyrics:
        reads = {}
        shift = 0
        for edit in sorted(replacements[line.id], key=lambda op: (op.start, op.end)):
            for i, word in enumerate(WORDS.finditer(edit.text)):
                if i in edit.readings:
                    reads[edit.start + shift + word.start()] = edit.readings[i]
            shift += len(edit.text) - (edit.end - edit.start)
        for i, word in enumerate(line.words):
            if word.id in old:
                choices[word.id] = old[word.id]
            else:
                choices[word.id] = selected(word, reads.get(word.start, specs.get((line.id, i))), engine)
    return choices


def _pronounce(document, edits, choices, profile):
    # Revalidate only after all edits. Never mutate objects owned by the parent.
    data = document.model_dump(mode="json")
    words = {word["id"]: word for line in data["lyrics"] for word in line["words"]}
    for key, edit in edits.items():
        if key not in words:
            raise ValueError(f"Unknown or replaced word {key}")
        word = words[key]
        groups = edit.syllables
        if groups is None:
            engine = RhymeEngine(Profile().overlay(profile)) if profile else g2._rhyme_engine()
            readings = engine.readings(word["text"].replace("’", "'"))
            if edit.reading_index >= len(readings):
                raise ValueError(f"Unknown dictionary reading for {key}")
            groups = [s["phonemes"] for s in _split_phones(readings[edit.reading_index])]
        original = word["syllables"] or []
        if original and len(original) != len(groups):
            raise ValueError("A syllable count change requires replace_text and explicit rebinding")
        word["syllables"] = [{"id": original[i]["id"] if original else f"{key}:s{i+1}", "phonemes": phones}
                             for i, phones in enumerate(groups)]
        choices[key] = {"source": "caller_selected" if edit.reading_index is not None else "caller_phonemes",
                        "reading_index": edit.reading_index}
    return g2.SongRevision.model_validate(data)


def apply(before: State, alt: Alternative) -> State:
    parent = before.document
    regular, phonetic = _expand(parent, alt.edits)
    pin = before.document_sha
    lexical = any(isinstance(e, (g2.AddLyric, g2.ReplaceText)) for e in regular)
    engine = dictionary(before.metadata.get("rhyme_profile")) if lexical else None
    doc = g2._apply(parent, pin, regular, engine=engine, share_validated_rows=True)
    choices = (_new_readings(before, doc, regular, engine) if doc.lyrics != parent.lyrics
               else dict(before.metadata["pronunciations"]))
    if phonetic:
        doc = _pronounce(doc, phonetic, choices, before.metadata.get("rhyme_profile"))
    metadata = before.metadata | {"pronunciations": choices}
    if "pitch_curves" in metadata:
        curves = dict(metadata["pitch_curves"])
        old_notes = {n.id: n for n in parent.melody}
        current = {n.id: n for n in doc.melody}
        for key, note in old_notes.items():
            if key not in current or note.midi_pitch != current[key].midi_pitch:
                curves.pop(key, None)
        metadata["pitch_curves"] = curves
    for track in alt.preserve:
        if getattr(parent, track) != getattr(doc, track):
            raise g2._EditConflict("preserve_conflict", {"track": track})
    if parent == doc and metadata == before.metadata:
        return before
    # A reading source can change even if the spelling and resulting phones stay identical.
    if doc.revision == parent.revision:
        doc = doc.model_copy(update={"revision": parent.revision + 1, "parent_sha256": pin})
    return State(doc, metadata, before.sha, _base=before)


def outside(state: State, ids: list[str]) -> str:
    """Hash every musical object outside the selected occurrences, including orphan tracks.

    Preserve the positions of the selected links as placeholders. Word offsets may shift
    when an earlier word changes length, but surrounding spelling and punctuation stay pinned.
    """
    view = IndexView(state)
    chosen = set(ids)
    if len(ids) != len(chosen) or chosen - view.links.keys():
        raise ValueError("Scope must name distinct, existing occurrence IDs on both revisions")
    links = [view.links[key] for key in ids]
    note_ids = {key for link in links for key in link.note_ids}
    slot_ids = {link.slot_id for link in links}
    syllables = {link.syllable_id for link in links}
    used_elsewhere = {link.syllable_id for link in view.links.values() if link.id not in chosen}
    words = set()
    lines = []
    for line in state.document.lyrics:
        text, rows, pos = [], [], 0
        for word in line.words:
            keys = {s.id for s in word.syllables or ()}
            if keys and keys.issubset(syllables) and not keys.intersection(used_elsewhere):
                words.add(word.id)
                text.extend([line.text[pos:word.start], None])
                pos = word.end
            else:
                rows.append(word.model_dump(mode="json", exclude={"start", "end"}))
        lines.append([line.id, [*text, line.text[pos:]], rows])
    state_rows = state.records
    return digest({"lyrics": lines, "clock": state_rows["header"]["clock"], "takes": state_rows["takes"],
                   "occurrences": [row if key not in chosen else key for key, row in
                                   state_rows["alignments"].items()],
                   "flow": [row for key, row in state_rows["flow"].items() if key not in slot_ids],
                   "melody": [row for key, row in state_rows["melody"].items() if key not in note_ids],
                   "pronunciations": {k: v for k, v in state_rows["pronunciations"].items() if k not in words},
                   "pitch_curves": {k: v for k, v in state_rows.get("pitch_curves", {}).items() if k not in note_ids},
                   "metadata": state_rows["metadata"], "analysis": state_rows.get("analysis_blobs", {})})
