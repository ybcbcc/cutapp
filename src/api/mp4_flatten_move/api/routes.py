"""Compatibility wrapper for the migrated MP4 flatten move feature routes."""

from features.mp4_flatten_move.api.routes import (
    StartMoveRequest,
    get_result,
    get_status,
    router,
    service,
    start_task,
)

__all__ = [
    "StartMoveRequest",
    "get_result",
    "get_status",
    "router",
    "service",
    "start_task",
]