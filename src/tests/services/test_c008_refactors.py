from __future__ import annotations

from api.ai_video_review.services.review_service import AIVideoReviewService
from api.ai_video_review.services.score_removal_service import AIVideoScoreRemovalService
from api.cluster_review.services.review_service import ClusterReviewService
from api.mp4_flatten_move.services.move_service import MP4FlattenMoveService
from api.vedio_segmentation.services.segmenter import get_video_files
from api.video_clustering.services.clustering_service import VideoClusteringService


def test_mp4_flatten_scan_uses_shared_video_scanner(tmp_path):
    service = MP4FlattenMoveService()
    (tmp_path / "b.mp4").write_text("b", encoding="utf-8")
    (tmp_path / "a.MP4").write_text("a", encoding="utf-8")
    (tmp_path / "ignore.mov").write_text("ignore", encoding="utf-8")

    found = service._scan_mp4_files(tmp_path)

    assert [path.name for path in found] == ["a.MP4", "b.mp4"]



def test_mp4_flatten_task_state_keeps_existing_behavior():
    service = MP4FlattenMoveService()

    task_id = service.create_task({"source_dir": " input ", "output_dir": " output "})

    assert service.latest_task_id == task_id
    task = service.get_task()
    assert task["task_id"] == task_id
    assert task["source_dir"] == "input"
    assert task["output_dir"] == "output"
    assert task["status"] == "queued"
    assert task["phase"] == "queued"
    assert len(task["logs"]) == 1

    task["logs"].append("mutated")
    assert "mutated" not in service.get_task(task_id)["logs"]

    for index in range(205):
        service._append_log(task_id, f"log-{index}")

    trimmed_logs = service.get_task(task_id)["logs"]
    assert len(trimmed_logs) == 200
    assert trimmed_logs[-1].endswith("log-204")


def test_cluster_review_task_state_uses_shared_task_store(tmp_path):
    service = ClusterReviewService(tmp_path / "data")

    task_id = service.create_task(
        {
            "cluster_dir": "clusters",
            "trash_dir": "trash",
            "mode": "selected",
            "selected_clusters": ["cluster_001", "cluster_002"],
        }
    )

    assert service.latest_task_id == task_id
    task = service.get_task()
    assert task["task_id"] == task_id
    assert task["status"] == "queued"
    assert task["phase"] == "queued"
    assert task["selected_cluster_count"] == 2
    assert len(task["logs"]) == 1

    task["selected_clusters"].append("mutated")
    assert service.get_task(task_id)["selected_clusters"] == ["cluster_001", "cluster_002"]

    service._update_task(task_id, status="running", phase="moving_clusters")
    updated_task = service.get_task(task_id)
    assert updated_task["status"] == "running"
    assert updated_task["phase"] == "moving_clusters"


def test_score_removal_task_state_uses_shared_task_store(tmp_path):
    service = AIVideoScoreRemovalService(tmp_path / "data")

    task_id = service.create_task(
        {
            "review_result_path": " review_result.json ",
            "trash_dir": " trash ",
            "min_score": "20",
            "max_score": "80",
        }
    )

    assert service.latest_task_id == task_id
    task = service.get_task()
    assert task["task_id"] == task_id
    assert task["review_result_path"] == "review_result.json"
    assert task["trash_dir"] == "trash"
    assert task["min_score"] == 20
    assert task["max_score"] == 80
    assert task["status"] == "queued"
    assert task["phase"] == "queued"
    assert len(task["logs"]) == 1

    task["moved_items"].append({"mutated": True})
    assert service.get_task(task_id)["moved_items"] == []

    service._update_task(task_id, status="running", phase="moving_videos")
    updated_task = service.get_task(task_id)
    assert updated_task["status"] == "running"
    assert updated_task["phase"] == "moving_videos"


def test_video_clustering_task_state_uses_shared_task_store(tmp_path):
    service = VideoClusteringService(tmp_path / "data")

    task_id = service.create_task(
        {
            "source_dir": "source",
            "output_dir": "output",
            "cluster_count": "3",
        }
    )

    assert service.latest_task_id == task_id
    task = service.get_task()
    assert task["task_id"] == task_id
    assert task["source_dir"] == "source"
    assert task["output_root_dir"] == "output"
    assert task["cluster_count"] == 3
    assert task["output_mode"] == "copy"
    assert task["missing_feature_decision"] == "pending"
    assert task["status"] == "queued"
    assert task["phase"] == "queued"
    assert len(task["logs"]) == 1

    task["failed_items"].append({"mutated": True})
    assert service.get_task(task_id)["failed_items"] == []

    missing_items = [{"reason": "feature_not_found", "source_path": "a.mp4"}]
    service._update_task(
        task_id,
        status="awaiting_missing_feature_decision",
        phase="awaiting_missing_feature_decision",
        failed_items=missing_items,
        missing_feature_items=missing_items,
        missing_feature_videos=1,
    )

    updated_task = service.get_task(task_id)
    assert updated_task["status"] == "awaiting_missing_feature_decision"
    assert updated_task["phase"] == "awaiting_missing_feature_decision"
    assert updated_task["missing_feature_videos"] == 1
    updated_task["failed_items"].append({"mutated": True})
    assert service.get_task(task_id)["failed_items"] == missing_items


def test_ai_video_review_task_state_uses_shared_task_store():
    service = AIVideoReviewService()

    task_id = service.create_task(
        {
            "source_dir": "source",
            "output_dir": "output",
            "score_threshold": 120,
            "max_files": "5",
            "delay_every_n_videos": "-3",
            "delay_minutes": "-2",
            "resume_output_dir": " checkpoint ",
        }
    )

    assert service.latest_task_id == task_id
    task = service.get_task()
    assert task["task_id"] == task_id
    assert task["source_dir"] == "source"
    assert task["output_root_dir"] == "output"
    assert task["score_threshold"] == 100
    assert task["max_files"] == 5
    assert task["delay_every_n_videos"] == 0
    assert task["delay_minutes"] == 0
    assert task["resume_output_dir"] == "checkpoint"
    assert task["resumed_from_checkpoint"] is False
    assert task["skipped_existing_videos"] == 0
    assert task["status"] == "queued"
    assert task["phase"] == "queued"
    assert len(task["logs"]) == 1

    task["results"].append({"mutated": True})
    assert service.get_task(task_id)["results"] == []

    service._update_task(
        task_id,
        status="running",
        phase="reviewing",
        resumed_from_checkpoint=True,
        skipped_existing_videos=2,
    )
    updated_task = service.get_task(task_id)
    assert updated_task["status"] == "running"
    assert updated_task["phase"] == "reviewing"
    assert updated_task["resumed_from_checkpoint"] is True
    assert updated_task["skipped_existing_videos"] == 2

def test_segmentation_get_video_files_uses_shared_scanner_and_excludes_output(tmp_path):
    (tmp_path / "root.mp4").write_text("root", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "nested.mov").write_text("nested", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    (output / "ignored.mp4").write_text("ignored", encoding="utf-8")

    found = get_video_files(str(tmp_path))

    assert [path.name for path in found] == ["root.mp4", "nested.mov"]

