from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from core.fs.jsonio import atomic_write_json, read_json
from core.fs.path_safety import normalize_video_path


@dataclass(frozen=True)
class MetadataSaveResult:
    metadata_path: Path
    backup_path: Path | None = None


class MetadataRepository:
    def __init__(
        self,
        data_dir: str | Path,
        *,
        filename: str = "metadata.json",
        history_dir_name: str = "metadata_history",
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.metadata_file = self.data_dir / filename
        self.history_dir = self.data_dir / history_dir_name
        self._clock = clock

    def load(self, default: Mapping[str, Any] | None = None) -> dict[str, Any]:
        fallback = dict(default or {})
        data = read_json(self.metadata_file, default=fallback)
        return data if isinstance(data, dict) else fallback

    def save(
        self,
        metadata: Mapping[str, Any],
        *,
        backup_suffix: str | None = None,
    ) -> Path:
        target_path = self._metadata_path_for_suffix(backup_suffix)
        return atomic_write_json(target_path, dict(metadata))

    def backup_with_timestamp(self, reason: str = "backup") -> Path | None:
        try:
            if not self.metadata_file.exists():
                return None

            self.history_dir.mkdir(parents=True, exist_ok=True)
            timestamp = self._clock().strftime("%Y%m%d_%H%M%S_%f")
            safe_reason = _sanitize_reason(reason)
            backup_path = self.history_dir / f"metadata_{safe_reason}_{timestamp}.json"
            shutil.copy2(self.metadata_file, backup_path)
            return backup_path
        except Exception:
            return None

    def save_with_timestamp_backup(
        self,
        metadata: Mapping[str, Any],
        *,
        reason: str = "backup",
    ) -> MetadataSaveResult:
        metadata_path = self.save(metadata)
        backup_path = self.backup_with_timestamp(reason)
        return MetadataSaveResult(metadata_path=metadata_path, backup_path=backup_path)

    def build_path_index(self, metadata: Mapping[str, Any]) -> dict[str, str]:
        index: dict[str, str] = {}
        for clip_id, meta in metadata.items():
            if not isinstance(meta, Mapping):
                continue

            video_path = meta.get("video_path")
            if video_path:
                index[normalize_video_path(video_path)] = str(clip_id)

        return index

    def update_video_path(
        self,
        metadata: MutableMapping[str, Any],
        *,
        old_path: str | Path,
        new_path: str | Path,
        clip_id: str | None = None,
        path_index: MutableMapping[str, str] | None = None,
    ) -> bool:
        old_normalized = normalize_video_path(old_path)
        new_normalized = normalize_video_path(new_path)
        resolved_clip_id = clip_id or (path_index or {}).get(old_normalized)
        if not resolved_clip_id:
            return False

        meta = metadata.get(resolved_clip_id)
        if not isinstance(meta, MutableMapping):
            return False

        current_path = meta.get("video_path")
        if current_path and normalize_video_path(current_path) == new_normalized:
            return False

        meta["video_path"] = str(new_path)
        if path_index is not None:
            path_index.pop(old_normalized, None)
            path_index[new_normalized] = resolved_clip_id
        return True

    def repair_video_path(
        self,
        metadata: MutableMapping[str, Any],
        *,
        new_path: str | Path,
        clip_id: str | None,
        path_index: MutableMapping[str, str] | None = None,
    ) -> bool:
        if not clip_id:
            return False

        meta = metadata.get(clip_id)
        if not isinstance(meta, MutableMapping):
            return False

        new_normalized = normalize_video_path(new_path)
        current_path = meta.get("video_path")
        if current_path and normalize_video_path(current_path) == new_normalized:
            return False

        if path_index is not None and current_path:
            path_index.pop(normalize_video_path(current_path), None)
            path_index[new_normalized] = clip_id

        meta["video_path"] = str(new_path)
        return True

    def _metadata_path_for_suffix(self, backup_suffix: str | None) -> Path:
        if not backup_suffix:
            return self.metadata_file

        safe_suffix = _sanitize_reason(backup_suffix)
        return self.data_dir / f"{self.metadata_file.stem}_{safe_suffix}{self.metadata_file.suffix}"


def _sanitize_reason(reason: str | None) -> str:
    text = str(reason or "").strip()
    if not text:
        return "backup"

    return re.sub(r"[^\w.-]+", "_", text)
