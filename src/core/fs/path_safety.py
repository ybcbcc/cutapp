"""Path normalization and containment helpers."""

from __future__ import annotations

import os
from pathlib import Path, PurePath


def resolve_path(path: str | os.PathLike[str], *, strict: bool = False) -> Path:
    return Path(path).expanduser().resolve(strict=strict)


def normalize_video_path(video_path: str | os.PathLike[str]) -> str:
    return str(resolve_path(video_path)).lower()


def is_subpath(
    path: str | os.PathLike[str] | PurePath,
    parent: str | os.PathLike[str] | PurePath,
) -> bool:
    try:
        current = _normalize_for_compare(path)
        base = _normalize_for_compare(parent)
        return os.path.commonpath([current, base]) == base
    except (OSError, ValueError):
        return False


def _normalize_for_compare(path: str | os.PathLike[str] | PurePath) -> str:
    if isinstance(path, PurePath) and not isinstance(path, Path):
        return os.path.normcase(str(path))
    return os.path.normcase(str(resolve_path(path)))


__all__ = [
    "is_subpath",
    "normalize_video_path",
    "resolve_path",
]

