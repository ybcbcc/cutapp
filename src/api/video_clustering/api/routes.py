"""Compatibility wrapper for the migrated video clustering feature routes."""

from features.video_clustering.api.routes import (
    MissingFeatureDecisionRequest,
    StartClusteringRequest,
    apply_missing_feature_decision,
    get_result,
    get_status,
    router,
    service,
    start_clustering,
)

__all__ = [
    "MissingFeatureDecisionRequest",
    "StartClusteringRequest",
    "apply_missing_feature_decision",
    "get_result",
    "get_status",
    "router",
    "service",
    "start_clustering",
]