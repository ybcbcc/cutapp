from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import numpy as np

from features.song_alignment.services.beat_gap_filler import analyze_wav_beats


def test_audio_beat_analysis_uses_time_units_and_normalizes_tempo(monkeypatch) -> None:
    captured = {}
    fake_soundfile = ModuleType("soundfile")
    fake_soundfile.read = lambda buffer, always_2d=False: (np.zeros(16000, dtype=np.float32), 16000)

    def fake_beat_track(**kwargs):
        captured.update(kwargs)
        return np.asarray([120.0]), np.asarray([0.25, 0.75])

    fake_librosa = ModuleType("librosa")
    fake_librosa.beat = SimpleNamespace(beat_track=fake_beat_track)
    monkeypatch.setitem(sys.modules, "soundfile", fake_soundfile)
    monkeypatch.setitem(sys.modules, "librosa", fake_librosa)

    result = analyze_wav_beats(b"fake wav bytes")

    assert result.duration == 1.0
    assert result.bpm == 120.0
    assert result.beat_times == (0.25, 0.75)
    assert captured["sr"] == 16000
    assert captured["units"] == "time"


def test_audio_decode_failure_is_reported_without_raising(monkeypatch) -> None:
    fake_soundfile = ModuleType("soundfile")

    def fail_read(buffer, always_2d=False):
        raise RuntimeError("bad wav")

    fake_soundfile.read = fail_read
    monkeypatch.setitem(sys.modules, "soundfile", fake_soundfile)

    result = analyze_wav_beats(b"bad audio")

    assert result.duration == 0.0
    assert result.beat_times == ()
    assert result.detector == "fixed_interval_fallback"
    assert "bad wav" in str(result.warning)
