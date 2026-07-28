"""Shared model-cache locations.

Model weights are runtime artifacts, so they live outside ``src`` by default.
All model providers resolve their cache lazily to keep environment overrides
effective in tests and deployment scripts.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from core.paths import REPOSITORY_ROOT, SRC_ROOT


MODEL_CACHE_ENV = "CUTAPP_MODEL_CACHE_DIR"
LEGACY_MODEL_CACHE_ENV = "CUTPILOT_MODEL_CACHE_DIR"


def model_cache_root(env: Mapping[str, str] | None = None) -> Path:
    """Return the configured model-cache root, rejecting paths below ``src``."""

    environment = os.environ if env is None else env
    configured = str(
        environment.get(MODEL_CACHE_ENV)
        or environment.get(LEGACY_MODEL_CACHE_ENV)
        or ""
    ).strip()
    path = (
        Path(configured).expanduser()
        if configured
        else REPOSITORY_ROOT / ".cache" / "models"
    )
    if not path.is_absolute():
        path = REPOSITORY_ROOT / path
    resolved = path.resolve()
    if resolved == SRC_ROOT or SRC_ROOT in resolved.parents:
        raise ValueError(f"Model cache must be outside the source tree: {resolved}")
    return resolved


def model_cache_dir(name: str, env: Mapping[str, str] | None = None) -> Path:
    """Return a named directory below the shared model-cache root."""

    normalized = str(name).strip().replace("\\", "/").strip("/")
    if not normalized or normalized in {".", ".."} or ".." in normalized.split("/"):
        raise ValueError(f"Invalid model cache name: {name!r}")
    return model_cache_root(env) / Path(normalized)


def huggingface_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    return model_cache_dir("huggingface/hub", env)


def whisper_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    return model_cache_dir("whisper", env)


def easyocr_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    return model_cache_dir("easyocr", env)


def demucs_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    return model_cache_dir("demucs", env)


__all__ = [
    "LEGACY_MODEL_CACHE_ENV",
    "MODEL_CACHE_ENV",
    "demucs_cache_dir",
    "easyocr_cache_dir",
    "huggingface_cache_dir",
    "model_cache_dir",
    "model_cache_root",
    "whisper_cache_dir",
]
