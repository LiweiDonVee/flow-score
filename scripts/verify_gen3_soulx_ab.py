"""Recreate the Lights On reference comparison and check Sampler swaps without live FL.

Requires the original saved-project stem previews, the Gen 3 guide verification,
and the two SoulX render receipts. Only writes to new ab, fl and scratch directories.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly
import soundfile as sf

from verify_gen2_soulx_ab import Audio, measure_level, read_json
from verify_gen3_fl import check, hash_file, verify_fl_projects

RATE = 48000
FRAMES = RATE * 48
TRACKS = ("drums", "bass", "guitar", "pad", "keys-bell", "vocal")
MAX_DELTA_LU = 0.15
MAX_PEAK_DBTP = -1.0


def load_stems(root, project_hash, guide_hash):
    # Sum at source rate, then convert the shared signal once. Do not trim lead-in
    # silence, time-stretch tails, or use an inverted vocal from a mastered mix.
    stems = []
    total = np.zeros((44100 * 48, 2))
    for track, name in enumerate(TRACKS, start=1):
        folder = root / ("B-" + name)
        receipt = read_json(folder / "preview.json")
        artifact, = receipt["artifacts"]
        scope = receipt["scope"]
        route = scope["routing"]
        dependency, = receipt["known_sample_dependencies"]
        check(receipt["source"]["sha256"] == project_hash and dependency["sha256"] == guide_hash
              and receipt["status"] == "ready" and receipt["native_render"]["status"] == "verified"
              and scope["native_timeline_preserved"] and scope["arrangement"] == 0
              and not route["master_fx"] and route["mixer_track"] == track
              and route["preserved_input_tracks"] == [track]
              and receipt["timeline"]["start_seconds"] == artifact["source_start_seconds"] == 0,
              f"Unexpected source, timeline or routing: {folder}")
        stem = Audio.read(folder / "audio.wav")
        check(stem.sha256 == artifact["sha256"] and stem.rate == 44100
              and stem.pcm.shape[1] == 2 and len(stem.pcm) >= len(total),
              f"Incomplete or changed stem: {folder}")
        included = name != "vocal"
        if included:
            total += stem.pcm[:len(total)]
        active = np.flatnonzero(np.max(np.abs(stem.pcm), axis=1) > 0.0002)
        stems.append({**stem.describe(), "included": included, "mixer_track": track,
                      "source_project": receipt["source"], "tail_cut_frames_at_source_rate": len(stem.pcm) - len(total),
                      "first_sample_above_0.0002": int(active[0])})
    backing = resample_poly(total, 160, 147, axis=0, window=("kaiser", 8.6))
    check(backing.shape == (FRAMES, 2), "Unexpected backing length")
    return backing, stems


def vocal(path, receipt, backend, frames):
    raw = Audio.read(path)
    info = receipt["audio"]
    check(receipt["backend"] == backend and info["sha256"] == raw.sha256 and not info.get("clipped_samples", 0)
          and info["start_sample"] == 0 and info["beat_sha256"] is None
          and info["sample_rate_hz"] == raw.rate == RATE and info["frames"] == len(raw.pcm) == frames
          and raw.pcm.shape[1] == info["channels"] == 1, f"Dry WAV differs from receipt: {path}")
    return raw


def notes(render):
    result = []
    for request, unit in zip(render["requested"], render["compiled"], strict=True):
        pitch, = request["pitches"]
        result.append({key: pitch[key] for key in ("start_sample", "end_sample", "note_id", "midi_pitch")} |
                      {"unit_id": request["unit_id"], "phonemes": request["phonemes"],
                       "line_id": unit["line_id"], "syllable_id": unit["syllable_id"]})
    return result


def match_notes(reference, actual):
    check(len(reference) == len(actual), "Note count mismatch")
    for ref, note in zip(reference, actual, strict=True):
        check(all(note[k] == v for k, v in ref.items()), f"Different note request: {ref['note_id']}")


def excerpt(directory, guide, candidate):
    source = read_json(directory / "fixture" / "excerpt-source.json")
    previous = read_json(directory / "lights-on-soulx-render.json")["result"]
    check(previous["execution"]["reference"] == candidate["execution"]["reference"]
          and previous["execution"]["model_config_sha256"] == candidate["execution"]["model_config_sha256"]
          and all(candidate["settings"][k] == previous["settings"][k] for k in ("steps", "cfg", "seed")),
          "The SoulX reference, model configuration or sampling controls differ")
    check(guide["plan_sha256"] == source["plan_hash"]
          and guide["audio"]["sha256"] == source["source_formant_sha256"]
          and guide["document_sha256"] == source["revision_hash"] == previous["revision_sha256"]
          and previous["plan_sha256"] == source["excerpt_plan_sha256"]
          and source["sample_rate_hz"] == RATE, "Old excerpt provenance mismatch")
    voice = vocal(directory / "lights-on-soulx-aligned.wav", previous, "soulx-singer", previous["audio"]["frames"])
    start, end = source["audition_start_sample"], source["audition_end_sample"]
    check(0 <= start < end <= min(FRAMES, len(voice.pcm)), "Excerpt outside recording")
    subset = [n for n in candidate["requested"] if start < n["end_sample"] and n["start_sample"] < end]
    check(len(subset) == source["unchanged_units"] == 20 and start <= subset[0]["start_sample"]
          and subset[-1]["end_sample"] == end, "Excerpt does not cover the original notes exactly")
    match_notes(notes(guide)[:len(subset)], previous["requested"])
    return voice, {"project_sample_window": [start, end], "matching_requested_notes": len(subset),
                   "first_note": subset[0]["note_id"], "last_note": subset[-1]["note_id"],
                   "old_settings": previous["settings"], "new_settings": candidate["settings"],
                   "comparison_scope": "same requested notes; generation window and conditioning may differ"}


def write_check(path, pcm, ffmpeg):
    check(np.max(np.abs(pcm)) < 1, f"Clipping: {path.name}")
    sf.write(path, pcm, RATE, subtype="PCM_24")
    saved = Audio.read(path)
    check(saved.rate == RATE and np.array_equal(saved.pcm, pcm), f"PCM readback failed: {path.name}")
    level = measure_level(ffmpeg, RATE, path)
    check(level.true_peak_dbtp <= MAX_PEAK_DBTP, f"Insufficient headroom: {path.name}")
    return saved.pcm, {**saved.describe(), **level.describe()}


def pcm24(pcm):
    return np.rint(pcm * 2**23) / 2**23


def compare(folder, ffmpeg, backing, voices, *, cropped=False):
    folder.mkdir(exist_ok=False)
    fade = np.linspace(0, 1, RATE // 100)[:, None]
    backing = backing.copy()
    backing[-len(fade):] *= fade[::-1]
    if cropped:
        backing[:len(fade)] *= fade
    # Measure dual-mono for the gain calculation; meter the written mono and
    # stereo files separately. Both comparisons use a single linear gain per take.
    backing_db = -20.4 - measure_level(ffmpeg, RATE, backing).integrated_lufs
    beat = backing * 10 ** (backing_db / 20)
    gains = {}
    takes = {}
    for label, voice in voices.items():
        data = voice.copy()
        if cropped:
            data[:len(fade)] *= fade
            data[-len(fade):] *= fade[::-1]
        gain = -20 - measure_level(ffmpeg, RATE, np.repeat(data, 2, axis=1)).integrated_lufs
        gains[label] = gain
        takes[label] = data * 10 ** (gain / 20)
    # Reduce all gains together if a mix needs more true-peak headroom.
    peak = max(measure_level(ffmpeg, RATE, beat + dry).true_peak_dbtp for dry in takes.values())
    trim = min(0, MAX_PEAK_DBTP - 0.25 - peak)
    scale = 10 ** (trim / 20)
    bed, bed_info = write_check(folder / "backing.wav", pcm24(beat * scale), ffmpeg)
    rows = []
    for label, take in takes.items():
        dry, dry_info = write_check(folder / f"{label}-dry.wav", pcm24(take * scale), ffmpeg)
        # Quantize components first. Subtraction of decoded PCM24 is exact.
        mix, mix_info = write_check(folder / f"{label}-mix.wav", bed + dry, ffmpeg)
        residual = np.count_nonzero(mix - dry - bed)
        check(not residual, f"Backing changed: {label}")
        rows.append({"label": label, "gain_db": gains[label] + trim, "dry": dry_info, "mix": mix_info,
                     "backing_residual_nonzero_values": int(residual)})
    delta = {kind: round(abs(rows[0][kind]["integrated_lufs"] - rows[1][kind]["integrated_lufs"]), 2)
             for kind in ("dry", "mix")}
    check(max(delta.values()) <= MAX_DELTA_LU, f"Loudness mismatch: {delta}")
    return {"backing": bed_info, "backing_gain_db": backing_db + trim, "takes": rows, "delta_lu": delta,
            "fade_ms": 10, "fade_scope": "all edges" if cropped else "backing tail only"}


def run(args):
    original = hash_file(args.project)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    ab = output / "ab"
    check(not any(p.exists() for p in (ab, output / "fl", args.scratch)), "Choose new output directories")
    report = read_json(args.song / "verification.json")
    guide = read_json(args.song / "v0-render.json")
    candidate = read_json(args.receipt)
    if "result" in candidate:
        check(candidate["ok"], "Candidate render failed")
        candidate = candidate["result"]
    a = vocal(args.song.resolve() / "v0-guide.wav", guide, "formant", FRAMES)
    b = vocal(args.candidate.resolve(), candidate, "soulx-singer", FRAMES)
    check(a.sha256 == report["versions"][0]["wav_sha256"] and a.sha256 != b.sha256
          and len(guide["requested"]) == len(candidate["compiled"]) == 243, "Wrong guide or candidate")
    match_notes(notes(guide), candidate["requested"])
    previous, window = excerpt(args.previous, guide, candidate)
    start, end = window["project_sample_window"]
    backing, stems = load_stems(args.stems, original, a.sha256)
    full = compare(ab, args.ffmpeg, backing, {"A-formant": a.pcm, "B-soulx": b.pcm})
    short = compare(ab / "excerpt", args.ffmpeg, backing[start:end],
                    {"A-previous": previous.pcm[start:end], "B-current": b.pcm[start:end]}, cropped=True)
    wavs = [(row["label"], Path(row["dry"]["path"]), row["dry"]["sha256"]) for row in full["takes"]]
    wavs.append(("B-raw", b.path, b.sha256))
    saved = verify_fl_projects(args, output / "fl", original, wavs)
    check(saved["mixer_track"] == 6 and saved["bpm"] == 140 and saved["ppq"] == 96
          and saved["trigger"]["length_tick"] * 60 * RATE == FRAMES * saved["bpm"] * saved["ppq"],
          "FL routing or clock mismatch")
    evidence = {
        "status": "verified", "listening": "pending", "native_render": "not_run",
        "scope": "Offline sums of five isolated post-insert stems. FLP Mixer and Master FX not applied to A/B.",
        "backing_method": "Discard tails after 48s, sum stereo frames at 44100 Hz, resample_poly 160/147 Kaiser 8.6",
        "meter": "FFmpeg loudnorm input measurements on final PCM24 WAVs",
        "max_delta_lu": MAX_DELTA_LU, "peak_ceiling_dbtp": MAX_PEAK_DBTP,
        "sources": [a.describe(), b.describe(), previous.describe()], "stems": stems,
        "full": {"matching_requested_notes": len(candidate["requested"]), **full},
        "excerpt": {**window, **short}, "fl_readback": "../fl/readback.json",
    }
    (ab / "comparison.json").write_text(json.dumps(evidence, indent=2, allow_nan=False) + "\n", encoding="utf8")
    print("Full and short-window dry/mix deltas (LU):", full["delta_lu"], short["delta_lu"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True, help="flstudio CLI")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--project", type=Path, required=True, help="Original B FLP")
    parser.add_argument("--stems", type=Path, required=True, help="B-* preview directories")
    parser.add_argument("--song", type=Path, required=True, help="Gen 3 guide acceptance directory")
    parser.add_argument("--previous", type=Path, required=True, help="Previous SoulX excerpt delivery")
    parser.add_argument("--candidate", type=Path, required=True, help="Full aligned SoulX WAV")
    parser.add_argument("--receipt", type=Path, required=True, help="Full SoulX render result JSON")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--channel", default="Vocal")
    run(parser.parse_args())
