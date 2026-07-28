"""Shared constants used across application modules."""

from __future__ import annotations


VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".avi",
        ".mov",
        ".mkv",
        ".flv",
        ".wmv",
        ".m4v",
        ".webm",
    }
)

NETWORK_RETRY_KEYWORDS = (
    "urlopen error",
    "unexpected_eof_while_reading",
    "connection reset",
    "connection aborted",
    "connection refused",
    "timed out",
    "timeout",
    "temporary failure",
    "name resolution",
)


__all__ = [
    "NETWORK_RETRY_KEYWORDS",
    "VIDEO_EXTENSIONS",
]

