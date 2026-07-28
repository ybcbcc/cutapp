from __future__ import annotations

from .adapters import LegacyApiAdapter, get_legacy_adapter, iter_legacy_adapters, load_legacy_router

__all__ = [
    "LegacyApiAdapter",
    "get_legacy_adapter",
    "iter_legacy_adapters",
    "load_legacy_router",
]
