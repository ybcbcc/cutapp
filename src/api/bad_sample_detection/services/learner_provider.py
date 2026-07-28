"""Compatibility alias for the migrated bad sample learner provider."""

import sys

from features.bad_sample_detection.services import learner_provider as _learner_provider

sys.modules[__name__] = _learner_provider