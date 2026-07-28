from __future__ import annotations

from pathlib import PureWindowsPath

from core.fs.path_safety import is_subpath, normalize_video_path, resolve_path


def test_resolve_path_returns_absolute_path(tmp_path):
    nested = tmp_path / "folder" / ".." / "video.mp4"

    resolved = resolve_path(nested)

    assert resolved.is_absolute()
    assert resolved.name == "video.mp4"


def test_normalize_video_path_matches_existing_lowercase_semantics(tmp_path):
    video_path = tmp_path / "MixedCase" / "Clip.MP4"

    normalized = normalize_video_path(video_path)

    assert normalized == str(video_path.resolve()).lower()


def test_is_subpath_accepts_child_path(tmp_path):
    parent = tmp_path / "root"
    child = parent / "nested" / "clip.mp4"

    assert is_subpath(child, parent)


def test_is_subpath_accepts_same_path(tmp_path):
    parent = tmp_path / "root"

    assert is_subpath(parent, parent)


def test_is_subpath_rejects_sibling_path(tmp_path):
    parent = tmp_path / "root"
    sibling = tmp_path / "root-other" / "clip.mp4"

    assert not is_subpath(sibling, parent)


def test_is_subpath_rejects_windows_different_drives():
    path = PureWindowsPath("D:/media/clip.mp4")
    parent = PureWindowsPath("E:/media")

    assert not is_subpath(path, parent)

