"""Compatibility alias for the migrated embedding match service."""

import sys

from features.embedding_match.services import matching as _matching

sys.modules[__name__] = _matching