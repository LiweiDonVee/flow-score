"""Stable command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from time import perf_counter

from . import __version__
from .config import AnalysisConfig, SUPPORTED_GRIDS, SUPPORTED_VOCAL_GATES
from .errors import AnalysisError
from .pipeline import analyze


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="freestyle-prosody", description="Analyze a complete vocal WAV into a prosody JSON reference.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    analyze_parser = subparsers.add_parser("analyze", help="analyze WAV and write JSON")
    analyze_parser.add_argument("--audio", required=True, type=Path, help="input WAV")
    analyze_parser.add_argument("--bpm", required=True, type=float, help="constant project BPM")
    analyze_parser.add_argument("--grid", default="auto", choices=["auto", *SUPPORTED_GRIDS], help="auto or explicit rhythmic subdivision")
    analyze_parser.add_argument("--beat-zero-seconds", type=float, default=0.0, help="project beat zero in the export timeline")
    analyze_parser.add_argument("--profile", default="default", help="named analysis profile recorded in output")
    analyze_parser.add_argument("--vocal-gate", default="none", choices=sorted(SUPPORTED_VOCAL_GATES), help="optional pitch-confidence gate; pyin requires librosa")
    analyze_parser.add_argument("--pyin-min-probability", type=float, default=0.30, help="minimum pYIN voiced probability when --vocal-gate pyin is used")
    analyze_parser.add_argument("--output", type=Path, help="output JSON path (defaults to <audio>.prosody.json)")
    config_parser = subparsers.add_parser("config", help="show validated effective configuration")
    config_parser.add_argument("--bpm", required=True, type=float)
    config_parser.add_argument("--grid", default="auto", choices=["auto", *SUPPORTED_GRIDS])
    config_parser.add_argument("--beat-zero-seconds", type=float, default=0.0)
    config_parser.add_argument("--profile", default="default")
    config_parser.add_argument("--vocal-gate", default="none", choices=sorted(SUPPORTED_VOCAL_GATES))
    config_parser.add_argument("--pyin-min-probability", type=float, default=0.30)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "config":
            config = AnalysisConfig(
                args.bpm,
                args.beat_zero_seconds,
                args.grid,
                args.profile,
                vocal_gate=args.vocal_gate,
                pyin_min_probability=args.pyin_min_probability,
            )
            print(json.dumps(config.to_dict(), ensure_ascii=False, indent=2))
            return 0
        began = perf_counter()
        result = analyze(
            args.audio,
            args.bpm,
            grid=args.grid,
            beat_zero_seconds=args.beat_zero_seconds,
            output_path=args.output,
            profile=args.profile,
            vocal_gate=args.vocal_gate,
            pyin_min_probability=args.pyin_min_probability,
        )
        destination = args.output or args.audio.with_suffix(".prosody.json")
        print(f"analysis complete: {result['summary']['syllable_count_total']} syllables in {result['summary']['phrase_count']} phrases")
        print(f"output: {destination}")
        print(f"elapsed: {perf_counter() - began:.3f} s")
        return 0
    except AnalysisError as exc:
        print(f"error[{exc.code}]: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError) as exc:
        print(f"error[analysis_error]: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
