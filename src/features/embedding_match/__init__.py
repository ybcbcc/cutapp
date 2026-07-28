"""Embedding match feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="embedding_match",
    legacy_package="api.vedio_json_match",
    api_prefixes=("/api/embedding",),
    description="Match lyrics to video clips and compose selections while preserving legacy embedding routes.",
)

__all__ = ["FEATURE"]
