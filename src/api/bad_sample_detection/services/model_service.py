"""Compatibility alias for the migrated bad sample model service."""

import sys

from features.bad_sample_detection.services import model_service as _model_service

sys.modules[__name__] = _model_service