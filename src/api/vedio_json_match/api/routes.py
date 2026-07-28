"""Compatibility alias for the migrated embedding match feature routes."""

import sys

from features.embedding_match.api import routes as _routes

sys.modules[__name__] = _routes