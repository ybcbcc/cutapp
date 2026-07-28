from __future__ import annotations

import json

from api.cluster_review.services import review_service as cluster_module
from api.cluster_review.services.review_service import ClusterReviewService


def test_cluster_review_metadata_wrappers_use_repository(tmp_path) -> None:
    service = ClusterReviewService(tmp_path)
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text(
        json.dumps({"clip-1": {"video_path": "old.mp4", "status": "bad"}}),
        encoding="utf-8",
    )

    metadata = service._reload_metadata()
    metadata["clip-1"]["video_path"] = "new.mp4"
    service._save_metadata_with_backup(reason="cluster review")

    assert service.metadata_file == metadata_path
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == {
        "clip-1": {"video_path": "new.mp4", "status": "bad"}
    }
    backups = list((tmp_path / "metadata_history").glob("metadata_cluster_review_*.json"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == {
        "clip-1": {"video_path": "new.mp4", "status": "bad"}
    }


def test_cluster_review_updates_outputs_video_json_with_repository(tmp_path, monkeypatch) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(cluster_module, "OUTPUTS_VIDEO_DIR", output_dir)
    json_path = output_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "1234567890abcdef", "file_path": "different.mp4"}),
        encoding="utf-8",
    )
    service = ClusterReviewService(tmp_path / "data")
    old_path = tmp_path / "source" / "scene_1234567890abcdef.mp4"
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"

    updated = service._update_outputs_video_json_path(
        old_path=old_path,
        new_path=new_path,
        clip_id="1234567890abcdef",
    )

    assert updated == 1
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_cluster_review_repairs_outputs_video_json_with_repository(tmp_path, monkeypatch) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(cluster_module, "OUTPUTS_VIDEO_DIR", output_dir)
    json_path = output_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "1234567890abcdef", "file_path": "old.mp4"}),
        encoding="utf-8",
    )
    service = ClusterReviewService(tmp_path / "data")
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"

    repaired = service._repair_outputs_video_json_path(
        new_path=new_path,
        clip_id="1234567890abcdef",
    )

    assert repaired == 1
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)
    assert service._repair_outputs_video_json_path(new_path, "1234567890abcdef") == 0


def test_cluster_review_updates_metadata_paths_with_repository(tmp_path) -> None:
    service = ClusterReviewService(tmp_path)
    old_path = tmp_path / "cluster_1" / "scene_1234567890abcdef.mp4"
    new_path = tmp_path / "trash" / "cluster_1" / "scene_1234567890abcdef.mp4"
    service.metadata = {"clip-1": {"video_path": str(old_path), "status": "bad"}}
    index = service._build_metadata_path_index()

    updated = service._update_bad_sample_metadata_path(
        clip_id=None,
        old_path=old_path,
        new_path=new_path,
        metadata_path_index=index,
    )

    assert updated == 1
    assert service.metadata["clip-1"]["video_path"] == str(new_path)
    assert index == service._build_metadata_path_index()
    assert service._update_bad_sample_metadata_path("clip-1", old_path, new_path, index) == 0


def test_cluster_review_repairs_metadata_paths_with_repository(tmp_path) -> None:
    service = ClusterReviewService(tmp_path)
    old_path = tmp_path / "cluster_1" / "scene_1234567890abcdef.mp4"
    new_path = tmp_path / "trash" / "cluster_1" / "scene_1234567890abcdef.mp4"
    service.metadata = {"clip-1": {"video_path": str(old_path), "status": "bad"}}
    index = service._build_metadata_path_index()

    repaired = service._repair_bad_sample_metadata_path(
        new_path=new_path,
        clip_id="clip-1",
        metadata_path_index=index,
    )

    assert repaired == 1
    assert service.metadata["clip-1"]["video_path"] == str(new_path)
    assert index == service._build_metadata_path_index()
    assert service._repair_bad_sample_metadata_path(new_path, "clip-1", index) == 0
    assert service._repair_bad_sample_metadata_path(new_path, None, index) == 0
