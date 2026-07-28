"""Compatibility alias for the migrated subtitle detection EasyOCR provider."""

import sys

from features.subtitle_detection.services import easyocr_provider as _easyocr_provider

sys.modules[__name__] = _easyocr_provider