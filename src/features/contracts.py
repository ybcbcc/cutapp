from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FeatureDescriptor:
    """Metadata for a feature module during the compatibility migration."""

    name: str
    legacy_package: str | None = None
    api_prefixes: tuple[str, ...] = field(default_factory=tuple)
    description: str = ""


__all__ = ["FeatureDescriptor"]
