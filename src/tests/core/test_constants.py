from __future__ import annotations

from core.constants import NETWORK_RETRY_KEYWORDS, VIDEO_EXTENSIONS


def test_video_extensions_cover_current_project_formats():
    expected = {
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".flv",
        ".wmv",
        ".m4v",
        ".webm",
    }

    assert expected.issubset(VIDEO_EXTENSIONS)


def test_video_extensions_are_normalized():
    assert all(item.startswith(".") for item in VIDEO_EXTENSIONS)
    assert all(item == item.lower() for item in VIDEO_EXTENSIONS)


def test_network_retry_keywords_are_normalized():
    assert "timeout" in NETWORK_RETRY_KEYWORDS
    assert "connection reset" in NETWORK_RETRY_KEYWORDS
    assert all(item == item.lower() for item in NETWORK_RETRY_KEYWORDS)

