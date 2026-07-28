from __future__ import annotations

import asyncio
import importlib

from features.subtitle_detection import FEATURE


def test_subtitle_detection_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "subtitle_detection"
    assert FEATURE.legacy_package == "api.subtitle_detection"
    assert FEATURE.api_prefixes == ("/subtitle-detection",)


def test_subtitle_detection_legacy_service_modules_alias_feature_modules():
    legacy_detector = importlib.import_module("api.subtitle_detection.services.detector")
    feature_detector = importlib.import_module("features.subtitle_detection.services.detector")
    legacy_provider = importlib.import_module("api.subtitle_detection.services.easyocr_provider")
    feature_provider = importlib.import_module("features.subtitle_detection.services.easyocr_provider")
    legacy_package = importlib.import_module("api.subtitle_detection.services")

    assert legacy_detector is feature_detector
    assert legacy_provider is feature_provider
    assert legacy_package.detector is feature_detector
    assert legacy_package.easyocr_provider is feature_provider


def test_subtitle_detection_legacy_routes_re_export_feature_router():
    legacy_routes = importlib.import_module("api.subtitle_detection.api.routes")
    feature_routes = importlib.import_module("features.subtitle_detection.api.routes")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.current_status is feature_routes.current_status
    assert legacy_routes.router.prefix == "/subtitle-detection"

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/subtitle-detection/process",
        "/subtitle-detection/status",
        "/subtitle-detection/stop",
    } <= route_paths


def test_subtitle_detection_stop_request_sets_explicit_stopping_state(tmp_path):
    routes = importlib.import_module("features.subtitle_detection.api.routes")
    detector = importlib.import_module("features.subtitle_detection.services.detector")

    class FakeBackgroundTasks:
        def __init__(self):
            self.tasks = []

        def add_task(self, func, *args):
            self.tasks.append((func, args))

    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    background_tasks = FakeBackgroundTasks()

    routes.update_status(
        {
            "status": "idle",
            "total": 0,
            "processed": 0,
            "moved": 0,
            "current_file": "",
            "error": None,
            "stop_requested": False,
        }
    )

    start_response = asyncio.run(
        routes.start_process(
            routes.ProcessRequest(input_dir=str(input_dir), output_dir=str(output_dir), max_workers=2),
            background_tasks,
        )
    )

    assert start_response["status"]["status"] == "starting"
    assert start_response["status"]["stop_requested"] is False
    assert len(background_tasks.tasks) == 1
    task_func, task_args = background_tasks.tasks[0]
    assert task_func is detector.process_videos
    assert task_args[-1]() is False

    stop_response = asyncio.run(routes.stop_process())

    assert stop_response["message"] == "Stop requested"
    assert stop_response["status"]["status"] == "stopping"
    assert stop_response["status"]["stop_requested"] is True
    assert task_args[-1]() is True


def test_subtitle_detection_process_videos_honors_stop_before_submitting_work(tmp_path, monkeypatch):
    detector = importlib.import_module("features.subtitle_detection.services.detector")

    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    video_path = input_dir / "clip.mp4"
    video_path.write_text("video", encoding="utf-8")
    statuses = []
    processed_files = []

    monkeypatch.setattr(detector, "get_detector", lambda: object())
    monkeypatch.setattr(detector, "scan_video_files", lambda path, recursive=False: [video_path])
    monkeypatch.setattr(
        detector,
        "process_single_video",
        lambda file_path, output_path, subtitle_detector: processed_files.append(file_path) or file_path.name,
    )

    detector.process_videos(
        str(input_dir),
        str(output_dir),
        statuses.append,
        max_workers=1,
        should_stop=lambda: True,
    )

    assert processed_files == []
    assert statuses[-1]["status"] == "stopped"
    assert statuses[-1]["processed"] == 0
