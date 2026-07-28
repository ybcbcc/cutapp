from __future__ import annotations

import importlib

from features.video_clustering import FEATURE


def test_video_clustering_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "video_clustering"
    assert FEATURE.legacy_package == "api.video_clustering"
    assert FEATURE.api_prefixes == ("/video-clustering",)


def test_video_clustering_legacy_service_module_aliases_feature_module(tmp_path, monkeypatch):
    legacy_module = importlib.import_module("api.video_clustering.services.clustering_service")
    feature_module = importlib.import_module("features.video_clustering.services.clustering_service")
    legacy_package = importlib.import_module("api.video_clustering.services")

    assert legacy_module is feature_module
    assert legacy_package.clustering_service is feature_module

    output_dir = tmp_path / "outputs" / "video"
    output_dir.mkdir(parents=True)
    monkeypatch.setattr(legacy_module, "OUTPUTS_VIDEO_DIR", output_dir)

    service = feature_module.VideoClusteringService(tmp_path / "data")

    assert output_dir.resolve() in service._get_outputs_video_dirs()


def test_video_clustering_cli_and_web_share_feature_service_class():
    feature_module = importlib.import_module("features.video_clustering.services.clustering_service")
    legacy_routes = importlib.import_module("api.video_clustering.api.routes")
    feature_routes = importlib.import_module("features.video_clustering.api.routes")
    cli_module = importlib.import_module("video_clustering_cli")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.service is feature_routes.service
    assert legacy_routes.service.__class__ is feature_module.VideoClusteringService
    assert cli_module.VideoClusteringService is feature_module.VideoClusteringService
    assert legacy_routes.router.prefix == "/video-clustering"

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/video-clustering/start",
        "/video-clustering/status",
        "/video-clustering/result",
        "/video-clustering/missing-feature-decision",
    } <= route_paths
