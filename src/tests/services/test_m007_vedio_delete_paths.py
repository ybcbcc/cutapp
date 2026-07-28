from __future__ import annotations

import json

from api.vedio_delete.api import routes


def _json(response) -> dict | list:
    return json.loads(response.body.decode("utf-8"))


def test_vedio_delete_list_item_and_progress_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(routes, "TARGET_DIR", None)
    monkeypatch.setattr(routes, "CONFIG_FILE", tmp_path / "video_swiper_config.json")
    (tmp_path / "clip.mp4").write_text("video", encoding="utf-8")
    (tmp_path / "clip.MOV").write_text("video", encoding="utf-8")
    (tmp_path / "meta.JSON").write_text(json.dumps({"file_path": "clip.mp4"}), encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("ignore", encoding="utf-8")

    set_response = routes.set_dir(str(tmp_path))
    list_response = routes.api_list()
    json_item_response = routes.api_item("meta.JSON")
    video_item_response = routes.api_item("clip.mp4")
    save_response = routes.save_progress(str(tmp_path), "clip.mp4")

    assert _json(set_response)["last_filename"] is None
    assert _json(list_response) == ["clip.MOV", "clip.mp4", "meta.JSON"]
    assert _json(json_item_response) == {"file_path": "clip.mp4"}
    assert _json(video_item_response)["file_path"] == str((tmp_path / "clip.mp4").resolve())
    assert _json(save_response) == {"status": "success"}
    assert json.loads((tmp_path / ".video_swiper_progress.json").read_text(encoding="utf-8")) == {
        "last_filename": "clip.mp4"
    }
    assert json.loads((tmp_path / "video_swiper_config.json").read_text(encoding="utf-8")) == {
        "last_dir": str(tmp_path),
        "last_filename": "clip.mp4",
    }


def test_vedio_delete_rejects_paths_outside_target_dir(tmp_path, monkeypatch) -> None:
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_text("outside", encoding="utf-8")
    monkeypatch.setattr(routes, "TARGET_DIR", str(target_dir))

    item_response = routes.api_item("../outside.mp4")
    delete_response = routes.api_delete("../outside.mp4")

    assert item_response.status_code == 400
    assert delete_response.status_code == 400
    assert outside.exists()


def test_vedio_delete_review_candidates_remain_compatible(monkeypatch) -> None:
    class FakeLearner:
        def __init__(self) -> None:
            self.labels: list[tuple[str, bool]] = []

        def label_sample(self, clip_id: str, is_bad: bool) -> None:
            self.labels.append((clip_id, is_bad))

    learner = FakeLearner()
    monkeypatch.setattr(routes, "get_learner", lambda: learner)
    routes.set_candidates(
        routes.CandidatesRequest(
            candidates=[
                {"clip_id": "clip-1", "video_path": "a.mp4", "probability": 0.75},
                {"clip_id": "clip-2", "video_path": "b.mp4", "probability": 0.25},
            ]
        )
    )

    assert _json(routes.get_review_list()) == ["clip-1", "clip-2"]
    assert _json(routes.get_review_item("clip-1"))["semantic_summary"] == "Probability: 0.75"
    action_response = routes.review_action(routes.ReviewActionRequest(clip_id="clip-1", action="bad"))

    assert _json(action_response) == {"status": "success", "remaining": 1}
    assert learner.labels == [("clip-1", True)]
    assert _json(routes.get_review_list()) == ["clip-2"]


def test_vedio_delete_video_delete_removes_related_output_json_and_source(tmp_path, monkeypatch) -> None:
    target_dir = tmp_path / "cluster"
    source_dir = tmp_path / "source"
    output_json_dir = tmp_path / "outputs" / "video"
    target_dir.mkdir()
    source_dir.mkdir()
    output_json_dir.mkdir(parents=True)
    clip_id = "1234567890abcdef"
    clustered_video = target_dir / f"scene_{clip_id}.mp4"
    source_video = source_dir / "scene.mp4"
    output_json = output_json_dir / "scene.json"
    clustered_video.write_text("clustered", encoding="utf-8")
    source_video.write_text("source", encoding="utf-8")
    output_json.write_text(
        json.dumps({"clip_id": clip_id, "file_path": str(source_video)}),
        encoding="utf-8",
    )

    class FakeDatasetManager:
        metadata = {clip_id: {"video_path": str(source_video)}}

        def reload_metadata(self) -> dict:
            return self.metadata

    class FakeLearner:
        dataset_manager = FakeDatasetManager()

    monkeypatch.setattr(routes, "TARGET_DIR", str(target_dir))
    monkeypatch.setattr(routes, "OUTPUTS_VIDEO_DIR", output_json_dir)
    monkeypatch.setattr(routes, "get_learner", lambda: FakeLearner())

    response = routes.api_delete(clustered_video.name)
    body = _json(response)

    assert body["status"] == "success"
    assert body["deleted"] == clustered_video.name
    assert body["deleted_source_files"] == [str(source_video)]
    assert body["deleted_json_files"] == [str(output_json)]
    assert not clustered_video.exists()
    assert not source_video.exists()
    assert not output_json.exists()


def test_vedio_delete_json_delete_removes_referenced_video(tmp_path, monkeypatch) -> None:
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    video = target_dir / "clip.mp4"
    metadata = target_dir / "clip.json"
    video.write_text("video", encoding="utf-8")
    metadata.write_text(json.dumps({"file_path": str(video)}), encoding="utf-8")
    monkeypatch.setattr(routes, "TARGET_DIR", str(target_dir))

    response = routes.api_delete("clip.json")

    assert _json(response) == {"status": "success", "deleted": "clip.json"}
    assert not metadata.exists()
    assert not video.exists()
