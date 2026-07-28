"""Compatibility alias for the migrated video segmentation service."""

import sys

from features.video_segmentation.services import segmenter as _segmenter

sys.modules[__name__] = _segmenter
