"""WAV input validation and immutable metadata extraction."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

import numpy as np
from scipy.io import wavfile

from .errors import InputValidationError


@dataclass(frozen=True)
class AudioData:
    samples: np.ndarray
    sample_rate_hz: int
    channels: int
    duration_seconds: float
    audio_sha256: str
    audio_file_name: str
    is_silent: bool


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _to_float32(samples: np.ndarray) -> np.ndarray:
    if np.issubdtype(samples.dtype, np.integer):
        info = np.iinfo(samples.dtype)
        if np.issubdtype(samples.dtype, np.unsignedinteger):
            midpoint = (float(info.max) + 1.0) / 2.0
            scale = max(midpoint, 1.0)
            return ((samples.astype(np.float64) - midpoint) / scale).astype(np.float32)
        scale = float(max(abs(info.min), info.max))
        return (samples.astype(np.float64) / scale).astype(np.float32)
    return samples.astype(np.float32, copy=False)


def read_wav(audio_path: str | Path) -> AudioData:
    """Read and validate a WAV without changing the source file.

    The analysis receives a mono derived view for stereo input, while the
    original channel count and hash stay in the result metadata.
    """

    path = Path(audio_path)
    if not path.exists():
        raise InputValidationError(f"audio file does not exist: {path}")
    if not path.is_file():
        raise InputValidationError(f"audio path is not a file: {path}")
    if path.suffix.lower() != ".wav":
        raise InputValidationError("audio input must be a WAV file")
    try:
        sample_rate, raw = wavfile.read(path)
    except Exception as exc:  # scipy exposes several decoder-specific errors
        raise InputValidationError(f"could not decode WAV: {exc}") from exc
    if not isinstance(sample_rate, (int, np.integer)) or int(sample_rate) <= 0:
        raise InputValidationError("WAV sample rate must be a positive integer")
    samples = np.asarray(raw)
    if samples.ndim not in (1, 2):
        raise InputValidationError("WAV must have one or two dimensions of samples")
    if samples.shape[0] == 0:
        raise InputValidationError("WAV contains no samples")
    converted = _to_float32(samples)
    source_peak = float(np.max(np.abs(converted)))
    if converted.ndim == 1:
        channels = 1
        mono = converted
    else:
        channels = int(converted.shape[1])
        if channels <= 0:
            raise InputValidationError("WAV contains no channels")
        mono = converted.mean(axis=1)
    if not np.isfinite(mono).all():
        raise InputValidationError("WAV contains NaN or infinite samples")
    duration = float(len(mono) / int(sample_rate))
    if duration <= 0 or not np.isfinite(duration):
        raise InputValidationError("WAV duration is invalid")
    return AudioData(
        samples=np.ascontiguousarray(mono),
        sample_rate_hz=int(sample_rate),
        channels=channels,
        duration_seconds=duration,
        audio_sha256=_sha256(path),
        audio_file_name=path.name,
        is_silent=source_peak <= 1e-8,
    )
