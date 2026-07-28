"""Compatibility alias for the migrated bad sample dataset manager."""

import sys

from features.bad_sample_detection.services import dataset_manager as _dataset_manager

sys.modules[__name__] = _dataset_manager