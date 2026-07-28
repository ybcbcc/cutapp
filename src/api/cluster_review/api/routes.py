"""Compatibility wrapper for the migrated cluster review feature routes."""

from features.cluster_review.api.routes import (
    ApplyReviewRequest,
    LoadClustersRequest,
    RepairBatchRequest,
    apply_review,
    get_result,
    get_status,
    load_clusters,
    repair_batch,
    router,
    service,
)

__all__ = [
    "ApplyReviewRequest",
    "LoadClustersRequest",
    "RepairBatchRequest",
    "apply_review",
    "get_result",
    "get_status",
    "load_clusters",
    "repair_batch",
    "router",
    "service",
]