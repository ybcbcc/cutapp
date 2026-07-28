"""Compatibility alias for the migrated video analysis analyzer."""

import sys

from features.video_analysis.services import analyzer as _analyzer

sys.modules[__name__] = _analyzer