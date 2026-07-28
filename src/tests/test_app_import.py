from __future__ import annotations

import importlib

import pytest


RUNTIME_DEPENDENCIES = {
    "cv2",
    "dotenv",
    "easyocr",
    "fastapi",
    "ffmpeg",
    "imageio_ffmpeg",
    "librosa",
    "numpy",
    "pandas",
    "PIL",
    "pydantic",
    "pypinyin",
    "sklearn",
    "soundfile",
    "threadpoolctl",
    "torch",
    "torchaudio",
    "torchvision",
    "tqdm",
    "transformers",
    "transnetv2_pytorch",
    "yaml",
}


def import_app_or_skip():
    try:
        return importlib.import_module("app")
    except ModuleNotFoundError as exc:
        if exc.name in RUNTIME_DEPENDENCIES:
            pytest.skip(f"runtime dependency is not installed: {exc.name}")
        raise


def test_app_imports_and_exposes_fastapi_app():
    app_module = import_app_or_skip()

    assert hasattr(app_module, "app")
    assert app_module.app.title == "Update Project"


def test_expected_routes_are_registered():
    app_module = import_app_or_skip()

    registered_paths = {route.path for route in app_module.app.routes}
    expected_paths = {
        "/",
        "/video",
        "/video_analysis",
        "/embedding",
        "/video_json_match",
        "/song",
        "/mobile",
        "/vedio_delete",
        "/video_delete",
        "/delete",
        "/segmentation",
        "/video_segmentation",
        "/bad_sample_detection",
        "/subtitle_detection",
        "/video_clustering",
        "/cluster_review",
        "/ai_video_review",
        "/mp4_flatten_move",
        "/api/video/analyze",
        "/api/embedding/match",
        "/api/song/align",
        "/api/mobile/health",
        "/api/mobile/workflows/start",
        "/api/delete",
        "/video-clustering/start",
        "/cluster-review/status",
        "/ai-video-review/status",
        "/bad-sample-detection/status",
        "/subtitle-detection/status",
        "/mp4-flatten-move/status",
    }

    assert expected_paths.issubset(registered_paths)
