"""Compatibility alias for the migrated embedding match tag indexer."""

import sys

from features.embedding_match.services import tag_indexer as _tag_indexer

sys.modules[__name__] = _tag_indexer