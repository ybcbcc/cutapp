from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from features.song_alignment.services.song_fetcher import SongCandidate


def _json(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


def _candidate() -> SongCandidate:
    return SongCandidate(
        source="netease",
        song_id="109530",
        name="童年",
        artist="罗大佑",
        audio_url="https://example.test/song.mp3",
        lrc_url="https://example.test/song.lrc",
    )


def test_song_fetcher_routes_are_registered() -> None:
    from features.song_alignment.api import routes

    paths = {route.path for route in routes.router.routes}
    assert {
        "/api/song/search",
        "/api/song/download_align",
        "/api/song/downloaded_file",
    } <= paths


def test_song_search_returns_ranked_public_candidates(monkeypatch) -> None:
    from features.song_alignment.api import routes

    monkeypatch.setattr(routes, "search_all", lambda *args, **kwargs: ([_candidate()], ["one source failed"]))

    response = routes.api_song_search(
        query="童年",
        artist="罗大佑",
        source="auto",
        limit=20,
        timeout=10,
    )
    body = _json(response)

    assert response.status_code == 200
    assert body["items"][0]["song_id"] == "109530"
    assert body["items"][0]["source_label"] == "网易云音乐"
    assert "audio_url" not in body["items"][0]
    assert body["errors"] == ["one source failed"]


def test_download_align_returns_timeline_and_download_links(tmp_path: Path, monkeypatch) -> None:
    from features.song_alignment.api import routes

    candidate = _candidate()
    song_dir = tmp_path / "童年-罗大佑"
    song_dir.mkdir()
    mp3_path = song_dir / "童年-罗大佑.mp3"
    lrc_path = song_dir / "童年-罗大佑.lrc"
    mp3_path.write_bytes(b"audio")
    lrc_path.write_text("[00:16.00]池塘边的榕树上", encoding="utf-8")
    downloaded = SimpleNamespace(
        candidate=candidate,
        mp3_path=mp3_path,
        lrc_path=lrc_path,
        mp3_size=5,
        lrc_size=lrc_path.stat().st_size,
        reused=False,
    )

    monkeypatch.setattr(routes, "resolve_candidate", lambda **kwargs: candidate)
    monkeypatch.setattr(routes, "download_candidate_with_retry", lambda *args, **kwargs: downloaded)
    monkeypatch.setattr(routes, "read_lrc_plain_lyrics", lambda path: "池塘边的榕树上")
    monkeypatch.setattr(routes, "convert_mp3_path_to_wav_bytes", lambda path: b"wav")
    monkeypatch.setattr(
        routes,
        "separate_vocals",
        lambda path: SimpleNamespace(path=mp3_path, engine="demucs", reused=False),
    )
    monkeypatch.setattr(
        routes,
        "build_alignment_payload",
        lambda *args, **kwargs: {
            "lines": [{"line_num": 1, "text": "池塘边的榕树上", "start_time": 16.0, "end_time": 20.0}],
            "coverage": {"generated_segments": 8},
        },
    )

    response = routes.api_song_download_align(
        query="童年",
        source="netease",
        song_id="109530",
        artist="罗大佑",
        overwrite=False,
        timeout=10,
        fill_instrumental=True,
        min_gap_seconds=2.0,
        beats_per_segment=4,
        include_outro=True,
    )
    body = _json(response)

    assert response.status_code == 200
    assert body["coverage"]["generated_segments"] == 8
    assert body["download"]["song_id"] == "109530"
    assert body["download"]["mp3_url"].startswith("/api/song/downloaded_file")
    assert Path(body["download"]["timeline_path"]).is_file()


def test_uploaded_lrc_is_reduced_to_plain_lyrics() -> None:
    from features.song_alignment.api import routes

    content = routes._lyrics_from_upload(
        "[ar:罗大佑]\n[00:16.00]池塘边的榕树上".encode("utf-8"),
        "童年.lrc",
    )

    assert content == "池塘边的榕树上"


def test_remote_song_page_submits_the_selected_title_and_artist() -> None:
    page = (Path(__file__).resolve().parents[2] / "templates" / "song_txt_match.html").read_text(
        encoding="utf-8"
    )

    assert "fd.append('query',selectedRemote.name)" in page
    assert "fd.append('artist',selectedRemote.artist)" in page
