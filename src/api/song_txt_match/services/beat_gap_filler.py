"""Compatibility alias for the song alignment beat-gap filler service."""

import sys

from features.song_alignment.services import beat_gap_filler as _beat_gap_filler

sys.modules[__name__] = _beat_gap_filler
