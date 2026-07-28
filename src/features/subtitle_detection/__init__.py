"""Subtitle detection feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="subtitle_detection",
    legacy_package="api.subtitle_detection",
    api_prefixes=("/subtitle-detection",),
    description="Detect hardcoded subtitles and move matched videos while preserving legacy routes.",
)

__all__ = ["FEATURE"]
