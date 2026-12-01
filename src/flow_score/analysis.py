"""Bridge from actual WAV observations to optional, editable performance targets."""

from __future__ import annotations

from bisect import bisect_left
from itertools import pairwise
import json
from math import isfinite
from pathlib import Path
from statistics import mean, median
from typing import Literal

from pydantic import Field

from .score import (
    Data, FlowSlot, Id, MelodyEvent, NativeProsody, Observation, ObservedPitch, ObservedSyllable,
    PitchPoint, Score, Seconds, audio_asset, canonical_hash, next_score, write_new,
)


def _pitch_frames(path: str, config) -> list[ObservedPitch]:
    try:
        import librosa
    except ImportError as exc:
        raise ValueError("Pitch extraction requires the flow-score[pitch] extra") from exc
    from freestyle_prosody.audio_io import read_wav

    audio = read_wav(path)
    rate = audio.sample_rate_hz
    hop = max(1, round(rate * config.hop_ms / 1000))
    frame = max(512, 2 ** (round(rate * 0.064) - 1).bit_length())
    f0, voiced, probability = librosa.pyin(
        audio.samples, fmin=65.4, fmax=min(1046.5, rate / 2 - 1),
        sr=rate, frame_length=frame, hop_length=hop,
    )
    return [
        ObservedPitch(time_sec=index * hop / rate,
                      hz=float(hz) if flag and isfinite(hz) else None,
                      voiced_probability=float(p) if isfinite(p) else None)
        for index, (hz, flag, p) in enumerate(zip(f0, voiced, probability))
        if index * hop < len(audio.samples)
    ]


def prosody_config(**options) -> dict:
    """Validate the extractor's standalone configuration without opening a recording."""
    from freestyle_prosody.config import AnalysisConfig

    return AnalysisConfig(**options).to_dict()


def _native_analysis(audio_path: str, config) -> dict:
    from freestyle_prosody.errors import AnalysisError
    from freestyle_prosody.pipeline import analyze_audio

    try:
        return analyze_audio(Path(audio_path), config)
    except AnalysisError as exc:
        raise ValueError(f"{exc.code}: {exc}") from exc


def _write_native_prosody(output_path: str, document: dict) -> None:
    serialized = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    write_new(Path(output_path), serialized.encode("utf-8"))


def analyze_prosody(audio_path: str, output_path: str | None = None, **options) -> dict:
    """Analyze a local WAV directly and return the native document without a Score."""
    from freestyle_prosody.config import AnalysisConfig

    document = _native_analysis(audio_path, AnalysisConfig(**options))
    if output_path is not None:
        _write_native_prosody(output_path, document)
    return document


def analyze_recording(
    score: Score, audio_path: str, take_id: Id = "take-1", recording_zero_sec: float = 0,
    analysis_parameters: dict | None = None, include_pitch: bool = False,
) -> dict:
    """Attach one local WAV take. Recording sample zero may have a different score time."""
    from freestyle_prosody.config import AnalysisConfig

    if not isfinite(recording_zero_sec):
        raise ValueError("recording_zero_sec must be finite")
    if any(take.id == take_id for take in score.observations):
        raise ValueError(f"Recording {take_id} already exists")
    options = dict(analysis_parameters or {})
    if {"bpm", "beat_zero_seconds"} & options.keys():
        raise ValueError("Set tempo and downbeat in score.clock and the WAV offset in recording_zero_sec")
    clock = score.clock
    grid_available = clock.bpm is not None and clock.downbeat_sec is not None
    if not grid_available and options.get("grid", "auto") != "auto":
        raise ValueError("A requested grid requires both score BPM and downbeat")
    # The native candidate detector is BPM-independent. The fallback value is
    # used only by the upstream grid calculation, whose output is then discarded.
    asset = audio_asset(audio_path)
    config = AnalysisConfig(
        bpm=clock.bpm if grid_available else 120,
        beat_zero_seconds=clock.downbeat_sec - recording_zero_sec if grid_available else 0,
        **options,
    )
    raw = _native_analysis(audio_path, config)
    if raw["source"]["audio_sha256"] != asset.sha256:
        raise ValueError("Recording changed during analysis")
    native = raw["analysis"]
    events = [
        ObservedSyllable(
            id=f"{take_id}:{phrase['id']}:{event['index']}", phrase_id=phrase["id"],
            peak_sec=event["onset_seconds"], offset_sec=event["offset_seconds"],
            prominence=event["stress"], confidence=event["confidence"], flags=event["flags"],
        )
        for phrase in raw["phrases"] for event in phrase["syllables"]
    ]
    diagnostic = dict(native["diagnostics"])
    scores = diagnostic.pop("candidate_grid_scores")
    grid = None
    parameters = config.to_dict()
    warnings = list(native["warnings"])
    if grid_available:
        grid = {
            "requested": native["requested_grid"], "selected": native["selected_grid"],
            "confidence": native["grid_confidence"], "candidate_scores": scores,
            "bpm": clock.bpm, "downbeat_sec": clock.downbeat_sec,
        }
    else:
        for field in ("bpm", "beat_zero_seconds", "grid", "grid_mode"):
            parameters.pop(field)
        warnings = [warning for warning in warnings if "grid" not in warning.lower()]
        warnings.append("grid_unavailable_without_explicit_bpm_and_downbeat")
    pitch = _pitch_frames(audio_path, config) if include_pitch else None
    if include_pitch and audio_asset(audio_path).sha256 != asset.sha256:
        raise ValueError("Recording changed during pitch extraction")
    if include_pitch:
        diagnostic["pitch_method"] = "librosa.pyin; voiced F0 frames on recording clock"
    take = Observation(
        id=take_id, audio=asset, recording_zero_sec=recording_zero_sec,
        tool=raw["tool"], diagnostics=diagnostic | {"parameters": parameters},
        warnings=warnings, grid=grid, events=events, pitch=pitch,
        native_prosody=NativeProsody(
            grid_basis="score_clock" if grid_available else "internal_placeholder", document=raw,
        ),
    )
    result = next_score(score, observations=[*score.observations, take])
    return {"score": result, "score_sha256": canonical_hash(result), "take_id": take.id,
            "candidate_count": len(events), "voiced_pitch_frames": sum(frame.hz is not None for frame in pitch or []),
            "event_anchor": "estimated_acoustic_peak"}


