"""Compatibility alias for the migrated AI video review service."""

import sys

from features.ai_video_review.services import review_service as _review_service

sys.modules[__name__] = _review_service