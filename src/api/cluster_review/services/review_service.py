"""Compatibility alias for the migrated cluster review feature service."""

import sys

from features.cluster_review.services import review_service as _review_service

sys.modules[__name__] = _review_service