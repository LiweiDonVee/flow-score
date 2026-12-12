"""Compile a monophonic note score and render it with a configured local singer."""

from __future__ import annotations

from collections import defaultdict
import io
import json
from math import gcd, log2
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, model_validator

from .lyrics import engine_for, pronounce
from .score import Clock, Data, Id, LyricLine, Score, canonical_hash, digest_file, write_new

SINGER_RATE = 24000
HOP = 480
FRAME_RATE = SINGER_RATE / HOP
REFERENCE_CHOICES = ("en_prompt", "en_target")


class SingingNote(Data):
    id: Id
    start_tick: int = Field(ge=0, strict=True)
    length_tick: int = Field(gt=0, strict=True)
    midi_pitch: int = Field(ge=1, le=127, strict=True)
    lyric: str = Field(min_length=1)
    phonemes: list[str] | None = Field(default=None, min_length=1, max_length=32)
    phrase: Id | None = None
    continuation: bool = Field(default=False, description="Sustain the preceding lyric on this adjacent note.")


class SingingScore(Data):
    schema_version: Literal["1.0"] = "1.0"
    clock: Clock
    ppq: int = Field(default=480, ge=1, le=9600, strict=True)
    notes: list[SingingNote] = Field(min_length=1)

    @model_validator(mode="after")
    def note_domain(self) -> SingingScore:
        if self.clock.bpm is None or self.clock.end is None:
            raise ValueError("A singing score needs BPM and an explicit duration or attached beat")
        ids = set()
        previous = None
        end_tick = round(self.clock.end * self.clock.bpm * self.ppq / 60)
        for note in self.notes:
            if note.id in ids:
                raise ValueError(f"Duplicate singing note ID {note.id}")
            ids.add(note.id)
            if note.start_tick + note.length_tick > end_tick:
                raise ValueError(f"Singing note {note.id} exceeds the score timeline")
            if previous and note.start_tick < previous.start_tick + previous.length_tick:
                raise ValueError(f"Singing note {note.id} is out of order or overlaps another note")
            if note.continuation and (previous is None or previous.start_tick + previous.length_tick != note.start_tick
                                      or previous.lyric != note.lyric or previous.phrase != note.phrase):
                raise ValueError(f"Singing note {note.id} must continue an adjacent note with the same lyric and phrase")
            previous = note
        return self


class SingingPlanRequest(Data):
    score: Score
    melody_ids: list[Id] | None = Field(default=None, min_length=1)
    ppq: int = Field(default=480, ge=1, le=9600, strict=True)
    pitch_projection: Literal["strict", "initial-midi"] = "strict"


class SingingRenderRequest(Data):
    singing_score: SingingScore
    output_path: str = Field(min_length=1)
    backend: Literal["soulx-singer"] = "soulx-singer"
    reference: Literal["en_prompt", "en_target"] = "en_target"
    grouping: Literal["continuous", "phrases"] = "continuous"
    sample_rate: int | None = Field(default=None, ge=8000, le=192000, strict=True)
    steps: int = Field(default=32, ge=1, le=128, strict=True)
    cfg: float = Field(default=3.0, ge=0, le=10)
    seed: int = Field(default=2407, ge=0, le=2**32-1, strict=True)


class SoulXRuntime(Data):
    python: str
    source_dir: str
    checkpoint: str
    ffmpeg: str | None = None
    max_window_sec: float = Field(default=30.0, gt=0)


def _midi(hz: float) -> float:
    return 69 + 12 * log2(hz / 440)


