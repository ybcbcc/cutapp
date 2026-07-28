"""Compatibility alias for the migrated embedding semantic analysis service."""

import sys

from features.embedding_match.services import semantic_analysis_service as _semantic_analysis_service

sys.modules[__name__] = _semantic_analysis_service