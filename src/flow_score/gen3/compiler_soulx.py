"""Native SoulX score conditioning. No synthesis, inference, or automatic retiming."""

from __future__ import annotations

from fractions import Fraction
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from .. import singing
from .._soulx_worker import make_metadata
from ..gen2.document import _hash
from ..gen2.soulx import SoulXOptions as NativeOptions, _ARPABET, _FRAME_MS


class SoulXOptions(NativeOptions):
    grouping: Literal["auto", "continuous", "phrases"] = Field(
        default="auto", description="Auto fits the fewest windows at rests or line breaks, keeping tied notes together.")
    short_notes: Literal["compact", "strict"] = Field(
        default="compact", description="Compact spends fewer frames on separators. It never drops a phone or moves a note. "
        "Strict requires the native separator budget.")

    @property
    def compact_notes(self) -> bool:
        return self.short_notes == "compact"


def _limits(issues):
    """Offline planning uses the same default as the local render process."""
    try:
        runtime, _ = singing._runtime()
    except (OSError, ValueError, RuntimeError):
        limit = singing.SoulXRuntime.model_fields["max_window_sec"].default
        issues.append(dict(severity="warning", code="runtime_unconfigured",
                           message="Runtime paths unavailable. Using default window limit without model inventory."))
        return "unconfigured", limit, None
    path = Path(runtime.source_dir) / "soulxsinger" / "utils" / "phoneme" / "phone_set.json"
    try:
        inventory = set(json.loads(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, TypeError):
        issues.append(dict(severity="error", code="inventory_unavailable",
                           message="Cannot read the configured SoulX-Singer phone inventory."))
        return "inventory_unavailable", runtime.max_window_sec, None
    return "paths_configured", runtime.max_window_sec, inventory


def _tolerance(rows, duration, scale):
    """Minimize exact frame error, then moved boundaries, with phrase edges pinned."""
    groups = []
    for row in rows:
        if (not groups or groups[-1][-1]["phrase"] != row["phrase"]
                or groups[-1][-1]["end_sample"] != row["start_sample"]):
            groups.append([])
        groups[-1].append(row)

    # Exact common integer clock, including rates such as 11025 Hz.
    sample, frame = scale.numerator, scale.denominator

    def bounds(group, budget):
        earliest = group[0]["start_frame"]
        if abs(earliest * frame - group[0]["start_sample"] * sample) > budget:
            return None
        limits = [(earliest, earliest)]
        for i, row in enumerate(group):
            target = row["end_sample"] * sample
            earliest = max(earliest + row["required_frames"], -((budget-target)//frame))
            latest = (target + budget)//frame
            if i + 1 == len(group):
                earliest = max(earliest, row["end_frame"])
                latest = min(latest, row["end_frame"])
            if earliest > latest:
                return None
            limits.append((earliest, latest))
        return limits

    result = {"applied": False, "scope": "note_capacity_only", "frame_ms": _FRAME_MS,
              "locked": "nearest frame at line and rest boundaries"}
    lo, hi = 0, duration * sample + frame
    if any(bounds(g, hi) is None for g in groups):
        return result | {"feasible": False}
    while lo < hi:
        mid = (lo + hi) // 2
        if any(bounds(g, mid) is None for g in groups):
            lo = mid + 1
        else:
            hi = mid

    def place(group):
        # At a fixed end, the minimum cost predecessor is a prefix minimum.
        # Ties after the requested objectives prefer lower total absolute error.
        limits = bounds(group, lo)
        costs = {group[0]["start_frame"]: (0, 0)}
        parents = []
        for row, (first, last) in zip(group, limits[1:]):
            candidates = iter(costs)
            prev, best = next(candidates, None), None
            layer, links = {}, {}
            for end in range(first, last + 1):
                while prev is not None and prev + row["required_frames"] <= end:
                    if best is None or costs[prev] < costs[best]:
                        best = prev
                    prev = next(candidates, None)
                changed, error = costs[best]
                layer[end] = (changed + (end != row["end_frame"]),
                              error + abs(end * frame - row["end_sample"] * sample))
                links[end] = best
            costs = layer
            parents.append(links)
        path = [group[-1]["end_frame"]]
        for links in reversed(parents):
            path.append(links[path[-1]])
        return path[::-1]

    changes, moved, max_shift, max_frames = [], 0, 0, 0
    for group in groups:
        points = place(group)
        for row, start, end in zip(group, points, points[1:]):
            if (start, end) == (row["start_frame"], row["end_frame"]):
                continue
            # Snapping an unchanged endpoint may overlap its untouched neighbour.
            a = row["start_sample"] if start == row["start_frame"] else round(start / scale)
            b = row["end_sample"] if end == row["end_frame"] else round(end / scale)
            moved += end != row["end_frame"]
            max_frames = max(max_frames, abs(end-row["end_frame"]))
            max_shift = max(max_shift, abs(a-row["start_sample"]), abs(b-row["end_sample"]))
            changes.append(dict(note_id=row["id"], start_frame=start, end_frame=end, start_sample=a, end_sample=b))
    return result | {"feasible": True, "minimum_max_error_samples": lo / sample,
                     "minimum_max_error_ms": lo * _FRAME_MS / frame, "moved_boundary_count": moved,
                     "suggested_max_shift_frames": max_frames, "suggested_max_shift_samples": max_shift,
                     "suggested_changes": changes}


def project(units, rate: int, duration: int, options: SoulXOptions, issues: list) -> dict:
    status, limit, inventory = _limits(issues)
    scale = Fraction(singing.SINGER_RATE, singing.HOP * rate)
    length = round(duration * scale)
    rows, errors = [], []
    unit_effects = {}
    settings = options.model_dump(mode="json")
    # Only the actual window boundaries and metadata reach inference.
    inference = options.model_dump(mode="json", exclude={"grouping", "short_notes"})
    for unit in units:
        target = unit["target"]
        phones = target["phonemes"]
        invalid = [term for term in phones if not _ARPABET.fullmatch(term)
                   or (inventory is not None and "en_" + term not in inventory)]
        if invalid:
            issues.append(dict(severity="error", code="unsupported_phonemes", unit_id=unit["unit_id"],
                               message="SoulX-Singer requires supported English ARPAbet.", phonemes=invalid))
        notes = []
        for pitch in target["pitches"]:
            start, end = pitch["start_sample"], pitch["end_sample"]
            a, b = round(start * scale), round(end * scale)
            left, right = float((a - start * scale) * _FRAME_MS), float((b - end * scale) * _FRAME_MS)
            errors.extend((abs(left), abs(right)))
            required = singing._minimum_frames(phones, options.compact_notes)
            native = len(phones) + 3
            compact = required <= b - a < native
            key = dict(note_id=pitch["note_id"], unit_id=unit["unit_id"])
            if not pitch["midi_pitch"]:
                issues.append(dict(**key, severity="error", code="reserved_pitch",
                                   message="SoulX-Singer reserves MIDI 0 for rests."))
            if b - a < required:
                issues.append(dict(**key, severity="error", code="note_too_short",
                                   message="Pronunciation does not fit on the 20 ms grid.",
                                   frames=b-a, required_frames=required, deficit_frames=required-(b-a)))
            continuation = bool(rows and rows[-1]["end_sample"] == start
                                and rows[-1]["syllable_id"] == unit["syllable_id"])
            note = dict(midi_pitch=pitch["midi_pitch"], continuation=continuation, start_frame=a, end_frame=b)
            if compact:
                note["compact"] = True
            rows.append(dict(**note, id=pitch["note_id"], unit_id=unit["unit_id"], syllable_id=unit["syllable_id"],
                             phrase=unit["line_id"], start_sample=start, end_sample=end, phonemes=phones,
                             required_frames=required))
            notes.append(dict(**note, note_id=pitch["note_id"], frames=b-a, required_frames=required,
                              native_required_frames=native,
                              start_rounding_ms=left, end_rounding_ms=right))
        unit["backend_input"] = dict(phonemes=phones, notes=notes)
        unit_effects[unit["unit_id"]] = _hash([inference, phones, [
            [n["midi_pitch"], n["continuation"], n["start_frame"], n["end_frame"]]
            + (["compact-v1"] if n.get("compact") else []) for n in notes
        ]])

    windows, inputs = [], []
    if rows:
        for segment in singing._segments(rows, length, options.grouping, limit, validate_limit=False):
            start, end = segment["start_frame"], segment["end_frame"]
            window = dict(start_frame=start, end_frame=end, duration_sec=(end-start)/singing.FRAME_RATE,
                          first_note_id=segment["notes"][0]["id"], last_note_id=segment["notes"][-1]["id"])
            fades = {k: segment[k] for k in ("rest_fade_in_frames", "rest_fade_out_frames") if k in segment}
            window.update(fades)
            if window["duration_sec"] > limit:
                issues.append(dict(**window, severity="error", code="window_too_long", limit_sec=limit,
                                   message="SoulX-Singer window exceeds the configured limit. Use shorter phrases."))
            windows.append(window)
            inputs.append([start, end, make_metadata(segment)])
            compact_indices = [i for i, note in enumerate(segment["notes"]) if note.get("compact")]
            if compact_indices:
                inputs[-1].append({"compact-v1": compact_indices})
            if fades:
                inputs[-1].append({"rest-raised-cosine-v1": fades})
    compact_ids = [r["id"] for r in rows if r.get("compact")]
    summary = dict(frame_ms=_FRAME_MS, max_abs_rounding_ms=max(errors, default=0), limit_sec=limit,
                   max_window_sec=max((w["duration_sec"] for w in windows), default=0),
                   window_count=len(windows), note_count=len(rows),
                   compact_note_count=len(compact_ids),
                   short_note_count=sum(i["code"] == "note_too_short" for i in issues),
                   overlong_window_count=sum(i["code"] == "window_too_long" for i in issues))
    suggestions = {}
    if summary["short_note_count"] and all(i["code"] != "overlap" for i in issues):
        suggestions["frame_tolerance"] = _tolerance(rows, duration, scale)
    if options.grouping == "continuous" and summary["overlong_window_count"]:
        phrases = singing._segments(rows, length, "phrases", float("inf"))
        longest = max(s["end_frame"] - s["start_frame"] for s in phrases) / singing.FRAME_RATE
        suggestions["phrases"] = dict(applied=False, window_count=len(phrases), max_window_sec=longest,
                                      fits_window_limit=longest <= limit)
    return dict(settings=settings, runtime_status=status, windows=windows, summary=summary, suggestions=suggestions,
                compact_note_ids=compact_ids,
                unit_effects=unit_effects,
                effect_sha256=_hash(["soulx-singer", rate, duration, inference, inputs]) if rows else None)
