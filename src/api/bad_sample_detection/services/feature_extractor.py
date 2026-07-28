"""Compatibility alias for the migrated bad sample feature extractor."""

import sys

from features.bad_sample_detection.services import feature_extractor as _feature_extractor

sys.modules[__name__] = _feature_extractor