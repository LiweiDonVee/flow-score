"""Freestyle Prosody Extractor public Python API."""

__version__ = "0.1.1"

from .config import AnalysisConfig, SUPPORTED_GRIDS
from .errors import AnalysisError, InputValidationError
from .pipeline import analyze, analyze_audio

__all__ = [
    "AnalysisConfig",
    "AnalysisError",
    "InputValidationError",
    "SUPPORTED_GRIDS",
    "analyze",
    "analyze_audio",
]