def plan_singing(score: Score, melody_ids: list[str] | None, ppq: int, pitch_projection: str = "strict") -> dict:
    if score.clock.bpm is None:
        raise ValueError("Set the Score BPM before compiling a singing score")
    melodies = {note.id: note for note in score.melody}
    ids = list(melodies) if melody_ids is None else melody_ids
    if not ids or len(set(ids)) != len(ids) or set(ids) - melodies.keys():
        raise ValueError("Choose unique existing melody_ids")
    lyric_links: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for tie in score.alignments:
        if tie.lyric:
            for note_id in tie.melody_ids:
                lyric_links[note_id].add((tie.lyric.line_id, tie.lyric.syllable_index))
    selected = sorted((melodies[key] for key in ids), key=lambda note: (note.start_sec, note.id))
    lines = {line.id: line for line in score.lyrics}
    engine = engine_for(score)
    pronunciations = {}
    notes, rounding, projected = [], [], []
    ticks_per_sec = score.clock.bpm * ppq / 60
    previous_anchor = None
    for event in selected:
        anchors = lyric_links[event.id]
        if len(anchors) != 1:
            raise ValueError(f"Melody event {event.id} needs exactly one lyric syllable; select a separately aligned note")
        anchor = line_id, index = next(iter(anchors))
        if line_id not in pronunciations:
            pronunciations[line_id] = pronounce(lines[line_id], engine)["syllables"]
        syllables = pronunciations[line_id]
        if syllables is None or index >= len(syllables):
            raise ValueError(f"Resolve the lyric syllable for melody event {event.id}")
        lexical = syllables[index]
        pitch = round(_midi(event.pitch[0].hz))
        if any(abs(_midi(point.hz) - pitch) > 0.02 for point in event.pitch):
            if pitch_projection == "strict":
                raise ValueError(f"Melody event {event.id} needs a constant semitone MIDI pitch; "
                                 "choose initial-midi to explicitly project it")
            projected.append({"id": event.id, "midi_pitch": pitch, "original_pitch_points": len(event.pitch),
                              "initial_rounding_cents": (pitch-_midi(event.pitch[0].hz))*100})
        end = event.start_sec + event.duration_sec
        start_tick, end_tick = round(event.start_sec * ticks_per_sec), round(end * ticks_per_sec)
        notes.append(SingingNote(id=event.id, start_tick=start_tick, length_tick=end_tick-start_tick,
                                 midi_pitch=pitch, lyric=lexical["word"], phonemes=lexical["phonemes"],
                                 phrase=line_id, continuation=anchor == previous_anchor))
        previous_anchor = anchor
        rounding.append({"id": event.id, "start_ms": (start_tick/ticks_per_sec-event.start_sec)*1000,
                         "end_ms": (end_tick/ticks_per_sec-end)*1000})
    clock = score.clock
    if clock.end is None:
        clock = clock.model_copy(update={"duration_sec": (notes[-1].start_tick+notes[-1].length_tick)/ticks_per_sec})
    return {"singing_score": SingingScore(clock=clock, ppq=ppq, notes=notes),
            "source_score_sha256": canonical_hash(score), "tick_rounding": rounding,
            "pitch_projection": pitch_projection, "projected_melodies": projected}


def _runtime() -> tuple[SoulXRuntime, Path]:
    config = Path(os.environ.get("FLOW_SCORE_SOULX_CONFIG") or Path.home()/".flow-score"/"soulx.json")
    if not config.is_file():
        raise RuntimeError("Configure the local SoulX-Singer runtime in ~/.flow-score/soulx.json or FLOW_SCORE_SOULX_CONFIG")
    runtime = SoulXRuntime.model_validate_json(config.read_text(encoding="utf-8-sig"))
    source = Path(runtime.source_dir)
    for name, value, is_directory in (("python", runtime.python, False), ("source_dir", runtime.source_dir, True),
                                      ("checkpoint", runtime.checkpoint, False)):
        path = Path(value)
        if not path.is_absolute() or not (path.is_dir() if is_directory else path.is_file()):
            raise RuntimeError(f"SoulX-Singer {name} needs an existing absolute local path")
    if not (source/"soulxsinger"/"config"/"soulxsinger.yaml").is_file():
        raise RuntimeError("SoulX-Singer source_dir does not contain the upstream model config")
    ffmpeg = Path(runtime.ffmpeg or shutil.which("ffmpeg") or "")
    if not ffmpeg.is_absolute() or not ffmpeg.is_file():
        raise RuntimeError("Provide the local FFmpeg executable in the SoulX-Singer config or on PATH")
    return runtime, ffmpeg


