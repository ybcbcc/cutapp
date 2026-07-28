"""Compatibility alias for the migrated song alignment feature routes."""

import sys

from features.song_alignment.api import routes as _routes

sys.modules[__name__] = _routes
