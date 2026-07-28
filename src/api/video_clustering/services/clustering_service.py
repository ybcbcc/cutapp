"""Compatibility alias for the migrated video clustering feature service."""

import sys

from features.video_clustering.services import clustering_service as _clustering_service

sys.modules[__name__] = _clustering_service