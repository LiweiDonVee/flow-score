"""Explainable syllable-candidate baseline.

This module intentionally calls its output *candidates*. Energy and spectral
peaks are useful for establishing a reproducible baseline, but they are not a
proof of a linguistic syllable. The result carries confidence and flags so
downstream agents can treat uncertain events as soft references.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import find_peaks

from .config import AnalysisConfig
from .preprocessing import FrameFeatures, compute_frame_features
from .voicing import nearest_pitch_frames, pyin_voicing


@dataclass(frozen=True)
class SyllableCandidate:
    onset_seconds: float
    offset_seconds: float | None
    duration_seconds: float | None
    strength: float
    confidence: str
    flags: tuple[str, ...]


@dataclass(frozen=True)
class DetectionResult:
    candidates: tuple[SyllableCandidate, ...]
    features: FrameFeatures
    active_threshold_db: float
    active_frame_count: int
    warnings: tuple[str, ...]
    vocal_gate: str = "none"
    candidates_before_gate: int = 0
    voicing_backend: str = "none"


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    if not mask.any():
        return []
    changes = np.diff(mask.astype(np.int8), prepend=0, append=0)
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    return [(int(start), int(end)) for start, end in zip(starts, ends) if end > start]


def _merge_short_gaps(mask: np.ndarray, max_gap_frames: int) -> np.ndarray:
    result = mask.copy()
    runs = _runs(result)
    for (_, first_end), (second_start, _) in zip(runs, runs[1:]):
        if 0 < second_start - first_end <= max_gap_frames:
            result[first_end:second_start] = True
    return result


def detect_syllable_candidates(samples: np.ndarray, sample_rate_hz: int, config: AnalysisConfig) -> DetectionResult:
    features = compute_frame_features(samples, sample_rate_hz, config.frame_ms, config.hop_ms)
    db = features.rms_db.astype(np.float64)
    if np.max(np.abs(samples)) <= 1e-8:
        return DetectionResult((), features, -55.0, 0, ("input_is_silent",), config.vocal_gate, 0)
    if config.active_threshold_db is not None:
        threshold = float(config.active_threshold_db)
    else:
        q20, q55, q80 = np.percentile(db, [20, 55, 80])
        threshold = max(-55.0, float(q20 + 8.0), float(q80 - 24.0), float(q55 - 12.0))
    hop_seconds = features.hop_samples / sample_rate_hz
    mask = db >= threshold
    mask = _merge_short_gaps(mask, max(1, int(round(0.055 / hop_seconds))))
    min_frames = max(1, int(round((config.min_active_ms / 1000.0) / hop_seconds)))
    runs = [(start, end) for start, end in _runs(mask) if end - start >= min_frames]
    if not runs:
        return DetectionResult((), features, threshold, 0, ("no_voice_activity_detected",), config.vocal_gate, 0)

    # The score retains the envelope as the primary signal and uses spectral
    # flux only to make soft consonant attacks visible in otherwise flat lines.
    lo, hi = np.percentile(db, [10, 90])
    envelope = np.clip((db - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    flux = features.spectral_flux.astype(np.float64)
    flux = flux / max(float(np.percentile(flux, 95)), 1e-8)
    score = np.clip(0.78 * envelope + 0.22 * np.clip(flux, 0.0, 1.0), 0.0, 1.0)
    distance = max(1, int(round((config.min_syllable_gap_ms / 1000.0) / hop_seconds)))
    candidates: list[SyllableCandidate] = []
    warnings: set[str] = set()
    for start, end in runs:
        segment = score[start:end]
        if len(segment) == 0:
            continue
        prominence = max(0.035, min(0.25, float(np.std(segment) * 0.45)))
        peaks, properties = find_peaks(segment, distance=distance, prominence=prominence)
        if len(peaks) == 0:
            peaks = np.array([int(np.argmax(segment))])
            properties = {"prominences": np.array([0.0])}
            warnings.add("flat_activity_interval")
        absolute = peaks + start
        prominences = np.asarray(properties.get("prominences", np.zeros(len(peaks))), dtype=float)
        for index, frame_index in enumerate(absolute):
            left = start if index == 0 else int((absolute[index - 1] + frame_index) // 2)
            right = end if index == len(absolute) - 1 else int((frame_index + absolute[index + 1]) // 2)
            # The candidate onset is the acoustic nucleus/peak estimate. The
            # interval boundary is used for offset and phrase grouping, but
            # reusing it as the onset duplicates nearby peaks whenever two
            # active runs touch or overlap.
            onset = float(features.frame_times_seconds[frame_index])
            offset_frame = min(len(features.frame_times_seconds) - 1, max(left, right - 1))
            offset = float(features.frame_times_seconds[offset_frame] + features.frame_samples / sample_rate_hz)
            offset = max(onset, min(offset, len(samples) / sample_rate_hz))
            duration = offset - onset
            strength = float(np.clip(score[frame_index], 0.0, 1.0))
            flags: list[str] = []
            if duration > 0.65:
                flags.append("long_event_possible_sustained_syllable")
                warnings.add("long_event_possible_sustained_syllable")
            if prominences[index] < 0.06:
                flags.append("weak_peak")
            if duration > 0.95 or prominences[index] < 0.025:
                confidence = "low"
            elif prominences[index] >= 0.12 and duration <= 0.45:
                confidence = "high"
            else:
                confidence = "medium"
            candidates.append(SyllableCandidate(onset, offset, duration, strength, confidence, tuple(flags)))
    candidates.sort(key=lambda item: item.onset_seconds)
    # Guard against adjacent peaks from one sustained vowel. The stronger
    # candidate survives only when the two estimates overlap almost entirely.
    deduped: list[SyllableCandidate] = []
    for candidate in candidates:
        if deduped and candidate.onset_seconds - deduped[-1].onset_seconds < (config.min_syllable_gap_ms / 1000.0) * 0.65:
            if candidate.strength > deduped[-1].strength:
                deduped[-1] = candidate
            continue
        deduped.append(candidate)
    candidates_before_gate = len(deduped)
    voicing_backend = "none"
    if config.vocal_gate == "pyin" and deduped:
        try:
            voiced, voiced_probability, voicing_backend = pyin_voicing(samples.astype(np.float32, copy=False), sample_rate_hz)
            indices = nearest_pitch_frames(np.array([c.onset_seconds for c in deduped]), len(voiced_probability), sample_rate_hz)
            kept: list[SyllableCandidate] = []
            for candidate, frame_index in zip(deduped, indices):
                probability = float(voiced_probability[frame_index])
                if voiced[frame_index] and np.isfinite(probability) and probability >= config.pyin_min_probability:
                    kept.append(candidate)
            if not kept:
                warnings.add("pyin_gate_removed_all_candidates")
            elif len(kept) < max(1, int(round(candidates_before_gate * 0.50))):
                warnings.add("pyin_gate_removed_many_candidates")
            deduped = kept
        except ImportError:
            voicing_backend = "unavailable"
            warnings.add("pyin_gate_unavailable")
        except Exception:
            # Keep the deterministic baseline when the optional pitch route
            # cannot process a particular WAV, and expose the fallback.
            voicing_backend = "failed"
            warnings.add("pyin_gate_failed")
    return DetectionResult(tuple(deduped), features, threshold, int(mask.sum()), tuple(sorted(warnings)), config.vocal_gate, candidates_before_gate, voicing_backend)
