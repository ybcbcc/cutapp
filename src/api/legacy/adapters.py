from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any


@dataclass(frozen=True)
class LegacyApiAdapter:
    name: str
    legacy_package: str
    legacy_routes_module: str
    feature_routes_module: str
    router_attribute: str = "router"


LEGACY_API_ADAPTERS: tuple[LegacyApiAdapter, ...] = (
    LegacyApiAdapter(
        name="vedio_analysis",
        legacy_package="api.vedio_analysis",
        legacy_routes_module="api.vedio_analysis.api.routes",
        feature_routes_module="features.video_analysis.api.routes",
    ),
    LegacyApiAdapter(
        name="vedio_json_match",
        legacy_package="api.vedio_json_match",
        legacy_routes_module="api.vedio_json_match.api.routes",
        feature_routes_module="features.embedding_match.api.routes",
    ),
    LegacyApiAdapter(
        name="song_txt_match",
        legacy_package="api.song_txt_match",
        legacy_routes_module="api.song_txt_match.api.routes",
        feature_routes_module="features.song_alignment.api.routes",
    ),
    LegacyApiAdapter(
        name="vedio_delete",
        legacy_package="api.vedio_delete",
        legacy_routes_module="api.vedio_delete.api.routes",
        feature_routes_module="features.material_delete.api.routes",
    ),
    LegacyApiAdapter(
        name="vedio_segmentation",
        legacy_package="api.vedio_segmentation",
        legacy_routes_module="api.vedio_segmentation.api.routes",
        feature_routes_module="features.video_segmentation.api.routes",
    ),
    LegacyApiAdapter(
        name="bad_sample_detection",
        legacy_package="api.bad_sample_detection",
        legacy_routes_module="api.bad_sample_detection.api.routes",
        feature_routes_module="features.bad_sample_detection.api.routes",
    ),
    LegacyApiAdapter(
        name="subtitle_detection",
        legacy_package="api.subtitle_detection",
        legacy_routes_module="api.subtitle_detection.api.routes",
        feature_routes_module="features.subtitle_detection.api.routes",
    ),
    LegacyApiAdapter(
        name="video_clustering",
        legacy_package="api.video_clustering",
        legacy_routes_module="api.video_clustering.api.routes",
        feature_routes_module="features.video_clustering.api.routes",
    ),
    LegacyApiAdapter(
        name="cluster_review",
        legacy_package="api.cluster_review",
        legacy_routes_module="api.cluster_review.api.routes",
        feature_routes_module="features.cluster_review.api.routes",
    ),
    LegacyApiAdapter(
        name="ai_video_review",
        legacy_package="api.ai_video_review",
        legacy_routes_module="api.ai_video_review.api.routes",
        feature_routes_module="features.ai_video_review.api.routes",
    ),
    LegacyApiAdapter(
        name="mp4_flatten_move",
        legacy_package="api.mp4_flatten_move",
        legacy_routes_module="api.mp4_flatten_move.api.routes",
        feature_routes_module="features.mp4_flatten_move.api.routes",
    ),
)

_ADAPTERS_BY_NAME = {adapter.name: adapter for adapter in LEGACY_API_ADAPTERS}
_ADAPTERS_BY_LEGACY_ROUTES_MODULE = {adapter.legacy_routes_module: adapter for adapter in LEGACY_API_ADAPTERS}


def iter_legacy_adapters() -> tuple[LegacyApiAdapter, ...]:
    return LEGACY_API_ADAPTERS


def get_legacy_adapter(name_or_module: str) -> LegacyApiAdapter:
    if name_or_module in _ADAPTERS_BY_NAME:
        return _ADAPTERS_BY_NAME[name_or_module]
    return _ADAPTERS_BY_LEGACY_ROUTES_MODULE[name_or_module]


def load_feature_router(adapter: LegacyApiAdapter) -> Any:
    module = import_module(adapter.feature_routes_module)
    return getattr(module, adapter.router_attribute)


def load_legacy_router(name_or_adapter: str | LegacyApiAdapter) -> Any:
    adapter = get_legacy_adapter(name_or_adapter) if isinstance(name_or_adapter, str) else name_or_adapter
    return load_feature_router(adapter)


__all__ = [
    "LEGACY_API_ADAPTERS",
    "LegacyApiAdapter",
    "get_legacy_adapter",
    "iter_legacy_adapters",
    "load_feature_router",
    "load_legacy_router",
]
