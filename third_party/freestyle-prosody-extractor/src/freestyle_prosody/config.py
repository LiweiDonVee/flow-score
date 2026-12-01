"""Validated, serializable analysis configuration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math

SUPPORTED_GRIDS: dict[str, int] = {
    "1/4": 1,
    "1/8": 2,
    "1/8T": 3,
    "1/16": 4,
    "1/16T": 6,
    "1/32": 8,
}
SUPPORTED_VOCAL_GATES = {"none", "pyin"}


@dataclass(frozen=True)
class AnalysisConfig:
    """Parameters for one deterministic analysis run.

    The detector is deliberately conservative about what it claims. The
    values below are exposed in the result so an identical run can be
    reproduced and compared.
    """

    bpm: float
    beat_zero_seconds: float = 0.0
    grid: str = "auto"
    profile: str = "default"
    frame_ms: float = 25.0
    hop_ms: float = 5.0
    min_syllable_gap_ms: float = 90.0
    min_active_ms: float = 45.0
    min_phrase_gap_seconds: float = 0.32
    active_threshold_db: float | None = None
    vocal_gate: str = "none"
    pyin_min_probability: float = 0.30

    def __post_init__(self) -> None:
        if not math.isfinite(float(self.bpm)) or float(self.bpm) <= 0:
            raise ValueError("bpm must be a finite positive number")
        if not math.isfinite(float(self.beat_zero_seconds)):
            raise ValueError("beat_zero_seconds must be finite")
        if self.grid != "auto" and self.grid not in SUPPORTED_GRIDS:
            choices = ", ".join(["auto", *SUPPORTED_GRIDS])
            raise ValueError(f"grid must be one of: {choices}")
        for name in ("frame_ms", "hop_ms", "min_syllable_gap_ms", "min_active_ms", "min_phrase_gap_seconds"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.hop_ms >= self.frame_ms:
            raise ValueError("hop_ms must be smaller than frame_ms")
        if self.active_threshold_db is not None and not math.isfinite(float(self.active_threshold_db)):
            raise ValueError("active_threshold_db must be finite when provided")
        if self.vocal_gate not in SUPPORTED_VOCAL_GATES:
            choices = ", ".join(sorted(SUPPORTED_VOCAL_GATES))
            raise ValueError(f"vocal_gate must be one of: {choices}")
        if not math.isfinite(float(self.pyin_min_probability)) or not 0.0 <= float(self.pyin_min_probability) <= 1.0:
            raise ValueError("pyin_min_probability must be between 0 and 1")

    @property
    def grid_mode(self) -> str:
        return "auto" if self.grid == "auto" else "fixed"

    def to_dict(self) -> dict[str, object]:
        return asdict(self) | {"grid_mode": self.grid_mode}