def _get_take(score: Score, take_id: str) -> Observation:
    take = next((entry for entry in score.observations if entry.id == take_id), None)
    if take is None:
        raise ValueError(f"Unknown recording {take_id}")
    return take


def export_prosody(score: Score, take_id: Id, output_path: str | None = None,
                   allow_placeholder_grid: bool = False) -> dict:
    """Read the preserved upstream document and optionally write it as a native JSON file."""
    take = _get_take(score, take_id)
    native = take.native_prosody
    if native is None:
        raise ValueError(f"Recording {take_id} predates native prosody retention; reanalyze its WAV to export")
    if output_path is not None:
        if native.grid_basis == "internal_placeholder" and not allow_placeholder_grid:
            raise ValueError("Native grid uses a placeholder clock; set allow_placeholder_grid to export it")
        _write_native_prosody(output_path, native.document)
    return {"take_id": take_id, "grid_basis": native.grid_basis, "prosody": native.document,
            "output_path": output_path}


def grid_projection(
    score: Score, subdivisions: int, take_id: Id | None = None,
) -> dict:
    """Project Flow or take candidates onto a caller-selected quarter-note subdivision."""
    if subdivisions < 1:
        raise ValueError("subdivisions must be positive")
    clock = score.clock
    if clock.bpm is None or clock.downbeat_sec is None:
        raise ValueError("Grid projection needs both clock.bpm and clock.downbeat_sec")
    step = 60 / clock.bpm / subdivisions
    take = _get_take(score, take_id) if take_id else None
    points = (
        [(event.id, take.recording_zero_sec + event.peak_sec, event.confidence) for event in take.events]
        if take else [(slot.id, slot.start_sec, None) for slot in score.flow]
    )
    result = []
    for key, sec, confidence in points:
        position = (sec - clock.downbeat_sec) / step
        cell = round(position)
        grid_sec = clock.downbeat_sec + cell * step
        result.append({"id": key, "time_sec": sec, "step_index": cell, "quarter_beat": cell / subdivisions,
                       "grid_sec": grid_sec, "offset_ms": round((sec - grid_sec) * 1000, 6),
                       "observation_confidence": confidence})
    return {"subdivisions_per_quarter": subdivisions, "bpm": clock.bpm, "downbeat_sec": clock.downbeat_sec,
            "offset_sign": "negative_early_positive_late",
            "anchor": "estimated_acoustic_peak" if take else "flow_target_start", "positions": result}


