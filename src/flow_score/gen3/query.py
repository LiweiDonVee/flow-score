"""Bounded song views and comparisons keyed by musical identity."""

from __future__ import annotations

from pydantic import Field

from ..gen2.document import resolve_span
from ..score import Id, Index
from .song import ProjectRequest, Pinned, evidence, summary
from .store import State, digest, project


class Page(ProjectRequest):
    offset: Index = 0
    limit: int = Field(default=16, ge=1, le=512)


class InspectRequest(Pinned, Page):
    occurrence_ids: list[Id] | None = Field(default=None, min_length=1)
    line_ids: list[Id] | None = Field(default=None, min_length=1)
    word_ids: list[Id] | None = Field(default=None, min_length=1)
    note_ids: list[Id] | None = Field(default=None, min_length=1)
    slot_ids: list[Id] | None = Field(default=None, min_length=1)
    include_tracks: bool = False


def history(project_path: str, offset: int, limit: int) -> dict:
    with project(project_path) as db:
        return db.history(offset, limit)


def assets(project_path: str, revision_sha256: str) -> dict:
    with project(project_path) as db:
        doc = db.read(revision_sha256).document
    return {"beat_path": doc.clock.beat.path if doc.clock.beat else None,
            "take_paths": [t.audio.path for t in doc.takes]}


def _timed(item, clock) -> dict:
    row = item.model_dump(mode="json")
    try:
        start, end = resolve_span(item.timing, clock)
        row.update(start_sample=start, end_sample=end)
    except ValueError as error:
        row.update(timing_issue=str(error))
    return row


class IndexView:
    def __init__(self, state: State):
        doc = state.document
        self.slots = {slot.id: slot for slot in doc.flow}
        self.notes = {note.id: note for note in doc.melody}
        self.words = {w.id: (line.id, w) for line in doc.lyrics for w in line.words}
        self.syllables = {sy.id: (line, word, sy) for line, word in self.words.values()
                          for sy in word.syllables or ()}
        self.links = {link.id: link for link in doc.alignments}
        self.doc = doc
        self.meta = state.metadata

    def occurrence(self, link) -> dict:
        row = link.model_dump(mode="json")
        slot = self.slots.get(link.slot_id)
        row["flow"] = _timed(slot, self.doc.clock) if slot else None
        row["notes"] = [_timed(self.notes[n], self.doc.clock) for n in link.note_ids]
        if link.syllable_id in self.syllables:
            line, word, syllable = self.syllables[link.syllable_id]
            row.update(line_id=line, word_id=word.id, text=word.text, phonemes=syllable.phonemes,
                       pronunciation=self.meta.get("pronunciations", {}).get(word.id))
        return row

    def filter(self, *, occurrence_ids=None, line_ids=None, word_ids=None, note_ids=None, slot_ids=None):
        for requested, pool in ((occurrence_ids, self.links), (word_ids, self.words), (note_ids, self.notes),
                                (slot_ids, self.slots), (line_ids, {line.id for line in self.doc.lyrics})):
            unknown = set(requested or ()) - set(pool)
            if unknown:
                raise ValueError(f"Unknown selection IDs: {sorted(unknown)}")
        for link in self.links.values():
            entry = self.syllables.get(link.syllable_id)
            if (occurrence_ids and link.id not in occurrence_ids
                    or line_ids and (not entry or entry[0] not in line_ids)
                    or word_ids and (not entry or entry[1].id not in word_ids)
                    or note_ids and not set(link.note_ids).intersection(note_ids)
                    or slot_ids and link.slot_id not in slot_ids):
                continue
            yield link


