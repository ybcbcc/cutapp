from __future__ import annotations

import io
import json
from types import SimpleNamespace

from features.song_alignment.services.beat_gap_filler import (
    AudioBeatAnalysis,
    build_instrumental_timeline,
    find_uncovered_gaps,
    split_gap_on_beats,
)


def _analysis(duration: float, beats: list[float], bpm: float = 120.0) -> AudioBeatAnalysis:
    return AudioBeatAnalysis(duration=duration, bpm=bpm, beat_times=tuple(beats))


def test_timeline_fills_intro_interlude_and_outro_on_beats() -> None:
    aligned = [
        (1, "第一句", 16.0, 20.0),
        (2, "第二句", 22.0, 26.0),
    ]
    beats = [index / 2 for index in range(1, 60)]

    result = build_instrumental_timeline(
        aligned,
        b"wav",
        min_gap_seconds=2.0,
        beats_per_segment=4,
        beat_analyzer=lambda _data: _analysis(30.0, beats),
    )

    assert [gap["gap_type"] for gap in result.coverage["gaps"]] == [
        "intro",
        "interlude",
        "outro",
    ]
    assert result.coverage["gap_count"] == 3
    assert result.coverage["generated_segments"] == 11
    assert result.coverage["uncovered_duration"] == 22.0
    assert [item["line_num"] for item in result.lines] == list(range(1, len(result.lines) + 1))
    assert result.lines[0] == {
        "line_num": 1,
        "original_line_num": None,
        "text": "[前奏卡点 1]",
        "start_time": 0.0,
        "end_time": 2.0,
        "segment_type": "instrumental",
        "gap_type": "intro",
        "is_instrumental": True,
        "beat_count": 4,
        "beat_times": [0.5, 1.0, 1.5, 2.0],
        "split_source": "beat",
        "bpm": 120.0,
    }
    first_lyric = next(item for item in result.lines if item["segment_type"] == "lyric")
    assert first_lyric["start_time"] == 16.0
    assert first_lyric["original_line_num"] == 1


def test_short_normal_lyric_pause_is_not_treated_as_interlude() -> None:
    gaps = find_uncovered_gaps(
        [(1, "a", 0.0, 4.0), (2, "b", 5.5, 9.0)],
        9.0,
        min_gap_seconds=2.0,
    )

    assert gaps == []


def test_gap_uses_fixed_interval_when_no_beats_are_detected() -> None:
    segments = split_gap_on_beats(0.0, 6.0, [], beats_per_segment=4)

    assert [(item["start_time"], item["end_time"]) for item in segments] == [
        (0.0, 2.0),
        (2.0, 4.0),
        (4.0, 6.0),
    ]
    assert all(item["split_source"] == "fixed_interval" for item in segments)


def test_instrumental_semantic_queries_do_not_require_ark_config() -> None:
    from features.embedding_match.services.semantic_analysis_service import analyze_line_queries

    queries, raw_data = analyze_line_queries(
        [
            {
                "line_num": 1,
                "text": "[前奏卡点 1]",
                "segment_type": "instrumental",
                "gap_type": "intro",
                "is_instrumental": True,
            },
            {
                "line_num": 2,
                "text": "[间奏卡点 1]",
                "segment_type": "instrumental",
                "gap_type": "interlude",
                "is_instrumental": True,
            },
        ],
        env={},
    )

    assert queries == {
        1: {"type": "emotion", "keyword": "唯美氛围 空镜 开场"},
        2: {"type": "action", "keyword": "节奏感 转场 动态画面"},
    }
    assert raw_data["lyrics_text"] == ""
    assert all(item["direct_instrumental_query"] for item in raw_data["line_debug"])


def test_embedding_upload_preserves_instrumental_metadata(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    from features.embedding_match.api.routes import api_embedding_upload_lyrics

    payload = [
        {
            "line_num": 1,
            "text": "[前奏卡点 1]",
            "start_time": 0.0,
            "end_time": 2.0,
            "segment_type": "instrumental",
            "gap_type": "intro",
            "is_instrumental": True,
            "beat_count": 4,
        }
    ]
    upload = SimpleNamespace(file=io.BytesIO(json.dumps(payload).encode("utf-8")))

    response = api_embedding_upload_lyrics(upload)
    body = json.loads(response.body.decode("utf-8"))

    assert response.status_code == 200
    assert body["lines"][0]["segment_type"] == "instrumental"
    assert body["lines"][0]["gap_type"] == "intro"
    assert body["lines"][0]["beat_count"] == 4


def test_song_alignment_payload_forwards_gap_settings(monkeypatch) -> None:
    from features.song_alignment.api import routes

    captured = {}
    monkeypatch.setattr(routes, "align", lambda wav, lyrics: [(1, lyrics, 4.0, 6.0)])

    def fake_timeline(lines, wav, **kwargs):
        captured.update({"lines": lines, "wav": wav, **kwargs})
        return SimpleNamespace(lines=[{"line_num": 1}], coverage={"gap_count": 1})

    monkeypatch.setattr(routes, "build_instrumental_timeline", fake_timeline)

    payload = routes.build_alignment_payload(
        b"audio",
        "歌词",
        fill_instrumental=True,
        min_gap_seconds=3.5,
        beats_per_segment=8,
        include_outro=False,
    )

    assert payload == {"lines": [{"line_num": 1}], "coverage": {"gap_count": 1}}
    assert captured["enabled"] is True
    assert captured["min_gap_seconds"] == 3.5
    assert captured["beats_per_segment"] == 8
    assert captured["include_outro"] is False
