from __future__ import annotations

import importlib

from features.cluster_review import FEATURE


def test_cluster_review_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "cluster_review"
    assert FEATURE.legacy_package == "api.cluster_review"
    assert FEATURE.api_prefixes == ("/cluster-review",)


def test_cluster_review_legacy_service_module_aliases_feature_module(tmp_path, monkeypatch):
    legacy_module = importlib.import_module("api.cluster_review.services.review_service")
    feature_module = importlib.import_module("features.cluster_review.services.review_service")
    legacy_package = importlib.import_module("api.cluster_review.services")

    assert legacy_module is feature_module
    assert legacy_package.review_service is feature_module

    output_dir = tmp_path / "outputs" / "video"
    monkeypatch.setattr(legacy_module, "OUTPUTS_VIDEO_DIR", output_dir)

    service = feature_module.ClusterReviewService(tmp_path / "data")

    assert service._derive_output_json_candidates("scene_1234567890abcdef.mp4") == [
        output_dir / "scene.json",
    ]


def test_cluster_review_legacy_routes_re_export_feature_router():
    legacy_routes = importlib.import_module("api.cluster_review.api.routes")
    feature_routes = importlib.import_module("features.cluster_review.api.routes")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.service is feature_routes.service
    assert legacy_routes.router.prefix == "/cluster-review"

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/cluster-review/load",
        "/cluster-review/apply",
        "/cluster-review/repair",
        "/cluster-review/status",
        "/cluster-review/result",
    } <= route_paths

