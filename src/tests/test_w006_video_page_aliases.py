from __future__ import annotations

import importlib

from web.pages import get_page_route, read_page_template


VIDEO_PAGE_ALIASES = (
    ("/video_analysis", "/video", "vedio_analysis.html", "video_analysis_page"),
    ("/video_json_match", "/embedding", "vedio_json_match.html", "video_json_match_page"),
    ("/video_delete", "/vedio_delete", "vedio_delete.html", "video_delete_page"),
    (
        "/video_segmentation",
        "/segmentation",
        "vedio_segmentation.html",
        "video_segmentation_page",
    ),
)


def test_video_spelling_page_aliases_render_existing_templates():
    for alias_path, legacy_path, template_name, endpoint_name in VIDEO_PAGE_ALIASES:
        alias_route = get_page_route(alias_path)
        legacy_route = get_page_route(legacy_path)

        assert alias_route.template_name == template_name
        assert alias_route.endpoint_name == endpoint_name
        assert read_page_template(alias_route) == read_page_template(legacy_route)


def test_api_pages_registers_video_spelling_alias_endpoints():
    pages_module = importlib.import_module("api.pages")
    registered_paths = {route.path for route in pages_module.router.routes}

    for alias_path, _legacy_path, _template_name, endpoint_name in VIDEO_PAGE_ALIASES:
        alias_route = get_page_route(alias_path)
        endpoint = getattr(pages_module, endpoint_name)

        assert alias_path in registered_paths
        assert endpoint().body == read_page_template(alias_route).encode("utf-8")
