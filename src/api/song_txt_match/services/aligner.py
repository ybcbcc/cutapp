"""Compatibility alias for the migrated song alignment aligner service."""

import sys

from features.song_alignment.services import aligner as _aligner

sys.modules[__name__] = _aligner
