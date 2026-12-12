"""Project a Score 1.0 without overwriting its evidence or inventing missing data."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from math import log2

from mumble_rhyme.phonetics import RhymeEngine
from mumble_rhyme.profile import Profile

from .. import score as v1
from ..gen2 import document as v2
from ..gen2.document import SongRevision
from ..gen2.operations import TakeAnalysis
from ..gen2.plan import _midi_hz
from ..lyrics import WORDS, _split_phones, pronounce
from ..score import Score


def _issue(code: str, message: str, **where) -> dict:
    return {"code": "legacy_" + code, "message": message, **where}


def _sidecar_hash(metadata: dict) -> str:
    return v2._hash({key: metadata[key] for key in ("pronunciations", "rhyme_profile", "pitch_curves")})


def _original(metadata: dict) -> Score:
    score = Score.model_validate(metadata["legacy_score"])
    if v1.canonical_hash(score) != metadata["legacy_score_sha256"]:
        raise ValueError("Saved Score 1.0 hash mismatch")
    return score


def legacy_analyses(metadata: dict) -> dict[str, bytes]:
    """Rebuild embedded observations as Gen 2 attachments, never reading the WAVs."""
    if "legacy_score" not in metadata:
        return {}
    return _analyses(_original(metadata), metadata["legacy_sample_rate_hz"])


def _analyses(score: Score, rate: int) -> dict[str, bytes]:
    payloads = {}
    for take in score.observations:
        # Metadata stores may sort nested maps. Normalize them before calculating
        # the hash, and keep the same bytes as Gen 2's analyze_take writer.
        data = json.dumps(take.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        analysis = TakeAnalysis(project_rate_hz=rate, recording_zero_sample=round(take.recording_zero_sec * rate),
                                observation=v1.Observation.model_validate_json(data))
        payloads[take.id] = (analysis.model_dump_json(indent=2) + "\n").encode("utf-8")
    return payloads


def _read_line(line: v1.LyricLine, engine: RhymeEngine | None, selections: dict, issues: list) -> v2.LyricLine:
    words = []
    for index, token in enumerate(WORDS.finditer(line.text)):
        word_id = f"{line.id}:w{index + 1}"
        choice = line.readings.get(index)
        syllables = None
        source = "invalid_profile"
        if engine is not None:
            # Resolve individual words: a bad or unknown neighbour must not
            # erase this word's selected dictionary pronunciation.
            single = v1.LyricLine(id=line.id, text=token.group(), readings={} if choice is None else {0: choice})
            try:
                facts = pronounce(single, engine)
            except ValueError:
                source = "invalid_reading"
            else:
                source = facts["words"][0]["selection"]
                choice = facts["words"][0]["selected_index"]
                syllables = [v2.Syllable(id=f"{word_id}:s{i + 1}", phonemes=s["phonemes"])
                             for i, s in enumerate(facts["syllables"] or [])] or None
        if syllables is None:
            issues.append(_issue("unresolved_pronunciation", "Word has no resolved syllable path.",
                                 line_id=line.id, word_id=word_id, reason=source))
        selections[word_id] = {"source": source, "reading_index": choice}
        words.append(v2.LyricWord(id=word_id, text=token.group(), start=token.start(), end=token.end(),
                                  syllables=syllables))
    for index in sorted(line.readings.keys() - set(range(len(words)))):
        issues.append(_issue("missing_word", "Reading refers to an absent word.", line_id=line.id, word_index=index))
    return v2.LyricLine(id=line.id, text=line.text, words=words)


def _anchors(lines: list[v2.LyricLine]) -> dict[tuple[str, int], str]:
    # Score 1.0 requires a complete line for absolute syllable indices.
    return {(line.id, index): syllable.id
            for line in lines if all(word.syllables for word in line.words)
            for index, syllable in enumerate(s for word in line.words for s in word.syllables)}


def _endpoints(start_sec: float, duration_sec: float, rate: int) -> tuple[Fraction, Fraction]:
    start = Fraction(str(start_sec)) * rate
    return start, start + Fraction(str(duration_sec)) * rate


def _span(row: v1.FlowSlot | v1.MelodyEvent, rate: int, issues: list) -> v2.SampleSpan | None:
    if row.duration_sec is None:
        issues.append(_issue("missing_duration", "Onset only. Supply a duration in Score 1.0.", slot_id=row.id))
        return None
    where = {"slot_id" if isinstance(row, v1.FlowSlot) else "note_id": row.id}
    start, end = _endpoints(row.start_sec, row.duration_sec, rate)
    if round(end) <= round(start):
        issues.append(_issue("subsample_span", "Both endpoints round to the same sample.", **where))
        return None
    if round(start) != start or round(end) != end:
        issues.append(_issue("sample_rounding", "Rounded start/end to project samples.", **where))
    return v2.SampleSpan(start_sample=round(start), length_samples=round(end) - round(start))


def import_legacy(score: Score, *, sample_rate_hz: int | None = None) -> tuple[SongRevision, dict, list[dict]]:
    issues = []
    clock = score.clock
    rate = sample_rate_hz if sample_rate_hz is not None else (clock.beat.sample_rate_hz if clock.beat else 48000)
    if type(rate) is not int or rate <= 0:
        raise ValueError("sample_rate_hz must be a positive integer")
    duration = round(clock.end * rate) if clock.end is not None else None
    if duration == 0:
        issues.append(_issue("subsample_clock", "Score duration rounds to zero. No editable end was inferred."))
    elif clock.end is not None and duration / rate != clock.end:
        issues.append(_issue("sample_rounding", "Rounded duration to project samples.", field="duration_sec"))
    downbeat = round(clock.downbeat_sec * rate) if clock.downbeat_sec is not None else None
    if downbeat is not None and downbeat / rate != clock.downbeat_sec:
        issues.append(_issue("sample_rounding", "Rounded downbeat to project samples.", field="downbeat_sec"))
    timeline = v2.Timeline(sample_rate_hz=rate, bpm=clock.bpm, downbeat_sample=downbeat, duration_samples=duration or None,
                           meter_numerator=clock.meter_numerator, meter_denominator=clock.meter_denominator,
                           beat=deepcopy(clock.beat))
    raw = score.model_dump(mode="json")
    metadata = {"legacy_score": raw, "legacy_score_sha256": v1.canonical_hash(score),
                "legacy_sample_rate_hz": rate, "rhyme_profile": deepcopy(raw["rhyme_profile"]),
                "pitch_curves": {}, "pronunciations": {}, "unprojected_flow_ids": []}
    try:
        engine = RhymeEngine(Profile().overlay(score.rhyme_profile))
    except (ValueError, TypeError):
        engine = None
        issues.append(_issue("invalid_profile", "Repair the saved rhyme profile before resolving pronunciations."))
    lyrics = [_read_line(line, engine, metadata["pronunciations"], issues) for line in score.lyrics]
    takes, sources = [], {}
    payloads = _analyses(score, rate)
    for take in score.observations:
        zero = round(take.recording_zero_sec * rate)
        if zero / rate != take.recording_zero_sec:
            issues.append(_issue("sample_rounding", "Rounded recording origin to project samples.", take_id=take.id))
        takes.append(v2.TakeRef(id=take.id, audio=deepcopy(take.audio), zero_sample=zero,
                                analysis_sha256=sha256(payloads[take.id]).hexdigest()))
        for event in take.events:
            sources[event.id] = v2.SourceAnchor(take_id=take.id, event_id=event.id)
    flow, melody, links = [], [], []
    for slot in score.flow:
        timing = _span(slot, rate, issues)
        if timing is None:
            metadata["unprojected_flow_ids"].append(slot.id)
            continue
        flow.append(v2.FlowTarget(id=slot.id, timing=timing, gain=slot.gain, accent=slot.accent,
                                  tags=slot.tags, vowel_fraction=slot.vowel_fraction,
                                  source=sources.get(slot.source_event_id)))
    for note in score.melody:
        timing = _span(note, rate, issues)
        nearest = round(69 + 12 * (log2(note.pitch[0].hz) - log2(440)))
        if not 0 <= nearest <= 127:
            issues.append(_issue("pitch_out_of_range", "Initial pitch outside MIDI range.", note_id=note.id))
            timing = None
        exact = timing is not None and all(point.hz == _midi_hz(nearest) for point in note.pitch)
        metadata["pitch_curves"][note.id] = note.model_dump(mode="json", exclude={"id"}) | {
            "midi_pitch": nearest if timing else None, "exact": exact}
        if timing is not None:
            if not exact:
                issues.append(_issue("pitch_approximation", "Editable MIDI uses the nearest initial pitch only. "
                                     "Use Score 1.0 for the full Hz curve.", note_id=note.id, midi_pitch=nearest))
            melody.append(v2.MelodyNote(id=note.id, timing=timing, midi_pitch=nearest))
    anchors = _anchors(lyrics)
    slots, notes = {s.id for s in flow}, {n.id for n in melody}
    uses = Counter(n for link in score.alignments for n in link.melody_ids)
    for link in score.alignments:
        slot_id = link.slot_id if link.slot_id in slots else None
        syllable = anchors.get((link.lyric.line_id, link.lyric.syllable_index)) if link.lyric else None
        retained = [n for n in link.melody_ids if n in notes and uses[n] == 1]
        if not slot_id or (link.lyric and not syllable) or retained != link.melody_ids:
            issues.append(_issue("partial_alignment", "Unresolved or shared references remain in Score 1.0.",
                                 slot_id=link.slot_id, missing_slot=slot_id is None,
                                 unresolved_lyric=bool(link.lyric and not syllable),
                                 unbound_note_ids=[n for n in link.melody_ids if n not in retained]))
        if sum(map(bool, (slot_id, syllable, retained))) >= 2:
            links.append(v2.Alignment(id=f"{link.slot_id}:link", slot_id=slot_id,
                                      syllable_id=syllable, note_ids=retained))
    document = SongRevision(id=score.id, clock=timeline, lyrics=lyrics, flow=flow, melody=melody,
                            alignments=links, takes=takes)
    metadata["legacy_document_sha256"] = v2.document_hash(document)
    metadata["legacy_sidecar_sha256"] = _sidecar_hash(metadata)
    return document, metadata, issues


class _CannotExport(ValueError):
    def __init__(self, code: str, message: str, **where):
        self.issue = _issue(code, message, **where)
        super().__init__(message)


def _export_line(line: v2.LyricLine, engine: RhymeEngine, choices: dict) -> v1.LyricLine:
    readings = {}
    for i, word in enumerate(line.words):
        selected = choices.get(word.id, {})
        alternatives = engine.readings(word.text.replace("’", "'"))
        paths = [[part["phonemes"] for part in _split_phones(phones)] for phones in alternatives]
        default = 0 if paths and len(set(map(len, paths))) == 1 else None
        phones = [s.phonemes for s in word.syllables or []]
        if not phones and default is None:
            continue
        if not phones or phones not in paths:
            raise _CannotExport("unrepresentable_reading", "No matching Score 1.0 pronunciation path.",
                                line_id=line.id, word_id=word.id)
        index = selected.get("reading_index")
        if type(index) is not int or not 0 <= index < len(paths) or paths[index] != phones:
            if selected.get("source") == "caller_selected":
                raise _CannotExport("reading_conflict", "Selected reading and stored phonemes disagree.",
                                    line_id=line.id, word_id=word.id)
            index = paths.index(phones)
        if index != default or selected.get("source") == "caller_selected":
            readings[i] = index
    return v1.LyricLine(id=line.id, text=line.text, readings=readings)


def _export_takes(document: SongRevision, metadata: dict, source: Score | None) -> tuple[list[v1.Observation], dict[str, str]]:
    payloads = _analyses(source, document.clock.sample_rate_hz) if source else {}
    observations, events = [], {}
    for ref in document.takes:
        text = metadata.get("analysis_blobs", {}).get(ref.id)
        blob = text.encode("utf-8") if text is not None else payloads.get(ref.id)
        if blob is None or sha256(blob).hexdigest() != ref.analysis_sha256:
            raise _CannotExport("missing_evidence", "Missing analysis attachment or SHA-256 mismatch.", take_id=ref.id)
        analysis = TakeAnalysis.model_validate_json(blob.decode("utf-8-sig"))
        take = analysis.observation
        if (analysis.project_rate_hz != document.clock.sample_rate_hz or analysis.recording_zero_sample != ref.zero_sample
                or take.id != ref.id or take.audio != ref.audio
                or round(take.recording_zero_sec * analysis.project_rate_hz) != ref.zero_sample):
            raise _CannotExport("mismatched_evidence", "Observation does not match its take reference.", take_id=ref.id)
        observations.append(take)
        events.update({e.id: ref.id for e in take.events})
    return observations, events


def _export_time(row, prior, original, rate: int) -> dict:
    if not isinstance(row.timing, v2.SampleSpan):
        raise _CannotExport("beat_span", "Score 1.0 cannot retain beat-relative timing. "
                           "Convert to a sample span explicitly.", id=row.id)
    if row.timing.start_sample < 0:
        raise _CannotExport("negative_onset", "Score 1.0 requires non-negative onsets.", id=row.id)
    start, length = row.timing.start_sample, row.timing.length_samples
    onset = original.start_sec if prior and start == prior.timing.start_sample else start / rate
    duration = original.duration_sec if prior and length == prior.timing.length_samples else length / rate
    if tuple(map(round, _endpoints(onset, duration, rate))) != (start, start + length):
        raise _CannotExport("time_precision", "Cannot retain the original sub-sample value and edited timing.",
                            id=row.id)
    return {"start_sec": onset, "duration_sec": duration}


def _export_link(link: v2.Alignment, positions: dict) -> v1.Alignment:
    if link.slot_id is None:
        raise _CannotExport("slotless_alignment", "Score 1.0 requires a flow slot per link.", alignment_id=link.id)
    anchor = None
    if link.syllable_id:
        if link.syllable_id not in positions:
            raise _CannotExport("unresolved_anchor", "Resolve the entire line before indexing its syllables.",
                                alignment_id=link.id, syllable_id=link.syllable_id)
        line_id, index = positions[link.syllable_id]
        anchor = v1.LyricAnchor(line_id=line_id, syllable_index=index)
    return v1.Alignment(slot_id=link.slot_id, lyric=anchor, melody_ids=link.note_ids)


def _convert(doc: SongRevision, metadata: dict, source: Score | None, base: SongRevision | None,
             migration: list[dict]) -> Score:
    rate = doc.clock.sample_rate_hz
    if base and (doc.id != base.id or rate != base.clock.sample_rate_hz):
        raise _CannotExport("project_mismatch", "Project ID or sample rate changed since import.")
    clock = doc.clock
    duration = clock.duration_samples / rate if clock.duration_samples is not None else None
    downbeat = clock.downbeat_sample / rate if clock.downbeat_sample is not None else None
    if base:
        if clock.duration_samples == base.clock.duration_samples and clock.beat == base.clock.beat:
            duration = source.clock.duration_sec
        if clock.downbeat_sample == base.clock.downbeat_sample:
            downbeat = source.clock.downbeat_sec
    old_clock = v1.Clock(bpm=clock.bpm, meter_numerator=clock.meter_numerator, meter_denominator=clock.meter_denominator,
                         beat=deepcopy(clock.beat), downbeat_sec=downbeat, duration_sec=duration)
    observations, events = _export_takes(doc, metadata, source)
    profile = metadata.get("rhyme_profile", {})
    engine = RhymeEngine(Profile().overlay(profile))
    choices = metadata.get("pronunciations", {})
    lyrics = [_export_line(line, engine, choices) for line in doc.lyrics]
    old_flow = {s.id: s for s in source.flow} if source else {}
    old_notes = {n.id: n for n in source.melody} if source else {}
    prior_flow = {s.id: s for s in base.flow} if base else {}
    prior_notes = {n.id: n for n in base.melody} if base else {}
    flow, melody = [], []
    for slot in doc.flow:
        if slot.source and events.get(slot.source.event_id) != slot.source.take_id:
            raise _CannotExport("source_mismatch", "Flow event is absent from the selected take.", slot_id=slot.id)
        flow.append(v1.FlowSlot(id=slot.id, accent=slot.accent, gain=slot.gain, tags=slot.tags,
                                vowel_fraction=slot.vowel_fraction,
                                source_event_id=slot.source.event_id if slot.source else None,
                                **_export_time(slot, prior_flow.get(slot.id), old_flow.get(slot.id), rate)))
    for note in doc.melody:
        times = _export_time(note, prior_notes.get(note.id), old_notes.get(note.id), rate)
        curve = metadata.get("pitch_curves", {}).get(note.id)
        if curve is not None:
            if curve["midi_pitch"] != note.midi_pitch:
                raise _CannotExport("curve_conflict", "Resolve the original Hz curve before retuning.", note_id=note.id)
            pitch = [v1.PitchPoint.model_validate(point) for point in curve["pitch"]]
            if pitch and pitch[-1].offset_sec > times["duration_sec"]:
                raise _CannotExport("curve_too_long", "Original Hz curve exceeds the edited note. "
                                    "Edit it in Score 1.0.", note_id=note.id)
        else:
            pitch = [v1.PitchPoint(offset_sec=0, hz=_midi_hz(note.midi_pitch))]
        melody.append(v1.MelodyEvent(id=note.id, pitch=pitch, **times))
    if base and old_flow.keys() - prior_flow.keys():
        if doc.flow != base.flow:
            raise _CannotExport("incomplete_flow", "Resolve missing or sub-sample durations in Score 1.0 first.",
                                slot_ids=sorted(old_flow.keys() - prior_flow.keys()))
        flow = source.flow
    if base and old_notes.keys() - prior_notes.keys():
        if doc.melody != base.melody:
            raise _CannotExport("incomplete_melody", "Resolve unprojected notes in Score 1.0 first.",
                                note_ids=sorted(old_notes.keys() - prior_notes.keys()))
        melody = source.melody
    if any(issue["code"] == "legacy_partial_alignment" for issue in migration):
        if (doc.alignments != base.alignments or doc.lyrics != base.lyrics
                or old_flow.keys() != {s.id for s in flow} or old_notes.keys() != {n.id for n in melody}):
            raise _CannotExport("incomplete_alignment", "Resolve partial bindings in Score 1.0 before editing them.")
        links = source.alignments
    else:
        positions = {s: key for key, s in _anchors(doc.lyrics).items()}
        links = [_export_link(link, positions) for link in doc.alignments]
    fields = dict(clock=old_clock, observations=observations, rhyme_profile=deepcopy(profile),
                  lyrics=lyrics, flow=flow, melody=melody, alignments=links)
    return v1.next_score(source, **fields) if source else Score(id=doc.id, **fields)


def export_legacy(document: SongRevision, metadata: dict) -> dict:
    """Return a validated Score or a reason for refusal. Never write a project."""
    source = base = None
    migration = []
    try:
        if "legacy_score" in metadata:
            source = _original(metadata)
            # Unchanged recovery must not depend on today's pronunciation dictionary.
            if (v2.document_hash(document) == metadata["legacy_document_sha256"]
                    and _sidecar_hash(metadata) == metadata["legacy_sidecar_sha256"]):
                if metadata.get("analysis_blobs"):
                    _export_takes(document, metadata, source)
                return {"score": source, "issues": []}
            base, saved, migration = import_legacy(source, sample_rate_hz=metadata["legacy_sample_rate_hz"])
            if saved["legacy_document_sha256"] != metadata["legacy_document_sha256"]:
                raise _CannotExport("baseline_mismatch", "Saved projection no longer matches this dictionary or source.")
            if any(i["code"] == "legacy_missing_word" or i.get("reason") == "invalid_reading" for i in migration):
                raise _CannotExport("invalid_reading", "Repair invalid word or reading indices in Score 1.0 first.")
        result = _convert(document, metadata, source, base, migration)
    except _CannotExport as exc:
        return {"score": None, "issues": [exc.issue]}
    except (ValueError, TypeError, KeyError) as exc:
        return {"score": None, "issues": [_issue("invalid_data", str(exc))]}
    return {"score": result, "issues": [
        _issue("identity_scope", "Score 1.0 uses line syllable indices and slot IDs. "
               "Keep the project for stable word, syllable, link IDs and edit history.")]}
