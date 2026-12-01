"""End-to-end WAV to structured prosody analysis."""

from __future__ import annotations

from pathlib import Path
import json
import os
import tempfile
from typing import Any

from . import __version__
from .audio_io import read_wav
from .config import AnalysisConfig
from .errors import InputValidationError
from .grid_inference import infer_grid, map_onset
from .phrase_segmentation import segment_phrases, stress_for_phrase
from .schema import validate_result
from .syllable_detection import detect_syllable_candidates


def _write_json_atomic(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def analyze_audio(audio_path: str | Path, config: AnalysisConfig) -> dict[str, Any]:
    audio = read_wav(audio_path)
    detection = detect_syllable_candidates(audio.samples, audio.sample_rate_hz, config)
    phrases = segment_phrases(detection.candidates, config.min_phrase_gap_seconds)
    grid = infer_grid([candidate.onset_seconds for candidate in detection.candidates], config.bpm, config.beat_zero_seconds, config.grid)
    warnings = list(detection.warnings) + list(grid.warnings)
    output_phrases: list[dict[str, Any]] = []
    uncertain_count = 0
    for phrase_index, phrase in enumerate(phrases):
        stresses = stress_for_phrase(phrase)
        output_syllables: list[dict[str, Any]] = []
        for index, (candidate, stress) in enumerate(zip(phrase.syllables, stresses)):
            confidence = candidate.confidence
            if confidence == "low":
                uncertain_count += 1
            position = map_onset(candidate.onset_seconds, config.bpm, config.beat_zero_seconds, grid.selected_grid, grid.confidence)
            output_syllables.append({
                "index": index,
                "onset_seconds": round(candidate.onset_seconds, 6),
                "offset_seconds": round(candidate.offset_seconds, 6) if candidate.offset_seconds is not None else None,
                "duration_seconds": round(candidate.duration_seconds, 6) if candidate.duration_seconds is not None else None,
                "grid_position": position,
                "stress": stress,
                "confidence": confidence,
                "flags": list(candidate.flags),
            })
        output_phrases.append({
            "id": f"phrase_{phrase_index:04d}",
            "start_seconds": round(phrase.start_seconds, 6),
            "end_seconds": round(phrase.end_seconds, 6),
            "syllable_count": len(output_syllables),
            "boundary_status": "estimated",
            "syllables": output_syllables,
        })
    if audio.is_silent:
        status = "silent"
    elif warnings or uncertain_count:
        status = "complete_with_warnings"
    else:
        status = "complete"
    result: dict[str, Any] = {
        "schema_version": "1.0.0",
        "tool": {"name": "freestyle-prosody-extractor", "version": __version__},
        "source": {
            "audio_file_name": audio.audio_file_name,
            "audio_sha256": audio.audio_sha256,
            "duration_seconds": round(audio.duration_seconds, 6),
            "sample_rate_hz": audio.sample_rate_hz,
            "channels": audio.channels,
            "bpm": float(config.bpm),
            "beat_zero_seconds": float(config.beat_zero_seconds),
            "timebase": "seconds_from_export_start",
        },
        "analysis": {
            "profile": config.profile,
            "grid_mode": config.grid_mode,
            "requested_grid": None if config.grid == "auto" else config.grid,
            "selected_grid": grid.selected_grid,
            "grid_confidence": grid.confidence,
            "parameters": config.to_dict(),
            "warnings": sorted(set(warnings)),
            "diagnostics": {
                "detector": "energy_spectral_flux_baseline",
                "frame_count": int(len(detection.features.rms)),
                "active_frame_count": detection.active_frame_count,
                "active_threshold_db": round(float(detection.active_threshold_db), 4),
                "vocal_gate": detection.vocal_gate,
                "voicing_backend": detection.voicing_backend,
                "candidate_count_before_gate": detection.candidates_before_gate,
                "candidate_count_after_gate": len(detection.candidates),
                "candidate_grid_scores": {name: round(score, 8) for name, score in grid.candidate_scores.items()},
            },
        },
        "phrases": output_phrases,
        "summary": {
            "syllable_count_total": sum(len(item["syllables"]) for item in output_phrases),
            "phrase_count": len(output_phrases),
            "uncertain_syllable_count": uncertain_count,
            "status": status,
        },
    }
    validate_result(result)
    return result


def analyze(
    audio_path: str | Path,
    bpm: float,
    *,
    grid: str = "auto",
    beat_zero_seconds: float = 0.0,
    output_path: str | Path | None = None,
    profile: str = "default",
    vocal_gate: str = "none",
    pyin_min_probability: float = 0.30,
) -> dict[str, Any]:
    """Analyze a WAV and optionally persist the JSON result."""

    try:
        config = AnalysisConfig(
            bpm=float(bpm),
            grid=grid,
            beat_zero_seconds=float(beat_zero_seconds),
            profile=profile,
            vocal_gate=vocal_gate,
            pyin_min_probability=float(pyin_min_probability),
        )
    except (TypeError, ValueError) as exc:
        raise InputValidationError(str(exc)) from exc
    source = Path(audio_path)
    if output_path is None:
        destination = source.with_suffix(".prosody.json")
    else:
        destination = Path(output_path)
    try:
        if source.resolve() == destination.resolve():
            raise InputValidationError("output_path must not overwrite the input WAV")
    except OSError:
        pass
    result = analyze_audio(source, config)
    _write_json_atomic(destination, result)
    return result
