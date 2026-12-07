"""Measure dry vocal timing and pitch and make same-beat, loudness-matched comparisons."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess

import numpy as np
import soundfile as sf

from verify_release import digest


ROUTES = ("humming", "design")
MAX_DIFFERENCE_LU = 0.15
MATCH_PRECISION_LU = 0.05
PEAK_CEILING_DBTP = -0.05
HOP_MS = 10
MARGIN_MS = 150
RMS_FLOOR_DBFS = -60
RMS_RELATIVE_DB = -32
TARGET_PITCH_CENTS = 75
TIGHT_PITCH_CENTS = 50
MIN_PITCH_FRAMES = 3
MIN_VOICED_PROBABILITY = 0.5
PYIN_OPTIONS = {
    "fmin": 55.0, "fmax": 1760.0, "n_thresholds": 100,
    "beta_parameters": (2, 18), "boltzmann_parameter": 2,
    "resolution": 0.1, "max_transition_rate": 35.92,
    "switch_prob": 0.01, "no_trough_prob": 0.01,
    "center": True, "pad_mode": "constant",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Audio:
    path: Path
    rate: int
    pcm: np.ndarray
    sha256: str
    subtype: str

    @classmethod
    def read(cls, path: Path) -> Audio:
        raw = path.read_bytes()
        with sf.SoundFile(io.BytesIO(raw)) as wave:
            pcm = wave.read(dtype="float64", always_2d=True)
            rate, subtype = wave.samplerate, wave.subtype
            require(wave.format in ("WAV", "WAVEX"), f"Expected WAV audio in {path}")
        require(pcm.size > 0 and np.isfinite(pcm).all() and np.any(pcm), f"Empty, silent or non-finite WAV: {path}")
        return cls(path, rate, pcm, hashlib.sha256(raw).hexdigest(), subtype)

    def describe(self) -> dict:
        frames, channels = self.pcm.shape
        return {"path": str(self.path), "sha256": self.sha256, "sample_rate_hz": self.rate,
                "frames": frames, "channels": channels, "subtype": self.subtype, "start_sample": 0}


@dataclass(frozen=True)
class DryRender:
    audio: Audio
    receipt_path: Path
    receipt: dict
    native_frame_ms: float | None


@dataclass(frozen=True)
class Pair:
    plan: dict
    plan_sha256: str
    baseline: DryRender
    candidate: DryRender


def load_render(audio_path: Path, receipt_path: Path, expected: dict, beat: Audio, notes: list[dict]) -> DryRender:
    audio = Audio.read(audio_path)
    receipt = read_json(receipt_path)
    require(all(receipt[key] == value for key, value in expected.items()), f"Wrong plan or backend in {receipt_path}")
    audio_meta = audio.describe()
    fields = ("sha256", "frames", "channels", "sample_rate_hz", "start_sample", "subtype")
    require(all(audio_meta[key] == receipt["audio"][key] for key in fields)
            and receipt["audio"]["beat_sha256"] == beat.sha256
            and audio.rate == beat.rate and audio.pcm.shape == (len(beat.pcm), 1),
            f"Wrong WAV bytes, mono layout or sample clock in {receipt_path}")
    frame_ms = None
    if expected["backend"] == "soulx-singer":
        frame_ms = validate_native(receipt, notes, audio.rate, len(audio.pcm))
    return DryRender(audio, receipt_path, receipt, frame_ms)


def load_pair(creative: Path, renders: Path, route: str, beat: Audio, expected_revision: str,
              baseline_renders: Path | None = None) -> Pair:
    source = creative / route
    plan_envelope = read_json(source / "combined-score.plan.json")
    plan, plan_sha = plan_envelope["plan"], plan_envelope["plan_sha256"]
    continuation = read_json(source / "continuation.json")
    revision = digest(continuation["document"])
    require(revision == expected_revision == continuation["document_sha256"] == plan["revision_sha256"]
            == plan_envelope["revision_sha256"] and continuation["status"] == "eligible",
            f"{route} score plan is not from the verified continuation revision")
    require(plan["mode"] == "score" and plan_sha == digest(plan), f"{route} score plan does not match its hash")
    beat_meta = beat.describe()
    clock = plan["clock"]
    attached_beat = clock["beat"]
    require(all(beat_meta[key] == attached_beat[key] for key in ("sha256", "frames", "channels", "sample_rate_hz"))
            and clock == continuation["document"]["clock"] and clock["sample_rate_hz"] == beat.rate
            and plan["duration_samples"] == len(beat.pcm) and 0 <= clock["downbeat_sample"] < len(beat.pcm),
            f"{route} score and beat disagree on the source sample clock")

    expected = {"plan_sha256": plan_sha, "revision_sha256": revision, "mode": "score"}
    notes = note_specs(plan)
    soulx_expected = expected | {"backend": "soulx-singer"}
    candidate = load_render(renders / route / "soulx.wav", renders / route / "soulx.render.json",
                            soulx_expected, beat, notes)
    if baseline_renders is None:
        baseline = load_render(source / "combined-score.wav", source / "combined-score.render.json",
                               expected | {"backend": "formant"}, beat, notes)
    else:
        baseline = load_render(baseline_renders / route / "soulx.wav", baseline_renders / route / "soulx.render.json",
                               soulx_expected, beat, notes)
        require(native_identity(baseline.receipt) == native_identity(candidate.receipt),
                f"{route} SoulX renders use different reference audio, model configuration or native clocks")
    require(candidate.audio.sha256 != baseline.audio.sha256, f"{route} dry sources are byte-identical")
    return Pair(plan, plan_sha, baseline, candidate)


def native_identity(receipt: dict) -> dict:
    execution = receipt["execution"]
    reference = execution["reference"]
    return {
        "reference": {key: reference[key] for key in ("name", "source_sha256", "excerpt_sec", "conditioning_frames")},
        **{key: execution[key] for key in ("model_config_sha256", "native_sample_rate_hz", "native_hop_samples")},
    }


def validate_native(receipt: dict, notes: list[dict], rate: int, frames: int) -> float:
    execution = receipt["execution"]
    native_rate, native_hop = execution["native_sample_rate_hz"], execution["native_hop_samples"]
    frame_ms = Fraction(1000 * native_hop, native_rate)
    require((native_rate, native_hop) == (24000, 480) and frame_ms == receipt["supported"]["note_frame_ms"] == 20
            and execution["mode"] == "score", "Unexpected native SoulX frame clock or worker mode")
    reference = native_identity(receipt)["reference"]
    excerpt_start, excerpt_end = reference["excerpt_sec"]
    require(reference["name"] == receipt["settings"]["reference"] and 0 <= excerpt_start < excerpt_end
            and reference["conditioning_frames"] > 0 and re.fullmatch(r"[0-9a-f]{64}", reference["source_sha256"])
            and re.fullmatch(r"[0-9a-f]{64}", execution["model_config_sha256"]),
            "Incomplete native SoulX reference or model provenance")
    total_frames = round(Fraction(frames * native_rate, rate * native_hop))
    windows = execution["windows"]
    previous_end = 0
    for window in windows:
        left, right = window["start_frame"], window["end_frame"]
        require(previous_end <= left < right <= total_frames and window["native_samples"] == (right - left) * native_hop,
                "Invalid SoulX native render window")
        previous_end = right
    previous_note = None
    for note, requested, compiled, conditioned in zip(notes, receipt["requested"], receipt["compiled"],
                                                       execution["input_notes"], strict=True):
        keys = ("note_id", "unit_id", "syllable_id", "midi_pitch")
        start, end = note["start_sample"], note["end_sample"]
        exact_start = Fraction(start * native_rate, rate * native_hop)
        exact_end = Fraction(end * native_rate, rate * native_hop)
        first, last = round(exact_start), round(exact_end)
        continuation = bool(previous_note and previous_note["end_sample"] == start
                            and previous_note["syllable_id"] == note["syllable_id"])
        require(all(requested[key] == compiled[key] == note[key] for key in keys)
                and all(requested[key] == note[key] for key in ("line_id", "phonemes"))
                and (requested["start_sample"], requested["end_sample"]) == (start, end)
                and (compiled["start_frame"], compiled["end_frame"]) == (first, last)
                and compiled["continuation"] == continuation
                and math.isclose(compiled["start_rounding_ms"], float((first - exact_start) * frame_ms), abs_tol=1e-9)
                and math.isclose(compiled["end_rounding_ms"], float((last - exact_end) * frame_ms), abs_tol=1e-9)
                and (conditioned["id"], conditioned["midi_pitch"]) == (note["note_id"], note["midi_pitch"])
                and conditioned["frames"] == conditioned["matching_frames"] == last - first
                and any(window["start_frame"] <= first < last <= window["end_frame"] for window in windows),
                f"SoulX native request or worker conditioning differs from the score for {note['note_id']}")
        previous_note = note
    return float(frame_ms)


@dataclass(frozen=True)
class Level:
    integrated_lufs: float
    true_peak_dbtp: float

    def describe(self) -> dict:
        return {"integrated_lufs": self.integrated_lufs, "true_peak_dbtp": self.true_peak_dbtp}


def ffmpeg_run(executable: str, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run([executable, *args], input=stdin, capture_output=True, timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip())
    return result


def measure_level(executable: str, rate: int, audio: np.ndarray | Path) -> Level:
    if isinstance(audio, Path):
        args, payload = ["-i", str(audio)], None
    else:
        args = ["-f", "f32le", "-ar", str(rate), "-ac", "2", "-i", "pipe:0"]
        payload = audio.astype("<f4").tobytes()
    result = ffmpeg_run(executable, "-hide_banner", "-nostats", "-loglevel", "info", *args,
                        "-af", "loudnorm=print_format=json", "-f", "null", "-", stdin=payload)
    stderr = result.stderr.decode(errors="replace")
    report = re.search(r'\{\s*"input_i"\s*:\s*"[^"]+"[^}]*\}', stderr)
    require(report is not None, "FFmpeg did not report EBU R128 input measurements")
    values = json.loads(report.group())
    lufs, true_peak = float(values["input_i"]), float(values["input_tp"])
    require(math.isfinite(lufs) and math.isfinite(true_peak), "FFmpeg returned non-finite audio measurements")
    return Level(lufs, true_peak)


def match_mix_levels(executable: str, beat: Audio, stereo_beat: np.ndarray, dry: tuple[Audio, Audio],
                     beat_level: Level, requested_lufs: float | None = None
                     ) -> tuple[float, list[tuple[float, Level]], list[tuple[float, Level]]]:
    def mixed_level(voice: Audio, gain: float) -> Level:
        return measure_level(executable, beat.rate, stereo_beat + voice.pcm * gain)

    def peak_safe(voice: Audio, upper: float, upper_level: Level) -> tuple[float, Level]:
        if upper_level.true_peak_dbtp <= PEAK_CEILING_DBTP:
            return upper, upper_level
        lower, safe = 0.0, beat_level
        for _ in range(12):
            gain = (lower + upper) / 2
            level = mixed_level(voice, gain)
            if level.true_peak_dbtp <= PEAK_CEILING_DBTP:
                lower, safe = gain, level
            else:
                upper = gain
        require(lower > 0, f"No peak-safe vocal gain found against the unity beat for {voice.path}")
        return lower, safe

    unity = [(1.0, mixed_level(voice, 1.0)) for voice in dry]
    safe_unity = [peak_safe(voice, gain, level) for voice, (gain, level) in zip(dry, unity, strict=True)]
    desired = max(level.integrated_lufs for _, level in safe_unity)
    if requested_lufs is not None:
        require(math.isfinite(requested_lufs) and requested_lufs > beat_level.integrated_lufs,
                "Requested loudness must be finite and above the loudness of the unity beat")
        desired = requested_lufs
    caps = safe_unity.copy()
    for index, (voice, (_, level)) in enumerate(zip(dry, safe_unity, strict=True)):
        if level.integrated_lufs >= desired - MATCH_PRECISION_LU:
            continue
        # Compute the first sample whose linear mix would reach full scale, then measure true peak.
        active = voice.pcm[:, 0] != 0
        vocal = voice.pcm[active]
        gain_bound = float(np.min((1 - np.sign(vocal) * stereo_beat[active]) / np.abs(vocal)))
        cap = peak_safe(voice, gain_bound, mixed_level(voice, gain_bound))
        if cap[1].integrated_lufs > level.integrated_lufs:
            caps[index] = cap

    target = min(desired, *(level.integrated_lufs for _, level in caps))
    matched = safe_unity.copy()
    for index, (voice, (_, level), cap) in enumerate(zip(dry, safe_unity, caps, strict=True)):
        if abs(level.integrated_lufs - target) <= MATCH_PRECISION_LU:
            continue
        high, cap_level = cap
        if abs(cap_level.integrated_lufs - target) <= MATCH_PRECISION_LU:
            matched[index] = cap
            continue
        require(beat_level.integrated_lufs < target,
                f"The quieter mix target {target:.2f} LUFS falls at or below the unity beat for {voice.path}")
        low = 0.0
        for _ in range(18):
            gain = (low + high) / 2
            level = mixed_level(voice, gain)
            error = level.integrated_lufs - target
            if abs(error) <= MATCH_PRECISION_LU and level.true_peak_dbtp <= PEAK_CEILING_DBTP:
                matched[index] = gain, level
                break
            if error > 0 or level.true_peak_dbtp > PEAK_CEILING_DBTP:
                high = gain
            else:
                low = gain
    delta = abs(matched[0][1].integrated_lufs - matched[1][1].integrated_lufs)
    require(delta <= MAX_DIFFERENCE_LU, f"Vocal attenuation against the unity beat left a {delta:.2f} LU mismatch")
    return target, unity, matched


def sustained_ranges(mask: np.ndarray, edges: np.ndarray, minimum_frames: int, bridge_one_frame: bool) -> list:
    active = mask.copy()
    if bridge_one_frame:
        active[1:-1] |= mask[:-2] & mask[2:]
    changes = np.flatnonzero(np.diff(active, prepend=False, append=False))
    return [(int(edges[start]), int(edges[end])) for start, end in zip(changes[::2], changes[1::2], strict=True)
            if np.count_nonzero(mask[start:end]) >= minimum_frames]


def timing(ranges: list, footprint: tuple[int, int], search: tuple[int, int], rate: int) -> dict:
    start, end = footprint
    lower, upper = search
    candidates = [(first, last) for first, last in ranges if first < upper and last > lower]
    overlapping = [(first, last) for first, last in candidates if first < end and last > start]
    edges = {"start": None, "end": None}
    reasons = dict.fromkeys(edges, "no_sustained_activity_overlapping_score_note")
    if overlapping:
        first, last = overlapping[0][0], overlapping[-1][1]
        for key, edge, beyond, separated in (("start", first, first <= lower, candidates[0][0] < first),
                                             ("end", last, last >= upper, candidates[-1][1] > last)):
            if beyond:
                reasons[key] = "activity_extends_to_search_boundary"
            elif separated:
                reasons[key] = "disconnected_activity_in_search_margin"
            else:
                edges[key], reasons[key] = edge, "estimated"
    signed = {key: None if edge is None else round((edge - reference) * 1000 / rate, 3)
              for (key, edge), reference in zip(edges.items(), footprint, strict=True)}
    return {"start_sample": edges["start"], "end_sample": edges["end"], "signed_error_ms": signed,
            "status": reasons, "candidate_active_ranges_samples": candidates}


def note_specs(plan: dict) -> list[dict]:
    notes = [pitch | {"syllable_id": unit["syllable_id"], "unit_id": unit["id"], "line_id": unit["line_id"],
                      "phonemes": unit["requested"]["phonemes"]}
             for unit in plan["units"] for pitch in unit["pitches"]]
    previous_end = 0
    seen = set()
    for note in notes:
        start, end = note["start_sample"], note["end_sample"]
        hz = 440 * 2 ** ((note["midi_pitch"] - 69) / 12)
        require(previous_end <= start < end <= plan["duration_samples"] and note["note_id"] not in seen
                and math.isclose(hz, note["hz"], rel_tol=1e-12), "Invalid score pitch or monophonic note footprint")
        previous_end = end
        seen.add(note["note_id"])
    require(bool(notes), "No score notes to measure")
    return notes


@dataclass(frozen=True)
class AcousticTrace:
    rate: int
    edges: np.ndarray
    active: np.ndarray
    voiced: np.ndarray
    f0: np.ndarray
    voiced_probability: np.ndarray
    activity_ranges: list[tuple[int, int]]

    def matching_pitch(self, hz: float, tolerance_cents: int) -> np.ndarray:
        match = np.zeros_like(self.voiced)
        cents = 1200 * np.log2(self.f0[self.voiced] / hz)
        match[self.voiced] = np.abs(cents) <= tolerance_cents + 1e-6
        return match

    def durations_ms(self, start: int, end: int, **masks: np.ndarray) -> dict[str, float]:
        counts = np.maximum(0, np.minimum(self.edges[1:], end) - np.maximum(self.edges[:-1], start))
        return {name: round(float(counts[mask].sum()) * 1000 / self.rate, 3) for name, mask in masks.items()}


def pitch_ranges(mask: np.ndarray, edges: np.ndarray) -> list[tuple[int, int]]:
    return sustained_ranges(mask, edges, minimum_frames=MIN_PITCH_FRAMES, bridge_one_frame=False)


def footprint(note: dict) -> tuple[int, int]:
    return note["start_sample"], note["end_sample"]


def target_pitch_timing(trace: AcousticTrace, note: dict, neighbors: tuple[dict | None, dict | None],
                        search: tuple[int, int], native_window: tuple[int, int] | None,
                        tolerance_cents: int) -> tuple[dict, list[tuple[int, int]]]:
    strong = trace.voiced_probability >= MIN_VOICED_PROBABILITY
    close = pitch_ranges(trace.matching_pitch(note["hz"], tolerance_cents) & strong, trace.edges)
    start, end = footprint(note)
    measured = timing(close, (start, end), search, trace.rate)
    overlapping = [(a, b) for a, b in close if a < end and b > start]
    if not overlapping:
        return measured, close
    for index, (key, neighbor, run) in enumerate(zip(("start", "end"), neighbors,
                                                     (overlapping[0], overlapping[-1]), strict=True)):
        edge = run[index]
        reason = measured["status"][key]
        if native_window is not None and search[index] == native_window[index]:
            native_edge = native_window[index]
            hop = round(trace.rate * HOP_MS / 1000)
            if abs(edge - native_edge) <= hop and any(a <= native_edge <= b for a, b in trace.activity_ranges):
                reason = "censored_at_native_render_window"
        if neighbor is not None:
            other_start, other_end = footprint(neighbor)
            other = pitch_ranges(trace.matching_pitch(neighbor["hz"], tolerance_cents) & strong, trace.edges)
            if any(a < other_end and b > other_start and a <= edge <= b
                   and a < run[1] and b > run[0] for a, b in other):
                reason = "ambiguous_with_previous_note" if key == "start" else "ambiguous_with_following_note"
        if reason != "estimated":
            measured[f"{key}_sample"] = measured["signed_error_ms"][key] = None
            measured["status"][key] = reason
    return measured, close


def previous_pitch_in_lead_in(trace: AcousticTrace, previous: dict | None, start: int) -> dict | None:
    if previous is None:
        return None
    previous_start, previous_end = footprint(previous)
    matching = trace.matching_pitch(previous["hz"], TARGET_PITCH_CENTS)
    strong = matching & (trace.voiced_probability >= MIN_VOICED_PROBABILITY)
    return {
        "previous_note_id": previous["note_id"], "previous_midi_pitch": previous["midi_pitch"],
        "lead_in_samples": (previous_end, start),
        "ranges": [
            {"range_samples": (max(first, previous_end), min(last, start)),
             "full_run_samples": (first, last), "connected_to_previous_note": first < previous_end and last > previous_start,
             **trace.durations_ms(max(first, previous_end), min(last, start), confident_f0_ms=strong)}
            for first, last in pitch_ranges(matching, trace.edges)
            if max(first, previous_end) < min(last, start)
        ],
    }


def ending_tail(trace: AcousticTrace, score_end: int, upper: int, target: dict,
                matching_ranges: list[tuple[int, int]]) -> dict:
    connected_end = next((b for a, b in trace.activity_ranges if a < score_end < b), None)
    stop = score_end if connected_end is None else max(score_end, min(connected_end, upper))
    status = "no_contiguous_post_note_activity"
    if upper <= score_end:
        status = "no_post_note_search_window"
    elif connected_end is not None:
        status = "censored_at_search_boundary" if connected_end >= upper else "observed"
    matching = np.zeros_like(trace.voiced)
    for first, last in matching_ranges:
        matching |= (trace.edges[:-1] >= first) & (trace.edges[1:] <= last)
    ambiguous = target["status"]["end"].startswith("ambiguous_")
    return {
        "observed_samples": (score_end, stop), "status": status,
        "activity_end_sample": connected_end if status == "observed" else None,
        "ms": trace.durations_ms(score_end, stop, pyin_unvoiced_active=trace.active & ~trace.voiced,
                                 stable_matching_pitch=matching & (not ambiguous),
                                 ambiguous_matching_pitch=matching & ambiguous,
                                 other_voiced=trace.voiced & ~matching, below_rms_gate=~trace.active),
    }


def pitch_attribution(trace: AcousticTrace, notes: list[dict], index: int, search: tuple[int, int],
                      native_window: tuple[int, int] | None = None) -> dict:
    note = notes[index]
    previous = notes[index - 1] if index else None
    following = notes[index + 1] if index + 1 < len(notes) else None
    bounded_search = search
    if native_window is not None:
        bounded_search = max(search[0], native_window[0]), min(search[1], native_window[1])
    target, close = target_pitch_timing(trace, note, (previous, following), bounded_search, native_window,
                                        TARGET_PITCH_CENTS)
    tighter, _ = target_pitch_timing(trace, note, (previous, following), bounded_search, native_window, TIGHT_PITCH_CENTS)
    return {
        "target_pitch": target,
        "target_pitch_50_cents": {key: tighter[key] for key in ("signed_error_ms", "status")},
        "pitch_boundary_search_samples": bounded_search,
        "native_window_samples": native_window,
        "previous_pitch_in_lead_in": previous_pitch_in_lead_in(trace, previous, note["start_sample"]),
        "ending_tail": ending_tail(trace, note["end_sample"], bounded_search[1], target, close),
    }


def inspect_notes(audio: Audio, notes: list[dict],
                  native_windows: list[tuple[int, int]] | None = None) -> tuple[dict, list[dict]]:
    import librosa

    signal = audio.pcm[:, 0]
    rate = audio.rate
    hop, frame = round(rate * HOP_MS / 1000), round(rate * 2048 / 48000)
    margin = round(rate * MARGIN_MS / 1000)
    f0, voiced, probability = librosa.pyin(signal, sr=rate, frame_length=frame, hop_length=hop, **PYIN_OPTIONS)
    centers = np.arange(len(f0)) * hop
    valid = centers < len(signal)
    centers, f0, voiced, probability = centers[valid], f0[valid], voiced[valid], probability[valid]
    edges = np.concatenate(([0], (centers[:-1] + centers[1:]) // 2, [len(signal)]))
    energy = np.concatenate(([0.0], np.cumsum(signal ** 2)))
    rms = np.sqrt(np.diff(energy[edges]) / np.diff(edges))
    level = max(10 ** (RMS_FLOOR_DBFS / 20), float(rms.max()) * 10 ** (RMS_RELATIVE_DB / 20))
    active = rms >= level
    voiced &= np.isfinite(f0) & active
    activity_ranges = sustained_ranges(active, edges, minimum_frames=2, bridge_one_frame=True)
    voiced_ranges = pitch_ranges(voiced, edges)
    trace = AcousticTrace(rate, edges, active, voiced, f0, probability, activity_ranges)
    measured = []
    for index, note in enumerate(notes):
        start, end = footprint(note)
        left_gap_limit = (notes[index - 1]["end_sample"] + start) // 2 if index else 0
        right_gap_limit = (end + notes[index + 1]["start_sample"]) // 2 if index + 1 < len(notes) else len(signal)
        score_bounds = start, end
        search = max(left_gap_limit, start - margin), min(right_gap_limit, end + margin)
        inside = (centers >= start) & (centers < end)
        frequencies = f0[inside & voiced]
        cents = 1200 * np.log2(frequencies / note["hz"])
        midpoint = (start + end) / 2
        window = None
        if native_windows is not None:
            window = next((span for span in native_windows if span[0] <= midpoint < span[1]), None)
            require(window is not None, f"Native render window misses the score note midpoint for {note['note_id']}")
        measured.append({
            "boundary_search_samples": search,
            "acoustic_activity": timing(activity_ranges, score_bounds, search, rate),
            "stable_voicing": timing(voiced_ranges, score_bounds, search, rate),
            "f0": {"voiced_frames": len(frequencies), "footprint_frames": int(np.count_nonzero(inside)),
                   "median_hz": round(float(np.median(frequencies)), 3) if len(frequencies) >= 3 else None,
                   "median_error_cents": round(float(np.median(cents)), 2) if len(cents) >= 3 else None,
                   "status": "estimated" if len(cents) >= 3 else "fewer_than_three_voiced_frames"},
            **pitch_attribution(trace, notes, index, search, window),
        })
    return {"rms_threshold_linear": level, "rms_threshold_dbfs": round(20 * math.log10(level), 2),
            "pyin": PYIN_OPTIONS | {"sr": rate, "hop_length": hop, "frame_length": frame, "fill_na": "NaN"}}, measured


def save_comparison(executable: str, directory: Path, beat: Audio, stereo_beat: np.ndarray, beat_level: Level,
                    pair: Pair, requested_lufs: float | None = None) -> dict:
    baseline, candidate = pair.baseline, pair.candidate
    renders = baseline, candidate
    dry = baseline.audio, candidate.audio
    compare_soulx = baseline.native_frame_ms is not None
    labels = ("A-soulx-baseline", "B-soulx-candidate") if compare_soulx else ("A-formant", "B-soulx")
    target, unity, matched = match_mix_levels(executable, beat, stereo_beat, dry, beat_level, requested_lufs)
    variants, analyses = {}, []
    notes = note_specs(pair.plan)
    directory.mkdir()
    for label, render, (gain, _), (_, unity_level) in zip(labels, renders, matched, unity, strict=True):
        voice = render.audio
        path = directory / f"{label}.wav"
        expected = stereo_beat + voice.pcm * gain
        sf.write(path, expected, beat.rate, subtype="PCM_24")
        delivered = Audio.read(path)
        require(delivered.rate == beat.rate and delivered.pcm.shape == expected.shape and delivered.subtype == "PCM_24",
                f"Comparison WAV does not retain the beat's sample clock: {path}")
        residual = float(np.max(np.abs(delivered.pcm - expected)))
        require(residual <= 2 ** -23, f"Comparison WAV altered or clipped the original samples: {path}")
        level = measure_level(executable, beat.rate, path)
        require(level.true_peak_dbtp <= 0, f"Comparison WAV exceeds 0 dBTP: {path}")
        native, windows = {}, None
        if render.native_frame_ms is not None:
            execution = render.receipt["execution"]
            samples_per_native_frame = Fraction(voice.rate * execution["native_hop_samples"],
                                                execution["native_sample_rate_hz"])
            windows = [(round(window["start_frame"] * samples_per_native_frame),
                        round(window["end_frame"] * samples_per_native_frame)) for window in execution["windows"]]
            native = {"native_soulx": native_identity(render.receipt) | {
                "frame_ms": render.native_frame_ms, "compiled": render.receipt["compiled"],
                "worker_input_notes": execution["input_notes"], "windows": execution["windows"],
                "settings": render.receipt["settings"],
            }}
        settings, analysis = inspect_notes(voice, notes, windows)
        analyses.append(analysis)
        variants[label] = {"mix": delivered.describe() | level.describe(), "dry": voice.describe(),
                           "backend": render.receipt["backend"], "render_receipt": str(render.receipt_path),
                           "vocal_gain_linear": gain, "vocal_gain_db": round(20 * math.log10(gain), 4),
                           "unity_mix_level": unity_level.describe(), "max_mix_pcm_residual": residual,
                           "acoustic_analysis": settings} | native
    a, b = (variant["mix"]["integrated_lufs"] for variant in variants.values())
    delta = round(abs(a - b), 4)
    require(delta <= MAX_DIFFERENCE_LU, f"Reopened stereo WAVs differ by {delta} LU in {directory}")
    comparison = {"plan_sha256": pair.plan_sha256, "revision_sha256": pair.plan["revision_sha256"],
                  "score_clock": pair.plan["clock"], "target_integrated_lufs": target,
                  "requested_integrated_lufs": requested_lufs, "difference_lu": delta,
                  "variants": variants,
                  "notes": [note | {labels[0]: a, labels[1]: b} for note, a, b in zip(notes, *analyses, strict=True)]}
    if compare_soulx:
        a_settings, b_settings = baseline.receipt["settings"], candidate.receipt["settings"]
        comparison["soulx_setting_changes"] = {
            key: {"baseline": a_settings.get(key), "candidate": b_settings.get(key)}
            for key in sorted(a_settings.keys() | b_settings.keys()) if a_settings.get(key) != b_settings.get(key)
        }
    else:
        comparison.update(formant_render_receipt=str(baseline.receipt_path),
                          soulx_render_receipt=str(candidate.receipt_path), soulx_native_frame_ms=candidate.native_frame_ms,
                          soulx_native_compiled=candidate.receipt["compiled"])
    return comparison


def verify(creative: Path, renders: Path, output: Path, executable: str, baseline_renders: Path | None = None,
           requested_lufs: float | None = None, route: str | None = None) -> dict:
    import librosa

    reference = read_json(creative / "verification.json")
    beat = Audio.read(creative / "beat.wav")
    require(beat.pcm.shape[1] in (1, 2) and beat.rate == reference["sample_rate_hz"]
            and len(beat.pcm) == reference["frames"], "Beat WAV does not match the creative fixture")
    routes = ROUTES if route is None else (route,)
    pairs = {side: load_pair(creative, renders, side, beat, reference[side]["final_document_sha256"], baseline_renders)
             for side in routes}
    stereo_beat = np.repeat(beat.pcm, 2, axis=1) if beat.pcm.shape[1] == 1 else beat.pcm
    beat_level = measure_level(executable, beat.rate, stereo_beat)
    require(beat_level.true_peak_dbtp <= PEAK_CEILING_DBTP, "The source beat alone exceeds the unity-gain peak ceiling")
    version = ffmpeg_run(executable, "-version").stdout.decode(errors="replace").splitlines()[0]
    report = {
        "reference": "Score-mode plans of the selected creative continuations",
        "comparison_mode": "soulx_baseline_vs_candidate" if baseline_renders is not None else "formant_vs_soulx",
        "beat": beat.describe() | beat_level.describe() | {"gain_linear": 1.0},
        "level_analysis": {"ffmpeg_version": version, "filter": "loudnorm=print_format=json",
                           "metrics": "EBU R128 input_i and input_tp on the saved PCM-24 stereo mixes",
                           "target": ("Requested stereo loudness bounded by peak-safe vocal gain"
                                      if requested_lufs is not None else
                                      "Louder peak-safe mix at unity vocal gain when both voices have headroom"),
                           "max_difference_lu": MAX_DIFFERENCE_LU,
                           "gain_search_peak_ceiling_dbtp": PEAK_CEILING_DBTP,
                           "mix": "Unity beat plus scaled mono vocal in both stereo channels, sample for sample"},
        "note_analysis": {
            "librosa_version": librosa.__version__, "hop_ms": HOP_MS, "boundary_search_extension_ms": MARGIN_MS,
            "boundary_search": "Search stops at neighboring gap midpoints or the file bounds",
            "activity": f"RMS close to {HOP_MS} ms per frame, gate max({RMS_FLOOR_DBFS} dBFS, peak RMS {RMS_RELATIVE_DB} dB). "
                        "At least two active frames; bridge one inactive frame",
            "stable_voicing": "At least three consecutive energy-gated pYIN voiced frames",
            "f0": "Median of all energy-gated pYIN voiced frames centered inside the score note, with at least three frames",
            "target_pitch": {"tolerance_cents": TARGET_PITCH_CENTS, "sensitivity_cents": TIGHT_PITCH_CENTS,
                             "minimum_consecutive_frames": MIN_PITCH_FRAMES,
                             "minimum_pyin_voiced_probability": MIN_VOICED_PROBABILITY,
                             "boundaries": "The first and last sustained match that overlaps the score note. "
                                           "An adjacent note can share the pitch and make the boundary ambiguous. "
                                           "The native window may further bound the search."},
            "previous_pitch_in_lead_in": "Runs in the gap that match the preceding score pitch, including weak voiced "
                                         "frames, with the higher-confidence duration and whether they span the prior note.",
            "ending_tail": "RMS-active bins connected to the written end, counted through the observation limit. "
                           "pYIN-unvoiced means no voiced estimate under this analysis.",
            "boundary_resolution": "RMS and voicing estimates use hop-bin edges. pYIN sees a longer centered window",
            "boundary_limits": "Consonants, continuous voicing and overlapping tails can make boundaries ambiguous. "
                               "Censored or ambiguous edges are null. These measurements need listening or labels for syllable timing.",
        },
        "listening_review": "pending",
    }
    output.mkdir(parents=True, exist_ok=False)
    report["comparisons"] = {route: save_comparison(executable, output / route, beat, stereo_beat, beat_level, pair,
                                                    requested_lufs)
                             for route, pair in pairs.items()}
    with (output / "verification.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--creative", required=True, type=Path)
    parser.add_argument("--renders", required=True, type=Path, help="SoulX render directories for both routes")
    parser.add_argument("--baseline-renders", type=Path, help="Compare against these SoulX renders in place of Formant")
    parser.add_argument("--output-dir", required=True, type=Path, help="New directory for comparison WAVs and verification.json")
    parser.add_argument("--route", choices=ROUTES, help="Compare only the selected continuation")
    parser.add_argument("--target-lufs", type=float, help="Aim for this stereo loudness within both mixes' peak headroom")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    executable = shutil.which(args.ffmpeg)
    if executable is None:
        parser.error(f"FFmpeg executable not found: {args.ffmpeg}")
    creative, renders, output = (path.resolve() for path in (args.creative, args.renders, args.output_dir))
    baseline = args.baseline_renders.resolve() if args.baseline_renders is not None else None
    inputs = [creative, renders] + ([baseline] if baseline is not None else [])
    if output.exists() or any(output.is_relative_to(source) for source in inputs):
        parser.error("Choose a new output directory outside the input directories")
    try:
        report = verify(creative, renders, output, executable, baseline, args.target_lufs, args.route)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Comparison failed: {exc}\n")
    for route, comparison in report["comparisons"].items():
        print(f"{route}: {comparison['difference_lu']:.2f} LU A/B difference at {comparison['target_integrated_lufs']:.2f} LUFS target")
    print(output / "verification.json")


if __name__ == "__main__":
    main()
