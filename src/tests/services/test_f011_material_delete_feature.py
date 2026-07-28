from __future__ import annotations

import importlib
import json

from features.material_delete import FEATURE


def _json(response) -> dict | list:
    return json.loads(response.body.decode("utf-8"))


def test_material_delete_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "material_delete"
    assert FEATURE.legacy_package == "api.vedio_delete"
    assert "/api/delete" in FEATURE.api_prefixes
    assert "/api/video" in FEATURE.api_prefixes
    assert "/api/set-dir" in FEATURE.api_prefixes


def test_material_delete_legacy_routes_alias_feature_router():
    legacy_routes = importlib.import_module("api.vedio_delete.api.routes")
    feature_routes = importlib.import_module("features.material_delete.api.routes")

    assert legacy_routes is feature_routes
    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.get_learner.__module__ == "features.bad_sample_detection.services.learner_provider"

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/api/set-candidates",
        "/api/review-list",
        "/api/review-item/{clip_id}",
        "/api/review-action",
        "/api/load-progress",
        "/api/save-progress",
        "/api/set-dir",
        "/api/list",
        "/api/item/{filename}",
        "/api/video",
        "/api/delete",
    } <= route_paths


def test_material_delete_legacy_state_patch_hits_feature_routes(tmp_path, monkeypatch):
    legacy_routes = importlib.import_module("api.vedio_delete.api.routes")
    feature_routes = importlib.import_module("features.material_delete.api.routes")
    video = tmp_path / "clip.mp4"
    video.write_text("video", encoding="utf-8")

    monkeypatch.setattr(legacy_routes, "TARGET_DIR", str(tmp_path))

    assert _json(feature_routes.api_list()) == ["clip.mp4"]
    assert _json(feature_routes.api_item("clip.mp4"))["file_path"] == str(video.resolve())
