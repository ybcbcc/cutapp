from __future__ import annotations

import importlib
from pathlib import Path

from web.pages import get_page_route, iter_page_routes, read_page_template, template_path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_web_page_routes_centralize_path_template_mapping():
    assert [(route.path, route.template_name, route.endpoint_name) for route in iter_page_routes()] == [
        ("/", "index.html", "index_page"),
        ("/video", "vedio_analysis.html", "video_page"),
        ("/video_analysis", "vedio_analysis.html", "video_analysis_page"),
        ("/embedding", "vedio_json_match.html", "embedding_page"),
        ("/video_json_match", "vedio_json_match.html", "video_json_match_page"),
        ("/song", "song_txt_match.html", "song_page"),
        ("/mobile", "mobile_app.html", "mobile_app_page"),
        ("/vedio_delete", "vedio_delete.html", "vedio_delete_page"),
        ("/video_delete", "vedio_delete.html", "video_delete_page"),
        ("/delete", "vedio_delete.html", "delete_page"),
        ("/segmentation", "vedio_segmentation.html", "segmentation_page"),
        ("/video_segmentation", "vedio_segmentation.html", "video_segmentation_page"),
        ("/bad_sample_detection", "bad_sample_detection.html", "bad_sample_detection_page"),
        ("/subtitle_detection", "subtitle_detection.html", "subtitle_detection_page"),
        ("/video_clustering", "video_clustering.html", "video_clustering_page"),
        ("/cluster_review", "cluster_review.html", "cluster_review_page"),
        ("/ai_video_review", "ai_video_review.html", "ai_video_review_page"),
        ("/mp4_flatten_move", "mp4_flatten_move.html", "mp4_flatten_move_page"),
    ]


def test_web_page_routes_point_to_existing_templates():
    for route in iter_page_routes():
        assert template_path(route).is_file()
        assert read_page_template(route).strip()


def test_api_pages_registers_routes_from_web_page_config():
    pages_module = importlib.import_module("api.pages")

    registered_paths = [route.path for route in pages_module.router.routes]
    assert registered_paths == [route.path for route in iter_page_routes()]
    for route in iter_page_routes():
        assert hasattr(pages_module, route.endpoint_name)


def test_api_pages_keeps_template_mapping_out_of_router_adapter():
    pages_source = (PROJECT_ROOT / "src" / "api" / "pages.py").read_text(encoding="utf-8")

    assert "@router.get" not in pages_source
    assert "templates" not in pages_source
    assert "iter_page_routes" in pages_source


def test_get_page_route_and_endpoint_render_expected_template():
    pages_module = importlib.import_module("api.pages")
    route = get_page_route("/delete")

    assert route.template_name == "vedio_delete.html"
    response = pages_module.delete_page()
    assert response.body == read_page_template(route).encode("utf-8")
