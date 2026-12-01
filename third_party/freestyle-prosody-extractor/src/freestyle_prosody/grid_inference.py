"""BPM grid inference that preserves measured onset times."""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .config import SUPPORTED_GRIDS


@dataclass(frozen=True)
class GridInference:
    selected_grid: str | None
    confidence: str
    warnings: tuple[str, ...]
    candidate_scores: dict[str, float]


def _step_seconds(bpm: float, subdivisions_per_beat: int) -> float:
    return 60.0 / bpm / subdivisions_per_beat


def infer_grid(onsets: list[float] | tuple[float, ...], bpm: float, beat_zero_seconds: float, requested_grid: str) -> GridInference:
    if requested_grid != "auto":
        return GridInference(requested_grid, "high", (), {requested_grid: 0.0})
    if not onsets:
        return GridInference(None, "uncertain", ("grid_undetermined_no_syllables",), {})
    times = np.asarray(onsets, dtype=np.float64)
    scores: dict[str, float] = {}
    for name, subdivisions in SUPPORTED_GRIDS.items():
        step = _step_seconds(bpm, subdivisions)
        phase = (times - beat_zero_seconds) / step
        deviations = np.abs(phase - np.round(phase))
        # Finer grids are nested inside coarser grids. A small complexity
        # penalty makes an exactly regular eighth-note phrase prefer 1/8 over
        # the equally exact 1/16 interpretation, without hiding genuine
        # timing evidence for a finer grid.
        scores[name] = float(np.median(deviations) + 0.25 * np.mean(deviations) + subdivisions * 0.003)
    ranked = sorted(scores.items(), key=lambda item: item[1])
    selected, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else best
    raw_deviation = max(0.0, best - SUPPORTED_GRIDS[selected] * 0.003)
    margin = second - best
    warnings: list[str] = []
    if raw_deviation <= 0.08 and margin >= 0.015:
        confidence = "high"
    elif raw_deviation <= 0.16 and margin >= 0.005:
        confidence = "medium"
    else:
        confidence = "low"
        warnings.append("grid_ambiguous_or_loose")
    return GridInference(selected, confidence, tuple(warnings), scores)


def map_onset(onset_seconds: float, bpm: float, beat_zero_seconds: float, grid: str | None, confidence: str) -> dict[str, object] | None:
    if grid is None:
        return None
    subdivisions = SUPPORTED_GRIDS[grid]
    step = _step_seconds(bpm, subdivisions)
    relative = onset_seconds - beat_zero_seconds
    step_index = int(round(relative / step))
    grid_time = beat_zero_seconds + step_index * step
    beat_index = math.floor(step_index / subdivisions)
    return {
        "beat_index": int(beat_index),
        "subdivision": grid,
        "step_index": step_index,
        "grid_time_seconds": float(grid_time),
        "deviation_seconds": float(onset_seconds - grid_time),
        "status": "estimated" if confidence in {"high", "medium"} else "uncertain",
    }
