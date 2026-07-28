from __future__ import annotations

import json

from api.ai_video_review.services import score_removal_service as score_module
from api.ai_video_review.services.score_removal_service import AIVideoScoreRemovalService


def test_score_removal_metadata_wrappers_use_repository(tmp_path) -> None:
    service = AIVideoScoreRemovalService(tmp_path)
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text(
        json.dumps({"clip-1": {"video_path": "old.mp4", "status": "bad"}}),
        encoding="utf-8",
    )

    metadata = service._reload_metadata()
    metadata["clip-1"]["video_path"] = "new.mp4"
    service._save_metadata_with_backup(reason="score removal")

    assert service.metadata_file == metadata_path
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == {
        "clip-1": {"video_path": "new.mp4", "status": "bad"}
    }
    backups = list((tmp_path / "metadata_history").glob("metadata_score_removal_*.json"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == {
        "clip-1": {"video_path": "new.mp4", "status": "bad"}
    }


def test_score_removal_updates_outputs_video_json_with_repository(tmp_path, monkeypatch) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(score_module, "OUTPUTS_VIDEO_DIR", output_dir)
    json_path = output_dir / "scene.json"
    json_path.write_text(
        json.dumps({"clip_id": "1234567890abcdef", "file_path": "different.mp4"}),
        encoding="utf-8",
    )
    service = AIVideoScoreRemovalService(tmp_path / "data")
    old_path = tmp_path / "source" / "scene_1234567890abcdef.mp4"
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"

    updated = service._update_outputs_video_json_path(
        old_path=old_path,
        new_path=new_path,
        clip_id="1234567890abcdef",
    )

    assert updated == 1
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(new_path)


def test_score_removal_outputs_update_keeps_candidate_only_behavior(tmp_path, monkeypatch) -> None:
    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(score_module, "OUTPUTS_VIDEO_DIR", output_dir)
    old_path = tmp_path / "source" / "scene_1234567890abcdef.mp4"
    new_path = tmp_path / "trash" / "scene_1234567890abcdef.mp4"
    json_path = output_dir / "unrelated.json"
    json_path.write_text(json.dumps({"file_path": str(old_path)}), encoding="utf-8")
    service = AIVideoScoreRemovalService(tmp_path / "data")

    updated = service._update_outputs_video_json_path(
        old_path=old_path,
        new_path=new_path,
        clip_id="1234567890abcdef",
    )

    assert updated == 0
    assert json.loads(json_path.read_text(encoding="utf-8"))["file_path"] == str(old_path)
