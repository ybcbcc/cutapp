"""Compatibility alias for the migrated video analysis Doubao helpers."""

import sys

from features.video_analysis.services import doubao_summary as _doubao_summary

sys.modules[__name__] = _doubao_summary