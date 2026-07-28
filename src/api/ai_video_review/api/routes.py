"""Compatibility wrapper for the migrated AI video review feature routes."""

from features.ai_video_review.api.routes import (
    PreviewScoreRemovalRequest,
    StartReviewRequest,
    StartScoreRemovalRequest,
    get_result,
    get_score_removal_result,
    get_score_removal_status,
    get_status,
    preview_score_removal,
    router,
    score_removal_service,
    service,
    start_review,
    start_score_removal,
)

__all__ = [
    "PreviewScoreRemovalRequest",
    "StartReviewRequest",
    "StartScoreRemovalRequest",
    "get_result",
    "get_score_removal_result",
    "get_score_removal_status",
    "get_status",
    "preview_score_removal",
    "router",
    "score_removal_service",
    "service",
    "start_review",
    "start_score_removal",
]