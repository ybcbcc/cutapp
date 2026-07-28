"""Video segmentation feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="video_segmentation",
    legacy_package="api.vedio_segmentation",
    api_prefixes=("/vedio_segmentation",),
    description="Split videos into scene segments while preserving legacy segmentation routes.",
)

__all__ = ["FEATURE"]
