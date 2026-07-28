from __future__ import annotations

import importlib

from api.legacy.adapters import get_legacy_adapter, iter_legacy_adapters, load_legacy_router


def test_legacy_api_adapters_centralize_legacy_to_feature_route_mapping():
    assert [(adapter.name, adapter.legacy_routes_module, adapter.feature_routes_module) for adapter in iter_legacy_adapters()] == [
        ("vedio_analysis", "api.vedio_analysis.api.routes", "features.video_analysis.api.routes"),
        ("vedio_json_match", "api.vedio_json_match.api.routes", "features.embedding_match.api.routes"),
        ("song_txt_match", "api.song_txt_match.api.routes", "features.song_alignment.api.routes"),
        ("vedio_delete", "api.vedio_delete.api.routes", "features.material_delete.api.routes"),
        ("vedio_segmentation", "api.vedio_segmentation.api.routes", "features.video_segmentation.api.routes"),
        ("bad_sample_detection", "api.bad_sample_detection.api.routes", "features.bad_sample_detection.api.routes"),
        ("subtitle_detection", "api.subtitle_detection.api.routes", "features.subtitle_detection.api.routes"),
        ("video_clustering", "api.video_clustering.api.routes", "features.video_clustering.api.routes"),
        ("cluster_review", "api.cluster_review.api.routes", "features.cluster_review.api.routes"),
        ("ai_video_review", "api.ai_video_review.api.routes", "features.ai_video_review.api.routes"),
        ("mp4_flatten_move", "api.mp4_flatten_move.api.routes", "features.mp4_flatten_move.api.routes"),
    ]


def test_legacy_api_adapters_match_feature_descriptors():
    for adapter in iter_legacy_adapters():
        feature_package_name = ".".join(adapter.feature_routes_module.split(".")[:2])
        feature_package = importlib.import_module(feature_package_name)

        assert feature_package.FEATURE.legacy_package == adapter.legacy_package


def test_legacy_api_adapter_loads_feature_router_shared_with_old_module():
    for adapter in iter_legacy_adapters():
        legacy_module = importlib.import_module(adapter.legacy_routes_module)
        feature_module = importlib.import_module(adapter.feature_routes_module)

        assert load_legacy_router(adapter) is feature_module.router
        assert legacy_module.router is feature_module.router


def test_legacy_api_adapter_lookup_by_name_or_legacy_module():
    adapter = get_legacy_adapter("mp4_flatten_move")

    assert get_legacy_adapter(adapter.legacy_routes_module) is adapter
    assert load_legacy_router("mp4_flatten_move") is importlib.import_module(
        "features.mp4_flatten_move.api.routes"
    ).router
