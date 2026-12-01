"""Deterministic frame features used by the explainable baseline detector."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import uniform_filter1d


@dataclass(frozen=True)
class FrameFeatures:
    frame_times_seconds: np.ndarray
    rms: np.ndarray
    rms_db: np.ndarray
    spectral_flux: np.ndarray
    hop_samples: int
    frame_samples: int


def _frame_signal(samples: np.ndarray, frame_samples: int, hop_samples: int) -> np.ndarray:
    if len(samples) <= frame_samples:
        count = 1
    else:
        count = int(np.ceil((len(samples) - frame_samples) / hop_samples)) + 1
    total = (count - 1) * hop_samples + frame_samples
    padded = np.pad(samples, (0, max(0, total - len(samples))))
    shape = (count, frame_samples)
    strides = (padded.strides[0] * hop_samples, padded.strides[0])
    return np.lib.stride_tricks.as_strided(padded, shape=shape, strides=strides, writeable=False)


def compute_frame_features(samples: np.ndarray, sample_rate_hz: int, frame_ms: float, hop_ms: float, *, block_frames: int = 512) -> FrameFeatures:
    if block_frames < 1:
        raise ValueError("block_frames must be positive")
    frame_samples = max(16, int(round(sample_rate_hz * frame_ms / 1000.0)))
    hop_samples = max(1, int(round(sample_rate_hz * hop_ms / 1000.0)))
    frames = _frame_signal(samples.astype(np.float32, copy=False), frame_samples, hop_samples)
    window = np.hanning(frame_samples).astype(np.float32)
    rms = np.empty(len(frames), dtype=np.float32)
    flux = np.zeros(len(frames), dtype=np.float32)
    previous_spectrum = None
    for start in range(0, len(frames), block_frames):
        end = min(start + block_frames, len(frames))
        block = frames[start:end]
        rms[start:end] = np.sqrt(np.mean(np.square(block, dtype=np.float64), axis=1)).astype(np.float32)
        magnitude = np.abs(np.fft.rfft(block * window[None, :], axis=1))
        scale = np.maximum(magnitude.sum(axis=1, keepdims=True), 1e-8)
        normalized = magnitude / scale
        if previous_spectrum is not None:
            delta = np.maximum(normalized[0] - previous_spectrum, 0.0)
            flux[start] = np.sqrt(np.sum(np.square(delta)))
        if end - start > 1:
            delta = np.diff(normalized, axis=0)
            flux[start + 1:end] = np.sqrt(np.sum(np.square(np.maximum(delta, 0.0)), axis=1)).astype(np.float32)
        previous_spectrum = normalized[-1].copy()
    # A short moving average reduces single-sample clicks while preserving
    # the syllabic envelope at the chosen hop size.
    smooth_width = max(1, int(round(35.0 / hop_ms)))
    rms = uniform_filter1d(rms, size=smooth_width, mode="nearest").astype(np.float32)
    rms_db = (20.0 * np.log10(np.maximum(rms, 1e-8))).astype(np.float32)
    times = (np.arange(len(frames), dtype=np.float64) * hop_samples / sample_rate_hz).astype(np.float64)
    return FrameFeatures(times, rms, rms_db, flux, hop_samples, frame_samples)
