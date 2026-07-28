"""Compatibility wrapper for the migrated video analysis feature routes."""

from features.video_analysis.api.routes import (
    api_video_analyze,
    api_video_analyze_path,
    api_video_batch,
    api_video_update_db,
    router,
)

__all__ = [
    "api_video_analyze",
    "api_video_analyze_path",
    "api_video_batch",
    "api_video_update_db",
    "router",
]