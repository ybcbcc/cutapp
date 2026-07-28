from __future__ import annotations

from api.mp4_flatten_move.api import routes as legacy_routes
from api.mp4_flatten_move.services.move_service import MP4FlattenMoveService as LegacyMP4FlattenMoveService
from features.mp4_flatten_move import FEATURE
from features.mp4_flatten_move.api import routes as feature_routes
from features.mp4_flatten_move.services.move_service import MP4FlattenMoveService as FeatureMP4FlattenMoveService


def test_mp4_flatten_feature_descriptor_documents_legacy_boundary() -> None:
    assert FEATURE.name == "mp4_flatten_move"
    assert FEATURE.legacy_package == "api.mp4_flatten_move"
    assert FEATURE.api_prefixes == ("/mp4-flatten-move",)


def test_mp4_flatten_legacy_service_reexports_feature_service() -> None:
    assert LegacyMP4FlattenMoveService is FeatureMP4FlattenMoveService
    service = LegacyMP4FlattenMoveService()

    task_id = service.create_task({"source_dir": " input ", "output_dir": " output "})
    task = service.get_task(task_id)

    assert task["source_dir"] == "input"
    assert task["output_dir"] == "output"
    assert task["status"] == "queued"


def test_mp4_flatten_legacy_routes_reexport_feature_router() -> None:
    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.service is feature_routes.service
    route_paths = {route.path for route in legacy_routes.router.routes}

    assert legacy_routes.router.prefix == "/mp4-flatten-move"
    assert {"/mp4-flatten-move/start", "/mp4-flatten-move/status", "/mp4-flatten-move/result"}.issubset(route_paths)
