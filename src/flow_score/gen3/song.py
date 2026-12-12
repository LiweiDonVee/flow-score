"""Project import/export, pronunciation provenance and recording evidence."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from mumble_rhyme.phonetics import RhymeEngine
from mumble_rhyme.profile import Profile
from pydantic import Field, TypeAdapter

from ..gen2 import operations as g2
from ..gen2.document import SongRevision, document_hash
from ..gen2.document import _rhyme_engine
from ..score import Data, Id, Index, Score, Sha256, canonical_hash, write_new
from . import legacy
from .store import State, allowed_input, encode, project


class ProjectRequest(Data):
    project_path: str = Field(min_length=1, description="Path to the local .flow.sqlite project.")


class Pinned(ProjectRequest):
    revision_sha256: Sha256 = Field(description="Exact Gen 3 revision to read or branch from.")


class NewRequest(g2.NewRequest, ProjectRequest):
    rhyme_profile: dict = Field(default_factory=dict)


class ImportRequest(ProjectRequest):
    source_path: str = Field(min_length=1)
    source_sha256: Sha256 | None = None
    candidate: Index | None = None
    analysis_paths: list[str] = Field(default_factory=list)
    sample_rate_hz: int | None = Field(default=None, gt=0, description="Score 1.0 projection only.")


class ExportRequest(Pinned):
    output_path: str
    format: Literal["gen3", "gen2", "legacy"] = "gen3"


class AnalyzeRequest(Pinned):
    audio_path: str
    analysis_path: str
    take_id: Id
    recording_zero_sample: int = 0
    include_pitch: bool = False
    analysis_parameters: dict | None = None


class AdoptRequest(Pinned):
    analysis_path: str
    analysis_sha256: Sha256
    event_ids: list[Id] = Field(min_length=1)
    pitch_projection: Literal["none", "median-midi"] = "none"


def counts(doc: SongRevision) -> dict:
    words = [w for line in doc.lyrics for w in line.words]
    return {"lines": len(doc.lyrics), "words": len(words), "syllables": sum(len(w.syllables or ()) for w in words),
            "unknown_words": sum(w.syllables is None for w in words), "flow": len(doc.flow),
            "notes": len(doc.melody), "occurrences": len(doc.alignments), "takes": len(doc.takes)}


def summary(state: State) -> dict:
    return {"song_id": state.document.id, "revision_sha256": state.sha,
            "parent_revision_sha256": state.parent, "document_sha256": state.document_sha,
            "counts": counts(state.document)}


def dictionary(profile: dict | None):
    return RhymeEngine(Profile().overlay(profile)) if profile else None


def selected(word, reading: int | None, engine=None) -> dict:
    if reading is not None:
        return {"source": "caller_selected", "reading_index": reading}
    if word.syllables is None:
        return {"source": "unresolved", "reading_index": None}
    count = len((engine or _rhyme_engine()).readings(word.text.replace("’", "'")))
    return {"source": "dictionary_first" if count > 1 else "only_reading", "reading_index": 0}


def evidence(state: State, *, baseline: SongRevision | None = None) -> dict:
    """Validate event membership, not merely the existence of a take identifier."""
    doc = state.document
    attached = {key: value.encode("utf-8") for key, value in state.metadata.get("analysis_blobs", {}).items()}
    if "legacy_score" in state.metadata:
        attached = {**legacy.legacy_analyses(state.metadata), **attached}
    takes = {item.id: item for item in doc.takes}
    unknown = sorted(attached.keys() - takes.keys())
    if unknown:
        raise ValueError(f"Analysis attachment does not belong to this song: {unknown}")
    events = {}
    for key, raw in attached.items():
        ref = takes[key]
        if sha256(raw).hexdigest() != ref.analysis_sha256:
            raise ValueError(f"Analysis attachment digest mismatch for {key}")
        parsed = g2.TakeAnalysis.model_validate_json(raw.decode("utf-8-sig"))
        if (parsed.observation.id != key or parsed.observation.audio != ref.audio
                or parsed.project_rate_hz != doc.clock.sample_rate_hz
                or parsed.recording_zero_sample != ref.zero_sample):
            raise ValueError(f"Observation clock, recording or ID differs for {key}")
        events[key] = {event.id for event in parsed.observation.events}
    old_sources = {row.id: row.source for row in baseline.flow} if baseline else {}
    links = 0
    unresolved = []
    for slot in doc.flow:
        source = slot.source
        if source is None:
            continue
        if source.take_id not in events:
            if baseline and old_sources.get(slot.id) != source:
                raise ValueError(f"Cannot add an unverified source to {slot.id} without its analysis attachment")
            unresolved.append(slot.id)
        elif source.event_id not in events[source.take_id]:
            raise ValueError(f"Unknown analysis event {source.event_id} in take {source.take_id} for {slot.id}")
        else:
            links += 1
    return {"verified_event_links": links, "unverified_slot_ids": unresolved,
            "unattached_take_ids": sorted(takes.keys() - events.keys())}


def _create(project_path: str, state: State, label: str) -> dict:
    refs = evidence(state)
    result = summary(state) | {"project_path": str(Path(project_path).absolute()), "evidence": refs,
                               "issues": state.metadata.get("import_issues", [])}
    with project(project_path, create=True) as database:
        database.save(state, label)
    return result


def new(project_path: str, rhyme_profile: dict, **args) -> dict:
    if args["beat_path"] is not None:
        args["beat_path"] = str(allowed_input(args["beat_path"]))
    engine = dictionary(rhyme_profile)
    doc = g2.new_document(**args, engine=engine)["document"]
    readings = {word.id: selected(word, spec.readings.get(i), engine)
                for line, spec in zip(doc.lyrics, args["lyrics"]) for i, word in enumerate(line.words)}
    return _create(project_path, State(doc, {"pronunciations": readings, "rhyme_profile": rhyme_profile}), "new")


def _extract(source: dict, candidate: int | None) -> tuple[dict, str | None]:
    if not isinstance(source, dict) or source.get("ok") is False:
        raise ValueError("Expected a song document or successful response")
    result = source.get("result", source)
    if candidate is not None:
        rows = result.get("candidates", [])
        if candidate >= len(rows) or rows[candidate].get("status") != "eligible":
            raise ValueError("Choose an eligible candidate from the saved response")
        result = rows[candidate]
    if "candidates" in result:
        raise ValueError("Select a candidate index to import")
    for key in ("document", "score"):
        if key in result:
            return result[key], result.get(key + "_sha256")
    return result, None


def _portable(raw: dict) -> State:
    if raw.get("kind") != "flow-score-song":
        raise ValueError("Expected a portable Flow Score song")
    song = dict(raw["song"])
    song["alignments"] = song.pop("occurrences")
    meta = raw["metadata"]
    if not isinstance(meta, dict) or not isinstance(meta.get("pronunciations"), dict) or not all(
            isinstance(meta.get(k, {}), dict) for k in ("pitch_curves", "rhyme_profile", "analysis_blobs")):
        raise ValueError("Invalid song metadata")
    parent = TypeAdapter(Sha256 | None).validate_python(raw["parent_revision_sha256"])
    state = State(SongRevision.model_validate(song), meta, parent)
    words = {word.id for line in state.document.lyrics for word in line.words}
    if words != meta["pronunciations"].keys() or any(
        not isinstance(entry, dict) or not isinstance(entry.get("source"), str)
        or "reading_index" not in entry or (entry["reading_index"] is not None and
        (type(entry["reading_index"]) is not int or entry["reading_index"] < 0))
        for entry in meta["pronunciations"].values()
    ):
        raise ValueError("Invalid or missing word pronunciation provenance")
    if any(not isinstance(curve, dict) or type(curve.get("exact")) is not bool
           for curve in meta.get("pitch_curves", {}).values()):
        raise ValueError("Invalid pitch curve provenance")
    if state.sha != raw.get("revision_sha256") or raw != state.portable():
        raise ValueError("Portable song content differs from its pinned revision")
    return state


def load(project_path: str, source_path: str, source_sha256: str | None, candidate: int | None,
         analysis_paths: list[str], sample_rate_hz: int | None) -> dict:
    payload = allowed_input(source_path).read_bytes()
    actual = sha256(payload).hexdigest()
    if source_sha256 and source_sha256 != actual:
        raise ValueError("Source JSON changed")
    try:
        raw, pin = _extract(json.loads(payload.decode("utf-8-sig")), candidate)
        version = raw.get("schema_version", "1.0")
        if sample_rate_hz is not None and version != "1.0":
            raise ValueError("Only legacy Score imports accept a sample rate")
        if version == "3.0":
            state = _portable(raw)
            if analysis_paths:
                raise ValueError("Gen 3 portable songs already contain their pinned analysis attachments")
        elif version == "2.0":
            doc = SongRevision.model_validate(raw)
            if pin is not None and pin != document_hash(doc):
                raise ValueError("Document hash differs from the supplied Gen 2 receipt")
            meta = {"pronunciations": {word.id: {"source": "imported", "reading_index": None}
                                        for line in doc.lyrics for word in line.words}}
            state = State(doc, meta)
        elif version == "1.0":
            score = Score.model_validate(raw)
            if pin is not None and pin != canonical_hash(score):
                raise ValueError("Legacy score hash differs from its receipt")
            doc, meta, issues = legacy.import_legacy(score, sample_rate_hz=sample_rate_hz)
            state = State(doc, meta | {"import_issues": issues})
        else:
            raise ValueError(f"Unsupported song version {version}")
        for path in analysis_paths:
            data = allowed_input(path).read_bytes()
            key = g2.TakeAnalysis.model_validate_json(data.decode("utf-8-sig")).observation.id
            attachments = state.metadata.setdefault("analysis_blobs", {})
            if key in attachments:
                raise ValueError(f"Duplicate attachment for take {key}")
            attachments[key] = data.decode("utf-8")
        return _create(project_path, state, "import") | {"source_sha256": actual, "source_version": version}
    except (AttributeError, KeyError, IndexError, TypeError, RecursionError) as error:
        raise ValueError("Invalid song, candidate or attachment") from error


def export(project_path: str, revision_sha256: str, output_path: str, format: str) -> dict:
    target = Path(output_path)
    if target.suffix.lower() != ".json":
        raise ValueError("Export requires a new JSON filename")
    with project(project_path) as db:
        state = db.read(revision_sha256)
    issues = []
    if format == "gen3":
        content = state.portable()
    elif format == "gen2":
        content = state.document.model_dump(mode="json")
        issues = [{"code": "projection_only", "message": "Gen 2 omits Gen 3 provenance, history and sidecar data."}]
    else:
        projected = legacy.export_legacy(state.document, state.metadata)
        issues = projected["issues"]
        if projected["score"] is None:
            return {"exported": False, "revision_sha256": revision_sha256, "issues": issues}
        content = projected["score"].model_dump(mode="json")
    payload = encode(content) + b"\n"
    write_new(target, payload)
    return {"exported": True, "revision_sha256": revision_sha256, "output_path": str(target.resolve()),
            "format": format, "sha256": sha256(payload).hexdigest(), "issues": issues}


def analyze(project_path: str, revision_sha256: str, audio_path: str, **request) -> dict:
    with project(project_path) as db:
        state = db.read(revision_sha256)
    return g2.analyze_take(state.document, audio_path=str(allowed_input(audio_path)), **request) | {
        "revision_sha256": revision_sha256}


def adopt(project_path: str, revision_sha256: str, analysis_path: str, analysis_sha256: str, **request) -> dict:
    path = allowed_input(analysis_path)
    payload = path.read_bytes()
    if sha256(payload).hexdigest() != analysis_sha256:
        raise ValueError("Analysis differs from analysis_sha256")
    take = g2.TakeAnalysis.model_validate_json(payload.decode("utf-8-sig")).observation
    allowed_input(take.audio.path)
    with project(project_path) as db:
        before = db.read(revision_sha256)
    result = g2.adopt_take(before.document, before.document_sha, str(path), analysis_sha256, **request)
    blobs = {**before.metadata.get("analysis_blobs", {}), take.id: payload.decode("utf-8")}
    after = State(result["document"], before.metadata | {"analysis_blobs": blobs}, before.sha)
    refs = evidence(after, baseline=before.document)
    with project(project_path, write=True) as db:
        db.save(after, "adopt", before)
    return summary(after) | {"adopted": result["adopted"], "evidence": refs}
