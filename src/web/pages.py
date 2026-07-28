from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.paths import TEMPLATES_ROOT


@dataclass(frozen=True)
class PageRoute:
    path: str
    template_name: str
    endpoint_name: str


PAGE_ROUTES: tuple[PageRoute, ...] = (
    PageRoute("/", "index.html", "index_page"),
    PageRoute("/video", "vedio_analysis.html", "video_page"),
    PageRoute("/video_analysis", "vedio_analysis.html", "video_analysis_page"),
    PageRoute("/embedding", "vedio_json_match.html", "embedding_page"),
    PageRoute("/video_json_match", "vedio_json_match.html", "video_json_match_page"),
    PageRoute("/song", "song_txt_match.html", "song_page"),
    PageRoute("/mobile", "mobile_app.html", "mobile_app_page"),
    PageRoute("/vedio_delete", "vedio_delete.html", "vedio_delete_page"),
    PageRoute("/video_delete", "vedio_delete.html", "video_delete_page"),
    PageRoute("/delete", "vedio_delete.html", "delete_page"),
    PageRoute("/segmentation", "vedio_segmentation.html", "segmentation_page"),
    PageRoute("/video_segmentation", "vedio_segmentation.html", "video_segmentation_page"),
    PageRoute("/bad_sample_detection", "bad_sample_detection.html", "bad_sample_detection_page"),
    PageRoute("/subtitle_detection", "subtitle_detection.html", "subtitle_detection_page"),
    PageRoute("/video_clustering", "video_clustering.html", "video_clustering_page"),
    PageRoute("/cluster_review", "cluster_review.html", "cluster_review_page"),
    PageRoute("/ai_video_review", "ai_video_review.html", "ai_video_review_page"),
    PageRoute("/mp4_flatten_move", "mp4_flatten_move.html", "mp4_flatten_move_page"),
)


def iter_page_routes() -> tuple[PageRoute, ...]:
    return PAGE_ROUTES


def get_page_route(path: str) -> PageRoute:
    for route in PAGE_ROUTES:
        if route.path == path:
            return route
    raise KeyError(path)


def template_path(route: PageRoute | str) -> Path:
    template_name = route.template_name if isinstance(route, PageRoute) else route
    return TEMPLATES_ROOT / template_name


def read_page_template(route: PageRoute | str) -> str:
    return template_path(route).read_text(encoding="utf-8")


__all__ = [
    "PAGE_ROUTES",
    "PageRoute",
    "get_page_route",
    "iter_page_routes",
    "read_page_template",
    "template_path",
]
