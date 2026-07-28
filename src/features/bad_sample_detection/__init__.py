"""Bad sample detection feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="bad_sample_detection",
    legacy_package="api.bad_sample_detection",
    api_prefixes=("/bad-sample-detection",),
    description="Manage active learning for bad sample detection while preserving legacy routes.",
)

__all__ = ["FEATURE"]
