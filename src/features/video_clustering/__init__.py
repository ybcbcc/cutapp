"""Video clustering feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="video_clustering",
    legacy_package="api.video_clustering",
    api_prefixes=("/video-clustering",),
    description="Cluster videos by bad-sample feature vectors while preserving CLI and Web entry points.",
)

__all__ = ["FEATURE"]
