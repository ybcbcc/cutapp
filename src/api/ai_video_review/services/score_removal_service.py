"""Compatibility alias for the migrated AI video score removal service."""

import sys

from features.ai_video_review.services import score_removal_service as _score_removal_service

sys.modules[__name__] = _score_removal_service