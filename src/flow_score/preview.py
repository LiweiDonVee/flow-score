"""Backend-neutral timing plan, local formant audition and DiffSinger interchange."""

from __future__ import annotations

import io
import hashlib
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
import soundfile as sf

from .lyrics import analysis_for, validate_lyric_anchors
from .score import FlowSlot, MelodyEvent, Score, canonical_hash, digest_file, write_new

DEFAULT_PITCH_HZ = 150.0
DEFAULT_GAIN = 0.72
DEFAULT_VOWEL_FRACTION = 0.72


@dataclass(frozen=True)
class Phone:
    slot_id: str
    symbol: str
    start: float
    end: float
    nucleus: bool
    gain: float


@dataclass(frozen=True)
class Plan:
    duration_sec: float
    phones: tuple[Phone, ...]
    slots: tuple[FlowSlot, ...]
    melodies: dict[str, tuple[MelodyEvent, ...]]
    rows: tuple[dict, ...]
    unrendered_lyrics: tuple[dict, ...]

    def f0(self, slot_id: str, timeline: np.ndarray) -> np.ndarray:
        result = np.full_like(timeline, DEFAULT_PITCH_HZ, dtype=float)
        for note in self.melodies[slot_id]:
            mask = (timeline >= note.start_sec) & (timeline < note.start_sec + note.duration_sec)
            result[mask] = np.interp(timeline[mask] - note.start_sec,
                                     [point.offset_sec for point in note.pitch], [point.hz for point in note.pitch])
        return result


class PreviewBackend(Protocol):
    """Process-local backend interface. Output is mono on the same score sample clock."""

    def capabilities(self) -> dict:
        ...

    def synthesize(self, plan: Plan, sample_rate: int) -> np.ndarray:
        ...


_VOICED_CONSONANTS = frozenset("B D G DH JH L M N NG R V W Y Z ZH".split())
_SUSTAINED_CONSONANTS = frozenset("F V S Z SH ZH TH DH M N NG L R W Y HH".split())


