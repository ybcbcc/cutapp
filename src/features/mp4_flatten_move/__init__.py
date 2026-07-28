"""MP4 flatten move feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="mp4_flatten_move",
    legacy_package="api.mp4_flatten_move",
    api_prefixes=("/mp4-flatten-move",),
    description="Flatten nested MP4 files into one output directory while preserving legacy routes.",
)

__all__ = ["FEATURE"]
