from __future__ import annotations

import json
from datetime import datetime

from core.repositories import MetadataRepository


def test_metadata_repository_load_returns_default_for_missing_or_invalid_file(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)

    assert repository.load() == {}
    assert repository.load(default={"existing": {"status": "good"}}) == {"existing": {"status": "good"}}

    repository.metadata_file.write_text("[1, 2, 3]", encoding="utf-8")

    assert repository.load(default={"fallback": {}}) == {"fallback": {}}


def test_metadata_repository_save_writes_metadata_json_atomically(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)
    metadata = {"clip-1": {"video_path": "a.mp4", "status": "good"}}

    saved_path = repository.save(metadata)

    assert saved_path == tmp_path / "metadata.json"
    assert json.loads(saved_path.read_text(encoding="utf-8")) == metadata
    assert not (tmp_path / "metadata.json.tmp").exists()


def test_metadata_repository_save_supports_legacy_backup_suffix_file(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)

    saved_path = repository.save({"clip-1": {}}, backup_suffix="backup 0")

    assert saved_path == tmp_path / "metadata_backup_0.json"
    assert json.loads(saved_path.read_text(encoding="utf-8")) == {"clip-1": {}}


def test_metadata_repository_backup_with_timestamp_copies_existing_metadata(tmp_path) -> None:
    repository = MetadataRepository(
        tmp_path,
        clock=lambda: datetime(2026, 7, 8, 10, 11, 12, 345678),
    )
    repository.save({"clip-1": {"status": "bad"}})

    backup_path = repository.backup_with_timestamp("label update")

    assert backup_path == tmp_path / "metadata_history" / "metadata_label_update_20260708_101112_345678.json"
    assert json.loads(backup_path.read_text(encoding="utf-8")) == {"clip-1": {"status": "bad"}}


def test_metadata_repository_backup_returns_none_when_metadata_missing(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)

    assert repository.backup_with_timestamp("missing") is None
    assert not (tmp_path / "metadata_history").exists()


def test_metadata_repository_save_with_timestamp_backup_returns_both_paths(tmp_path) -> None:
    repository = MetadataRepository(
        tmp_path,
        clock=lambda: datetime(2026, 7, 8, 10, 11, 12, 345678),
    )

    result = repository.save_with_timestamp_backup({"clip-1": {}}, reason="sync/move")

    assert result.metadata_path == tmp_path / "metadata.json"
    assert result.backup_path == tmp_path / "metadata_history" / "metadata_sync_move_20260708_101112_345678.json"
    assert json.loads(result.backup_path.read_text(encoding="utf-8")) == {"clip-1": {}}


def test_metadata_repository_builds_and_updates_video_path_index(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)
    old_path = tmp_path / "source" / "clip.mp4"
    new_path = tmp_path / "trash" / "clip.mp4"
    metadata = {
        "clip-1": {"video_path": str(old_path), "status": "bad"},
        "ignored": "not a metadata dict",
    }

    index = repository.build_path_index(metadata)
    assert index[str(old_path.resolve()).lower()] == "clip-1"

    updated = repository.update_video_path(
        metadata,
        old_path=old_path,
        new_path=new_path,
        path_index=index,
    )

    assert updated is True
    assert metadata["clip-1"]["video_path"] == str(new_path)
    assert str(old_path.resolve()).lower() not in index
    assert index[str(new_path.resolve()).lower()] == "clip-1"

    assert repository.update_video_path(
        metadata,
        old_path=old_path,
        new_path=new_path,
        clip_id="clip-1",
        path_index=index,
    ) is False


def test_metadata_repository_updates_video_path_by_clip_id_without_index(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)
    metadata = {"clip-1": {"video_path": "old.mp4", "status": "bad"}}
    new_path = tmp_path / "trash" / "clip.mp4"

    updated = repository.update_video_path(
        metadata,
        old_path="does-not-need-to-match.mp4",
        new_path=new_path,
        clip_id="clip-1",
    )

    assert updated is True
    assert metadata["clip-1"]["video_path"] == str(new_path)


def test_metadata_repository_repairs_video_path_by_clip_id(tmp_path) -> None:
    repository = MetadataRepository(tmp_path)
    old_path = tmp_path / "source" / "clip.mp4"
    new_path = tmp_path / "trash" / "clip.mp4"
    metadata = {"clip-1": {"video_path": str(old_path), "status": "bad"}}
    index = repository.build_path_index(metadata)

    repaired = repository.repair_video_path(
        metadata,
        new_path=new_path,
        clip_id="clip-1",
        path_index=index,
    )

    assert repaired is True
    assert metadata["clip-1"]["video_path"] == str(new_path)
    assert str(old_path.resolve()).lower() not in index
    assert index[str(new_path.resolve()).lower()] == "clip-1"
    assert repository.repair_video_path(
        metadata,
        new_path=new_path,
        clip_id="clip-1",
        path_index=index,
    ) is False
    assert repository.repair_video_path(metadata, new_path=new_path, clip_id=None, path_index=index) is False

