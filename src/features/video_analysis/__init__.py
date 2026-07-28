"""Video analysis feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="video_analysis",
    legacy_package="api.vedio_analysis",
    api_prefixes=("/api/video",),
    description="Analyze videos with vision models while preserving legacy /api/video routes.",
)

__all__ = ["FEATURE"]
