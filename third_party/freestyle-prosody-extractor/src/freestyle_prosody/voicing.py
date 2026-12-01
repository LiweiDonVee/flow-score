"""Bounded-memory pYIN voicing for the extractor's fixed pitch settings.

Observation equations are adapted from librosa 1.0.0 core/pitch.py (ISC;
see THIRD_PARTY_NOTICES.md). This preserves the complete Viterbi sequence and
frame grid, while batching local minima and precomputing fixed priors. Other
librosa versions retain their own pyin implementation rather than receiving a
different observation model. This estimates periodic voicing, not syllables.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

FRAME_LENGTH = 2048
HOP_LENGTH = 256


def nearest_pitch_frames(onsets: np.ndarray, frame_count: int, sample_rate_hz: int) -> np.ndarray:
    """Match the old argmin grid exactly, including leftmost ties."""
    times = np.arange(frame_count, dtype=np.float64) * HOP_LENGTH / sample_rate_hz
    right = np.searchsorted(times, onsets).clip(0, frame_count - 1)
    left = np.maximum(right - 1, 0)
    return np.where(np.abs(times[left] - onsets) <= np.abs(times[right] - onsets), left, right)


@lru_cache(maxsize=4)
def _priors(period_count: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    from scipy.stats import beta, boltzmann

    thresholds = np.linspace(0, 1, 101)
    beta_probs = np.diff(beta.cdf(thresholds, 2, 18))
    ranks = np.arange(period_count + 1)[:, None]
    counts = np.arange(1, period_count + 1)[None, :]
    prior = np.zeros((period_count + 1, period_count + 1), dtype=np.float64)
    prior[:, 1:] = boltzmann.pmf(ranks, 2, counts)
    return thresholds, beta_probs, prior


def _cmndf(frames: np.ndarray, min_period: int, max_period: int) -> np.ndarray:
    import librosa

    # Within a block, contiguous time samples make FFT and cumulative sums
    # substantially cheaper than traversing the strided whole-file frame view.
    contiguous = np.ascontiguousarray(frames.T)
    acf = librosa.autocorrelate(contiguous, max_size=max_period + 1, axis=-1)
    difference = np.square(contiguous)
    np.cumsum(difference, out=difference, axis=-1)
    difference[:, 0] = 0
    difference[:, 1:max_period + 1] = 2 * (acf[:, 0:1] - acf[:, 1:max_period + 1]) - difference[:, :max_period]
    cumulative_mean = np.cumsum(difference[:, 1:max_period + 1], axis=-1) / np.arange(1, max_period + 1)[None, :]
    denominator = cumulative_mean[:, min_period - 1:max_period]
    return (difference[:, min_period:max_period + 1] / (denominator + librosa.util.tiny(denominator))).T


def _shifts(yin: np.ndarray) -> np.ndarray:
    shifts = np.zeros_like(yin)
    a = yin[2:] + yin[:-2] - 2 * yin[1:-1]
    b = (yin[2:] - yin[:-2]) / 2
    np.divide(-b, a, out=shifts[1:-1], where=np.abs(b) < np.abs(a))
    return shifts


def _observations(yin: np.ndarray, shifts: np.ndarray, sample_rate_hz: int,
                  min_period: int, fmax: float) -> tuple[np.ndarray, np.ndarray]:
    import librosa

    thresholds, beta_probs, prior_table = _priors(yin.shape[0])
    # One array call avoids a numba dispatch and type inspection per frame.
    troughs = librosa.util.localmin(yin, axis=0)
    troughs[0] = yin[0] < yin[1]
    yin_probs = np.zeros_like(yin)
    for frame in range(yin.shape[1]):
        indices = np.flatnonzero(troughs[:, frame])
        if len(indices) == 0:
            continue
        heights = yin[indices, frame]
        below = np.less.outer(heights, thresholds[1:])
        positions = np.cumsum(below, axis=0) - 1
        counts = np.count_nonzero(below, axis=0)
        prior = prior_table[np.maximum(positions, 0), counts]
        prior[~below] = 0
        probs = prior.dot(beta_probs)
        global_min = np.argmin(heights)
        below_min = np.count_nonzero(~below[global_min])
        probs[global_min] += 0.01 * np.sum(beta_probs[:below_min])
        yin_probs[indices, frame] = probs
    period, frame_index = np.nonzero(yin_probs)
    refined = min_period + period + shifts[period, frame_index]
    f0_candidates = sample_rate_hz / refined
    pitch_bins = int(np.floor(120 * np.log2(fmax / 60.0))) + 1
    bins = np.clip(np.round(120 * np.log2(f0_candidates / 60.0)), 0, pitch_bins).astype(int)
    observations = np.zeros((2 * pitch_bins, yin.shape[1]), dtype=np.float64)
    # Deliberately preserve assignment/last-wins semantics for bin collisions.
    observations[bins, frame_index] = yin_probs[period, frame_index]
    probability = np.clip(np.sum(observations[:pitch_bins], axis=0), 0, 1)
    observations[pitch_bins:] = (1 - probability) / pitch_bins
    return observations, probability


def pyin_voicing(samples: np.ndarray, sample_rate_hz: int, *, block_frames: int = 512) -> tuple[np.ndarray, np.ndarray, str]:
    """Return voiced flags, pYIN probabilities and the actual backend used.

    Only acoustic calculations are blocked. The observation sequence is decoded
    once for the complete timeline; no silence is removed and no frame restarts.
    """
    import librosa

    fmax = min(500.0, sample_rate_hz / 2.0 - 1.0)
    if librosa.__version__ != "1.0.0" or sample_rate_hz / 60.0 >= FRAME_LENGTH // 2 or fmax <= 60:
        f0, _, probability = librosa.pyin(samples, sr=sample_rate_hz, fmin=60.0, fmax=fmax,
                                         frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH, fill_na=np.nan)
        return np.isfinite(f0), probability, "librosa_reference"
    if block_frames < 1:
        raise ValueError("block_frames must be positive")
    librosa.util.valid_audio(samples)
    padded = np.pad(samples, (FRAME_LENGTH // 2, FRAME_LENGTH // 2))
    frames = librosa.util.frame(padded, frame_length=FRAME_LENGTH, hop_length=HOP_LENGTH)
    min_period = int(np.floor(sample_rate_hz / fmax))
    max_period = min(int(np.ceil(sample_rate_hz / 60.0)), FRAME_LENGTH - 1)
    pitch_bins = int(np.floor(120 * np.log2(fmax / 60.0))) + 1
    observations = np.empty((2 * pitch_bins, frames.shape[1]), dtype=np.float64)
    probability = np.empty(frames.shape[1], dtype=np.float64)
    for start in range(0, frames.shape[1], block_frames):
        end = min(start + block_frames, frames.shape[1])
        yin = _cmndf(frames[:, start:end], min_period, max_period)
        obs, prob = _observations(yin, _shifts(yin), sample_rate_hz, min_period, fmax)
        observations[:, start:end] = obs
        probability[start:end] = prob
    max_semitones_per_frame = round(35.92 * 12 * HOP_LENGTH / sample_rate_hz)
    transition = librosa.sequence.transition_local(pitch_bins, max_semitones_per_frame * 10 + 1,
                                                    window="triangle", wrap=False)
    transition = np.kron(librosa.sequence.transition_loop(2, 0.99), transition)
    states = librosa.sequence.viterbi(observations, transition,
                                      p_init=np.ones(2 * pitch_bins) / (2 * pitch_bins), transition_min_prob=1e-4)
    return states < pitch_bins, probability, "blocked_pyin_1.0.0"
