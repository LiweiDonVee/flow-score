"""Portable revision snapshots and an append-only SQLite store.

A project has no implicit moving head. Any known revision can be the parent of
any number of alternatives. Only changed records are stored between checkpoints.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from typing import Iterator

from ..gen2.document import SongRevision
from ..score import TRACKS


def encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def digest(value: object) -> str:
    return sha256(encode(value)).hexdigest()


@dataclass(frozen=True)
class State:
    """One in-memory snapshot. Branches replace rows and never mutate the parent.

    JSON rows are shared by identity within one request. Each new request
    reconstructs the document and checks the full digest from disk again.
    """
    document: SongRevision
    metadata: dict
    parent: str | None = None
    _base: State | None = field(default=None, repr=False, compare=False)

    @cached_property
    def _serialized(self) -> dict:
        if self._base is None:
            return self.document.model_dump(mode="json")
        data = self.document.model_dump(mode="json", exclude={*TRACKS, "takes"})
        for track in (*TRACKS, "takes"):
            original = getattr(self._base.document, track)
            encoded = self._base._serialized[track]
            current = getattr(self.document, track)
            if len(original) == len(current) and all(a is b for a, b in zip(original, current)):
                data[track] = encoded
            else:
                reused = {id(row): raw for row, raw in zip(original, encoded)}
                data[track] = [reused[id(row)] if id(row) in reused else row.model_dump(mode="json")
                               for row in current]
        return data

    @cached_property
    def document_sha(self) -> str:
        return digest(self._serialized)

    @property
    def sha(self) -> str:
        return digest(["flow-score/3.0", self.parent, self.document_sha, self.metadata])

    def portable(self) -> dict:
        song = dict(self._serialized)
        del song["schema_version"]
        song["occurrences"] = song.pop("alignments")
        return {"schema_version": "3.0", "kind": "flow-score-song", "revision_sha256": self.sha,
                "parent_revision_sha256": self.parent, "song": song, "metadata": self.metadata}

    @cached_property
    def records(self) -> dict[str, dict]:
        data = dict(self._serialized)
        result = {}
        order = {}
        for track in (*TRACKS, "takes"):
            objects = data.pop(track)
            if self._base is not None and objects is self._base._serialized[track]:
                result[track] = self._base.records[track]
                order[track] = self._base.records["order"][track]
            else:
                result[track] = {item["id"]: item for item in objects}
                order[track] = list(result[track])
        attrs = dict(self.metadata)
        for field in ("pronunciations", "pitch_curves", "analysis_blobs"):
            if field in attrs:
                result[field] = attrs.pop(field)
        result.update(header=data, order=order, metadata=attrs)
        return result

    @classmethod
    def from_records(cls, records: dict, parent: str | None) -> State:
        data = dict(records["header"])
        for track in (*TRACKS, "takes"):
            data[track] = [records[track][key] for key in records["order"][track]]
        meta = dict(records["metadata"])
        for field in ("pronunciations", "pitch_curves", "analysis_blobs"):
            if field in records:
                meta[field] = records[field]
        return cls(SongRevision.model_validate(data), meta, parent)


def delta(old: dict, new: dict) -> dict:
    """Preserve JSON null separately from object deletion."""
    change = {}
    for bucket, after in new.items():
        before = old.get(bucket, {})
        # A digest distinguishes JSON numbers (e.g. -0.0 and 0.0) that Python
        # considers equal. Encode with the same canonicalizer used by the pin.
        if before is after:
            continue
        put = {k: v for k, v in after.items()
               if k not in before or (v is not before[k] and encode(v) != encode(before[k]))}
        removed = sorted(before.keys() - after.keys())
        if put or removed or bucket not in old:
            change[bucket] = [put, removed]
    return change


def restore(records: dict, patch: dict) -> None:
    for bucket, (put, removed) in patch.items():
        items = records.setdefault(bucket, {})
        items.update(put)
        for key in removed:
            del items[key]


# The file identifier and exact schema prevent appending to an unrelated SQLite file.
_APP_ID = 0x46534333
_TABLE = """CREATE TABLE revisions (
    sha TEXT PRIMARY KEY NOT NULL,
    parent TEXT,
    depth INTEGER NOT NULL,
    checkpoint INTEGER NOT NULL,
    label TEXT NOT NULL,
    payload BLOB NOT NULL
)"""
_CHECKPOINT = 32


def project_file(value: str) -> Path:
    path = Path(value).absolute()
    if not path.name.lower().endswith(".flow.sqlite"):
        raise ValueError("Use a project filename ending in .flow.sqlite")
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("Use a regular, independent project file")
    for suffix in ("-journal", "-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        if side.is_symlink() or (side.exists() and (not side.is_file() or side.stat().st_nlink != 1)):
            raise ValueError("Unexpected SQLite side file")
    return path


def allowed_input(value: str) -> Path:
    """Under DSH the host grants each resolved input separately, including embedded audio."""
    paths = os.environ.get("FLOW_SCORE_ALLOWED_INPUTS")
    path = Path(value)
    if paths is not None:
        if not path.is_absolute() or path not in {Path(p) for p in json.loads(paths)}:
            raise ValueError("Input is outside the host's granted project files")
        if path.resolve(strict=True) != path:
            raise ValueError("A granted input path has changed")
    return path.resolve(strict=True)


class Store:
    def __init__(self, connection: sqlite3.Connection):
        self.db = connection

    def read(self, sha: str) -> State:
        key, stack = sha, []
        for _ in range(_CHECKPOINT):
            row = self.db.execute("SELECT parent, checkpoint, payload FROM revisions WHERE sha=?", (key,)).fetchone()
            if row is None:
                raise ValueError(f"Revision {key} not found in this project")
            parent, checkpoint, payload = row
            if not stack:
                direct_parent = parent
            stack.append(payload)
            if checkpoint:
                break
            key = parent
        else:
            raise ValueError("Invalid project history")
        records = {}
        try:
            for payload in reversed(stack):
                restore(records, json.loads(payload))
            result = State.from_records(records, direct_parent)
        except (KeyError, TypeError, IndexError, AttributeError, ValueError, RecursionError) as error:
            raise ValueError("Invalid stored project revision") from error
        if result.sha != sha:
            raise ValueError("Stored project revision does not match its digest")
        return result

    def save(self, state: State, label: str, base: State | None = None) -> str:
        sha = state.sha
        depth = 0
        if base is not None:
            if base.sha != state.parent:
                raise ValueError("Mismatched revision parent")
            row = self.db.execute("SELECT depth FROM revisions WHERE sha=?", (state.parent,)).fetchone()
            if row is None:
                raise ValueError("Missing project parent")
            depth = row[0] + 1
        checkpoint = depth % _CHECKPOINT == 0
        old = {} if checkpoint else base.records
        patch = encode(delta(old, state.records))
        self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?) ON CONFLICT(sha) DO NOTHING",
                        (sha, state.parent, depth, int(checkpoint), label, patch))
        return sha

    def history(self, offset: int, limit: int) -> dict:
        rows = self.db.execute(
            "SELECT sha, parent, depth, label FROM revisions ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (limit, offset))
        return {"total": self.db.execute("SELECT count(*) FROM revisions").fetchone()[0],
                "revisions": [{"revision_sha256": key, "parent_revision_sha256": parent,
                               "depth": depth, "label": label} for key, parent, depth, label in rows]}


@contextmanager
def project(path: str, *, create: bool = False, write: bool = False) -> Iterator[Store]:
    location = project_file(path)
    if create:
        location.parent.mkdir(parents=True, exist_ok=True)
        with location.open("xb"):
            pass
    db = None
    success = False
    try:
        uri = location.as_uri() + ("?mode=rw" if write or create else "?mode=ro")
        db = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if not create:
            if db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID:
                raise ValueError("Not a Flow Score Gen 3 project")
            schema = db.execute("SELECT sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
            if schema != [(_TABLE,)]:
                raise ValueError("Unsupported Flow Score database layout")
        db.execute("BEGIN IMMEDIATE" if create or write else "BEGIN")
        if create:
            db.execute(f"PRAGMA application_id={_APP_ID}")
            db.execute(_TABLE)
        yield Store(db)
        db.commit()
        success = True
    except sqlite3.Error as error:
        raise ValueError(f"Cannot access Flow Score project: {error}") from error
    finally:
        if db is not None:
            db.close()
        if create and not success:
            location.unlink(missing_ok=True)
