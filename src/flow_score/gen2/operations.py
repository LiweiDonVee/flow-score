"""Tool requests, recording evidence, and DAW handoff for Gen 2."""

from __future__ import annotations

from fractions import Fraction
from hashlib import sha256
from math import log2
from pathlib import Path
from statistics import median
from typing import Literal

from pydantic import Field

from ..analysis import analyze_recording
from ..score import AudioAsset, Clock, Data, Id, Observation, Score, Sha256, audio_asset, write_new
from .document import (
    Alignment, Alternative, FlowTarget, LyricInput, MelodyNote, SampleSpan, SongRevision, SourceAnchor,
    TakeRef, Timeline, document_hash, make_document,
)
from .plan import RenderPlan, plan_hash, render_plan
from .soulx import SoulXOptions, render_soulx


class NewRequest(Data):
    id: Id
    clock: Timeline = Field(default_factory=Timeline)
    beat_path: str | None = None
    lyrics: list[LyricInput] = Field(default_factory=list)
    flow: list[FlowTarget] = Field(default_factory=list)
    melody: list[MelodyNote] = Field(default_factory=list)
    alignments: list[Alignment] = Field(default_factory=list)
    takes: list[TakeRef] = Field(default_factory=list)


class DocumentRequest(Data):
    document: SongRevision


class RevisionRequest(DocumentRequest):
    base_sha256: Sha256
    alternatives: list[Alternative] = Field(min_length=1)


class AnalyzeRequest(DocumentRequest):
    audio_path: str = Field(min_length=1)
    analysis_path: str = Field(min_length=1)
    take_id: Id
    recording_zero_sample: int = 0
    include_pitch: bool = False
    analysis_parameters: dict | None = None


class AdoptRequest(DocumentRequest):
    base_sha256: Sha256
    analysis_path: str = Field(min_length=1)
    analysis_sha256: Sha256
    event_ids: list[Id] = Field(min_length=1)
    pitch_projection: Literal["none", "median-midi"] = "none"


class PlanRequest(DocumentRequest):
    mode: Literal["performance", "score"]
    unbound: Literal["hum", "skip", "error"] = "hum"


class RenderRequest(Data):
    plan: RenderPlan
    plan_sha256: Sha256
    output_path: str = Field(min_length=1)
    backend: Literal["formant", "soulx-singer"] = "formant"
    soulx: SoulXOptions | None = None


class HandoffRequest(Data):
    plan: RenderPlan
    plan_sha256: Sha256
    revision_sha256: Sha256
    render_receipt: dict
    ppq: int = Field(ge=1, le=9600)
    zero_tick: int = Field(ge=0, default=0)


class TakeAnalysis(Data):
    kind: Literal["flow-score-take"] = "flow-score-take"
    schema_version: Literal["2.0"] = "2.0"
    project_rate_hz: int = Field(gt=0)
    recording_zero_sample: int
    observation: Observation

    def source_sample(self, seconds: float) -> int:
        return round(seconds * self.observation.audio.sample_rate_hz)

    def project_sample(self, seconds: float) -> int:
        source = self.source_sample(seconds)
        return self.recording_zero_sample + round(
            Fraction(source * self.project_rate_hz, self.observation.audio.sample_rate_hz)
        )


def new_document(id: Id, clock: Timeline, beat_path: str | None, lyrics: list[LyricInput],
                 flow: list[FlowTarget], melody: list[MelodyNote], alignments: list[Alignment],
                 takes: list[TakeRef], *, engine=None) -> dict:
    if beat_path is not None:
        if clock.beat is not None:
            raise ValueError("Supply clock.beat or beat_path")
        beat = audio_asset(str(Path(beat_path).resolve(strict=True)))
        fields = clock.model_dump(mode="python")
        if "sample_rate_hz" not in clock.model_fields_set:
            fields["sample_rate_hz"] = beat.sample_rate_hz
        clock = Timeline.model_validate(fields | {"beat": beat})
    return make_document(id, clock, lyrics, flow, melody, alignments, takes, engine=engine)


