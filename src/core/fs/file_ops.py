"""Common file operation helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def make_unique_file_path(
    target_path: str | os.PathLike[str],
    source_path: str | os.PathLike[str] | None = None,
) -> tuple[Path, bool]:
    target = Path(target_path)
    source = Path(source_path) if source_path is not None else None
    if not target.exists() or _is_same_path(target, source):
        return target, False

    index = 1
    while True:
        candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")
        if not candidate.exists() or _is_same_path(candidate, source):
            return candidate, True
        index += 1


def make_unique_dir_path(target_dir: str | os.PathLike[str]) -> Path:
    target = Path(target_dir)
    if not target.exists():
        return target

    index = 1
    while True:
        candidate = target.with_name(f"{target.name}_{index}")
        if not candidate.exists():
            return candidate
        index += 1


def move_file(
    source_file: str | os.PathLike[str],
    target_file: str | os.PathLike[str],
    *,
    unique: bool = False,
) -> Path:
    source = Path(source_file)
    target = Path(target_file)
    if unique:
        target, _ = make_unique_file_path(target, source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    return target


def link_or_copy(
    source_file: str | os.PathLike[str],
    target_file: str | os.PathLike[str],
    *,
    skip_existing: bool = True,
) -> Path:
    source = Path(source_file)
    target = Path(target_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    if skip_existing and target.exists():
        return target
    try:
        os.link(str(source), str(target))
    except Exception:
        shutil.copy2(str(source), str(target))
    return target


def _is_same_path(path: Path, other: Path | None) -> bool:
    if other is None:
        return False
    try:
        return path.resolve() == other.resolve()
    except Exception:
        return False


__all__ = [
    "link_or_copy",
    "make_unique_dir_path",
    "make_unique_file_path",
    "move_file",
]

