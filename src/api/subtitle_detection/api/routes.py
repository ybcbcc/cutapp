"""Compatibility wrapper for the migrated subtitle detection feature routes."""

from features.subtitle_detection.api.routes import (
    PROCESSING_STATUSES,
    ProcessRequest,
    current_status,
    get_status,
    router,
    should_stop,
    start_process,
    stop_process,
    update_status,
)

__all__ = [
    "PROCESSING_STATUSES",
    "ProcessRequest",
    "current_status",
    "get_status",
    "router",
    "should_stop",
    "start_process",
    "stop_process",
    "update_status",
]