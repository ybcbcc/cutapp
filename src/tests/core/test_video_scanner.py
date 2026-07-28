from __future__ import annotations

from core.fs.video_scanner import scan_video_files


def test_scan_video_files_recursively_with_default_extensions(tmp_path):
    (tmp_path / "a.mp4").write_text("a", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.MOV").write_text("b", encoding="utf-8")
    (nested / "note.txt").write_text("text", encoding="utf-8")

    found = scan_video_files(tmp_path, resolve=False)

    assert found == [tmp_path / "a.mp4", nested / "b.MOV"]


def test_scan_video_files_can_scan_only_current_dir(tmp_path):
    (tmp_path / "a.mp4").write_text("a", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.mp4").write_text("b", encoding="utf-8")

    found = scan_video_files(tmp_path, recursive=False, resolve=False)

    assert found == [tmp_path / "a.mp4"]


def test_scan_video_files_excludes_dir_names(tmp_path):
    (tmp_path / "keep.mp4").write_text("keep", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    (output / "drop.mp4").write_text("drop", encoding="utf-8")

    found = scan_video_files(tmp_path, exclude_dir_names={"output"}, resolve=False)

    assert found == [tmp_path / "keep.mp4"]


def test_scan_video_files_excludes_specific_dirs(tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    drop = tmp_path / "drop"
    drop.mkdir()
    (keep / "keep.mp4").write_text("keep", encoding="utf-8")
    (drop / "drop.mp4").write_text("drop", encoding="utf-8")

    found = scan_video_files(tmp_path, exclude_dirs=[drop], resolve=False)

    assert found == [keep / "keep.mp4"]


def test_scan_video_files_supports_custom_extensions(tmp_path):
    (tmp_path / "a.mp4").write_text("a", encoding="utf-8")
    (tmp_path / "b.mov").write_text("b", encoding="utf-8")

    found = scan_video_files(tmp_path, extensions={".mov"}, resolve=False)

    assert found == [tmp_path / "b.mov"]


def test_scan_video_files_returns_empty_for_missing_root(tmp_path):
    assert scan_video_files(tmp_path / "missing") == []