def inspect(project_path: str, revision_sha256: str, offset: int, limit: int, include_tracks: bool,
            **filters) -> dict:
    with project(project_path) as db:
        state = db.read(revision_sha256)
    doc = state.document
    index = IndexView(state)
    stop = offset + limit
    rows = list(index.filter(**filters))
    occurrences = [index.occurrence(row) for row in rows[offset:stop]]
    response = summary(state) | {
        "clock": doc.clock, "occurrences": occurrences, "selected_count": len(rows),
        "next_offset": stop if stop < len(rows) else None, "evidence": evidence(state),
        "issues": state.metadata.get("import_issues", []),
    }
    if include_tracks or not rows:
        selected = any(filters.values())
        line_ids = set(filters.get("line_ids") or ())
        word_ids = set(filters.get("word_ids") or ())
        note_ids = set(filters.get("note_ids") or ())
        slot_ids = set(filters.get("slot_ids") or ())
        if selected:
            # Resolve the selection once, then page each independent track. A melody
            # can span many notes per occurrence or have no lyric binding at all.
            for row in rows:
                if row.syllable_id in index.syllables:
                    line_ids.add(index.syllables[row.syllable_id][0])
                note_ids.update(row.note_ids)
                slot_ids.add(row.slot_id)
            line_ids.update(index.words[key][0] for key in word_ids)
        lines = [line for line in doc.lyrics if not selected or line.id in line_ids]
        notes = [note for note in doc.melody if not selected or note.id in note_ids]
        flow = [slot for slot in doc.flow if not selected or slot.id in slot_ids]
        page = slice(offset, stop)
        response["track_counts"] = {"lyrics": len(lines), "flow": len(flow), "melody": len(notes),
                                    "takes": len(doc.takes)}
        if max(response["track_counts"].values()) > stop:
            response["next_offset"] = stop
        response["tracks"] = {
            "lyrics": lines[page], "flow": flow[page], "melody": notes[page],
            "pronunciations": {word.id: state.metadata.get("pronunciations", {}).get(word.id)
                               for line in lines[page] for word in line.words},
            "pitch_curves": {n.id: state.metadata["pitch_curves"][n.id] for n in notes[page]
                             if n.id in state.metadata.get("pitch_curves", {})},
            "takes": doc.takes[offset:stop],
        }
    return response


def _word_changes(left: list, right: list) -> list[dict]:
    """Show spelling and selected phones, ignoring offsets shifted by an earlier word."""
    def index(words):
        return {word["id"]: {k: word[k] for k in ("text", "syllables")} for word in words}

    a, b = index(left), index(right)
    return [{"id": key, "before": a.get(key), "after": b.get(key)}
            for key in dict.fromkeys([*a, *b]) if a.get(key) != b.get(key)]


def difference(before: State, after: State) -> dict:
    """Return only changed IDs; bind the untouched rows independently of revision metadata."""
    a, b = before.records, after.records
    changes = {}
    same = {}
    for name in ("lyrics", "flow", "melody", "alignments", "takes", "pronunciations", "pitch_curves",
                 "analysis_blobs", "metadata"):
        left, right = a.get(name, {}), b.get(name, {})
        changed = [key for key in left if key in right and left[key] != right[key]]
        added = [key for key in right if key not in left]
        removed = [key for key in left if key not in right]
        shared_order = [key for key in left if key in right]
        reordered = (name in a["order"] and shared_order != [key for key in right if key in left])
        if added or removed or changed or reordered:
            block = {"added_ids": added, "removed_ids": removed, "changed_ids": changed,
                     "reordered": reordered}
            if name in ("flow", "melody", "alignments", "lyrics", "pronunciations"):
                entries = []
                for key in changed:
                    fields = [k for k in left[key] if k != "words" and left[key][k] != right[key].get(k)]
                    entries.append({"id": key, "before": {k: left[key][k] for k in fields},
                                    "after": {k: right[key].get(k) for k in fields}})
                    if name == "lyrics":
                        entries[-1]["word_changes"] = _word_changes(left[key]["words"], right[key]["words"])
                block["changes"] = entries
            changes[name] = block
        same[name] = [[key, left[key]] for key in shared_order if left[key] == right[key]]
    if a["header"]["clock"] != b["header"]["clock"]:
        changes["clock"] = {"before": a["header"]["clock"], "after": b["header"]["clock"]}
    else:
        same["clock"] = a["header"]["clock"]
    return {"tracks": changes, "unchanged_sha256": digest(same),
            "unchanged_counts": {key: len(rows) for key, rows in same.items() if key != "clock"}}
