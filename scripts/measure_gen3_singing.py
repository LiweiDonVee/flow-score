"""Measure a dry WAV against an original Gen 3 score, without using conditioned note frames."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from flow_score.gen2.document import SongRevision, resolve_span
from flow_score.gen3.store import State, digest


HOP_MS = 5
MIN_RUN = 4
STRONG = 0.5
WEAK = 0.1
BAND = 75
MARGIN_MS = 150


@dataclass(frozen=True)
class Note:
    note_id: str
    start_sample: int
    end_sample: int
    midi_pitch: int


def runs(mask):
    changes = np.flatnonzero(np.diff(mask, prepend=False, append=False)).tolist()
    return list(zip(changes[::2], changes[1::2], strict=True))


def sustained(mask):
    return any(b - a >= MIN_RUN for a, b in runs(mask))


def median(values):
    return round(float(np.median(values)), 2)


def bounds(rate, note, neighbor, release):
    start, end = note.start_sample, note.end_sample
    ref = end if release else start
    outer = rate * MARGIN_MS / 1000
    inner = min(outer, (end - start) / 2)
    if neighbor:
        gap = abs((neighbor.start_sample if release else neighbor.end_sample) - ref)
        outer = min(outer, (gap or neighbor.end_sample - neighbor.start_sample) / 2)
    return (ref - inner, ref + outer) if release else (ref - outer, ref + inner)


def render_boundaries(execution, rate):
    scale = rate * execution["native_hop_samples"] / execution["native_sample_rate_hz"]
    cuts, fades = set(), []
    previous_end = None
    for window in execution["windows"]:
        start, end = window["start_frame"], window["end_frame"]
        overlap = window.get("rest_crossfade_frames", 0)
        fade_in = window.get("rest_fade_in_frames", 0)
        fade_out = window.get("rest_fade_out_frames", 0)
        if overlap != (max(0, previous_end - start) if previous_end is not None else 0) or end <= start + overlap:
            raise ValueError("Inconsistent render window overlap")
        if min(fade_in, fade_out) < 0 or fade_in + fade_out + overlap > end - start or (overlap and fade_in):
            raise ValueError("Inconsistent render window fades")
        if overlap:
            cuts.remove(round(previous_end * scale))
            fades.append((round(start * scale), round(previous_end * scale), "rest_crossfade"))
        elif fade_in:
            fades.append((round(start * scale), round((start + fade_in) * scale), "rest_fade_in"))
        else:
            cuts.add(round(start * scale))
        if fade_out:
            fades.append((round((end - fade_out) * scale), round(end * scale), "rest_fade_out"))
        else:
            cuts.add(round(end * scale))
        previous_end = end
    return sorted(cuts), fades


@dataclass
class Trace:
    rate: int
    half_frame: int
    centers: np.ndarray
    edges: np.ndarray
    active: np.ndarray
    cents: np.ndarray
    probability: np.ndarray

    @classmethod
    def extract(cls, audio, rate):
        import librosa

        hop, half = round(rate * HOP_MS / 1000), round(rate * 1024 / 48000)
        f0, voiced, prob = librosa.pyin(audio, sr=rate, frame_length=half * 2, hop_length=hop,
                                       fmin=librosa.midi_to_hz(36), fmax=librosa.midi_to_hz(84),
                                       resolution=0.1, center=True)
        centers = np.arange(0, len(audio), hop)
        edges = np.r_[0, (centers[1:] + centers[:-1]) // 2, len(audio)]
        energy = np.r_[0., np.cumsum(audio ** 2, dtype=np.float64)]
        rms = np.sqrt(np.diff(energy[edges]) / np.diff(edges))
        gate = max(1e-3, float(rms.max()) * 10 ** (-32 / 20))
        n = len(centers)
        cents = 6900 + 1200 * np.log2(f0[:n] / 440)
        probability = np.where(voiced[:n] & (rms >= gate) & np.isfinite(cents), prob[:n], 0.)
        return cls(rate, half, centers, edges, rms >= gate, cents, probability), {
            "librosa": librosa.__version__, "method": "centered pYIN", "frame_samples": half * 2,
            "hop_samples": hop, "midi_range": [36, 84], "resolution_cents": 10, "rms_gate": gate,
        }

    def edge(self, reference, sample=None, reason="estimated"):
        return {"status": reason, "sample": sample,
                "signed_error_ms": None if sample is None else round(1000 * (sample - reference) / self.rate, 3)}

    def inspect(self, note, prev, following):
        start, end = note.start_sample, note.end_sample
        inside = (self.centers >= start + self.half_frame) & (self.centers <= end - self.half_frame)
        error = self.cents - note.midi_pitch * 100
        strong = inside & (self.probability >= STRONG)
        usable = inside & (self.probability >= WEAK)
        status = "measured" if sustained(strong) else "weak" if sustained(usable) else "insufficient"
        pitch = {
            "status": status, "interior_frames": int(inside.sum()),
            "strong_frames": int(strong.sum()), "usable_frames": int(usable.sum()),
            "median_signed_cents": median(error[strong]) if status == "measured" else None,
            "median_abs_cents": median(abs(error[strong])) if status == "measured" else None,
            "weak_only_median_signed_cents": median(error[usable]) if status == "weak" else None,
        }

        # A target run must have its own sustained anchor well inside this note.
        # A previous note's tail or a fleeting crossing cannot supply that evidence.
        matches = (self.probability >= WEAK) & (abs(error) <= BAND)
        for other in (prev, following):
            if other and other.midi_pitch != note.midi_pitch:
                matches &= abs(error) + 20 <= abs(self.cents - 100 * other.midi_pitch)
        anchors = [(a, b) for a, b in runs(matches) if sustained(strong[a:b])]
        row = asdict(note) | {"pitch": pitch, "target_runs_samples": [
            [int(self.edges[a]), int(self.edges[b])] for a, b in anchors]}
        for idx, (key, reference, neighbor) in enumerate((("onset", start, prev), ("release", end, following))):
            lower, upper = bounds(self.rate, note, neighbor, idx)
            adjacent = neighbor and (neighbor.start_sample if idx else neighbor.end_sample) == reference
            if adjacent and neighbor.midi_pitch == note.midi_pitch:
                row[key] = self.edge(reference, reason="same_pitch_join")
            elif len(anchors) != 1:
                row[key] = self.edge(reference, reason="multiple_target_runs" if anchors else "no_strong_target_run")
            else:
                edge = int(self.edges[anchors[0][idx]])
                if edge in (0, self.edges[-1]) or not lower < edge < upper:
                    row[key] = self.edge(reference, reason="censored_or_outside_margin")
                else:
                    row[key] = self.edge(reference, edge)

            if not adjacent:
                row["activity_" + key] = self.activity_edge(note, idx, lower, upper)
        return row

    def activity_edge(self, note, idx, lower, upper):
        # Only measure activity beside a written rest. Require quiet and sound on opposite sides.
        reference = note.end_sample if idx else note.start_sample
        candidates = []
        for a, b in runs(self.active):
            i = (a, b)[idx]
            sample = int(self.edges[i])
            if not lower < sample < upper:
                continue
            quiet = self.active[i:i + MIN_RUN] if idx else self.active[max(0, i - MIN_RUN):i]
            overlap = min(note.end_sample, self.edges[b]) - max(note.start_sample, self.edges[a])
            if overlap >= MIN_RUN * HOP_MS * self.rate / 1000 and len(quiet) == MIN_RUN and not quiet.any():
                candidates.append(sample)
        if len(candidates) == 1:
            return self.edge(reference, candidates[0])
        return self.edge(reference, reason="multiple_edges" if candidates else "no_isolated_edge")

    def transition(self, left, right):
        """Estimate a unique pitch midpoint crossing only between independently supported tones."""
        ref = right["start_sample"]
        first, last = left["release"]["sample"], right["onset"]["sample"]
        if first is None or last is None:
            return self.edge(ref, reason="unresolved_target_edge")
        i = int(np.searchsorted(self.centers, first)) - 1
        j = int(np.searchsorted(self.centers, last))
        if j <= i or not np.all(self.probability[i:j + 1] >= WEAK):
            return self.edge(ref, reason="disconnected_voicing")
        direction = np.sign(right["midi_pitch"] - left["midi_pitch"])
        delta = (self.cents[i:j + 1] - 50 * (left["midi_pitch"] + right["midi_pitch"])) * direction
        if delta[0] >= 0 or delta[-1] <= 0 or np.count_nonzero(np.diff(delta >= 0)) != 1:
            return self.edge(ref, reason="ambiguous_pitch_crossing")
        index = i + int(np.argmax(delta >= 0))
        return self.edge(ref, int(self.edges[index]))

    def measure(self, notes, short_ids, cuts=(), fades=()):
        rows = []
        for i, note in enumerate(notes):
            prev = notes[i - 1] if i else None
            following = notes[i + 1] if i + 1 < len(notes) else None
            row = self.inspect(note, prev, following)
            # A PCM edge at a render cut cannot demonstrate a natural vocal release or attack.
            # Window positions only censor observations, never supply a timing estimate.
            for key, ref in (("onset", note.start_sample), ("release", note.end_sample)):
                for field in (key, "activity_" + key):
                    sample = row.get(field, {}).get("sample")
                    if sample is None:
                        continue
                    # A release is the exclusive end of the last active hop.
                    position = sample - 1 if key == "release" else sample
                    processing = next((name for a, b, name in fades if a <= position < b), None)
                    if processing:
                        row[field]["processing"] = processing
                    elif any(abs(sample - cut) <= self.rate * HOP_MS / 1000 for cut in cuts):
                        row[field] = self.edge(ref, reason="censored_at_render_cut") | {"observed_edge": sample}
            row["original_short"] = note.note_id in short_ids
            if prev and prev.end_sample == note.start_sample and prev.midi_pitch != note.midi_pitch:
                row["change"] = self.transition(rows[-1], row)
            rows.append(row)
        return rows


def errors(values):
    return {"n": len(values), "median_signed": median(values) if values else None,
            "median_abs": median(np.abs(values)) if values else None,
            "p90_abs": round(float(np.percentile(np.abs(values), 90)), 2) if values else None,
            "max_abs": round(float(np.max(np.abs(values))), 2) if values else None}


def summarize(rows):
    pitch = [row["pitch"] for row in rows]
    values = [p["median_signed_cents"] for p in pitch if p["status"] == "measured"]
    absolute = [p["median_abs_cents"] for p in pitch if p["status"] == "measured"]
    result = {"notes": len(rows), "pitch_cents": errors(values) | {
        "status": dict(Counter(p["status"] for p in pitch)),
        "median_of_per_note_median_abs": median(absolute) if absolute else None,
        "within_50": sum(abs(c) <= 50 for c in values), "within_100": sum(abs(c) <= 100 for c in values)}}
    for name in ("onset", "release", "change", "activity_onset", "activity_release"):
        edges = [row[name] for row in rows if name in row]
        result[name + "_ms"] = errors([e["signed_error_ms"] for e in edges if e["sample"] is not None]) | {
            "eligible": len(edges), "status": dict(Counter(e["status"] for e in edges)),
            "processed": dict(Counter(e["processing"] for e in edges if "processing" in e))}
    return result


def read(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return data.get("result", data)


def pin(path):
    return {"path": str(path.resolve()), "sha256": sha256(path.read_bytes()).hexdigest()}


def measure(song_path, preflight_path, wav_path, receipt_path, excerpt=False):
    portable = read(song_path)
    song = portable["song"].copy()
    song["alignments"] = song.pop("occurrences")
    state = State(SongRevision.model_validate(song), portable["metadata"], portable["parent_revision_sha256"])
    preflight, receipt = read(preflight_path), read(receipt_path)
    if portable["revision_sha256"] != state.sha or preflight["revision_sha256"] != state.sha:
        raise ValueError("Song and original preflight revisions disagree")
    short = {issue["note_id"] for issue in preflight["issues"] if issue["code"] == "note_too_short"}
    clock = state.document.clock
    notes = sorted([Note(m.id, *resolve_span(m.timing, clock), m.midi_pitch) for m in state.document.melody],
                   key=lambda n: n.start_sample)
    if (len(short) != preflight["summary"]["short_note_count"] or not short <= {n.note_id for n in notes}
            or len(notes) != preflight["summary"]["note_count"] or not notes
            or any(a.end_sample > b.start_sample for a, b in zip(notes, notes[1:]))):
        raise ValueError("Expected monophonic notes matching the preflight")
    inputs = {name: pin(path) for name, path in (("song", song_path), ("preflight", preflight_path),
                                                ("wav", wav_path), ("receipt", receipt_path))}
    audio, rate = sf.read(wav_path, dtype="float64")
    meta = receipt["audio"]
    if (audio.ndim != 1 or not np.all(np.isfinite(audio)) or not np.any(audio)
            or meta["sha256"] != inputs["wav"]["sha256"] or rate != clock.sample_rate_hz
            or rate != meta["sample_rate_hz"] or len(audio) != meta["frames"] or meta["start_sample"] != 0
            or receipt["mode"] != "score" or (not excerpt and len(audio) != clock.end_samples)):
        raise ValueError("Expected a finite non-silent mono score WAV matching the receipt and song clock")
    if excerpt:
        if receipt["backend"] != "soulx-singer" or len(audio) >= clock.end_samples:
            raise ValueError("Expected an aligned SoulX prefix")
        notes = notes[:len(receipt["requested"])]
    elif receipt["revision_sha256"] != state.sha or receipt.pop("receipt_sha256") != digest(receipt):
        raise ValueError("Wrong or modified Gen 3 render receipt")
    cuts, fades = [], []
    if receipt["backend"] == "soulx-singer":
        cuts, fades = render_boundaries(receipt["execution"], rate)
        for n, req in zip(notes, receipt["requested"], strict=True):
            if any(req[k] != v for k, v in asdict(n).items()):
                raise ValueError(f"Receipt request disagrees with score for {n.note_id}")
    if not notes or notes[0].start_sample < 0 or notes[-1].end_sample > len(audio):
        raise ValueError("Missing score notes or incomplete WAV for this selection")
    trace, method = Trace.extract(audio, rate)
    rows = trace.measure(notes, short, cuts, fades)
    return {
        "inputs": inputs, "script_sha256": pin(Path(__file__))["sha256"], "revision_sha256": state.sha,
        "backend": receipt["backend"], "excerpt": excerpt, "sample_rate_hz": rate, "frames": len(audio),
        "method": method | {
            "strong_probability": STRONG, "usable_probability": WEAK, "minimum_consecutive_hops": MIN_RUN,
            "pitch": "Median signed error across all strong interior frames, without tuning or pitch selection. "
                     "The entire centered window must fit inside the written note. Weak-only notes excluded.",
            "edges": f"Entry and exit of an isolated +/-{BAND} cent run with a strong interior anchor. "
                     "Usable voiced frames must favor the target over different neighbors by at least 20 cents. "
                     f"Search strictly within {MARGIN_MS} ms, bounded on each side by that note or gap midpoint.",
            "change": "Single continuous voiced crossing of the midpoint in cents at a distinct-pitch join. "
                      "Counted on the incoming note. Same-pitch joins have no identifiable pitch transition.",
            "activity": "Isolated RMS crossings beside rests or outer boundaries, independent of pitch.",
            "censor_only_render_cuts_samples": cuts,
            "rest_processing": [{"start_sample": a, "end_sample": b, "processing": name} for a, b, name in fades],
            "censor": "No natural edge inferred within one hop of a hard cut. Edges within a rest fade "
                      "or crossfade are included as processed WAV observations, not natural attacks or releases.",
            "limits": "Signed errors are observed minus score. Nulls do not enter percentiles. "
                      "Pitch windows cannot establish note or syllable identity. No phoneme or listening verdict.",
        },
        "all": summarize(rows), "original_short": summarize([r for r in rows if r["original_short"]]),
        "notes": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("song", "preflight", "wav", "receipt", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--excerpt", action="store_true", help="Score only the requested prefix in a legacy SoulX WAV")
    args = parser.parse_args()
    result = measure(args.song, args.preflight, args.wav, args.receipt, args.excerpt)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({key: result[key] for key in ("all", "original_short")}, indent=2))


if __name__ == "__main__":
    main()
