"""AI video review feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="ai_video_review",
    legacy_package="api.ai_video_review",
    api_prefixes=("/ai-video-review",),
    description="Review videos with AI and remove low-scoring videos while preserving legacy entry points.",
)

__all__ = ["FEATURE"]
