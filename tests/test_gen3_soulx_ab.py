import importlib
from pathlib import Path
import shutil

import numpy as np
import pytest
import soundfile as sf


@pytest.fixture
def ab(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("verify_gen3_soulx_ab")


@pytest.mark.parametrize("change", [{"midi_pitch": 62}, {"start_sample": 1}, {"phonemes": ["AH1"]}])
def test_changed_note_rejected_even_if_count_matches(ab, change):
    expected = {"note_id": "n", "start_sample": 0, "end_sample": 1000, "midi_pitch": 60, "phonemes": ["IH1"]}
    with pytest.raises(ValueError, match="Different note"):
        ab.match_notes([expected], [expected | change])


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="Needs the external FFmpeg loudness meter")
def test_pcm24_backing_cancels_exactly_after_two_gain_changes(ab, tmp_path):
    time = np.arange(ab.RATE)[:, None] / ab.RATE
    voice = np.sin(2 * np.pi * 440 * time)
    bed = 0.25 * np.cos(2 * np.pi * np.array([100, 150]) * time)
    folder = tmp_path / "ab"
    result = ab.compare(folder, "ffmpeg", bed, {"a": 0.2 * voice, "b": 0.035 * voice})
    assert max(result["delta_lu"].values()) <= 0.15
    backing = sf.read(folder / "backing.wav", dtype="int32")[0].astype("int64")
    for label in ("a", "b"):
        mix = sf.read(folder / f"{label}-mix.wav", dtype="int32")[0].astype("int64")
        dry = sf.read(folder / f"{label}-dry.wav", dtype="int32")[0][:, None]
        np.testing.assert_array_equal(mix - dry, backing)
