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
        pitches = target["note_pitch"].gather(1, target["mel2note"]).view(-1).cpu().numpy()
        for note in segment["notes"]:
            part = pitches[note["start_frame"]-start:note["end_frame"]-start]
            matched = int(np.count_nonzero(part == note["midi_pitch"]))
            if not len(part) or matched < .8*len(part):
                raise ValueError(f"Note {note['id']} lost too many MIDI conditioning frames")
            all_notes.append({"id": note["id"], "midi_pitch": note["midi_pitch"], "frames": len(part),
                              "matching_frames": matched})
        with torch.inference_mode():
            rendered = model.infer({"prompt": prompt, "target": target}, auto_shift=False, pitch_shift=0,
                                   n_steps=payload["steps"], cfg=payload["cfg"], control="score",
                                   use_fp16=True).view(-1).float().cpu().numpy()
        if len(rendered) != (stop-start)*HOP:
            raise RuntimeError("SoulX-Singer generated an unexpected number of native frames")
        left, right = start*HOP, min(stop*HOP, len(audio))
        audio[left:right] = rendered[:right-left]
        windows.append({"start_frame": start, "end_frame": stop, "native_samples": len(rendered)})
    sf.write("native.wav", audio, RATE, subtype="FLOAT")
    Path("receipt.json").write_text(json.dumps({
        "torch": torch.__version__, "device": torch.cuda.get_device_name(), "dtype": "float16",
        "native_sample_rate_hz": RATE, "native_hop_samples": HOP, "model_config_sha256": sha256(cfg_file.read_bytes()).hexdigest(),
        "mode": "score", "reference": reference, "input_notes": all_notes, "windows": windows,
        "elapsed_seconds": perf_counter()-started,
    }), encoding="utf-8")


if __name__ == "__main__":
    run(json.load(sys.stdin))
