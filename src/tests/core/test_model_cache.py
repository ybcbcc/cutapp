from __future__ import annotations

from pathlib import Path

import pytest

from core import model_cache


def test_default_model_cache_is_repository_cache(monkeypatch) -> None:
    monkeypatch.delenv(model_cache.MODEL_CACHE_ENV, raising=False)
    monkeypatch.delenv(model_cache.LEGACY_MODEL_CACHE_ENV, raising=False)

    assert model_cache.model_cache_root() == (
        model_cache.REPOSITORY_ROOT / ".cache" / "models"
    ).resolve()
    assert model_cache.huggingface_cache_dir() == (
        model_cache.model_cache_root() / "huggingface" / "hub"
    )


def test_model_cache_environment_override_is_resolved_from_repository(
    monkeypatch,
) -> None:
    monkeypatch.setenv(model_cache.MODEL_CACHE_ENV, ".runtime-models")

    assert model_cache.model_cache_root() == (
        model_cache.REPOSITORY_ROOT / ".runtime-models"
    ).resolve()
    assert model_cache.whisper_cache_dir().name == "whisper"
    assert model_cache.easyocr_cache_dir().name == "easyocr"
    assert model_cache.demucs_cache_dir().name == "demucs"


def test_legacy_environment_override_remains_supported(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv(model_cache.MODEL_CACHE_ENV, raising=False)
    monkeypatch.setenv(model_cache.LEGACY_MODEL_CACHE_ENV, str(tmp_path))

    assert model_cache.model_cache_root() == tmp_path.resolve()


def test_model_cache_rejects_source_tree(tmp_path: Path, monkeypatch) -> None:
    source_child = model_cache.SRC_ROOT / "generated-models"
    monkeypatch.setenv(model_cache.MODEL_CACHE_ENV, str(source_child))

    with pytest.raises(ValueError, match="outside the source tree"):
        model_cache.model_cache_root()

    with pytest.raises(ValueError, match="Invalid model cache name"):
        model_cache.model_cache_dir(
            "../escape",
            env={model_cache.MODEL_CACHE_ENV: str(tmp_path)},
        )
