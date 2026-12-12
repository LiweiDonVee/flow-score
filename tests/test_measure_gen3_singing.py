"""Known pitch and timing offsets, plus cases where a boundary must remain unknown."""

import importlib
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def analysis(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("measure_gen3_singing")


def test_measured_audio_glide_and_edges(analysis):
    pytest.importorskip("librosa")
    sr = 48000
    t = np.arange(sr) / sr
    # Energy starts 25 ms late and stops 50 ms late. The glide midpoint is 30 ms late.
    midi = np.interp(t, [0, .51, .55, 1], [57, 57, 61, 61])
    hz = 440 * 2 ** ((midi - 69) / 12)
    y = .2 * np.sin(2 * np.pi * np.cumsum(hz) / sr) * ((t >= .225) & (t < .85))
    trace, _ = analysis.Trace.extract(y, sr)
    notes = [analysis.Note("a", 9600, 24000, 57), analysis.Note("b", 24000, 38400, 61)]
    a, b = trace.measure(notes, {"b"})
    assert abs(a["pitch"]["median_signed_cents"]) <= 10
    assert abs(b["pitch"]["median_signed_cents"]) <= 10 and b["original_short"]
    assert b["change"]["signed_error_ms"] == pytest.approx(30, abs=6)
    assert a["activity_onset"]["signed_error_ms"] == pytest.approx(25, abs=5)
    assert b["activity_release"]["signed_error_ms"] == pytest.approx(50, abs=5)
    assert a["onset"]["signed_error_ms"] == pytest.approx(25, abs=10)
    assert b["release"]["signed_error_ms"] == pytest.approx(50, abs=10)


def rows(analysis, bands, target=62):
    centers = np.arange(0, 400, 5)
    edges = np.r_[0, centers[1:] - 3, 400]
    cents, p = np.full(len(centers), np.nan), np.zeros(len(centers))
    for a, b, midi, prob in bands:
        mask = (centers >= a) & (centers < b)
        cents[mask], p[mask] = midi * 100, prob
    trace = analysis.Trace(1000, 21, centers, edges, p > 0, cents, p)
    return trace.measure([analysis.Note("a", 100, 200, 60), analysis.Note("b", 200, 300, target)], set())


def test_previous_pitch_continuing_through_missing_note_is_an_error_not_an_onset(analysis):
    a, b = rows(analysis, [(100, 305, 60, .9)])
    assert b["pitch"]["median_signed_cents"] == -200
    assert a["release"]["sample"] is b["onset"]["sample"] is b["change"]["sample"] is None
    assert analysis.summarize([a, b])["pitch_cents"]["within_50"] == 1


def test_identical_notes_and_ambiguous_half_step(analysis):
    a, b = rows(analysis, [(100, 300, 60, .9)], target=60)
    assert a["release"]["status"] == b["onset"]["status"] == "same_pitch_join"
    assert "change" not in b
    a, b = rows(analysis, [(100, 300, 60.5, .9)], target=61)
    assert a["release"]["sample"] is b["onset"]["sample"] is b["change"]["sample"] is None


def test_weak_or_missing_evidence_does_not_contribute_zero(analysis):
    a, b = rows(analysis, [(100, 205, 60, .25), (225, 240, 62, .95)])
    assert a["pitch"]["status"] == "weak"
    assert b["pitch"]["status"] == "insufficient"
    assert b["onset"]["sample"] is None
    summary = analysis.summarize([a, b])
    assert summary["pitch_cents"]["n"] == 0 and summary["pitch_cents"]["median_abs"] is None
    assert summary["change_ms"]["n"] == 0 and summary["change_ms"]["median_abs"] is None


def test_voicing_gap_and_disjoint_runs_do_not_fake_a_transition(analysis):
    a, b = rows(analysis, [(100, 190, 60, .9), (215, 290, 62, .9)])
    assert a["release"]["sample"] < 200 < b["onset"]["sample"]
    assert b["change"]["status"] == "disconnected_voicing"
    a, b = rows(analysis, [(100, 200, 60, .9), (210, 245, 62, .9), (255, 300, 62, .9)])
    assert b["onset"]["status"] == b["release"]["status"] == "multiple_target_runs"


def test_activity_lying_entirely_in_a_rest_is_not_an_onset_or_release(analysis):
    a, b = rows(analysis, [(40, 80, 60, .9), (320, 380, 62, .9)])
    assert a["activity_onset"]["sample"] is b["activity_release"]["sample"] is None


def test_render_cut_never_supplies_a_natural_release(analysis):
    centers = np.arange(0, 400, 5)
    active = (centers >= 100) & (centers < 230)
    trace = analysis.Trace(1000, 21, centers, np.r_[0, centers[1:] - 3, 400], active,
                           np.full(len(centers), 6000.), active * .9)
    note = analysis.Note("one", 100, 200, 60)
    row, = trace.measure([note], set(), cuts=[230])
    for key in ("release", "activity_release"):
        assert row[key]["status"] == "censored_at_render_cut"
        assert row[key]["signed_error_ms"] is None and row[key]["observed_edge"] == 227
    assert row["onset"]["sample"] == 97

    execution = {"native_hop_samples": 20, "native_sample_rate_hz": 1000, "windows": [
        {"start_frame": 0, "end_frame": 15}, {"start_frame": 10, "end_frame": 30, "rest_crossfade_frames": 5}]}
    cuts, fades = analysis.render_boundaries(execution, 1000)
    assert cuts == [0, 600] and fades == [(200, 300, "rest_crossfade")]
    blended, = trace.measure([note], set(), cuts, fades)
    for key in ("release", "activity_release"):
        assert blended[key]["processing"] == "rest_crossfade"
        assert blended[key]["sample"] == 227 and blended[key]["signed_error_ms"] == 27
    assert "processing" not in blended["onset"]


def test_two_sided_rest_fades_only_mark_affected_edges(analysis):
    execution = {"native_hop_samples": 20, "native_sample_rate_hz": 1000, "windows": [
        {"start_frame": 0, "end_frame": 12, "rest_fade_out_frames": 2},
        {"start_frame": 12, "end_frame": 25, "rest_fade_in_frames": 2}]}
    cuts, fades = analysis.render_boundaries(execution, 1000)
    assert cuts == [0, 500] and fades == [(200, 240, "rest_fade_out"), (240, 280, "rest_fade_in")]
    centers = np.arange(0, 500, 5)
    active = ((centers >= 100) & (centers < 230)) | ((centers >= 265) & (centers < 380))
    trace = analysis.Trace(1000, 21, centers, np.r_[0, centers[1:] - 3, 500], active,
                           np.where(centers < 240, 6000., 6200.), active * .9)
    notes = [analysis.Note("one", 100, 200, 60), analysis.Note("two", 280, 380, 62)]
    a, b = trace.measure(notes, set(), cuts, fades)
    for prefix in ("", "activity_"):
        assert a[prefix+"release"]["processing"] == "rest_fade_out"
        assert b[prefix+"onset"]["processing"] == "rest_fade_in"
        assert a[prefix+"release"]["signed_error_ms"] == 27
        assert b[prefix+"onset"]["signed_error_ms"] == -18
        assert "processing" not in a[prefix+"onset"] and "processing" not in b[prefix+"release"]
    assert analysis.summarize([a, b])["release_ms"]["processed"] == {"rest_fade_out": 1}
