from __future__ import annotations

import importlib

from features.ai_video_review import FEATURE


def test_ai_video_review_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "ai_video_review"
    assert FEATURE.legacy_package == "api.ai_video_review"
    assert FEATURE.api_prefixes == ("/ai-video-review",)


def test_ai_video_review_legacy_service_modules_alias_feature_modules(tmp_path, monkeypatch):
    legacy_review = importlib.import_module("api.ai_video_review.services.review_service")
    feature_review = importlib.import_module("features.ai_video_review.services.review_service")
    legacy_score = importlib.import_module("api.ai_video_review.services.score_removal_service")
    feature_score = importlib.import_module("features.ai_video_review.services.score_removal_service")
    legacy_client = importlib.import_module("api.ai_video_review.services.review_ai_client")
    feature_client = importlib.import_module("features.ai_video_review.services.review_ai_client")
    legacy_package = importlib.import_module("api.ai_video_review.services")

    assert legacy_review is feature_review
    assert legacy_score is feature_score
    assert legacy_client is feature_client
    assert legacy_package.review_service is feature_review
    assert legacy_package.score_removal_service is feature_score
    assert legacy_package.review_ai_client is feature_client

    default_output_dir = tmp_path / "ai_review_output"
    monkeypatch.setattr(legacy_review, "DEFAULT_OUTPUT_DIR", default_output_dir)
    review_service = feature_review.AIVideoReviewService()
    task_id = review_service.create_task({"source_dir": "source"})
    assert review_service.get_task(task_id)["output_root_dir"] == str(default_output_dir)

    output_json_dir = tmp_path / "outputs" / "video"
    monkeypatch.setattr(legacy_score, "OUTPUTS_VIDEO_DIR", output_json_dir)
    score_service = feature_score.AIVideoScoreRemovalService(tmp_path / "data")
    assert score_service._derive_output_json_candidates("scene_1234567890abcdef.mp4") == [
        output_json_dir / "scene.json",
    ]


def test_ai_video_review_cli_and_web_share_feature_service_classes():
    feature_review = importlib.import_module("features.ai_video_review.services.review_service")
    feature_score = importlib.import_module("features.ai_video_review.services.score_removal_service")
    legacy_routes = importlib.import_module("api.ai_video_review.api.routes")
    feature_routes = importlib.import_module("features.ai_video_review.api.routes")
    cli_module = importlib.import_module("ai_video_review_cli")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.service is feature_routes.service
    assert legacy_routes.score_removal_service is feature_routes.score_removal_service
    assert legacy_routes.service.__class__ is feature_review.AIVideoReviewService
    assert legacy_routes.score_removal_service.__class__ is feature_score.AIVideoScoreRemovalService
    assert cli_module.AIVideoReviewService is feature_review.AIVideoReviewService
    assert legacy_routes.router.prefix == "/ai-video-review"

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/ai-video-review/start",
        "/ai-video-review/status",
        "/ai-video-review/result",
        "/ai-video-review/score-removal/start",
        "/ai-video-review/score-removal/preview",
        "/ai-video-review/score-removal/status",
        "/ai-video-review/score-removal/result",
    } <= route_paths
