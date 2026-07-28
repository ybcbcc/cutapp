from __future__ import annotations

import json

from core.repositories.output_video_repository import OutputVideoRepository, derive_output_json_stems


def test_derive_output_json_stems_removes_clip_id_suffix() -> None:
    assert derive_output_json_stems("scene_1234567890abcdef_2.mp4") == [
        "scene",
        "scene_1234567890abcdef_2",
    ]
    assert derive_output_json_stems("plain.mp4") == ["plain"]


def test_update_file_path_updates_candidate_by_clip_id(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    json_path = output_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "1234567890abcdef", "file_path": "old-different.mp4"}),
        encoding="utf-8",
    )
    repository = OutputVideoRepository(output_dir)
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"

    result = repository.update_file_path(
        tmp_path / "source" / "scene_1234567890abcdef.mp4",
        new_path,
        clip_id="1234567890abcdef",
    )

    assert result.updated is True
    assert result.json_path == json_path
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_update_file_path_updates_candidate_by_old_path(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    old_path = tmp_path / "source" / "scene.mp4"
    new_path = tmp_path / "trash" / "scene.mp4"
    json_path = output_dir / "scene.json"
    json_path.write_text(json.dumps({"file_path": str(old_path)}), encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    result = repository.update_file_path(old_path, new_path)

    assert result.updated is True
    assert result.json_path == json_path
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_update_file_path_scans_fallback_when_candidate_is_missing(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    old_path = tmp_path / "source" / "missing_candidate.mp4"
    new_path = tmp_path / "trash" / "missing_candidate.mp4"
    json_path = output_dir / "unrelated_name.json"
    json_path.write_text(json.dumps({"file_path": str(old_path)}), encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    result = repository.update_file_path(old_path, new_path)

    assert result.updated is True
    assert result.json_path == json_path
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_update_file_path_returns_false_when_no_json_matches(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    json_path = output_dir / "scene.json"
    json_path.write_text(json.dumps({"clip_id": "other", "file_path": "other.mp4"}), encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    result = repository.update_file_path(
        tmp_path / "source" / "scene_1234567890abcdef.mp4",
        tmp_path / "trash" / "scene_1234567890abcdef.mp4",
        clip_id="1234567890abcdef",
        scan_fallback=False,
    )

    assert result.updated is False
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == "other.mp4"


def test_repair_file_path_updates_candidate_and_detects_already_current(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"
    json_path = output_dir / "scene.json"
    json_path.write_text(json.dumps({"clip_id": "1234567890abcdef", "file_path": "old.mp4"}), encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    result = repository.repair_file_path(new_path, clip_id="1234567890abcdef")
    second_result = repository.repair_file_path(new_path, clip_id="1234567890abcdef")

    assert result.updated is True
    assert result.json_path == json_path
    assert second_result.updated is False
    assert second_result.already_current is True
    assert second_result.json_path == json_path
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_invalid_json_is_ignored(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    (output_dir / "scene.json").write_text("{bad", encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    result = repository.update_file_path(
        tmp_path / "source" / "scene.mp4",
        tmp_path / "trash" / "scene.mp4",
    )

    assert result.updated is False


def test_find_by_file_paths_returns_related_jsons(tmp_path) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    source_path = tmp_path / "source" / "scene.mp4"
    related_json = output_dir / "scene.json"
    related_json.write_text(json.dumps({"file_path": str(source_path)}), encoding="utf-8")
    (output_dir / "other.json").write_text(json.dumps({"file_path": "other.mp4"}), encoding="utf-8")
    (output_dir / "invalid.json").write_text("{bad", encoding="utf-8")
    repository = OutputVideoRepository(output_dir)

    assert repository.find_by_file_paths([source_path]) == [related_json]
    assert repository.find_by_file_paths([]) == []

