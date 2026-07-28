from __future__ import annotations

import importlib

from core.model_cache import MODEL_CACHE_ENV
from features.song_alignment import FEATURE


def test_song_alignment_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "song_alignment"
    assert FEATURE.legacy_package == "api.song_txt_match"
    assert FEATURE.api_prefixes == ("/api/song",)


def test_song_alignment_legacy_service_modules_alias_feature_modules():
    for module_name in ["aligner", "wav2vec2_provider"]:
        legacy_module = importlib.import_module(f"api.song_txt_match.services.{module_name}")
        feature_module = importlib.import_module(f"features.song_alignment.services.{module_name}")

        assert legacy_module is feature_module


def test_song_alignment_legacy_routes_alias_feature_router():
    legacy_routes = importlib.import_module("api.song_txt_match.api.routes")
    feature_routes = importlib.import_module("features.song_alignment.api.routes")

    assert legacy_routes is feature_routes
    assert legacy_routes.router is feature_routes.router

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/api/song/align",
        "/api/song/model",
        "/api/song/align_inputs",
        "/api/song/file",
    } <= route_paths


def test_song_alignment_default_model_dir_uses_shared_cache(tmp_path, monkeypatch):
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))
    provider = importlib.import_module("features.song_alignment.services.wav2vec2_provider")

    assert provider.default_wav2vec2_model_dir() == tmp_path / "huggingface" / "hub"


def test_song_alignment_legacy_monkeypatch_hits_feature_aligner(monkeypatch):
    legacy_aligner = importlib.import_module("api.song_txt_match.services.aligner")
    feature_aligner = importlib.import_module("features.song_alignment.services.aligner")

    assert legacy_aligner is feature_aligner

    def fail_provider():
        raise AssertionError("empty-audio fallback should not load Wav2Vec2")

    monkeypatch.setattr(legacy_aligner, "get_wav2vec2_provider", fail_provider)

    assert feature_aligner.align(b"", "first line\nsecond line") == [
        (1, "first line", 0.0, 2.0),
        (2, "second line", 2.0, 4.0),
    ]
