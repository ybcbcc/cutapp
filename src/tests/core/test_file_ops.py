from __future__ import annotations

from core.fs.file_ops import link_or_copy, make_unique_dir_path, make_unique_file_path, move_file


def test_make_unique_file_path_returns_original_when_available(tmp_path):
    target = tmp_path / "clip.mp4"

    unique_path, renamed = make_unique_file_path(target)

    assert unique_path == target
    assert renamed is False


def test_make_unique_file_path_adds_suffix_on_conflict(tmp_path):
    target = tmp_path / "clip.mp4"
    target.write_text("existing", encoding="utf-8")

    unique_path, renamed = make_unique_file_path(target)

    assert unique_path == tmp_path / "clip_1.mp4"
    assert renamed is True


def test_make_unique_file_path_accepts_same_source(tmp_path):
    target = tmp_path / "clip.mp4"
    target.write_text("same", encoding="utf-8")

    unique_path, renamed = make_unique_file_path(target, source_path=target)

    assert unique_path == target
    assert renamed is False


def test_make_unique_dir_path_adds_suffix_on_conflict(tmp_path):
    target = tmp_path / "batch"
    target.mkdir()

    assert make_unique_dir_path(target) == tmp_path / "batch_1"


def test_move_file_creates_parent_and_can_unique_target(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_text("video", encoding="utf-8")
    target = tmp_path / "out" / "clip.mp4"
    target.parent.mkdir()
    target.write_text("existing", encoding="utf-8")

    moved_path = move_file(source, target, unique=True)

    assert moved_path == tmp_path / "out" / "clip_1.mp4"
    assert moved_path.read_text(encoding="utf-8") == "video"
    assert not source.exists()


def test_link_or_copy_creates_target(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("content", encoding="utf-8")
    target = tmp_path / "nested" / "target.txt"

    returned_path = link_or_copy(source, target)

    assert returned_path == target
    assert target.read_text(encoding="utf-8") == "content"