def singing_capabilities() -> dict:
    info = {"backend": "soulx-singer", "input": "monophonic MIDI notes and English lyric syllables",
            "references": list(REFERENCE_CHOICES), "native_sample_rate_hz": SINGER_RATE, "conditioning_frame_ms": 20}
    try:
        runtime, _ = _runtime()
    except (ValueError, OSError, RuntimeError) as exc:
        return info | {"status": "unconfigured", "reason": str(exc)}
    return info | {"status": "paths_configured", "max_window_sec": runtime.max_window_sec}


def _minimum_frames(phonemes: list[str], compact: bool) -> int:
    # Keep a distinct onset marker and at least one frame per phone.
    if compact and sum(p.endswith(("0", "1", "2")) for p in phonemes) == 1:
        return len(phonemes) + 1
    return len(phonemes) + 3


def _require_note_capacity(note_id: str, frames: int, phonemes: list[str], *, compact: bool = False) -> None:
    if frames < _minimum_frames(phonemes, compact):
        raise ValueError(f"Note {note_id} is too short for its pronunciation on SoulX-Singer's 20 ms grid")


def _note_rows(score: SingingScore) -> list[dict]:
    from .lyrics import get_mumble

    seconds_per_tick = 60/(score.clock.bpm*score.ppq)
    rows = []
    phones_by_lyric = {}
    for note in score.notes:
        phones = note.phonemes
        if note.continuation and phones is None:
            phones = rows[-1]["phonemes"]
        if phones is None:
            if note.lyric not in phones_by_lyric:
                line = pronounce(LyricLine(id="note", text=note.lyric), get_mumble().engine)
                if line["syllable_count"] != 1:
                    raise ValueError(f"Note {note.id} needs one resolved English syllable or explicit phonemes")
                phones_by_lyric[note.lyric] = line["syllables"][0]["phonemes"]
            phones = phones_by_lyric[note.lyric]
        if note.continuation and phones != rows[-1]["phonemes"]:
            raise ValueError(f"Continuation note {note.id} must use the preceding pronunciation")
        if not note.lyric.strip() or any(not phone.isascii() or not phone[:1].isalpha()
                                         or not phone.isalnum() or phone != phone.upper() for phone in phones):
            raise ValueError(f"Note {note.id} needs a lyric and uppercase ARPAbet tokens with vowel stress digits")
        start = note.start_tick*seconds_per_tick
        end = (note.start_tick+note.length_tick)*seconds_per_tick
        begin_frame, end_frame = round(start*FRAME_RATE), round(end*FRAME_RATE)
        _require_note_capacity(note.id, end_frame-begin_frame, phones)
        rows.append({"id": note.id, "midi_pitch": note.midi_pitch, "lyric": note.lyric, "phonemes": phones,
                     "phrase": note.phrase, "continuation": note.continuation,
                     "start_sec": start, "end_sec": end, "start_frame": begin_frame, "end_frame": end_frame,
                     "start_rounding_ms": (begin_frame/FRAME_RATE-start)*1000,
                     "end_rounding_ms": (end_frame/FRAME_RATE-end)*1000})
    return rows


