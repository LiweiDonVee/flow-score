import json
import sqlite3
from hashlib import sha256
from pathlib import Path

import pytest

from flow_score.cli import main
from flow_score.core import execute
from flow_score.gen3.store import project


def invoke(song, command, **request):
    response = execute("gen3-" + command, {"project_path": str(song), **request})
    assert response["ok"], response
    return response["result"]


def draft(song, **kwargs):
    items = [{"kind": "samples", "start_sample": i * 24000, "length_samples": 12000} for i in range(2)]
    return invoke(song, "new", id="song", clock={"bpm": 120, "downbeat_sample": 0, "duration_samples": 48000},
                  lyrics=[{"id": "l", "text": "go read"}],
                  melody=[dict(id=f"n{i}", timing=t, midi_pitch=60+i) for i, t in enumerate(items)],
                  flow=[dict(id=f"f{i}", timing=t) for i, t in enumerate(items)],
                  alignments=[dict(id=f"a{i}", slot_id=f"f{i}", note_ids=[f"n{i}"], syllable_id=f"l:w{i+1}:s1")
                              for i in (0, 1)], **kwargs)["revision_sha256"]


def edit(song, parent, *edits, **criteria):
    result = invoke(song, "revise", revision_sha256=parent,
                    alternatives=[{"id": "try", "edits": list(edits)}], **criteria)
    return result["candidates"][0]


def test_outside_lock_replay_and_ineffective_edit(tmp_path):
    song = tmp_path / "片段.flow.sqlite"
    base = draft(song)
    transposition = {"op": "set_pitch", "note_id": "n1", "midi_pitch": 63}
    rejected = edit(song, base, transposition, scope=["a0"])
    assert rejected["failures"] == ["outside_scope"] and "revision_sha256" not in rejected
    shift = {"op": "shift", "track": "flow", "id": "f1", "samples": 120}
    silent = edit(song, base, shift, backend="formant", require_backend_change=True)
    assert silent["status"] == "rejected" and silent["effect"]["changed"] is False
    active = edit(song, base, shift, mode="performance", backend="formant", require_backend_change=True)
    assert active["status"] == "eligible" and active["effect"]["changed_unit_ids"] == ["slot:f1"]
    pin = active["revision_sha256"]
    child = edit(song, pin, transposition, scope=["a1"])
    assert child == edit(song, pin, transposition, scope=["a1"])
    assert child["scope"]["outside_before"] == child["scope"]["outside_after"]
    assert invoke(song, "history")["total"] == 3
    item, = invoke(song, "inspect", revision_sha256=child["revision_sha256"], note_ids=["n1"])["occurrences"]
    assert item["notes"][0]["midi_pitch"] == 63 and item["flow"]["start_sample"] == 24120
    assert not execute("gen3-inspect", dict(project_path=str(song), revision_sha256="0"*64))["ok"]


def test_portable_chain_and_database_integrity(tmp_path):
    song, other = tmp_path / "a.flow.sqlite", tmp_path / "b.flow.sqlite"
    base = key = draft(song)
    for i in range(35):
        key = edit(song, key, dict(op="set_pitch", note_id="n1", midi_pitch=63+i%2))["revision_sha256"]
    assert invoke(song, "history", limit=1)["revisions"][0]["depth"] == 35
    exported = tmp_path / "song.json"
    receipt = invoke(song, "export", revision_sha256=key, output_path=str(exported))
    copied = invoke(other, "import", source_path=str(exported), source_sha256=receipt["sha256"])
    assert copied["revision_sha256"] == key
    assert invoke(other, "inspect", revision_sha256=key) == invoke(song, "inspect", revision_sha256=key)
    assert edit(other, key, dict(op="set_pitch", note_id="n0", midi_pitch=54))["eligible"]
    assert not execute("gen3-new", dict(project_path=str(other), id="overwrite"))["ok"]
    assert invoke(song, "inspect", revision_sha256=base)["occurrences"][1]["notes"][0]["midi_pitch"] == 61
    with sqlite3.connect(song) as db:
        db.execute("UPDATE revisions SET payload=? WHERE sha=?", (b"{}", key))
    assert not execute("gen3-inspect", dict(project_path=str(song), revision_sha256=key))["ok"]
    assert invoke(song, "inspect", revision_sha256=base)["counts"]["notes"] == 2


