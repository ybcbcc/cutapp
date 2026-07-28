from __future__ import annotations

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import import_app_or_skip


def _client() -> TestClient:
    app_module = import_app_or_skip()
    return TestClient(app_module.app)


def _module(name: str):
    return importlib.import_module(name)


def _create_task(module_name: str, service_name: str, request_data: dict) -> tuple[object, str]:
    routes = _module(module_name)
    service = getattr(routes, service_name)
    task_id = service.create_task(request_data)
    return service, task_id


def _mark_completed(service: object, task_id: str) -> None:
    service._update_task(  # noqa: SLF001 - API smoke tests intentionally seed task state.
        task_id,
        status="completed",
        phase="completed",
        progress_percent=100.0,
    )


@pytest.mark.parametrize(
    ("module_name", "service_name", "prefix", "request_data"),
    [
        (
            "features.mp4_flatten_move.api.routes",
            "service",
            "/mp4-flatten-move",
            {"source_dir": "input", "output_dir": "output"},
        ),
        (
            "features.cluster_review.api.routes",
            "service",
            "/cluster-review",
            {
                "cluster_dir": "clusters",
                "trash_dir": "trash",
                "selected_clusters": [],
                "mode": "keep_selected",
            },
        ),
        (
            "features.video_clustering.api.routes",
            "service",
            "/video-clustering",
            {
                "source_dir": "input",
                "output_dir": "output",
                "cluster_count": 2,
                "output_mode": "copy",
            },
        ),
        (
            "features.ai_video_review.api.routes",
            "service",
            "/ai-video-review",
            {
                "source_dir": "input",
                "recursive": True,
                "output_dir": "",
                "resume_output_dir": "",
                "score_threshold": 80,
                "max_files": 0,
                "delay_every_n_videos": 0,
                "delay_minutes": 0,
            },
        ),
        (
            "features.ai_video_review.api.routes",
            "score_removal_service",
            "/ai-video-review/score-removal",
            {
                "review_result_path": "review_result.json",
                "trash_dir": "trash",
                "min_score": 0,
                "max_score": 100,
            },
        ),
    ],
)
def test_task_status_and_result_api_endpoints_are_callable(
    module_name: str,
    service_name: str,
    prefix: str,
    request_data: dict,
):
    service, task_id = _create_task(module_name, service_name, request_data)
    client = _client()

    status_response = client.get(f"{prefix}/status", params={"task_id": task_id})
    pending_result_response = client.get(f"{prefix}/result", params={"task_id": task_id})
    missing_status_response = client.get(f"{prefix}/status", params={"task_id": "missing-task"})

    assert status_response.status_code == 200
    assert status_response.json()["task_id"] == task_id
    assert pending_result_response.status_code == 400
    assert missing_status_response.status_code == 404

    _mark_completed(service, task_id)
    completed_result_response = client.get(f"{prefix}/result", params={"task_id": task_id})

    assert completed_result_response.status_code == 200
    assert completed_result_response.json()["task_id"] == task_id
    assert completed_result_response.json()["status"] == "completed"


def test_subtitle_detection_status_api_is_callable():
    routes = _module("features.subtitle_detection.api.routes")
    routes.update_status(
        {
            "status": "idle",
            "total": 3,
            "processed": 1,
            "moved": 0,
            "current_file": "clip.mp4",
            "error": None,
            "stop_requested": False,
        }
    )
    client = _client()

    response = client.get("/subtitle-detection/status")

    assert response.status_code == 200
    assert response.json()["status"] == "idle"
    assert response.json()["processed"] == 1


class _FakeDatasetManager:
    def __init__(self) -> None:
        self.metadata = {
            "clip-1": {"status": "unlabeled", "video_path": "a.mp4"},
            "clip-2": {"status": "bad", "video_path": "b.mp4"},
        }

    def reload_metadata(self) -> None:
        return None


class _FakeLearner:
    def __init__(self) -> None:
        self.dataset_manager = _FakeDatasetManager()


def test_bad_sample_detection_status_api_is_callable(monkeypatch: pytest.MonkeyPatch):
    routes = _module("features.bad_sample_detection.api.routes")
    monkeypatch.setattr(routes, "get_learner", lambda: _FakeLearner())
    client = _client()

    response = client.get("/bad-sample-detection/status")

    assert response.status_code == 200
    assert response.json() == {
        "total_samples": 2,
        "labeled_samples": 1,
        "unlabeled_samples": 1,
    }


def test_static_api_client_asset_is_served_by_app():
    client = _client()

    response = client.get("/static/api_client.js")

    assert response.status_code == 200
    assert "window.AppApi" in response.text
    assert Path(response.url.path).name == "api_client.js"
