"""Video file scanning helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

from core.constants import VIDEO_EXTENSIONS
from core.fs.path_safety import is_subpath


def scan_video_files(
    root_dir: str | os.PathLike[str],
    *,
    extensions: Iterable[str] = VIDEO_EXTENSIONS,
    recursive: bool = True,
    exclude_dir_names: Iterable[str] = (),
    exclude_dirs: Iterable[str | os.PathLike[str]] = (),
    resolve: bool = True,
    sort: bool = True,
) -> list[Path]:
    root = Path(root_dir)
    normalized_extensions = {item.lower() for item in extensions}
    excluded_names = set(exclude_dir_names)
    excluded_dirs = [Path(item).resolve() for item in exclude_dirs]

    if not root.exists() or not root.is_dir():
        return []

    files = (
        _scan_recursive(root, normalized_extensions, excluded_names, excluded_dirs)
        if recursive
        else _scan_current_dir(root, normalized_extensions)
    )
    result = [path.resolve() if resolve else path for path in files]
    if sort:
        result.sort(key=lambda item: str(item).lower())
    return result


def _scan_recursive(
    root: Path,
    extensions: set[str],
    exclude_dir_names: set[str],
    exclude_dirs: list[Path],
) -> list[Path]:
    results: list[Path] = []
    for current_root, dir_names, file_names in os.walk(root):
        current_path = Path(current_root)
        dir_names[:] = [
            name
            for name in dir_names
            if name not in exclude_dir_names and not _is_excluded_dir(current_path / name, exclude_dirs)
        ]
        for file_name in file_names:
            file_path = current_path / file_name
            if file_path.suffix.lower() in extensions:
                results.append(file_path)
    return results


def _scan_current_dir(root: Path, extensions: set[str]) -> list[Path]:
    return [path for path in root.iterdir() if path.is_file() and path.suffix.lower() in extensions]


def _is_excluded_dir(path: Path, exclude_dirs: list[Path]) -> bool:
    return any(is_subpath(path, excluded_dir) for excluded_dir in exclude_dirs)


__all__ = [
    "scan_video_files",
]