def seed_flow(
    score: Score, take_id: Id, event_ids: list[Id] | None = None,
    include_melody: bool = False,
) -> dict:
    """Promote selected observations. Pitch is copied only across consecutive voiced frames."""
    take = _get_take(score, take_id)
    known = {item.id: item for item in take.events}
    ids = list(known) if event_ids is None else event_ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - known.keys():
        raise ValueError("Select one or more unique IDs from this recording")
    if include_melody and take.pitch is None:
        raise ValueError("This recording has no pitch extraction")

    from .score import Alignment

    flow, melody, ties = list(score.flow), list(score.melody), list(score.alignments)
    pitch = take.pitch or []
    times = [frame.time_sec for frame in pitch] if include_melody and len(ids) > 1 else None
    if times is not None and any(first > second for first, second in pairwise(times)):
        times = None  # Imported takes can contain frames in their original, unsorted order.
    seeded = []
    for event_id in ids:
        event = known[event_id]
        start = take.recording_zero_sec + event.peak_sec
        duration = event.offset_sec - event.peak_sec if event.offset_sec and event.offset_sec > event.peak_sec else None
        slot = FlowSlot(id=f"{event.id}:flow", start_sec=start, duration_sec=duration, source_event_id=event.id)
        flow.append(slot)
        seeded.append(slot.id)
        if include_melody and duration:
            stop = event.peak_sec + duration
            if times is None:
                frames = [frame for frame in pitch if event.peak_sec <= frame.time_sec < stop]
            else:
                frames = pitch[bisect_left(times, event.peak_sec):bisect_left(times, stop)]
            runs: list[list[ObservedPitch]] = []
            run: list[ObservedPitch] = []
            for frame in frames:
                if frame.hz is None:
                    if run:
                        runs.append(run)
                        run = []
                else:
                    run.append(frame)
            if run:
                runs.append(run)
            notes = []
            for index, run in enumerate(runs):
                if len(run) < 2:
                    continue
                first, last = run[0].time_sec, run[-1].time_sec
                notes.append(MelodyEvent(
                    id=f"{event.id}:pitch:{index}", start_sec=take.recording_zero_sec + first,
                    duration_sec=last - first,
                    pitch=[PitchPoint(offset_sec=frame.time_sec - first, hz=frame.hz) for frame in run],
                ))
            if notes:
                melody.extend(notes)
                ties.append(Alignment(slot_id=slot.id, melody_ids=[note.id for note in notes]))
    result = next_score(score, flow=flow, melody=melody, alignments=ties)
    return {"score": result, "score_sha256": canonical_hash(result), "created_slot_ids": seeded,
            "start_source": "promoted_estimated_acoustic_peak"}


class Reference(Data):
    label: str = Field(min_length=1)
    time_sec: Seconds


def evaluate(
    score: Score, take_id: Id, references: list[Reference], window_start_sec: Seconds,
    window_end_sec: Seconds, tolerance_ms: float,
    anchor: Literal["manual_syllable_onset", "manual_vowel_onset", "manual_acoustic_peak", "manual_note_onset"],
    reference_source: str,
) -> dict:
    """Match independent reference times one-to-one in order, then measure signed errors."""
    take = _get_take(score, take_id)
    if not references or not reference_source.strip() or not isfinite(tolerance_ms) or tolerance_ms <= 0:
        raise ValueError("Provide at least one reference, its source, and a positive finite tolerance")
    time = [item.time_sec for item in references]
    if not (0 <= window_start_sec < window_end_sec and
            take.recording_zero_sec <= window_start_sec and
            window_end_sec <= take.recording_zero_sec + take.audio.duration + 1e-9):
        raise ValueError("Evaluation window must lie within the recording on the score timeline")
    if time != sorted(set(time)) or any(not window_start_sec <= sec < window_end_sec for sec in time):
        raise ValueError("Reference times must increase strictly within the half-open evaluation window")
    points = sorted((take.recording_zero_sec + event.peak_sec, event.id) for event in take.events
                    if window_start_sec <= take.recording_zero_sec + event.peak_sec < window_end_sec)
    # Optimize matched count first, then total absolute error. Store decisions for backtracking.
    best: dict[tuple[int, int], tuple[int, float]] = {
        (i, 0): (0, 0.0) for i in range(len(references) + 1)
    } | {(0, j): (0, 0.0) for j in range(len(points) + 1)}
    decisions = {}
    for i, sec in enumerate(time, start=1):
        for j, (predicted, _) in enumerate(points, start=1):
            choices = [(best[i - 1, j], "miss"), (best[i, j - 1], "extra")]
            error = abs((predicted - sec) * 1000)
            if error <= tolerance_ms:
                n, neg_error = best[i - 1, j - 1]
                choices.append(((n + 1, neg_error - error), "match"))
            best[i, j], decisions[i, j] = max(choices, key=lambda choice: choice[0])
    matches = []
    i, j = len(time), len(points)
    while i and j:
        action = decisions[i, j]
        if action == "match":
            actual, key = points[j - 1]
            matches.append({"reference_index": i - 1, "label": references[i - 1].label, "event_id": key,
                            "reference_sec": time[i - 1], "candidate_sec": actual,
                            "signed_error_ms": round((actual - time[i - 1]) * 1000, 6)})
        i -= action != "extra"
        j -= action != "miss"
    matches.reverse()
    matched = {match["reference_index"] for match in matches}
    used = {match["event_id"] for match in matches}
    signed = [match["signed_error_ms"] for match in matches]
    return {
        "reference_source": reference_source, "candidate_anchor": "estimated_acoustic_peak", "reference_anchor": anchor,
        "window_sec": [window_start_sec, window_end_sec], "tolerance_ms": tolerance_ms,
        "reference_count": len(time), "candidate_count": len(points),
        "matched_count": len(matches), "matches": matches,
        "missed_references": [row for index, row in enumerate(references) if index not in matched],
        "extra_candidates": [{"time_sec": sec, "event_id": key} for sec, key in points if key not in used],
        "matched_mean_signed_error_ms": mean(signed) if signed else None,
        "matched_median_absolute_error_ms": median(map(abs, signed)) if signed else None,
    }
