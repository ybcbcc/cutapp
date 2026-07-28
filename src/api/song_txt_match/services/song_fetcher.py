"""Compatibility alias for the song alignment remote song fetcher service."""

import sys

from features.song_alignment.services import song_fetcher as _song_fetcher

sys.modules[__name__] = _song_fetcher