def analyze_take(document: SongRevision, audio_path: str, analysis_path: str, take_id: Id,
                 recording_zero_sample: int, include_pitch: bool, analysis_parameters: dict | None) -> dict:
    destination = Path(analysis_path).resolve()
    if destination.suffix.lower() != ".json" or destination.exists():
        raise ValueError("Analysis requires a new .json path")
    if any(take.id == take_id for take in document.takes):
        raise ValueError(f"Document already uses the take ID {take_id}")
    clock = document.clock
    rate = clock.sample_rate_hz
    detection_clock = Clock(
        bpm=clock.bpm,
        downbeat_sec=None if clock.downbeat_sample is None else clock.downbeat_sample / rate,
        meter_numerator=clock.meter_numerator, meter_denominator=clock.meter_denominator,
        beat=clock.beat,
    )
    result = analyze_recording(
        Score(id=document.id, clock=detection_clock),
        str(Path(audio_path).resolve(strict=True)), take_id, recording_zero_sample / rate,
        analysis_parameters, include_pitch,
    )
    take, = result["score"].observations
    attachment = TakeAnalysis(
        project_rate_hz=rate, recording_zero_sample=recording_zero_sample, observation=take,
    )
    payload = (attachment.model_dump_json(indent=2) + "\n").encode("utf-8")
    write_new(destination, payload)
    return {
        "analysis_path": str(destination), "analysis_sha256": sha256(payload).hexdigest(),
        "take_id": take.id, "audio": take.audio, "recording_zero_sample": recording_zero_sample,
        "project_rate_hz": rate, "candidate_count": result["candidate_count"],
        "voiced_pitch_frames": result["voiced_pitch_frames"], "event_anchor": result["event_anchor"],
        "candidates": [
            {"id": event.id, "source_peak_sample": attachment.source_sample(event.peak_sec),
             "project_peak_sample": attachment.project_sample(event.peak_sec),
             "project_offset_sample": (None if event.offset_sec is None
                                       else attachment.project_sample(event.offset_sec)),
             "confidence": event.confidence, "phrase_id": event.phrase_id, "flags": event.flags}
            for event in take.events
        ],
    }


def adopt_take(document: SongRevision, base_sha256: Sha256, analysis_path: str, analysis_sha256: Sha256,
               event_ids: list[Id], pitch_projection: str) -> dict:
    if document_hash(document) != base_sha256:
        raise ValueError("Base revision does not match the supplied document")
    payload = Path(analysis_path).read_bytes()
    if sha256(payload).hexdigest() != analysis_sha256:
        raise ValueError("Observation attachment does not match analysis_sha256")
    attachment = TakeAnalysis.model_validate_json(payload.decode("utf-8-sig"))
    take = attachment.observation
    if document.clock.sample_rate_hz != attachment.project_rate_hz:
        raise ValueError("Take analysis uses a different project sample rate")
    if pitch_projection == "median-midi" and take.pitch is None:
        raise ValueError("Median MIDI projection requires a take analyzed with include_pitch")
    if audio_asset(take.audio.path) != take.audio:
        raise ValueError("Source recording does not match the analyzed WAV")
    available = {event.id: event for event in take.events}
    if len(set(event_ids)) != len(event_ids) or set(event_ids) - available.keys():
        raise ValueError("Select unique candidate IDs from this take")
    take_ref = TakeRef(
        id=take.id, audio=take.audio, zero_sample=attachment.recording_zero_sample, analysis_sha256=analysis_sha256,
    )
    prior = next((ref for ref in document.takes if ref.id == take.id), None)
    if prior is not None and prior != take_ref:
        raise ValueError(f"Take ID {take.id} refers to different evidence in this revision")

    new_flow, new_melody, new_alignments, promotion = [], [], [], []
    for identifier in event_ids:
        event = available[identifier]
        start = attachment.project_sample(event.peak_sec)
        end = None if event.offset_sec is None else attachment.project_sample(event.offset_sec)
        if end is None or end <= start:
            raise ValueError(f"Candidate {identifier} lacks a positive interval to adopt")
        timing = SampleSpan(kind="samples", start_sample=start, length_samples=end - start)
        slot = FlowTarget(id=f"{identifier}:flow", timing=timing, source=SourceAnchor(
            take_id=take.id, event_id=identifier, anchor="estimated_acoustic_peak",
        ))
        new_flow.append(slot)
        row = {"event_id": identifier, "slot_id": slot.id, "start_sample": start, "end_sample": end,
               "start_basis": "estimated_acoustic_peak", "pitch_projection": pitch_projection}
        if pitch_projection == "median-midi":
            voiced = [frame.hz for frame in take.pitch or ()
                      if frame.hz is not None and event.peak_sec <= frame.time_sec < event.offset_sec]
            row.update(voiced_frames=len(voiced), median_hz=None, midi_pitch=None)
            if voiced:
                hz = median(voiced)
                midi_pitch = round(69 + 12 * log2(hz / 440))
                note = MelodyNote(id=f"{identifier}:note", timing=timing, midi_pitch=midi_pitch)
                new_melody.append(note)
                new_alignments.append(Alignment(id=f"{identifier}:link", slot_id=slot.id, note_ids=[note.id]))
                row.update(median_hz=hz, midi_pitch=midi_pitch, note_id=note.id)
        promotion.append(row)

    adopted = SongRevision.model_validate(document.model_dump(mode="python") | {
        "revision": document.revision + 1, "parent_sha256": base_sha256,
        "takes": document.takes if prior is not None else [*document.takes, take_ref],
        "flow": [*document.flow, *new_flow], "melody": [*document.melody, *new_melody],
        "alignments": [*document.alignments, *new_alignments],
    })
    return {"document": adopted, "document_sha256": document_hash(adopted), "adopted": promotion}