def test_phonetic_provenance_and_local_constraints(tmp_path):
    song = tmp_path / "lyrics.flow.sqlite"
    base = draft(song)
    explicit = edit(song, base, dict(op="set_pronunciation", word_id="l:w2", reading_index=0))
    assert explicit["changed"] and set(explicit["diff"]["tracks"]) == {"pronunciations"}
    rule = {"kind": "min_rhyme", "target": "red", "line_id": "l", "id": "end", "min_weight": .99}
    choice = dict(op="set_pronunciation", word_id="l:w2", reading_index=1)
    bad = edit(song, base, choice, policy={"hard": [rule]})
    assert bad["status"] == "rejected" and bad["constraints"]["hard"][0]["candidate_phones"] == ["R", "IY1", "D"]
    ok = edit(song, base, choice, policy={"preferences": [rule]}, scope=["a1"])
    assert ok["eligible"] and ok["constraints"]["preferences"][0]["status"] == "fail"
    change, = ok["diff"]["tracks"]["lyrics"]["changes"][0]["word_changes"]
    assert change["id"] == "l:w2"
    assert change["before"]["syllables"][0]["phonemes"] == ["R", "EH1", "D"]
    assert change["after"]["syllables"][0]["phonemes"] == ["R", "IY1", "D"]
    assert ok["diff"]["tracks"]["pronunciations"]["changes"][0]["after"]["reading_index"] == 1
    after = invoke(song, "assess", revision_sha256=ok["revision_sha256"], occurrence_ids=["a1"])
    assert after["facts"]["occurrences"][0]["phonemes"] == ["R", "IY1", "D"]
    assert after["facts"]["coverage"]["projected_occurrences"] == 2
    assert edit(song, base, choice, scope=["a0"])["status"] == "rejected"
    custom = invoke(song, "propose", revision_sha256=base, scope=["a0"],
                    options={"word_ids": ["l:w1"], "texts": ["blue", "easy"],
                             "rebind_equal_syllables": True, "use_model_for_ranking": False})
    assert [c["status"] for c in custom["candidates"]] == ["eligible", "rejected"]
    good = custom["candidates"][0]
    assert good["proposal"]["candidate_sha256"] == good["revision_sha256"]
    assert invoke(song, "inspect", revision_sha256=good["revision_sha256"])["occurrences"][0]["text"] == "blue"


def test_custom_pronunciations_are_shared_between_creation_and_edits(tmp_path):
    song = tmp_path / "custom.flow.sqlite"
    profile = {"pronunciations": {"floskor": ["F L OW1"], "nexword": ["N EH1 K S"]}}
    base = invoke(song, "new", id="s", rhyme_profile=profile,
                  lyrics=[{"id": "l", "text": "floskor"}])["revision_sha256"]
    view = invoke(song, "inspect", revision_sha256=base)
    assert view["tracks"]["lyrics"][0]["words"][0]["syllables"][0]["phonemes"] == ["F", "L", "OW1"]
    link = {"id": "a", "note_ids": ["n"], "syllable_id": "l:w1:s1"}
    note = {"id": "n", "timing": {"kind": "samples", "start_sample": 0, "length_samples": 5000}, "midi_pitch": 60}
    pinned = edit(song, base, {"op": "put_melody", "value": note}, {"op": "put_alignment", "value": link})
    result = invoke(song, "propose", revision_sha256=pinned["revision_sha256"],
                    options={"word_ids": ["l:w1"], "texts": ["nexword"], "rebind_equal_syllables": True})
    chosen = result["candidates"][0]["revision_sha256"]
    assert invoke(song, "inspect", revision_sha256=chosen)["occurrences"][0]["phonemes"] == ["N", "EH1", "K", "S"]


def test_failed_creation_and_cli_retry_never_claim_the_output(tmp_path, capsys):
    song, source, out = (tmp_path / name for name in ("demo.flow.sqlite", "input.json", "receipt.json"))
    request = {"project_path": str(song), "id": "song", "alignments": [{"id": "bad", "note_ids": ["missing"]}]}
    args = ["gen3-new", "--input", str(source), "--output", str(out)]
    source.write_text(json.dumps(request))
    assert main(args) == 2
    assert not json.loads(capsys.readouterr().out)["ok"]
    assert not song.exists() and not out.exists()
    request.pop("alignments")
    source.write_text(json.dumps(request))
    assert main(args) == 0 and json.loads(out.read_bytes())["ok"]
    with pytest.raises(RuntimeError):
        with project(str(tmp_path / "rollback.flow.sqlite"), create=True):
            raise RuntimeError("cancelled")
    assert not (tmp_path / "rollback.flow.sqlite").exists()


def test_source_membership_and_file_grants(tmp_path, monkeypatch):
    from flow_score.gen2.operations import TakeAnalysis
    from flow_score.score import Observation
    raw = Observation(id="t", audio=dict(path=str(tmp_path/"recording.wav"), sha256="1"*64, sample_rate_hz=48000,
                                       frames=60000, channels=1), recording_zero_sec=0,
                      tool={}, diagnostics={}, warnings=[], events=[
                          dict(id="peak", phrase_id="p", peak_sec=.2, offset_sec=.3, prominence="low",
                               confidence="medium", flags=[])])
    evidence = TakeAnalysis(project_rate_hz=48000, recording_zero_sample=0, observation=raw)
    attachment, source = tmp_path/"events.json", tmp_path/"score.json"
    attachment.write_text(evidence.model_dump_json(), encoding="utf-8-sig")
    slot = dict(id="f", timing=dict(kind="samples", start_sample=9600, length_samples=4800),
                source={"take_id": "t", "event_id": "peak"})
    score = execute("gen2-new", {"id": "s", "flow": [slot],
                    "takes": [dict(id="t", audio=raw.audio.model_dump(), zero_sample=0,
                                   analysis_sha256=sha256(attachment.read_bytes()).hexdigest())]})
    source.write_text(json.dumps(score))
    song = tmp_path/"recording.flow.sqlite"
    request = dict(project_path=str(song), source_path=str(source), analysis_paths=[str(attachment)])
    monkeypatch.setenv("FLOW_SCORE_ALLOWED_INPUTS", json.dumps([str(source)]))
    assert not execute("gen3-import", request)["ok"] and not song.exists()
    monkeypatch.setenv("FLOW_SCORE_ALLOWED_INPUTS", json.dumps([str(source), str(attachment)]))
    result = execute("gen3-import", request)["result"]
    assert result["evidence"]["verified_event_links"] == 1
    slot["source"]["event_id"] = "missing"
    invalid = edit(song, result["revision_sha256"], dict(op="put_flow", value=slot))
    assert invalid["status"] == "rejected" and "Unknown analysis event" in invalid["message"]
    assert invoke(song, "history")["total"] == 1


