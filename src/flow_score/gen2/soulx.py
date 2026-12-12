"""Project a Gen 2 score plan onto SoulX-Singer's native note clock."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import re
from typing import Literal

import numpy as np
from pydantic import Field

from .. import singing
from ..score import Data, audio_asset, write_new
from .plan import RenderPlan, plan_hash

_FRAME_MS = 1000 * singing.HOP // singing.SINGER_RATE
_ARPABET = re.compile(r"[A-Z]+[012]?")


class SoulXOptions(Data):
    reference: Literal["en_prompt", "en_target"] = "en_target"
    grouping: Literal["continuous", "phrases"] = "continuous"
    steps: int = Field(default=32, ge=1, le=128, strict=True)
    cfg: float = Field(default=3.0, ge=0, le=10)
    seed: int = Field(default=2407, ge=0, le=2**32 - 1, strict=True)

    @property
    def compact_notes(self) -> bool:
        return False


def _native_rows(plan: RenderPlan, *, compact_notes: bool = False) -> list[dict]:
    frames_per_sample = Fraction(singing.SINGER_RATE, singing.HOP * plan.clock.sample_rate_hz)
    rows = []
    note_ids = set()
    for unit in plan.units:
        phones = unit.requested.phonemes
        if unit.syllable_id is None or unit.line_id is None or not phones:
            raise ValueError(f"SoulX-Singer needs a resolved lyric syllable for {unit.id} before rendering")
        if any(not _ARPABET.fullmatch(phone) for phone in phones):
            raise ValueError(f"SoulX-Singer needs resolved English ARPAbet for {unit.id}")
        if any(pitch.note_id is None or pitch.midi_pitch is None for pitch in unit.pitches):
            raise ValueError(f"SoulX-Singer cannot use a fallback pitch in {unit.id}")
        if unit.timing_projection != "score_notes" or unit.pitches != unit.requested.pitches:
            raise ValueError(f"SoulX-Singer needs unchanged score note timing and MIDI pitches in {unit.id}")

        for pitch in unit.pitches:
            note_id = pitch.note_id
            if note_id in note_ids:
                raise ValueError(f"Duplicate SoulX-Singer note ID {note_id}")
            if pitch.midi_pitch == 0:
                raise ValueError(f"Note {note_id} needs MIDI 1–127 because SoulX-Singer reserves MIDI 0 for rests")
            if not 0 <= pitch.start_sample < pitch.end_sample <= plan.duration_samples:
                raise ValueError(f"SoulX-Singer note {note_id} falls outside the plan's sample clock")
            previous = rows[-1] if rows else None
            if previous and pitch.start_sample < previous["end_sample"]:
                raise ValueError(f"SoulX-Singer note {note_id} overlaps another note or is out of sample order")
            exact_start = pitch.start_sample * frames_per_sample
            exact_end = pitch.end_sample * frames_per_sample
            start_frame, end_frame = round(exact_start), round(exact_end)
            singing._require_note_capacity(note_id, end_frame - start_frame, phones, compact=compact_notes)

            continuation = bool(previous and previous["end_sample"] == pitch.start_sample
                                and previous["syllable_id"] == unit.syllable_id)
            if continuation and (previous["phonemes"] != phones or previous["phrase"] != unit.line_id):
                raise ValueError(f"SoulX-Singer continuation {note_id} needs the preceding syllable pronunciation and line")
            rows.append({
                "id": note_id, "unit_id": unit.id, "syllable_id": unit.syllable_id, "phrase": unit.line_id,
                "phonemes": phones, "midi_pitch": pitch.midi_pitch, "continuation": continuation,
                "start_sample": pitch.start_sample, "end_sample": pitch.end_sample,
                "start_frame": start_frame, "end_frame": end_frame,
                "start_rounding_ms": float((start_frame - exact_start) * _FRAME_MS),
                "end_rounding_ms": float((end_frame - exact_end) * _FRAME_MS),
            })
            if end_frame - start_frame < len(phones) + 3:
                rows[-1]["compact"] = True
            note_ids.add(note_id)
    return rows


def _unapplied_controls(plan: RenderPlan) -> list[dict]:
    rows = []
    for unit in plan.units:
        controls = [*unit.unapplied_controls, "phoneme_timing"]
        flow = unit.requested.flow
        if flow is not None:
            if flow.gain is not None:
                controls.append("gain")
            if flow.vowel_fraction is not None:
                controls.append("vowel_fraction")
        rows.append({"unit_id": unit.id, "controls": controls})
    return rows


def render_soulx(plan: RenderPlan, plan_sha256: str, output_path: str, options: SoulXOptions | None = None) -> dict:
    """Render a score plan as a dry mono WAV on its original sample clock."""
    if plan_hash(plan) != plan_sha256:
        raise ValueError("Render plan has changed or does not match the provided plan_sha256")
    if plan.mode != "score":
        raise ValueError("SoulX-Singer requires a plan compiled in score mode")
    path = Path(output_path)
    if path.suffix.lower() != ".wav" or path.exists():
        raise ValueError("Provide a new .wav output path")
    beat = plan.clock.beat
    if beat is not None:
        try:
            actual_beat = audio_asset(beat.path)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("Cannot verify the attached beat WAV against the pinned plan") from exc
        if actual_beat != beat or (beat.sample_rate_hz, beat.frames) != (plan.clock.sample_rate_hz, plan.duration_samples):
            raise ValueError("Attached beat does not match the plan's WAV hash or metadata")

    rate = plan.clock.sample_rate_hz
    if not 8000 <= rate <= 192000:
        raise ValueError("SoulX-Singer requires a sample rate between 8000 and 192000 Hz")
    options = options if options is not None else SoulXOptions()
    rows = _native_rows(plan, compact_notes=options.compact_notes)
    native_length = Fraction(plan.duration_samples * singing.SINGER_RATE, rate)
    runtime, ffmpeg = singing._runtime()
    segments = singing._segments(rows, round(native_length / singing.HOP), options.grouping, runtime.max_window_sec)
    native, execution = singing._render_native(
        runtime, ffmpeg, segments, options.reference, options.steps, options.cfg, options.seed, round(native_length),
        preserve_note_frames=True,
    )
    wav, pcm, clipped = singing._encode_aligned_pcm24(native, rate, plan.duration_samples)
    write_new(path, wav)
    audio = audio_asset(str(path.resolve()))
    if (audio.sample_rate_hz, audio.frames, audio.channels) != (rate, plan.duration_samples, 1):
        raise RuntimeError("The written SoulX-Singer WAV does not match the planned mono sample clock")

    return {
        "revision_sha256": plan.revision_sha256, "plan_sha256": plan_sha256, "mode": plan.mode, "backend": "soulx-singer",
        "requested": [{
            "note_id": row["id"], "unit_id": row["unit_id"], "syllable_id": row["syllable_id"], "line_id": row["phrase"],
            "midi_pitch": row["midi_pitch"], "phonemes": row["phonemes"],
            "start_sample": row["start_sample"], "end_sample": row["end_sample"],
        } for row in rows],
        "compiled": [{
            "note_id": row["id"], "unit_id": row["unit_id"], "syllable_id": row["syllable_id"],
            "midi_pitch": row["midi_pitch"], "start_frame": row["start_frame"], "end_frame": row["end_frame"],
            "start_rounding_ms": row["start_rounding_ms"], "end_rounding_ms": row["end_rounding_ms"],
            "continuation": row["continuation"],
            **({"compact": True} if row.get("compact") else {}),
        } for row in rows],
        "supported": {
            "note_frame_ms": _FRAME_MS, "note_rounding": "nearest frame, ties to even",
            "midi_pitch": "exact MIDI conditioning", "phoneme_identity": "resolved English ARPAbet",
            "generated_vocal_timing": "model interpreted", "generated_f0": "model predicted",
            "flow_timing": False, "phoneme_timing_controls": False, "vowel_fraction": False,
            "gain": False, "accent": False, "articulation_tags": False, "pitch_transposition": False, "target_f0": False,
        },
        "unapplied_controls": _unapplied_controls(plan), "diagnostics": plan.diagnostics.model_dump(mode="json"),
        "settings": options.model_dump(mode="json"), "execution": execution,
        "audio": audio.model_dump(mode="json") | {
            "subtype": "PCM_24", "start_sample": 0, "beat_sha256": beat.sha256 if beat else None,
            "duration_sec": audio.duration, "peak_linear": float(np.max(np.abs(pcm))),
            "rms_linear": float(np.sqrt(np.mean(pcm ** 2))), "clipped_samples": clipped,
        },
        "listening_review": "pending",
    }
