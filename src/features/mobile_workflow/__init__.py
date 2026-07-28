"""Mobile-friendly orchestration for the full song-to-video workflow."""

from dataclasses import dataclass


@dataclass(frozen=True)
class FeatureDescriptor:
    name: str = "mobile_workflow"
    api_prefix: str = "/api/mobile"


FEATURE = FeatureDescriptor()

__all__ = ["FEATURE", "FeatureDescriptor"]