def test_stale_render_wrong_digest_and_tampered_receipt(tmp_path):
    song = tmp_path/"song.flow.sqlite"
    pin = draft(song)
    wav, receipt = tmp_path / "voice.wav", tmp_path / "receipt.json"
    req = dict(project_path=str(song), revision_sha256=pin, mode="score", backend="formant", output_path=str(wav))
    assert not execute("gen3-render", req | {"expected_effect_sha256": "0"*64})["ok"] and not wav.exists()
    response = execute("gen3-render", req)
    assert response["ok"]
    receipt.write_text(json.dumps(response))
    h = dict(project_path=str(song), revision_sha256=pin, receipt_path=str(receipt), ppq=96)
    assert execute("gen3-handoff", h)["result"]["dry"]["length_tick"] == 192
    child = edit(song, pin, dict(op="set_pitch", note_id="n0", midi_pitch=62))["revision_sha256"]
    assert not execute("gen3-handoff", h | {"revision_sha256": child})["ok"]
    response["result"]["backend"] = "soulx-singer"
    receipt.write_text(json.dumps(response))
    assert not execute("gen3-handoff", h)["ok"]


def test_independent_tracks_page_with_and_without_selection(tmp_path):
    song = tmp_path / "notes.flow.sqlite"
    notes = [dict(id=f"n{i}", timing={"kind": "samples", "start_sample": 10000*i, "length_samples": 9000},
                  midi_pitch=60+i) for i in range(5)]
    pin = invoke(song, "new", id="song", melody=notes)["revision_sha256"]
    for selection, expected in [({}, ["n0", "n1", "n2", "n3", "n4"]),
                                ({"note_ids": ["n1", "n2", "n4"]}, ["n1", "n2", "n4"])]:
        seen, offset = [], 0
        while offset is not None:
            view = invoke(song, "inspect", revision_sha256=pin, offset=offset, limit=2, **selection)
            assert view["track_counts"]["melody"] == len(expected)
            seen.extend(n["id"] for n in view["tracks"]["melody"])
            offset = view["next_offset"]
        assert seen == expected


def test_missing_runtime_is_distinct_from_a_valid_vocal_score(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_SCORE_SOULX_CONFIG", str(tmp_path / "not-installed.json"))
    song = tmp_path / "unconfigured.flow.sqlite"
    pin = draft(song)
    change = dict(op="set_pitch", note_id="n1", midi_pitch=64)
    result = edit(song, pin, change, backend="soulx-singer", require_renderable=True)
    assert result["backend_status"] == "compiled"
    assert result["backend"]["runtime_status"] == "unconfigured"
    assert not result["eligible"] and result["failures"] == ["backend_runtime_unavailable"]
    assert invoke(song, "history")["total"] == 1
    invalid = edit(song, pin, dict(op="set_pitch", note_id="missing", midi_pitch=64))
    assert invalid["eligible"] is False and "revision_sha256" not in invalid


def test_concurrent_branches_and_identical_retries_preserve_pins(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    song = tmp_path / "siblings.flow.sqlite"
    base = draft(song)

    def update(value):
        return edit(song, base, dict(op="set_pitch", note_id="n1", midi_pitch=value))["revision_sha256"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        a, b, again, c = pool.map(update, (62, 64, 62, 66))
    assert a == again and len({a, b, c}) == 3
    history = invoke(song, "history")
    assert history["total"] == 4
    assert all(row["parent_revision_sha256"] == base for row in history["revisions"][:-1])


def test_revision_delta_matches_pinned_json_numbers(tmp_path):
    song = tmp_path / "zero.flow.sqlite"
    slot = dict(id="f", timing=dict(kind="samples", start_sample=0, length_samples=12000), gain=0.0)
    base = invoke(song, "new", id="song", flow=[slot])["revision_sha256"]
    result = edit(song, base, dict(op="put_flow", value=slot | {"gain": -0.0}),
                  dict(op="put_flow", value=slot | {"id": "new"}))
    view = invoke(song, "inspect", revision_sha256=result["revision_sha256"])
    assert view["track_counts"]["flow"] == 2
