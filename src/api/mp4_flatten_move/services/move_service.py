"""Compatibility wrapper for the migrated MP4 flatten move feature service."""

from features.mp4_flatten_move.services.move_service import (
    ID_SUFFIX_PATTERN,
    MP4FlattenMoveService,
    MP4_SUFFIX,
)

__all__ = [
    "ID_SUFFIX_PATTERN",
    "MP4FlattenMoveService",
    "MP4_SUFFIX",
]