def _window(rows, i, j, end_frame):
    """Base window in absolute frame space, with room for the adjacent window."""
    start = max(0, rows[i]["start_frame"] - 10)
    stop = min(end_frame, rows[j-1]["end_frame"] + 12)
    if i:
        start = max(start, (rows[i-1]["end_frame"] + rows[i]["start_frame"]) // 2)
    if j < len(rows):
        stop = min(stop, (rows[j-1]["end_frame"] + rows[j]["start_frame"]) // 2)
    return start, stop


def _auto_cuts(rows, end_frame, limit_sec):
    """Fewest bounded windows, preferring rests, then lyric boundaries, then balanced loads."""
    n = len(rows)
    limit = int(limit_sec * FRAME_RATE)
    edges = [0] + [i for i in range(1, n) if not rows[i]["continuation"] and (
        rows[i]["start_frame"] > rows[i-1]["end_frame"] or rows[i]["phrase"] != rows[i-1]["phrase"]
    )] + [n]
    costs = {0: (0, 0, 0, 0)}
    previous = {}
    for k, j in enumerate(edges[1:], 1):
        for index in range(k-1, -1, -1):
            i = edges[index]
            start, stop = _window(rows, i, j, end_frame)
            length = stop - start
            if length > limit:
                break
            if i not in costs:
                continue
            windows, joined, inline, squared = costs[i]
            cost = (windows + 1, joined + int(i > 0 and rows[i]["start_frame"] == rows[i-1]["end_frame"]),
                    inline + int(i > 0 and rows[i]["phrase"] == rows[i-1]["phrase"]), squared + length**2)
            if j not in costs or cost < costs[j]:
                costs[j], previous[j] = cost, i
    if n not in costs:
        # Return the actual overlong group for the compiler's blocking diagnostic.
        return edges
    cuts = [n]
    while cuts[-1]:
        cuts.append(previous[cuts[-1]])
    return cuts[::-1]


def _segments(rows: list[dict], end_frame: int, grouping: str, limit_sec: float, *,
              validate_limit: bool = True) -> list[dict]:
    if grouping == "auto":
        cuts = _auto_cuts(rows, end_frame, limit_sec)
    elif grouping == "phrases":
        cuts = [0] + [i for i in range(1, len(rows)) if rows[i-1]["phrase"] != rows[i]["phrase"]] + [len(rows)]
    else:
        cuts = [0, len(rows)]
    result = []
    for i, j in zip(cuts, cuts[1:]):
        start, stop = _window(rows, i, j, end_frame)
        if validate_limit and (stop-start)/FRAME_RATE > limit_sec:
            raise ValueError(f"SoulX-Singer window exceeds the host's {limit_sec:g} second limit; choose shorter phrase groups")
        result.append({"start_frame": start, "end_frame": stop, "notes": rows[i:j]})
    if grouping == "auto":
        # Keep each model context intact. Extra SP tokens can delay the next attack.
        # Only taper in an existing rest, on the two sides of a shared cut.
        for left, right in zip(result, result[1:]):
            cut = left["end_frame"]
            if cut != right["start_frame"]:
                continue
            a, b = left["notes"][-1]["end_frame"], right["notes"][0]["start_frame"]
            if a < cut:
                left["rest_fade_out_frames"] = min(2, cut-a)
            if cut < b:
                right["rest_fade_in_frames"] = min(2, b-cut)
    return result


def _render_native(runtime: SoulXRuntime, ffmpeg: Path, segments: list[dict],
                   reference: str, steps: int, cfg: float, seed: int, frames: int, *,
                   preserve_note_frames: bool = False):
    import soundfile as sf

    with TemporaryDirectory(prefix="flow-score-soulx-") as temporary:
        work = Path(temporary)
        worker = Path(__file__).with_name("_soulx_worker.py")
        payload = runtime.model_dump() | {"ffmpeg": str(ffmpeg), "segments": segments, "reference": reference,
                                         "steps": steps, "cfg": cfg, "seed": seed, "samples": frames}
        if preserve_note_frames:
            payload["preserve_note_frames"] = True
        env = os.environ | {"PYTHONUTF8": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1", "HF_HOME": temporary,
                            "TEMP": temporary, "TMP": temporary, "TMPDIR": temporary,
                            "NUMBA_CACHE_DIR": temporary, "TORCH_HOME": temporary, "CUDA_CACHE_PATH": temporary}
        for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
            env.pop(name, None)
        try:
            child = subprocess.run([runtime.python, "-I", "-B", str(worker)], cwd=work, env=env,
                                   input=json.dumps(payload), encoding="utf-8", errors="replace",
                                   capture_output=True, timeout=240, check=False,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Local SoulX-Singer render timed out") from exc
        if child.returncode:
            message = child.stderr.strip().splitlines()
            raise RuntimeError("Local SoulX-Singer failed: " + (message[-1][:800] if message else f"exit {child.returncode}"))
        try:
            receipt = json.loads((work/"receipt.json").read_text(encoding="utf-8"))
            samples, rate = sf.read(work/"native.wav", dtype="float32")
        except (ValueError, OSError, RuntimeError) as exc:
            raise RuntimeError("Local SoulX-Singer did not produce a complete render receipt and WAV") from exc
        if rate != SINGER_RATE or samples.shape != (frames,):
            raise RuntimeError("Local SoulX-Singer WAV does not match the requested native sample clock")
        return samples, receipt


def _encode_aligned_pcm24(native, rate: int, frames: int):
    import numpy as np
    from scipy.signal import resample_poly
    import soundfile as sf

    if not np.isfinite(native).all() or not np.any(native):
        raise RuntimeError("SoulX-Singer returned silence or non-finite samples")
    common = gcd(SINGER_RATE, rate)
    scaled = resample_poly(native, rate//common, SINGER_RATE//common) if rate != SINGER_RATE else native
    aligned = np.pad(scaled[:frames], (0, max(0, frames-len(scaled))))
    stream = io.BytesIO()
    sf.write(stream, aligned, rate, format="WAV", subtype="PCM_24")
    wav = stream.getvalue()
    pcm, _ = sf.read(io.BytesIO(wav))
    return wav, pcm, int(np.count_nonzero(np.abs(aligned)>1))


def render_singing(singing_score: SingingScore, output_path: str, backend: str, reference: str, grouping: str,
                   sample_rate: int | None, steps: int, cfg: float, seed: int) -> dict:
    import numpy as np

    from .preview import _measure_pitch

    path = Path(output_path)
    if path.suffix.lower() != ".wav" or path.exists():
        raise ValueError("Provide a new .wav output path")
    clock = singing_score.clock
    if clock.beat and digest_file(clock.beat.path) != clock.beat.sha256:
        raise ValueError("Attached beat does not match the singing score's WAV hash")
    rate = sample_rate or (clock.beat.sample_rate_hz if clock.beat else 44100)
    if not 8000 <= rate <= 192000 or (clock.beat and rate != clock.beat.sample_rate_hz):
        raise ValueError("Use 8000–192000 Hz and match the attached beat's sample rate")
    rows = _note_rows(singing_score)
    runtime, ffmpeg = _runtime()
    segments = _segments(rows, round(clock.end*FRAME_RATE), grouping, runtime.max_window_sec)
    native, execution = _render_native(runtime, ffmpeg, segments, reference, steps, cfg, seed, round(clock.end*SINGER_RATE))
    frames = clock.beat.frames if clock.beat else round(clock.end*rate)
    wav, pcm, clipped_samples = _encode_aligned_pcm24(native, rate, frames)
    readback = []
    for row in rows:
        midpoint = (row["start_sec"]+row["end_sec"])/2
        a, b = round(max(row["start_sec"], midpoint-.04)*rate), round(min(row["end_sec"], midpoint+.04)*rate)
        estimate = _measure_pitch(pcm[a:b], rate)
        target = 440 * 2**((row["midi_pitch"]-69)/12)
        readback.append({"id": row["id"], "measured_midpoint_hz": estimate, "target_hz": target,
                         "midpoint_error_cents": 1200*log2(estimate/target) if estimate else None})
    write_new(path, wav)
    return {"backend": backend, "singing_score": singing_score, "requested": rows,
            "supported": {"note_frame_ms": 20, "generated_vocal_timing": "model interpreted",
                          "generated_f0": "model predicted", "phoneme_timing_controls": False,
                          "pitch_transposition": False, "target_f0": False},
            "settings": {"reference": reference, "grouping": grouping, "steps": steps, "cfg": cfg, "seed": seed},
            "execution": execution, "readback": readback,
            "measurement_method": "Short-window autocorrelation at written note midpoints; listening pending",
            "audio": {"path": output_path, "sha256": digest_file(path), "sample_rate_hz": rate,
                      "frames": frames, "channels": 1, "start_sec": 0, "duration_sec": frames/rate,
                      "beat_sha256": clock.beat.sha256 if clock.beat else None,
                      "peak_linear": float(np.max(np.abs(pcm))), "clipped_samples": clipped_samples},
            "listening_review": "pending"}
