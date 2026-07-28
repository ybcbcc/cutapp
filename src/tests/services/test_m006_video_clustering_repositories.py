from __future__ import annotations

import json

from api.video_clustering.services.clustering_service import VideoClusteringService


def test_video_clustering_updates_outputs_video_json_with_repository(tmp_path) -> None:
    output_json_dir = tmp_path / "outputs" / "video"
    output_json_dir.mkdir(parents=True)
    json_path = output_json_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "clip-1", "file_path": "different.mp4"}),
        encoding="utf-8",
    )
    service = VideoClusteringService(tmp_path / "data")
    old_path = tmp_path / "source" / "scene.mp4"
    new_path = tmp_path / "clustered" / "scene.mp4"

    updated = service._update_outputs_video_json_path(
        str(old_path),
        str(new_path),
        output_json_dirs=[output_json_dir],
        clip_id="clip-1",
    )

    assert updated is True
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_video_clustering_outputs_update_keeps_scan_fallback(tmp_path) -> None:
    output_json_dir = tmp_path / "outputs" / "video"
    output_json_dir.mkdir(parents=True)
    old_path = tmp_path / "source" / "missing_candidate.mp4"
    new_path = tmp_path / "clustered" / "missing_candidate.mp4"
    json_path = output_json_dir / "unrelated_name.json"
    json_path.write_text(json.dumps({"file_path": str(old_path)}), encoding="utf-8")
    service = VideoClusteringService(tmp_path / "data")

    updated = service._update_outputs_video_json_path(
        str(old_path),
        str(new_path),
        output_json_dirs=[output_json_dir],
    )

    assert updated is True
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_video_clustering_move_side_effects_sync_outputs_video_json(tmp_path, monkeypatch) -> None:
    output_json_dir = tmp_path / "outputs" / "video"
    output_json_dir.mkdir(parents=True)
    old_path = tmp_path / "source" / "scene.mp4"
    new_path = tmp_path / "clustered" / "cluster_001" / "scene.mp4"
    json_path = output_json_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "clip-1", "file_path": str(old_path)}),
        encoding="utf-8",
    )
    service = VideoClusteringService(tmp_path / "data")
    task_id = service.create_task(
        {
            "source_dir": str(tmp_path / "source"),
            "output_dir": str(tmp_path / "clustered"),
            "cluster_count": 2,
            "output_mode": "move",
        }
    )
    service.dataset_manager.metadata = {"clip-1": {"video_path": str(old_path), "status": "bad"}}
    monkeypatch.setattr(service, "_get_outputs_video_dirs", lambda: [output_json_dir])

    service._sync_move_side_effects(
        task_id,
        [
            {
                "clip_id": "clip-1",
                "original_video_path": str(old_path),
                "video_path": str(new_path),
                "output_path": str(new_path),
            }
        ],
    )

    assert service.dataset_manager.metadata["clip-1"]["video_path"] == str(new_path)
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)
    assert json.loads((tmp_path / "data" / "metadata.json").read_text(encoding="utf-8")) == {
        "clip-1": {"video_path": str(new_path), "status": "bad"}
    }


def test_video_clustering_summary_keeps_missing_feature_fields(tmp_path) -> None:
    service = VideoClusteringService(tmp_path / "data")
    task_id = service.create_task(
        {
            "source_dir": str(tmp_path / "source"),
            "output_dir": str(tmp_path / "clustered"),
            "cluster_count": 2,
        }
    )
    output_dir = tmp_path / "clustered" / "run"
    output_dir.mkdir(parents=True)
    failed_items = [{"video_path": str(tmp_path / "source" / "missing.mp4"), "reason": "feature_not_found"}]

    paths = service._write_summary_files(
        task_id=task_id,
        output_dir=output_dir,
        source_dir=tmp_path / "source",
        cluster_count=2,
        matched_items=[],
        failed_items=failed_items,
        clusters=[],
        output_mode="copy",
        status="awaiting_missing_feature_decision",
        missing_feature_decision="pending",
        success_videos_override=0,
        total_videos_override=1,
    )

    summary = json.loads((output_dir / "cluster_summary.json").read_text(encoding="utf-8"))
    failed = json.loads((output_dir / "failed_files.json").read_text(encoding="utf-8"))
    assert paths["summary_json"] == str(output_dir / "cluster_summary.json")
    assert summary["status"] == "awaiting_missing_feature_decision"
    assert summary["missing_feature_videos"] == 1
    assert summary["missing_feature_decision"] == "pending"
    assert failed == failed_items
    assert (output_dir / "cluster_summary.csv").exists()
