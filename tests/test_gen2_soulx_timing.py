import importlib
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def analysis(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("verify_gen2_soulx_ab")


def hz(midi):
    return 440 * 2 ** ((midi - 69) / 12)


def note(note_id, start, end, midi):
    return {"note_id": note_id, "start_sample": start, "end_sample": end, "hz": hz(midi), "midi_pitch": midi}


def trace(analysis, bands, *, unvoiced=(), weak=()):
    f0 = np.full(16, np.nan)
    for first, last, midi in bands:
        f0[first:last] = hz(midi)
    voiced = np.isfinite(f0)
    active = voiced.copy()
    for first, last in unvoiced:
        active[first:last] = True
    probability = np.where(voiced, .9, 0.)
    probability[list(weak)] = .2
    edges = np.arange(len(f0) + 1) * 10
    activity_ranges = analysis.sustained_ranges(active, edges, minimum_frames=2, bridge_one_frame=True)
    return analysis.AcousticTrace(1000, edges, active, voiced, f0, probability, activity_ranges)


def test_target_onset_and_tail_exclude_previous_pitch_and_weak_voicing(analysis):
    notes = [note("previous", 10, 40, 65), note("new", 90, 125, 67)]
    measured = trace(analysis, [(1, 5, 65), (7, 13, 67)], unvoiced=[(13, 15)], weak=[7])
    report = analysis.pitch_attribution(measured, notes, 1, (65, 155))

    assert report["target_pitch"]["signed_error_ms"] == {"start": -10, "end": 5}
    assert report["previous_pitch_in_lead_in"]["ranges"] == [
        {"range_samples": (40, 50), "full_run_samples": (10, 50), "connected_to_previous_note": True,
         "confident_f0_ms": 10}
    ]
    assert report["ending_tail"]["activity_end_sample"] == 150
    tail = report["ending_tail"]["ms"]
    assert (tail["stable_matching_pitch"], tail["pyin_unvoiced_active"], tail["other_voiced"]) == (5, 20, 0)


@pytest.mark.parametrize("first_midi, second_midi, heard_midi", [(65, 65, 65), (64, 65, 64.5)])
def test_continuous_pitch_shared_by_adjacent_notes_keeps_boundaries_ambiguous(analysis, first_midi, second_midi, heard_midi):
    notes = [note("first", 10, 50, first_midi), note("second", 50, 90, second_midi)]
    measured = trace(analysis, [(2, 8, heard_midi)])
    first = analysis.pitch_attribution(measured, notes, 0, (0, 50))["target_pitch"]
    second = analysis.pitch_attribution(measured, notes, 1, (50, 140))["target_pitch"]

    assert first["end_sample"] is None and first["status"]["end"] == "ambiguous_with_following_note"
    assert second["start_sample"] is None and second["status"]["start"] == "ambiguous_with_previous_note"


def test_voicing_that_reaches_the_native_window_is_censored(analysis):
    notes = [note("last", 30, 90, 67)]
    measured = trace(analysis, [(2, 10, 67)])
    report = analysis.pitch_attribution(measured, notes, 0, (10, 140), native_window=(0, 100))

    assert report["target_pitch"]["end_sample"] is None
    assert report["target_pitch"]["status"]["end"] == "censored_at_native_render_window"
    assert report["ending_tail"]["activity_end_sample"] is None
    assert report["ending_tail"]["ms"]["stable_matching_pitch"] == 10
