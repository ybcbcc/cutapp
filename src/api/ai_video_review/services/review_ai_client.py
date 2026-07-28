"""Compatibility alias for the migrated AI video review client."""

import sys

from features.ai_video_review.services import review_ai_client as _review_ai_client

sys.modules[__name__] = _review_ai_client