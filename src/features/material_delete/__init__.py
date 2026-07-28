"""Material delete feature module."""

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="material_delete",
    legacy_package="api.vedio_delete",
    api_prefixes=(
        "/api/delete",
        "/api/video",
        "/api/set-dir",
        "/api/list",
        "/api/item",
        "/api/set-candidates",
        "/api/review-list",
        "/api/review-item",
        "/api/review-action",
        "/api/load-progress",
        "/api/save-progress",
    ),
    description="Review, preview, and delete source materials while preserving legacy delete routes.",
)

__all__ = ["FEATURE"]
