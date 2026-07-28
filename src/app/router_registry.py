from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any, Iterable, TypeAlias

from fastapi import FastAPI

from api.legacy.adapters import LegacyApiAdapter, iter_legacy_adapters, load_legacy_router


@dataclass(frozen=True)
class RouterSpec:
    name: str
    module: str
    attribute: str = "router"


AppRouterSpec: TypeAlias = RouterSpec | LegacyApiAdapter

ROUTER_SPECS: tuple[AppRouterSpec, ...] = (
    RouterSpec("pages", "api.pages"),
    RouterSpec("mobile_workflow", "features.mobile_workflow.api.routes"),
    *iter_legacy_adapters(),
)


def iter_router_specs() -> tuple[AppRouterSpec, ...]:
    return ROUTER_SPECS


def load_router(spec: AppRouterSpec) -> Any:
    if isinstance(spec, LegacyApiAdapter):
        return load_legacy_router(spec)
    module = import_module(spec.module)
    return getattr(module, spec.attribute)


def register_routers(app: FastAPI, specs: Iterable[AppRouterSpec] = ROUTER_SPECS) -> FastAPI:
    for spec in specs:
        app.include_router(load_router(spec))
    return app


__all__ = [
    "AppRouterSpec",
    "ROUTER_SPECS",
    "RouterSpec",
    "iter_router_specs",
    "load_router",
    "register_routers",
]