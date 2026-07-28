from __future__ import annotations

import importlib

from features.video_analysis import FEATURE


def test_video_analysis_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "video_analysis"
    assert FEATURE.legacy_package == "api.vedio_analysis"
    assert FEATURE.api_prefixes == ("/api/video",)


def test_video_analysis_legacy_service_modules_alias_feature_modules():
    legacy_service = importlib.import_module("api.vedio_analysis.services.video_analysis_service")
    feature_service = importlib.import_module("features.video_analysis.services.video_analysis_service")
    legacy_analyzer = importlib.import_module("api.vedio_analysis.services.analyzer")
    feature_analyzer = importlib.import_module("features.video_analysis.services.analyzer")
    legacy_doubao = importlib.import_module("api.vedio_analysis.services.doubao_summary")
    feature_doubao = importlib.import_module("features.video_analysis.services.doubao_summary")
    legacy_package = importlib.import_module("api.vedio_analysis.services")

    assert legacy_service is feature_service
    assert legacy_analyzer is feature_analyzer
    assert legacy_doubao is feature_doubao
    assert legacy_package.video_analysis_service is feature_service
    assert legacy_package.analyzer is feature_analyzer
    assert legacy_package.doubao_summary is feature_doubao


def test_video_analysis_legacy_routes_re_export_feature_router(monkeypatch):
    legacy_routes = importlib.import_module("api.vedio_analysis.api.routes")
    feature_routes = importlib.import_module("features.video_analysis.api.routes")
    legacy_service = importlib.import_module("api.vedio_analysis.services.video_analysis_service")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.api_video_analyze_path is feature_routes.api_video_analyze_path

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/api/video/analyze",
        "/api/video/analyze_path",
        "/api/video/batch",
        "/api/video/update_db",
    } <= route_paths

    monkeypatch.setattr(legacy_service, "analyze_video_vision", lambda *args, **kwargs: {"summary": "ok"})
    assert feature_routes.analyze_video_file.__globals__["analyze_video_vision"] is legacy_service.analyze_video_vision
