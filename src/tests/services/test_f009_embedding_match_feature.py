from __future__ import annotations

import importlib
import json

from features.embedding_match import FEATURE


def _json(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


def test_embedding_match_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "embedding_match"
    assert FEATURE.legacy_package == "api.vedio_json_match"
    assert FEATURE.api_prefixes == ("/api/embedding",)


def test_embedding_match_legacy_service_modules_alias_feature_modules():
    for module_name in ["matching", "editor", "semantic_analysis_service", "tag_indexer"]:
        legacy_module = importlib.import_module(f"api.vedio_json_match.services.{module_name}")
        feature_module = importlib.import_module(f"features.embedding_match.services.{module_name}")

        assert legacy_module is feature_module


def test_embedding_match_legacy_routes_alias_feature_router(monkeypatch):
    legacy_routes = importlib.import_module("api.vedio_json_match.api.routes")
    feature_routes = importlib.import_module("features.embedding_match.api.routes")

    assert legacy_routes is feature_routes
    assert legacy_routes.router is feature_routes.router

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/api/embedding/check_ai",
        "/api/embedding/upload_lyrics",
        "/api/embedding/list_sources",
        "/api/embedding/list_videos",
        "/api/embedding/match",
        "/api/embedding/match_line",
        "/api/embedding/video",
        "/api/embedding/file",
        "/api/embedding/compose",
        "/api/embedding/model",
        "/api/embedding/duration",
        "/api/embedding/delete_video",
        "/api/embedding/trim_video",
    } <= route_paths

    monkeypatch.setattr(
        legacy_routes,
        "analyze_line_queries",
        lambda lines: ({1: {"type": "emotion", "keyword": "sunset"}}, {"source": "patched"}),
    )

    response = legacy_routes.api_embedding_check_ai()
    body = _json(response)

    assert response.status_code == 200
    assert body["ok"] is True
    assert body["queries"] == {"1": {"type": "emotion", "keyword": "sunset"}}
    assert body["raw_data"] == {"source": "patched"}
