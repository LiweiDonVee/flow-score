"""Output schema validation kept close to the public API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import OutputValidationError

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - dependency is declared in pyproject
    Draft202012Validator = None  # type: ignore[assignment,misc]


SCHEMA_VERSION = "1.0.0"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "prosody-output.schema.json"


def validate_result(result: dict[str, Any]) -> None:
    if Draft202012Validator is None:
        return
    schema = _inline_schema()
    errors = sorted(Draft202012Validator(schema).iter_errors(result), key=lambda error: list(error.path))
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.path) or "root"
        raise OutputValidationError(f"schema validation failed at {location}: {first.message}")


def _inline_schema() -> dict[str, Any]:
    # The checked-in JSON file is the human-facing copy. Keeping a small
    # runtime copy avoids a package install depending on the repository cwd.
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["schema_version", "tool", "source", "analysis", "phrases", "summary"],
        "properties": {
            "schema_version": {"const": SCHEMA_VERSION},
            "tool": {"type": "object", "required": ["name", "version"], "properties": {"name": {"const": "freestyle-prosody-extractor"}, "version": {"type": "string"}}, "additionalProperties": False},
            "source": {"type": "object", "required": ["audio_file_name", "audio_sha256", "duration_seconds", "sample_rate_hz", "channels", "bpm", "beat_zero_seconds", "timebase"], "properties": {"audio_file_name": {"type": "string"}, "audio_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "duration_seconds": {"type": "number", "minimum": 0}, "sample_rate_hz": {"type": "integer", "minimum": 1}, "channels": {"type": "integer", "minimum": 1}, "bpm": {"type": "number", "exclusiveMinimum": 0}, "beat_zero_seconds": {"type": "number"}, "timebase": {"const": "seconds_from_export_start"}}, "additionalProperties": False},
            "analysis": {"type": "object", "required": ["profile", "grid_mode", "requested_grid", "selected_grid", "grid_confidence", "parameters", "warnings", "diagnostics"], "properties": {"profile": {"type": "string"}, "grid_mode": {"enum": ["auto", "fixed"]}, "requested_grid": {"type": ["string", "null"]}, "selected_grid": {"type": ["string", "null"]}, "grid_confidence": {"enum": ["high", "medium", "low", "uncertain"]}, "parameters": {"type": "object"}, "warnings": {"type": "array", "items": {"type": "string"}}, "diagnostics": {"type": "object"}}, "additionalProperties": False},
            "phrases": {"type": "array", "items": {"$ref": "#/$defs/phrase"}},
            "summary": {"type": "object", "required": ["syllable_count_total", "phrase_count", "uncertain_syllable_count", "status"], "properties": {"syllable_count_total": {"type": "integer", "minimum": 0}, "phrase_count": {"type": "integer", "minimum": 0}, "uncertain_syllable_count": {"type": "integer", "minimum": 0}, "status": {"enum": ["complete", "complete_with_warnings", "silent", "failed"]}}, "additionalProperties": False},
        },
        "$defs": {
            "phrase": {"type": "object", "required": ["id", "start_seconds", "end_seconds", "syllable_count", "boundary_status", "syllables"], "properties": {"id": {"type": "string"}, "start_seconds": {"type": "number", "minimum": 0}, "end_seconds": {"type": "number", "minimum": 0}, "syllable_count": {"type": "integer", "minimum": 0}, "boundary_status": {"const": "estimated"}, "syllables": {"type": "array", "items": {"$ref": "#/$defs/syllable"}}}, "additionalProperties": False},
            "syllable": {"type": "object", "required": ["index", "onset_seconds", "offset_seconds", "duration_seconds", "grid_position", "stress", "confidence", "flags"], "properties": {"index": {"type": "integer", "minimum": 0}, "onset_seconds": {"type": "number", "minimum": 0}, "offset_seconds": {"type": ["number", "null"], "minimum": 0}, "duration_seconds": {"type": ["number", "null"], "minimum": 0}, "grid_position": {"type": ["object", "null"]}, "stress": {"enum": ["strong", "neutral", "weak", "unknown"]}, "confidence": {"enum": ["high", "medium", "low", "uncertain"]}, "flags": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False},
        },
        "additionalProperties": False,
    }
