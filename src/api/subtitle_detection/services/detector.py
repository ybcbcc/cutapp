"""Compatibility alias for the migrated subtitle detection service."""

import sys

from features.subtitle_detection.services import detector as _detector

sys.modules[__name__] = _detector