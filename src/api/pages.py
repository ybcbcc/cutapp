from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from web.pages import PageRoute, iter_page_routes, read_page_template


router = APIRouter()


def _build_page_endpoint(route: PageRoute):
    def page_endpoint() -> HTMLResponse:
        return HTMLResponse(read_page_template(route))

    page_endpoint.__name__ = route.endpoint_name
    return page_endpoint


for page_route in iter_page_routes():
    endpoint = _build_page_endpoint(page_route)
    globals()[page_route.endpoint_name] = endpoint
    router.add_api_route(
        page_route.path,
        endpoint,
        methods=["GET"],
        response_class=HTMLResponse,
        name=page_route.endpoint_name,
    )


__all__ = ["router", *(route.endpoint_name for route in iter_page_routes())]
