"""Compatibility alias for the migrated embedding match editor service."""

import sys

from features.embedding_match.services import editor as _editor

sys.modules[__name__] = _editor