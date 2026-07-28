"""Compatibility alias for the migrated video segmentation feature routes."""

import sys

from features.video_segmentation.api import routes as _routes

sys.modules[__name__] = _routes
