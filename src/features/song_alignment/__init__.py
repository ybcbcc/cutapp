"""Song alignment feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="song_alignment",
    legacy_package="api.song_txt_match",
    api_prefixes=("/api/song",),
    description="Fetch song/LRC inputs, align lyrics, and fill instrumental gaps with beat-card segments.",
)

__all__ = ["FEATURE"]
