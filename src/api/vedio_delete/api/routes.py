"""Compatibility alias for the migrated material delete feature routes."""

import sys

from features.material_delete.api import routes as _routes

sys.modules[__name__] = _routes
