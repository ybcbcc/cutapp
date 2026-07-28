from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

import features
from features import FeatureDescriptor
from features.contracts import FeatureDescriptor as ContractFeatureDescriptor


def test_features_package_imports_descriptor_without_side_effects() -> None:
    assert features.FeatureDescriptor is ContractFeatureDescriptor
    descriptor = FeatureDescriptor(
        name="mp4_flatten_move",
        legacy_package="api.mp4_flatten_move",
        api_prefixes=("/mp4-flatten-move",),
        description="Flatten MP4 files while keeping legacy routes.",
    )

    assert descriptor.name == "mp4_flatten_move"
    assert descriptor.legacy_package == "api.mp4_flatten_move"
    assert descriptor.api_prefixes == ("/mp4-flatten-move",)


def test_feature_descriptor_is_immutable() -> None:
    descriptor = FeatureDescriptor(name="cluster_review")

    with pytest.raises(FrozenInstanceError):
        descriptor.name = "mutated"
