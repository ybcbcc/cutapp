from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

from core.fs.path_safety import is_subpath
from core.paths import REPOSITORY_ROOT


VIDEO_EXTENSIONS = frozenset({".mp4", ".avi", ".mov"})
DEFAULT_MATERIAL_LIBRARY = REPOSITORY_ROOT / "media"


class MobileLibraryError(ValueError):
    pass


def configured_library_roots() -> list[Path]:
    """Return the directories that the phone is allowed to browse."""

    values: list[str] = []
    library_root = os.environ.get("LIBRARY_ROOT", "").strip()
    if library_root:
        values.append(library_root)
    configured = os.environ.get("MOBILE_LIBRARY_ROOTS", "")
    if configured:
        values.extend(part for part in configured.split(os.pathsep) if part.strip())
    if not values:
        values.append(str(DEFAULT_MATERIAL_LIBRARY))

    roots: list[Path] = []
    seen: set[str] = set()
    for value in values:
        path = Path(value).expanduser().resolve()
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            roots.append(path)
    return roots


class MobileLibraryBrowser:
    def __init__(self, roots: Iterable[str | Path] | None = None) -> None:
        source = configured_library_roots() if roots is None else roots
        self.roots = self._normalize_roots(source)
        if not self.roots:
            raise MobileLibraryError("没有可映射到手机的电脑目录")

    def list_roots(self) -> list[dict]:
        return [
            {
                "path": str(path),
                "name": path.name or str(path),
                "video_count": self._direct_video_count(path),
            }
            for path in self.roots
        ]

    def browse(self, value: str | Path | None = None) -> dict:
        path, root = self.resolve_allowed(value)
        children = []
        try:
            entries = sorted(
                (item for item in path.iterdir() if item.is_dir()),
                key=lambda item: item.name.casefold(),
            )
        except OSError as exc:
            raise MobileLibraryError(f"无法读取目录: {exc}") from exc

        for child in entries:
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if not is_subpath(resolved, root):
                continue
            children.append(
                {
                    "path": str(resolved),
                    "name": child.name,
                    "video_count": self._direct_video_count(resolved),
                    "has_children": self._has_child_directory(resolved),
                }
            )

        parent = path.parent.resolve()
        parent_path = str(parent) if path != root and is_subpath(parent, root) else None
        return {
            "path": str(path),
            "name": path.name or str(path),
            "root_path": str(root),
            "parent_path": parent_path,
            "direct_video_count": self._direct_video_count(path),
            "children": children,
            "roots": self.list_roots(),
        }

    def list_sources(self, value: str | Path) -> dict:
        path, _ = self.resolve_allowed(value)
        sources: list[dict] = []
        direct_count = self._direct_video_count(path)
        if direct_count:
            sources.append({"id": ".", "name": "当前目录", "video_count": direct_count})

        try:
            directories = sorted(
                (
                    item
                    for item in path.iterdir()
                    if item.is_dir() and not item.name.startswith((".", "_"))
                ),
                key=lambda item: item.name.casefold(),
            )
        except OSError as exc:
            raise MobileLibraryError(f"无法读取目录: {exc}") from exc
        for directory in directories:
            try:
                resolved = directory.resolve()
            except OSError:
                continue
            if not is_subpath(resolved, path):
                continue
            count = self._recursive_video_count(resolved)
            if count:
                sources.append({"id": directory.name, "name": directory.name, "video_count": count})
        return {"path": str(path), "sources": sources, "total_sources": len(sources)}

    def default_selection(self) -> dict:
        """Return the fixed material root and its usable first-level sources.

        This intentionally avoids full recursive video counts. The material
        library can contain many thousands of files, and connecting the phone
        must not wait for a complete inventory scan.
        """

        path, _ = self.resolve_allowed(None)
        available = self._source_ids(path)
        if not available:
            raise MobileLibraryError("默认素材库中没有可用视频")
        return {
            "path": str(path),
            "name": path.name or str(path),
            "available_libraries": available,
            "selected_libraries": [],
            "total_sources": len(available),
            "selection_required": True,
            "root_locked": True,
        }

    def validate_sources(self, value: str | Path, selected: Iterable[str]) -> tuple[Path, list[str]]:
        path, _ = self.resolve_allowed(value)
        if path != self.roots[0]:
            raise MobileLibraryError("默认素材库根目录已锁定，不能切换")
        available = set(self._source_ids(path))
        normalized: list[str] = []
        for raw in selected:
            source = str(raw or "").strip()
            if not source or source in normalized:
                continue
            if source != "." and (Path(source).name != source or "/" in source or "\\" in source):
                raise MobileLibraryError(f"无效的素材库名称: {source}")
            if source not in available:
                raise MobileLibraryError(f"素材库不存在或不含视频: {source}")
            normalized.append(source)
        if not normalized:
            raise MobileLibraryError("请至少选择一个参与匹配的素材库")
        return path, normalized

    def _source_ids(self, path: Path) -> list[str]:
        sources: list[str] = []
        if self._direct_video_count(path):
            sources.append(".")
        try:
            directories = sorted(
                (
                    item
                    for item in path.iterdir()
                    if item.is_dir() and not item.name.startswith((".", "_"))
                ),
                key=lambda item: item.name.casefold(),
            )
        except OSError as exc:
            raise MobileLibraryError(f"无法读取目录: {exc}") from exc
        for directory in directories:
            try:
                resolved = directory.resolve()
            except OSError:
                continue
            if is_subpath(resolved, path) and self._contains_video(resolved):
                sources.append(directory.name)
        return sources

    def resolve_allowed(self, value: str | Path | None) -> tuple[Path, Path]:
        path = Path(value).expanduser().resolve() if value else self.roots[0]
        if not path.is_dir():
            raise MobileLibraryError("目录不存在")
        for root in self.roots:
            if is_subpath(path, root):
                return path, root
        raise MobileLibraryError("该目录未映射到手机，不能访问")

    @staticmethod
    def _normalize_roots(values: Iterable[str | Path]) -> list[Path]:
        roots: list[Path] = []
        seen: set[str] = set()
        for value in values:
            path = Path(value).expanduser().resolve()
            key = os.path.normcase(str(path))
            if key not in seen:
                roots.append(path)
                seen.add(key)
        return roots

    @staticmethod
    def _direct_video_count(path: Path) -> int:
        try:
            return sum(1 for item in path.iterdir() if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS)
        except OSError:
            return 0

    @staticmethod
    def _recursive_video_count(path: Path) -> int:
        try:
            return sum(1 for item in path.rglob("*") if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS)
        except OSError:
            return 0

    @staticmethod
    def _contains_video(path: Path) -> bool:
        try:
            for root, directories, filenames in os.walk(path):
                directories[:] = [
                    name for name in directories if not name.startswith((".", "_"))
                ]
                if any(Path(name).suffix.lower() in VIDEO_EXTENSIONS for name in filenames):
                    return True
        except OSError:
            return False
        return False

    @staticmethod
    def _has_child_directory(path: Path) -> bool:
        try:
            return any(item.is_dir() for item in path.iterdir())
        except OSError:
            return False


__all__ = [
    "MobileLibraryBrowser",
    "MobileLibraryError",
    "DEFAULT_MATERIAL_LIBRARY",
    "VIDEO_EXTENSIONS",
    "configured_library_roots",
]
