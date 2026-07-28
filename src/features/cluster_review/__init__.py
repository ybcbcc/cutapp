"""Cluster review feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="cluster_review",
    legacy_package="api.cluster_review",
    api_prefixes=("/cluster-review",),
    description="Review clustering results and move discarded clusters while preserving legacy routes.",
)

__all__ = ["FEATURE"]
