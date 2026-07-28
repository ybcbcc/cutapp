from __future__ import annotations

import io
import json
from urllib.parse import parse_qs

import pytest

from features.song_alignment.services.myhkw_open_api import (
    AUDIO_API_URL,
    LRC_API_URL,
    OpenMusicApiError,
    OpenMusicConfig,
    fetch_lrc_text,
    resolve_audio_url,
)


class _Headers(dict):
    def get_content_type(self) -> str:
        return str(self.get("Content-Type") or "application/json")


class _Response(io.BytesIO):
    def __init__(self, payload: object, content_type: str = "application/json") -> None:
        if isinstance(payload, bytes):
            body = payload
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        super().__init__(body)
        self.headers = _Headers({"Content-Type": content_type})

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


def test_audio_and_lrc_use_paid_post_without_key_in_url() -> None:
    api_key = "unit-test-paid-key"
    config = OpenMusicConfig(api_key=api_key)
    responses = [
        _Response({"code": 1, "data": "https://media.example.test/full.mp3?token=abc"}),
        _Response({"code": 1, "data": "[00:01.00]第一句\n[00:05.00]第二句"}),
    ]
    requests = []

    def opener(request, timeout):
        requests.append((request, timeout))
        return responses.pop(0)

    audio_url = resolve_audio_url(
        "004Vl6HS0IKK6a",
        "qq",
        config,
        timeout=9,
        opener=opener,
    )
    lrc = fetch_lrc_text(
        "004Vl6HS0IKK6a",
        "qq",
        config,
        timeout=9,
        opener=opener,
    )

    assert audio_url.startswith("https://media.example.test/")
    assert "[00:05.00]第二句" in lrc
    assert [item[0].full_url for item in requests] == [AUDIO_API_URL, LRC_API_URL]
    assert all(item[0].method == "POST" for item in requests)
    assert all(api_key not in item[0].full_url for item in requests)
    assert all(parse_qs(item[0].data.decode())["key"] == [api_key] for item in requests)
    assert api_key not in repr(config)


@pytest.mark.parametrize(
    "value",
    [
        "http://media.example.test/song.mp3",
        "https://user:password@media.example.test/song.mp3",
        "https://127.0.0.1/song.mp3",
        "https://media.example.test/song.mp3#fragment",
        "https://media.example.test:444/song.mp3",
    ],
)
def test_audio_url_rejects_unsafe_locations(value: str) -> None:
    def opener(request, timeout):
        return _Response({"code": 1, "data": value})

    with pytest.raises(OpenMusicApiError, match="歌曲地址"):
        resolve_audio_url(
            "song-id",
            "qq",
            OpenMusicConfig(api_key="unit-test-paid-key"),
            opener=opener,
        )


def test_protocol_html_is_rejected_without_leaking_key() -> None:
    api_key = "unit-test-paid-key"

    def opener(request, timeout):
        return _Response(b"<!doctype html><html>home</html>", "text/html")

    with pytest.raises(OpenMusicApiError) as captured:
        fetch_lrc_text(
            "song-id",
            "qq",
            OpenMusicConfig(api_key=api_key),
            opener=opener,
        )

    assert "HTML" in str(captured.value)
    assert api_key not in str(captured.value)
