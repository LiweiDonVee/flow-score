"""Run the optional SoulX-Singer dependency stack in its own Python environment."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

RATE = 24000
HOP = 480


def make_metadata(segment):
    parts = []
    cursor = segment["start_frame"]
    for note in segment["notes"]:
        if note["start_frame"] > cursor:
            parts.append(("<SP>", 0, 1, note["start_frame"] - cursor))
        parts.append(("en_" + "-".join(note["phonemes"]), note["midi_pitch"],
                      3 if note["continuation"] else 2, note["end_frame"]-note["start_frame"]))
        cursor = note["end_frame"]
    if cursor < segment["end_frame"]:
        parts.append(("<SP>", 0, 1, segment["end_frame"] - cursor))
    seconds = [part[-1]*HOP/RATE for part in parts]
    # DataProcessor floors the total frame count. Keep a sub-microsecond
    # roundoff from discarding an entire final frame.
    if int(sum(seconds) * RATE/HOP) < segment["end_frame"]-segment["start_frame"]:
        seconds[-1] += .0000001
    return {"phoneme": " ".join(part[0] for part in parts),
            "note_pitch": " ".join(str(part[1]) for part in parts),
            "note_type": " ".join(str(part[2]) for part in parts),
            "duration": " ".join(f"{value:.7f}" for value in seconds)}


def load_reference(source, name, processor, ffmpeg):
    if name not in ("en_target", "en_prompt"):
        raise ValueError("Choose an upstream English reference")
    folder = source/"example"/"audio"
    native = folder/(name+".mp3")
    metadata = json.loads((folder/(name+".json")).read_text(encoding="utf-8"))[0]
    start, stop = (value/1000 for value in metadata["time"])
    wav = Path("reference.wav").resolve()
    subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(native),
                    "-ss", str(start), "-t", str(stop-start), "-ac", "1", "-ar", str(RATE),
                    "-c:a", "pcm_s16le", "-n", str(wav)],
                   check=True, timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    condition = processor.process(metadata, str(wav))
    return condition, {"name": name, "source_sha256": sha256(native.read_bytes()).hexdigest(),
                       "excerpt_sec": [start, stop], "conditioning_frames": condition["mel2note"].shape[-1]}


def _compact_frames(note, indices, first, token_ids, phone_ids):
    """Reassign marker-only frames in one short English note, never a neighbouring token."""
    phones = note["phonemes"]
    name = note["id"]
    expected = [phone_ids[key] for key in ("<BOW>", *("en_" + p for p in phones), "<SEP>", "<EOW>")]
    if (len(indices) not in (len(phones) + 1, len(phones) + 2)
            or sum(p.endswith(("0", "1", "2")) for p in phones) != 1
            or token_ids[first:first+len(expected)] != expected
            or indices != [first] + [0] * (len(indices)-2) + [first + len(expected) - 1]):
        raise ValueError(f"Note {name} does not match the short-note SoulX-Singer token layout")
    # BOW, one frame per phone in order, then EOW only if there is room.
    # The full token sequence, including SEP and EOW, still enters the text encoder.
    return list(range(first, first + 1 + len(phones))) + indices[len(phones)+1:]


def check_note_frames(target, segment, phone_ids, preserve_note_frames=False):
    receipts = []
    # Validate indices on the CPU once per window instead of synchronizing CUDA per note.
    original = target["mel2note"]
    target = {k: target[k].cpu() for k in ("mel2note", "note_pitch", "note_type", "phoneme")}
    token_ids = target["phoneme"][0].tolist()
    first = 1  # initial PAD
    cursor = segment["start_frame"]
    for note in segment["notes"]:
        if note["start_frame"] > cursor:
            first += 3  # BOW, SP, EOW
        start = note["start_frame"] - segment["start_frame"]
        end = note["end_frame"] - segment["start_frame"]
        mapping = target["mel2note"][0, start:end]
        pitch = note["midi_pitch"]
        matches = target["note_pitch"][0, mapping] == pitch
        frame_count = mapping.numel()
        matched = int(matches.sum().item())
        row = {"id": note["id"], "midi_pitch": pitch, "frames": frame_count, "matching_frames": matched}
        if preserve_note_frames:
            expected_type = 3 if note["continuation"] else 2
            typed = target["note_type"][0, mapping] == expected_type
            padding = mapping == 0
            if not frame_count or frame_count != end - start or ((~padding) & ~(matches & typed)).any().item():
                raise ValueError(f"Note {note['id']} has conflicting SoulX-Singer conditioning frames")
            count = int(padding.sum().item())
            if note.get("compact"):
                indices = _compact_frames(note, mapping.tolist(), first, token_ids, phone_ids)
                mapping.copy_(mapping.new_tensor(indices))
                row.update(compact=True, marker_frames_saved=len(note["phonemes"]) + 3 - frame_count)
            elif count:
                # The upstream processor repeats complete English phone groups. A
                # remainder inside a note can point at PAD (MIDI 0). Extend that
                # note's existing vowel, leaving all mapped phones and rests alone.
                vowels = [phone_ids["en_" + phone] for phone in note["phonemes"] if phone[-1] in "012"]
                if len(vowels) != 1:
                    raise ValueError(f"Note {note['id']} needs one vowel to fill its unassigned conditioning frames")
                nucleus = mapping[matches & typed & (target["phoneme"][0, mapping] == vowels[0])]
                if not nucleus.numel():
                    raise ValueError(f"Note {note['id']} has no mapped vowel in its own conditioning window")
                mapping[padding] = nucleus[-1]
            actual = (target["note_pitch"][0, mapping] == pitch) & (target["note_type"][0, mapping] == expected_type)
            if not actual.all().item():
                raise ValueError(f"Note {note['id']} could not retain its MIDI pitch on every conditioning frame")
            phones = [phone_ids["en_" + phone] for phone in note["phonemes"]]
            indices = mapping[1:1+len(phones)].tolist()
            if (indices != list(range(first + 1, first + 1 + len(phones)))
                    or [token_ids[i] for i in indices] != phones):
                raise ValueError(f"Note {note['id']} lost or reordered a SoulX-Singer phone")
            row["ordered_phones"] = len(phones)
            row.update(matching_frames=frame_count, matching_frames_before_padding=matched, padding_frames_filled=count)
        elif not frame_count or matched < .8 * frame_count:
            raise ValueError(f"Note {note['id']} lost too many MIDI conditioning frames")
        receipts.append(row)
        first += len(note["phonemes"]) + 3
        cursor = note["end_frame"]
    if preserve_note_frames:
        original.copy_(target["mel2note"])
    return receipts


def _place_window(audio, rendered, segment):
    """Suppress boundary transients inside written rests without shifting a sample."""
    import numpy as np

    left = segment["start_frame"] * HOP
    right = min(segment["end_frame"] * HOP, len(audio))
    lead = segment.get("rest_fade_in_frames", 0) * HOP
    tail = segment.get("rest_fade_out_frames", 0) * HOP
    if ((lead and left + lead > segment["notes"][0]["start_frame"] * HOP)
            or (tail and right - tail < segment["notes"][-1]["end_frame"] * HOP)):
        raise ValueError("SoulX-Singer rest fade would overlap a scored note")
    audio[left:right] = rendered[:right-left]
    if lead:
        audio[left:left+lead] *= .5 - .5 * np.cos(np.linspace(0, np.pi, lead))
    if tail:
        audio[right-tail:right] *= .5 + .5 * np.cos(np.linspace(0, np.pi, tail))


def run(payload):
    import numpy as np
    import soundfile as sf
    import torch

    source = Path(payload["source_dir"])
    sys.path.insert(0, str(source))
    from soulxsinger.models.soulxsinger import SoulXSinger
    from soulxsinger.utils.data_processor import DataProcessor
    from soulxsinger.utils.file_utils import load_config

    started = perf_counter()
    if not torch.cuda.is_available():
        raise RuntimeError("SoulX-Singer needs a working CUDA PyTorch runtime")
    cfg_file = source/"soulxsinger"/"config"/"soulxsinger.yaml"
    config = load_config(str(cfg_file))
    if config.audio.sample_rate != RATE or config.audio.hop_size != HOP:
        raise RuntimeError("Use the upstream SoulX-Singer 24 kHz, 480-sample hop model configuration")
    torch.manual_seed(payload["seed"])
    model = SoulXSinger(config)
    checkpoint = torch.load(payload["checkpoint"], map_location="cpu", weights_only=True, mmap=True)
    model.load_state_dict(checkpoint["state_dict"], strict=True)
    del checkpoint
    model.eval().half().to("cuda")
    model.mel.float()
    processor = DataProcessor(HOP, RATE, str(source/"soulxsinger"/"utils"/"phoneme"/"phone_set.json"), "cuda")
    prompt, reference = load_reference(source, payload["reference"], processor, payload["ffmpeg"])
    audio = np.zeros(payload["samples"], dtype=np.float32)
    windows, all_notes = [], []
    for segment in payload["segments"]:
        for note in segment["notes"]:
            for term in note["phonemes"]:
                if "en_"+term not in processor.phone2idx:
                    raise ValueError(f"Note {note['id']} uses ARPAbet token {term!r} outside the model inventory")
        start, stop = segment["start_frame"], segment["end_frame"]
        target = processor.process(make_metadata(segment), None)
        if target["f0"] is not None or target["mel2note"].shape[-1] != stop-start:
            raise RuntimeError("SoulX-Singer rejected the compiled frame clock")
        all_notes.extend(check_note_frames(target, segment, processor.phone2idx, payload.get("preserve_note_frames", False)))
        with torch.inference_mode():
            rendered = model.infer({"prompt": prompt, "target": target}, auto_shift=False, pitch_shift=0,
                                   n_steps=payload["steps"], cfg=payload["cfg"], control="score",
                                   use_fp16=True).view(-1).float().cpu().numpy()
        if len(rendered) != (stop-start)*HOP:
            raise RuntimeError("SoulX-Singer generated an unexpected number of native frames")
        _place_window(audio, rendered, segment)
        windows.append({"start_frame": start, "end_frame": stop, "native_samples": len(rendered),
                        **{k: segment[k] for k in ("rest_fade_in_frames", "rest_fade_out_frames") if k in segment}})
    sf.write("native.wav", audio, RATE, subtype="FLOAT")
    Path("receipt.json").write_text(json.dumps({
        "torch": torch.__version__, "device": torch.cuda.get_device_name(), "dtype": "float16",
        "native_sample_rate_hz": RATE, "native_hop_samples": HOP, "model_config_sha256": sha256(cfg_file.read_bytes()).hexdigest(),
        "mode": "score", "reference": reference, "input_notes": all_notes, "windows": windows,
        "elapsed_seconds": perf_counter()-started,
    }), encoding="utf-8")


if __name__ == "__main__":
    run(json.load(sys.stdin))