def build_plan(score: Score, unbound: Literal["hum", "skip", "error"]) -> Plan:
    tracks = analysis_for(score)
    validate_lyric_anchors(score, tracks)
    links = {item.slot_id: item for item in score.alignments}
    notes = {item.id: item for item in score.melody}
    slots, rows, phones, melodies = [], [], [], {}
    bound = set()
    last = 0.0
    for slot in sorted(score.flow, key=lambda item: (item.start_sec, item.id)):
        tie = links.get(slot.id)
        if not tie or not tie.lyric:
            if unbound == "skip":
                continue
            if unbound == "error":
                raise ValueError(f"Slot {slot.id} has no lyric alignment")
            symbols, nucleus, lexical = ["M"], 0, None
        else:
            line_id, index = tie.lyric.line_id, tie.lyric.syllable_index
            lexical = tracks[line_id]["syllables"][index]
            symbols = [phone.rstrip("012") for phone in lexical["phonemes"]]
            nucleus = lexical["vowel_index"]
            bound.add((line_id, index))
        if slot.duration_sec is None:
            raise ValueError(f"Slot {slot.id} needs a duration target to render")
        if slot.start_sec < last - 1e-9:
            raise ValueError(f"Slot {slot.id} overlaps another slot in the monophonic preview plan")
        last = slot.start_sec + slot.duration_sec
        slots.append(slot)
        selected = sorted((notes[key] for key in tie.melody_ids), key=lambda note: note.start_sec) if tie else []
        for left, right in zip(selected, selected[1:]):
            if left.start_sec + left.duration_sec > right.start_sec + 1e-9:
                raise ValueError(f"Melody events overlap in the pitch control of slot {slot.id}")
        melodies[slot.id] = tuple(selected)
        coverage = sum(max(0.0, min(last, note.start_sec + note.duration_sec) -
                           max(slot.start_sec, note.start_sec)) for note in selected)
        fraction = slot.vowel_fraction
        if fraction is None:
            fraction = 1.0 if len(symbols) == 1 else DEFAULT_VOWEL_FRACTION
        consonant_weight = sum(1.4 if s in _SUSTAINED_CONSONANTS else 1.0
                               for index, s in enumerate(symbols) if index != nucleus)
        gain = slot.gain if slot.gain is not None else DEFAULT_GAIN
        if fraction == 1 and consonant_weight:
            raise ValueError(f"Slot {slot.id} leaves zero time for its consonants")
        cursor = slot.start_sec
        phone_rows = []
        for index, symbol in enumerate(symbols):
            duration = fraction
            if index != nucleus:
                duration = (1 - fraction) * (1.4 if symbol in _SUSTAINED_CONSONANTS else 1.0) / consonant_weight
            end = cursor + duration * slot.duration_sec
            if index == len(symbols) - 1 and (len(symbols) > 1 or fraction == 1):
                end = last
            phone = Phone(slot.id, symbol, cursor, end, index == nucleus, gain)
            phones.append(phone)
            phone_rows.append({"phone": symbol, "start_sec": cursor, "end_sec": end, "nucleus": phone.nucleus})
            cursor = end
        rows.append({
            "slot_id": slot.id, "requested_start_sec": slot.start_sec, "requested_duration_sec": slot.duration_sec,
            "requested_gain": slot.gain, "requested_accent": slot.accent,
            "requested_articulation_tags": slot.tags,
            "requested_vowel_fraction": slot.vowel_fraction,
            "applied_vowel_fraction": fraction, "applied_gain": gain, "phones": phone_rows,
            "lyrics": lexical, "melody_ids": [note.id for note in selected],
            "requested_pitch_coverage_sec": round(min(coverage, slot.duration_sec), 9),
            "fallback_pitch_sec": max(0, round(slot.duration_sec - coverage, 9)),
            "fallback_pitch_hz": DEFAULT_PITCH_HZ if slot.duration_sec - coverage > 1e-8 else None,
        })
    if not phones:
        raise ValueError("Preview requires at least one renderable Flow slot")
    unrendered = []
    for line_id, info in tracks.items():
        if info["syllables"] is None:
            unrendered.append({"line_id": line_id, "syllable_index": None, "reason": "unresolved_pronunciation"})
        else:
            unrendered.extend({"line_id": line_id, "syllable_index": row["syllable_index"], "reason": "unbound"}
                              for row in info["syllables"] if (line_id, row["syllable_index"]) not in bound)
    return Plan(score.clock.end or last, tuple(phones), tuple(slots), melodies, tuple(rows), tuple(unrendered))


# Formant center frequencies in Hz for a generic illustration voice. Dipthongs
# glide between the named endpoints. This synth does not model a specific singer.
_VOWELS = {
    "AA": (730, 1090, 2440), "AE": (660, 1720, 2410), "AH": (640, 1190, 2390),
    "AO": (570, 840, 2410), "EH": (530, 1840, 2480), "ER": (490, 1350, 1690),
    "IH": (390, 1990, 2550), "IY": (270, 2290, 3010), "UH": (440, 1020, 2240),
    "UW": (300, 870, 2240),
}
_GLIDES = {"AY": ("AA", "IY"), "AW": ("AA", "UW"), "OY": ("AO", "IY"),
           "EY": ("EH", "IY"), "OW": ("AO", "UW")}
_SONORANTS = {
    "M": (290, 990, 2140), "N": (300, 1460, 2170), "NG": (300, 1800, 2350),
    "L": (410, 1130, 2720), "R": (430, 1250, 1650), "W": (360, 760, 2270), "Y": _VOWELS["IY"],
}


def _harmonic_voice(phase: np.ndarray, pitch: np.ndarray, formants: np.ndarray, rate: int) -> np.ndarray:
    result = 0.36 * np.sin(phase)
    widths = np.array([115, 165, 220])
    for harmonic in range(2, min(45, int(rate / (2 * float(max(pitch))))) + 1):
        distance = (pitch[:, None] * harmonic - formants) / widths
        weight = np.exp(-0.5 * distance ** 2) @ np.array([1.45, 0.85, 0.44])
        result += (weight + 0.05) * np.sin(phase * harmonic) / harmonic ** 0.65
    return result


