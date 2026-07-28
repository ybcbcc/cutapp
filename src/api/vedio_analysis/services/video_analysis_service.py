"""Compatibility alias for the migrated video analysis service."""

import sys

from features.video_analysis.services import video_analysis_service as _video_analysis_service

sys.modules[__name__] = _video_analysis_service