def render(plan: RenderPlan, plan_sha256: Sha256, output_path: str, backend: str,
           soulx: SoulXOptions | None) -> dict:
    if backend == "soulx-singer":
        return render_soulx(plan, plan_sha256, output_path, options=soulx)
    if soulx is not None:
        raise ValueError("SoulX options require backend='soulx-singer'")
    return render_plan(plan, plan_sha256, output_path, backend)


def handoff(plan: RenderPlan, plan_sha256: Sha256, revision_sha256: Sha256, render_receipt: dict,
            ppq: int, zero_tick: int) -> dict:
    if plan.revision_sha256 != revision_sha256 or render_receipt.get("revision_sha256") != revision_sha256:
        raise ValueError("Render or plan belongs to a different document revision")
    if plan_hash(plan) != plan_sha256 or render_receipt.get("plan_sha256") != plan_sha256:
        raise ValueError("Render receipt does not match the selected plan")
    clock = plan.clock
    if clock.bpm is None or clock.downbeat_sample is None:
        raise ValueError("Set the project tempo and reference downbeat for DAW placement")
    raw_audio = render_receipt.get("audio")
    if not isinstance(raw_audio, dict) or raw_audio.get("start_sample") != 0:
        raise ValueError("Render receipt needs a dry WAV starting at file sample zero")
    raw_path = raw_audio.get("path")
    if not isinstance(raw_path, str):
        raise ValueError("Render receipt needs the dry WAV path")
    dry = audio_asset(raw_path)
    if (dry.sha256 != raw_audio.get("sha256") or dry.sample_rate_hz != raw_audio.get("sample_rate_hz")
            or dry.frames != raw_audio.get("frames") or dry.channels != raw_audio.get("channels")):
        raise ValueError("Dry WAV bytes or metadata differ from the render receipt")
    beat = clock.beat
    if (dry.sample_rate_hz != clock.sample_rate_hz or dry.frames != plan.duration_samples or dry.channels != 1
            or raw_audio.get("beat_sha256") != (beat.sha256 if beat else None)):
        raise ValueError("Dry WAV does not match the selected plan's clock or beat")
    if beat is not None and audio_asset(beat.path) != beat:
        raise ValueError("Beat WAV bytes or metadata differ from the plan")

    ticks_per_sample = Fraction(str(clock.bpm)) * ppq / (60 * clock.sample_rate_hz)
    downbeat_tick = zero_tick + clock.downbeat_sample * ticks_per_sample

    def placement(asset: AudioAsset) -> dict:
        length = ticks_per_sample * asset.frames
        ticks = round(length)
        return {"asset": asset, "start_tick": zero_tick, "length_tick": ticks,
                "length_rounding_samples": float((ticks - length) / ticks_per_sample),
                "source_start_sample": 0, "source_end_sample": asset.frames}

    return {
        "status": "assets_verified", "revision_sha256": revision_sha256, "plan_sha256": plan_sha256,
        "bpm": clock.bpm, "meter": [clock.meter_numerator, clock.meter_denominator], "ppq": ppq,
        "ticks_per_bar": ppq * clock.meter_numerator * 4 / clock.meter_denominator,
        "sample_zero_tick": zero_tick, "reference_downbeat_sample": clock.downbeat_sample,
        "reference_downbeat_tick": float(downbeat_tick), "nearest_downbeat_tick": round(downbeat_tick),
        "beat": placement(beat) if beat else None, "dry": placement(dry),
    }
