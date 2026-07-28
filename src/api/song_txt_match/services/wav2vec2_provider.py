"""Compatibility alias for the migrated Wav2Vec2 provider."""

import sys

from features.song_alignment.services import wav2vec2_provider as _wav2vec2_provider

sys.modules[__name__] = _wav2vec2_provider
