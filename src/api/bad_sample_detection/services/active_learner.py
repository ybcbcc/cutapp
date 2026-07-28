"""Compatibility alias for the migrated bad sample active learner."""

import sys

from features.bad_sample_detection.services import active_learner as _active_learner

sys.modules[__name__] = _active_learner