"""JSON CLI for Flow Score operations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .core import OPERATIONS, execute
from .score import write_new


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="flow-score")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, operation in OPERATIONS.items():
        sub = commands.add_parser(name, help=operation.description, description=operation.description)
        sub.add_argument("--input", metavar="JSON", help="UTF-8 request file. Use - for standard input.")
        sub.add_argument("--output", metavar="JSON", help="New file for the UTF-8 response.")
    args = parser.parse_args(argv)
    try:
        if args.output and Path(args.output).exists():
            raise ValueError("Response --output must be a new file")
        model_command_defaults = args.input is None and args.command in {"model-status", "model-download"}
        if args.input is None and args.command in {"schema", "capabilities"}:
            request = {}
        elif model_command_defaults and sys.stdin.isatty():
            request = {}
        else:
            source = (Path(args.input).read_text(encoding="utf-8-sig")
                      if args.input and args.input != "-" else sys.stdin.buffer.read().decode("utf-8-sig"))
            request = json.loads(source if source.strip() or not model_command_defaults else "{}")
        artifact_fields = {"render": "output_path", "singing-render": "output_path",
                           "export-prosody": "output_path", "analyze-prosody": "output_path",
                           "gen2-render": "output_path", "gen2-analyze": "analysis_path",
                           "gen3-render": "output_path", "gen3-analyze": "analysis_path",
                           "gen3-export": "output_path", "gen3-new": "project_path", "gen3-import": "project_path"}
        artifact_field = artifact_fields.get(args.command)
        artifact = request.get(artifact_field) if artifact_field and isinstance(request, dict) else None
        if args.output and isinstance(artifact, str) and Path(args.output).resolve() == Path(artifact).resolve():
            raise ValueError(f"Response --output and artifact {artifact_field} must be different files")
        response = execute(args.command, request)
        output = json.dumps(response, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if args.output and (response["ok"] or not args.command.startswith("gen3-")):
            write_new(Path(args.output), output.encode("utf-8"))
        else:
            print(output, end="")
        return 0 if response["ok"] else 2
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": {"code": "cli_io", "message": str(exc)}},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