class FormantBackend:
    def capabilities(self) -> dict:
        return {"wav": "mono_PCM16_dry", "independent_phone_timing": True,
                "slot_gain": "linear_synthesis_amplitude", "voiced_f0": "curve_interpolated_in_hz",
                "pitch_range_hz": [55, 1000], "vowel_duration": True, "accent_perception": "unsupported",
                "additional_articulation_tags": "unsupported", "speaker_or_reference_timbre": "unsupported"}

    def synthesize(self, plan: Plan, sample_rate: int) -> np.ndarray:
        from scipy.signal import butter, sosfilt

        output = np.zeros(round(plan.duration_sec * sample_rate), dtype=float)
        phase_by_slot: dict[str, float] = {}
        noise_by_slot: dict[str, np.random.Generator] = {}
        for item in plan.phones:
            start, end = round(item.start * sample_rate), round(item.end * sample_rate)
            size = end - start
            if size < 2:
                raise ValueError(f"Phone {item.symbol} in {item.slot_id} is too short at {sample_rate} Hz")
            times = np.arange(start, end) / sample_rate
            pitch = plan.f0(item.slot_id, times)
            voiced = item.symbol in _VOWELS or item.symbol in _GLIDES or item.symbol in _VOICED_CONSONANTS
            if voiced and (np.min(pitch) < 55 or np.max(pitch) > 1000):
                raise ValueError(f"Pitch outside the formant backend's 55–1000 Hz range in {item.slot_id}")
            phase = np.cumsum(2 * np.pi * pitch / sample_rate) + phase_by_slot.get(item.slot_id, 0)
            phase_by_slot[item.slot_id] = float(phase[-1] % (2 * np.pi))
            if item.symbol in _GLIDES:
                start_vowel, end_vowel = _GLIDES[item.symbol]
                blend = np.clip((np.linspace(0, 1, size) - 0.42) / 0.53, 0, 1)[:, None]
                formants = np.array(_VOWELS[start_vowel]) * (1 - blend) + np.array(_VOWELS[end_vowel]) * blend
                audio = _harmonic_voice(phase, pitch, formants, sample_rate)
            elif item.symbol in _VOWELS or item.symbol in _SONORANTS:
                formants = np.array(_VOWELS.get(item.symbol, _SONORANTS.get(item.symbol)))
                audio = _harmonic_voice(phase, pitch, formants, sample_rate)
                if not item.nucleus:
                    audio *= 0.71
            else:
                if item.slot_id not in noise_by_slot:
                    seed = int.from_bytes(hashlib.blake2b(item.slot_id.encode(), digest_size=8).digest(), "little")
                    noise_by_slot[item.slot_id] = np.random.default_rng(seed)
                rng = noise_by_slot[item.slot_id]
                cutoff = 2100 if item.symbol in {"S", "Z", "SH", "ZH", "CH", "JH"} else 900
                noise = sosfilt(butter(2, cutoff, btype="highpass", fs=sample_rate, output="sos"),
                                 rng.normal(0.0, 0.30, size))
                is_stop = item.symbol not in _SUSTAINED_CONSONANTS and item.symbol not in {"CH", "JH"}
                if is_stop:
                    progress = np.linspace(0, 1, size)
                    noise *= np.exp(-np.square((progress - 0.65) / 0.14))
                audio = 0.45 * noise + (0.14 * np.sin(phase) if voiced else 0)
            fade = min(size // 2, max(1, round(0.004 * sample_rate)))
            ramp = np.linspace(0, 1, fade, endpoint=False)
            audio[:fade] *= ramp
            audio[-fade:] *= ramp[::-1]
            output[start:end] = 0.50 * item.gain * audio
        return np.clip(output, -1, 1)


def _backend(name: str) -> PreviewBackend:
    if name == "formant":
        return FormantBackend()
    choices = tuple(entry_points(group="flow_score.preview", name=name))
    if len(choices) != 1:
        raise ValueError(f"Expected one registered preview backend named {name!r}")
    return choices[0].load()()


def _measure_pitch(samples: np.ndarray, rate: int) -> float | None:
    from scipy.signal import correlate, find_peaks

    if len(samples) < rate * 0.025 or float(np.max(np.abs(samples))) < 0.0005:
        return None
    samples = samples - samples.mean()
    ac = correlate(samples, samples, mode="full", method="fft")[len(samples) - 1:]
    upper = min(len(samples) // 2, round(rate / 55))
    lower = max(2, round(rate / 1000))
    if ac[0] <= 0 or upper <= lower:
        return None
    ac = ac[:upper + 1] / (ac[0] * (1 - np.arange(upper + 1) / len(samples)))
    peaks = find_peaks(ac)[0]
    plausible = [p for p in peaks if lower <= p <= upper]
    if not plausible:
        return None
    threshold = max(0.55, max(ac[p] for p in plausible) * 0.91)
    period = next((p for p in plausible if ac[p] >= threshold), None)
    if period is None:
        return None
    left, center, right = ac[period - 1:period + 2]
    denominator = left - 2 * center + right
    fractional = 0.5 * (left - right) / denominator if denominator else 0
    return rate / (period + fractional)


def _measure(plan: Plan, pcm: np.ndarray, rate: int) -> list[dict]:
    measured = []
    nuclei = {item.slot_id: item for item in plan.phones if item.nucleus}
    for slot in plan.slots:
        start = round(slot.start_sec * rate)
        stop = round((slot.start_sec + slot.duration_sec) * rate)
        chunk = pcm[start:stop]
        peak = float(np.max(np.abs(chunk))) if len(chunk) else 0.0
        threshold = max(2 / 32768, peak * 0.01)
        active = np.flatnonzero(np.abs(chunk) >= threshold)
        onset = float(start + active[0]) / rate if len(active) else None
        end = float(start + active[-1] + 1) / rate if len(active) else None
        vowel = nuclei[slot.id]
        center = (vowel.start + vowel.end) / 2
        half_window = min((vowel.end - vowel.start) * 0.33, 0.025)
        f0_start, f0_end = round((center - half_window) * rate), round((center + half_window) * rate)
        actual_pitch = _measure_pitch(pcm[f0_start:f0_end], rate)
        expected = float(np.mean(plan.f0(slot.id, np.arange(f0_start, f0_end) / rate))) if f0_end > f0_start else None
        measured.append({
            "slot_id": slot.id, "scheduled_sample_range": [start, stop],
            "sample_rounding_start_ms": (start / rate - slot.start_sec) * 1000,
            "sample_rounding_duration_ms": ((stop - start) / rate - slot.duration_sec) * 1000,
            "pcm_activity_sec": [onset, end], "pcm_gate_absolute": threshold,
            "pcm_activity_start_error_ms": (onset - slot.start_sec) * 1000 if onset is not None else None,
            "pcm_activity_end_error_ms": (end - slot.start_sec - slot.duration_sec) * 1000 if end is not None else None,
            "vowel_midpoint_measured_hz": actual_pitch, "vowel_midpoint_target_hz": expected,
            "vowel_midpoint_error_cents": float(1200 * np.log2(actual_pitch / expected))
            if actual_pitch and expected else None, "peak_linear": peak,
        })
    return measured


def render(score: Score, output_path: str, backend: str = "formant", sample_rate: int | None = None,
           unbound: Literal["hum", "skip", "error"] = "hum") -> dict:
    """Render an unprocessed dry WAV from sample zero and read it back for measurement."""
    path = Path(output_path)
    if path.suffix.lower() != ".wav" or path.exists():
        raise ValueError("Provide a new .wav output path")
    if score.clock.beat and digest_file(score.clock.beat.path) != score.clock.beat.sha256:
        raise ValueError("Attached beat does not match the score's WAV hash")
    rate = sample_rate or (score.clock.beat.sample_rate_hz if score.clock.beat else 44100)
    if not 8000 <= rate <= 192000 or (score.clock.beat and rate != score.clock.beat.sample_rate_hz):
        raise ValueError("Use 8000–192000 Hz and match the attached beat's sample rate")
    plan = build_plan(score, unbound)
    synthesizer = _backend(backend)
    audio = np.asarray(synthesizer.synthesize(plan, rate))
    if audio.shape != (round(plan.duration_sec * rate),) or not np.all(np.isfinite(audio)):
        raise ValueError("Preview backend did not return one finite mono sample per requested frame")
    stream = io.BytesIO()
    sf.write(stream, audio, rate, format="WAV", subtype="PCM_16")
    write_new(path, stream.getvalue())
    pcm, read_rate = sf.read(path)
    return {
        "score_sha256": canonical_hash(score), "backend": backend, "requested": list(plan.rows),
        "supported": synthesizer.capabilities(), "readback": _measure(plan, pcm, read_rate),
        "measurement_method": "PCM activity gate and short-window autocorrelation on the written WAV",
        "unrendered_lyrics": list(plan.unrendered_lyrics), "unbound_mode": unbound,
        "audio": {"path": output_path, "sha256": digest_file(path), "sample_rate_hz": read_rate, "frames": len(pcm),
                  "channels": 1, "start_sec": 0, "beat_sha256": score.clock.beat.sha256 if score.clock.beat else None,
                  "duration_sec": len(pcm) / read_rate, "peak_linear": float(np.max(np.abs(pcm)))},
        "listening_review": "pending",
    }


DIFFSINGER_SOURCE = (
    "https://github.com/openvpi/DiffSinger/blob/17d8140b04baf8ad0cff8338bb59d3c6325e3ead/inference/ds_acoustic.py"
)


def diffsinger_input(score: Score, phone_map: dict[str, str], f0_timestep: float,
                     silence_phone: str, unbound: Literal["hum", "skip", "error"] = "hum") -> dict:
    """Compile .ds acoustic inputs against the caller's voicebank phoneme inventory."""
    plan = build_plan(score, unbound)
    if not 0.001 <= f0_timestep <= 0.050:
        raise ValueError("f0_timestep must be between 1 and 50 ms")
    names, lengths = [], []
    times = np.arange(max(1, round(plan.duration_sec / f0_timestep))) * f0_timestep
    f0 = np.zeros(len(times))
    end = 0.0

    def append(symbol: str, duration: float) -> None:
        if not symbol or len(symbol.split()) != 1 or symbol != symbol.strip():
            raise ValueError("Voicebank phonemes must be nonempty single tokens")
        if duration < 0.5e-6:
            raise ValueError("A phone or silence duration is below the export time resolution")
        names.append(symbol)
        lengths.append(f"{duration:.6f}")

    for phone in plan.phones:
        if phone.symbol not in phone_map:
            raise ValueError(f"Voicebank mapping missing ARPAbet {phone.symbol}")
        if phone.start - end > 1e-8:
            append(silence_phone, phone.start - end)
        append(phone_map[phone.symbol], phone.end - phone.start)
        if phone.nucleus or phone.symbol in _VOICED_CONSONANTS:
            mask = (times >= phone.start) & (times < phone.end)
            f0[mask] = plan.f0(phone.slot_id, times[mask])
        end = phone.end
    if plan.duration_sec - end > 1e-8:
        append(silence_phone, plan.duration_sec - end)
    segment = {"offset": 0.0, "ph_seq": " ".join(names), "ph_dur": " ".join(lengths),
               "f0_timestep": f0_timestep, "f0_seq": " ".join(f"{item:.5f}" for item in f0)}
    return {"score_sha256": canonical_hash(score), "source_contract": DIFFSINGER_SOURCE, "segments": [segment],
            "requested": list(plan.rows), "unrendered_lyrics": list(plan.unrendered_lyrics),
            "compiled_controls": ["phoneme_durations", "frame_f0_hz", "offset_sec"],
            "model_dependent_controls": ["energy", "breathiness", "voicing", "tension"],
            "uncompiled_controls": ["gain", "accent", "articulation_tags"], "output_measurement": None,
            "checkpoint_inference": "unverified"}
