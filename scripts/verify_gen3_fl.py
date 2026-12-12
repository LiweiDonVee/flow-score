"""Saved-project acceptance for a Sampler-backed guide. No live FL Studio or GUI."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess


def check(ok, why):
    if not ok:
        raise ValueError(why)


def hash_file(path):
    return sha256(path.read_bytes()).hexdigest()


def run(args):
    song = args.song.resolve(strict=True)
    source = args.project.resolve(strict=True)
    original = hash_file(source)
    report = json.loads((song / "verification.json").read_text(encoding="utf8"))
    check(report["result"] == "passed", "Run CLI/MCP acceptance first")
    dest = song / "fl"
    dest.mkdir(exist_ok=False)
    args.scratch.mkdir(parents=True, exist_ok=False)

    def fl(*command):
        proc = subprocess.run([str(args.cli), *map(str, command), "--view", "legacy", "--output-budget", "0"],
                              capture_output=True, timeout=90)
        receipt = json.loads(proc.stdout)
        check(proc.returncode == 0 and receipt["status"] in {"verified", "artifact_ready"},
              f"{command[:2]} failed: {receipt.get('reason_code')}")
        return receipt["data"]

    def inspect(path):
        result = fl("project", "inspect", "--input", path, "--settings")
        check(hash_file(path) == result["source_sha256"], "Project changed while reading")
        return result

    def replace(path, wav, target):
        check(not target.exists(), "Use a new output project")
        request = args.scratch / (target.stem + ".json")
        request.write_text(json.dumps({"channels": [{"index": channel["index"], "sample_path": str(wav)}]}),
                           encoding="utf8")
        saved = fl("project", "edit", "--input", path, "--request", request, "--output", target)
        check(saved["output_sha256"] == hash_file(target), "Unexpected FLP output hash")

    base = inspect(source)
    channels = [c for c in base["channels"] if c["name"] == args.channel]
    check(len(channels) == 1 and channels[0]["type"] == 0, "Expected one matching Sampler")
    channel = channels[0]
    path = Path(channel["sample_path"])
    check(hash_file(path) == report["versions"][0]["wav_sha256"], "Sampler does not use the original guide")
    triggers = [(p, n) for p in base["patterns"] for n in p["notes"] if n["channel_index"] == channel["index"]]
    check(len(triggers) == 1, "Expected one vocal trigger")
    pattern, trigger = triggers[0]
    playlist = fl("playlist", "list", "--project", source, "--arrangement", 0, "--limit", 200)
    check(playlist["source_sha256"] == original and playlist["selection"]["next_offset"] is None, "Incomplete Playlist")
    clip, = [c for c in playlist["clips"] if c.get("pattern_number") == pattern["number"]]
    score_clock = json.loads((song / "v0.song.json").read_bytes())["song"]["clock"]
    check(base["tempo_bpm"] == score_clock["bpm"] and base["ppq"] == 96
          and base["metadata"]["numerator"] == score_clock["meter_numerator"]
          and base["metadata"]["denominator"] == score_clock["meter_denominator"]
          and base["metadata"]["song_mode"] and base["metadata"]["current_arrangement"] == 0,
          "Saved clock differs from the score")
    check(clip["start_tick"] == trigger["start_tick"] == 0 and not clip["muted"]
          and trigger["key"] == 60 and trigger["length_tick"] == clip["length_tick"] == report["versions"][0]["dry_ticks"],
          "Sampler placement differs from the score")
    evidence = {"source_sha256": original, "cli": fl("--version")["version"],
                "source_name": source.name, "bpm": base["tempo_bpm"], "ppq": base["ppq"],
                "pattern_count": len(base["patterns"]), "clip_count": len(playlist["clips"]),
                "trigger": trigger, "clip": clip, "mixer_track": channel["mixer_track"],
                "scope": "saved FLP only", "native_render": "not_run", "versions": []}
    for index, version in enumerate(report["versions"]):
        wav = song / f"v{index}-guide.wav"
        check(hash_file(wav) == version["wav_sha256"], "Guide has changed")
        target = dest / f"v{index}.flp"
        replace(source, wav, target)
        reread = inspect(target)
        expected = deepcopy(base)
        expected["channels"][channel["index"]]["sample_path"] = str(wav)
        for field in ("path", "source_sha256"):
            expected[field] = reread[field]
        check(expected == reread, "Other saved FLP objects changed")
        diff = fl("project", "diff", "--before", source, "--after", target)
        check(diff["change_count"] == 1 and diff["changes"][0]["section"] == "channels"
              and diff["changes"][0]["target"] == channel["index"], "Unexpected FL diff")
        reverse = args.scratch / f"reverse-{index}.flp"
        replace(target, path, reverse)
        check(hash_file(reverse) == original, "Restoring only the original sample did not restore FLP bytes")
        evidence["versions"].append({"project": target.name, "sha256": hash_file(target),
                                     "guide_sha256": version["wav_sha256"], "changes": diff["changes"],
                                     "reverse_sha256": hash_file(reverse), "reverse_byte_identical": True})
    check(hash_file(source) == original and hash_file(path) == report["versions"][0]["wav_sha256"],
          "Source project or original WAV changed")
    evidence["status"] = "verified"
    (dest / "readback.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    print(f"Verified {len(evidence['versions'])} saved projects and byte-identical reverse edits")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", type=Path, required=True)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--song", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--channel", default="Vocal")
    run(parser.parse_args())
