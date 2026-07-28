from __future__ import annotations

import importlib

import pytest

from features.video_segmentation import FEATURE


def test_video_segmentation_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "video_segmentation"
    assert FEATURE.legacy_package == "api.vedio_segmentation"
    assert FEATURE.api_prefixes == ("/vedio_segmentation",)


def test_video_segmentation_legacy_service_module_aliases_feature_module():
    legacy_segmenter = importlib.import_module("api.vedio_segmentation.services.segmenter")
    feature_segmenter = importlib.import_module("features.video_segmentation.services.segmenter")

    assert legacy_segmenter is feature_segmenter


def test_video_segmentation_legacy_routes_alias_feature_router(monkeypatch):
    legacy_routes = importlib.import_module("api.vedio_segmentation.api.routes")
    feature_routes = importlib.import_module("features.video_segmentation.api.routes")

    assert legacy_routes is feature_routes
    assert legacy_routes.router is feature_routes.router

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert "/vedio_segmentation/start" in route_paths

    monkeypatch.setattr(
        legacy_routes,
        "process_folder",
        lambda folder_path: {"status": "success", "message": folder_path, "total_segments": 2},
    )

    response = feature_routes.start_segmentation(feature_routes.SegmentationRequest(folder_path="clips"))

    assert response == {"status": "success", "message": "clips", "total_segments": 2}


def test_video_segmentation_start_preserves_error_response(monkeypatch):
    routes = importlib.import_module("api.vedio_segmentation.api.routes")
    monkeypatch.setattr(routes, "process_folder", lambda folder_path: {"status": "error", "message": "bad folder"})

    with pytest.raises(routes.HTTPException) as exc_info:
        routes.start_segmentation(routes.SegmentationRequest(folder_path="missing"))

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "bad folder"
