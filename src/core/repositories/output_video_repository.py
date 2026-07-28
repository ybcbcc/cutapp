from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.fs.jsonio import atomic_write_json, read_json
from core.fs.path_safety import normalize_video_path


CLIP_ID_FILENAME_PATTERN = re.compile(
    r"^(?P<base>.+)_(?P<clip_id>[0-9a-fA-F]{16,32})(?:_(?P<dup>\d+))?$"
)


@dataclass(frozen=True)
class OutputVideoJsonUpdateResult:
    updated: bool
    json_path: Path | None = None
    already_current: bool = False


class OutputVideoRepository:
    def __init__(self, output_dirs: str | Path | Sequence[str | Path]) -> None:
        self.output_dirs = _normalize_output_dirs(output_dirs)

    def candidate_json_paths(self, video_path_or_name: str | Path) -> list[Path]:
        stems = derive_output_json_stems(video_path_or_name)
        candidates: list[Path] = []
        seen: set[str] = set()
        for output_dir in self.output_dirs:
            for stem in stems:
                candidate = output_dir / f"{stem}.json"
                key = str(candidate.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(candidate)
        return candidates

    def update_file_path(
        self,
        old_path: str | Path,
        new_path: str | Path,
        *,
        clip_id: str | None = None,
        candidate_name: str | Path | None = None,
        scan_fallback: bool = True,
    ) -> OutputVideoJsonUpdateResult:
        old_normalized = normalize_video_path(old_path)

        for json_path in self._iter_candidate_paths(candidate_name or old_path):
            data = self._load_json_dict(json_path)
            if not data:
                continue

            if _matches_output_json(data, old_normalized=old_normalized, clip_id=clip_id):
                data["file_path"] = str(new_path)
                atomic_write_json(json_path, data)
                return OutputVideoJsonUpdateResult(updated=True, json_path=json_path)

        if not scan_fallback:
            return OutputVideoJsonUpdateResult(updated=False)

        for json_path in self._iter_all_json_files():
            data = self._load_json_dict(json_path)
            if not data:
                continue

            file_path = data.get("file_path")
            if file_path and normalize_video_path(file_path) == old_normalized:
                data["file_path"] = str(new_path)
                atomic_write_json(json_path, data)
                return OutputVideoJsonUpdateResult(updated=True, json_path=json_path)

        return OutputVideoJsonUpdateResult(updated=False)

    def repair_file_path(
        self,
        new_path: str | Path,
        *,
        clip_id: str | None = None,
        candidate_name: str | Path | None = None,
    ) -> OutputVideoJsonUpdateResult:
        new_normalized = normalize_video_path(new_path)

        for json_path in self._iter_candidate_paths(candidate_name or new_path):
            data = self._load_json_dict(json_path)
            if not data:
                continue

            json_clip_id = _json_clip_id(data)
            if clip_id and json_clip_id and clip_id != json_clip_id:
                continue

            current_path = data.get("file_path")
            if current_path and normalize_video_path(current_path) == new_normalized:
                return OutputVideoJsonUpdateResult(
                    updated=False,
                    json_path=json_path,
                    already_current=True,
                )

            data["file_path"] = str(new_path)
            atomic_write_json(json_path, data)
            return OutputVideoJsonUpdateResult(updated=True, json_path=json_path)

        return OutputVideoJsonUpdateResult(updated=False)

    def find_by_file_paths(self, video_paths: Iterable[str | Path]) -> list[Path]:
        normalized_targets = {normalize_video_path(video_path) for video_path in video_paths if video_path}
        if not normalized_targets:
            return []

        related_paths: list[Path] = []
        for json_path in self._iter_all_json_files():
            data = self._load_json_dict(json_path)
            if not data:
                continue

            file_path = data.get("file_path")
            if file_path and normalize_video_path(file_path) in normalized_targets:
                related_paths.append(json_path)

        return related_paths

    def _iter_candidate_paths(self, video_path_or_name: str | Path) -> Iterable[Path]:
        for json_path in self.candidate_json_paths(video_path_or_name):
            if json_path.exists():
                yield json_path

    def _iter_all_json_files(self) -> Iterable[Path]:
        seen: set[str] = set()
        for output_dir in self.output_dirs:
            if not output_dir.exists() or not output_dir.is_dir():
                continue
            for json_path in output_dir.glob("*.json"):
                key = str(json_path.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                yield json_path

    def _load_json_dict(self, json_path: Path) -> dict[str, Any] | None:
        data = read_json(json_path, default=None)
        return data if isinstance(data, dict) else None


def derive_output_json_stems(video_path_or_name: str | Path) -> list[str]:
    stem = Path(video_path_or_name).stem
    match = CLIP_ID_FILENAME_PATTERN.match(stem)
    if not match:
        return [stem]

    base_stem = match.group("base")
    return _dedupe([base_stem, stem])


def _matches_output_json(
    data: dict[str, Any],
    *,
    old_normalized: str,
    clip_id: str | None,
) -> bool:
    file_path = data.get("file_path")
    path_matches = bool(file_path and normalize_video_path(file_path) == old_normalized)
    json_clip_id = _json_clip_id(data)
    clip_matches = bool(clip_id and json_clip_id and clip_id == json_clip_id)
    return path_matches or clip_matches


def _json_clip_id(data: dict[str, Any]) -> str:
    return str(data.get("clip_id") or "").strip()


def _normalize_output_dirs(output_dirs: str | Path | Sequence[str | Path]) -> list[Path]:
    if isinstance(output_dirs, (str, Path)):
        raw_dirs = [output_dirs]
    else:
        raw_dirs = list(output_dirs)

    normalized: list[Path] = []
    seen: set[str] = set()
    for output_dir in raw_dirs:
        path = Path(output_dir)
        key = str(path.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(path)
    return normalized


def _dedupe(items: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result
