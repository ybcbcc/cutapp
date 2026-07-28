from __future__ import annotations

import builtins
import importlib
import sys
from types import ModuleType, SimpleNamespace

from api.song_txt_match.services import wav2vec2_provider
from core.model_cache import MODEL_CACHE_ENV, huggingface_cache_dir


def test_song_aligner_import_keeps_wav2vec2_runtime_lazy(monkeypatch) -> None:
    for module_name in [
        "api.song_txt_match.services.aligner",
        "api.song_txt_match.services.wav2vec2_provider",
    ]:
        sys.modules.pop(module_name, None)

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        root_name = name.split(".", 1)[0]
        if root_name in {"torch", "torchaudio", "transformers", "soundfile"}:
            raise AssertionError(f"lazy import violated: {name}")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)

    aligner = importlib.import_module("api.song_txt_match.services.aligner")

    assert aligner.model_dir() == str(huggingface_cache_dir())


def test_align_without_audio_does_not_load_provider(monkeypatch) -> None:
    from api.song_txt_match.services import aligner

    def fail_provider():
        raise AssertionError("empty-audio fallback should not load Wav2Vec2")

    monkeypatch.setattr(aligner, "get_wav2vec2_provider", fail_provider)

    assert aligner.align(b"", "第一句\n第二句") == [
        (1, "第一句", 0.0, 2.0),
        (2, "第二句", 2.0, 4.0),
    ]


def test_wav2vec2_provider_loads_and_caches_model(tmp_path, monkeypatch) -> None:
    calls = []

    fake_torch = ModuleType("torch")
    fake_torch.cuda = SimpleNamespace(is_available=lambda: False)
    fake_torch.device = lambda name: f"device:{name}"

    class FakeProcessor:
        @classmethod
        def from_pretrained(cls, name, cache_dir):
            calls.append(("processor", name, cache_dir))
            return cls()

    class FakeModel:
        config = SimpleNamespace(pad_token_id=0)

        @classmethod
        def from_pretrained(cls, name, cache_dir):
            calls.append(("model", name, cache_dir))
            return cls()

        def to(self, device):
            calls.append(("to", device))
            return self

    fake_transformers = ModuleType("transformers")
    fake_transformers.Wav2Vec2Processor = FakeProcessor
    fake_transformers.Wav2Vec2ForCTC = FakeModel

    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    provider = wav2vec2_provider.Wav2Vec2Provider(model_cache_dir=tmp_path)

    first_runtime = provider.load_model()
    second_runtime = provider.load_model()

    assert first_runtime is second_runtime
    assert first_runtime.device == "device:cpu"
    assert calls == [
        ("processor", wav2vec2_provider.DEFAULT_WAV2VEC2_MODEL_NAME, str(tmp_path)),
        ("model", wav2vec2_provider.DEFAULT_WAV2VEC2_MODEL_NAME, str(tmp_path)),
        ("to", "device:cpu"),
    ]


def test_model_dir_uses_shared_model_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))

    assert wav2vec2_provider.default_wav2vec2_model_dir() == (
        tmp_path / "huggingface" / "hub"
    )

def test_wav2vec2_provider_can_reuse_configured_local_model(tmp_path, monkeypatch) -> None:
    model_path = tmp_path / "cached-model"
    model_path.mkdir()
    monkeypatch.setenv(wav2vec2_provider.WAV2VEC2_MODEL_PATH_ENV, str(model_path))

    provider = wav2vec2_provider.Wav2Vec2Provider(model_cache_dir=tmp_path / "downloads")

    assert provider.model_name == str(model_path)
    assert provider.model_dir() == str(model_path.resolve())

    calls = []
    fake_torch = ModuleType("torch")
    fake_torch.cuda = SimpleNamespace(is_available=lambda: False)
    fake_torch.device = lambda name: f"device:{name}"

    class FakeProcessor:
        @classmethod
        def from_pretrained(cls, name, cache_dir):
            calls.append(("processor", name, cache_dir))
            return cls()

    class FakeModel:
        @classmethod
        def from_pretrained(cls, name, cache_dir):
            calls.append(("model", name, cache_dir))
            return cls()

        def to(self, device):
            calls.append(("to", device))
            return self

    fake_transformers = ModuleType("transformers")
    fake_transformers.Wav2Vec2Processor = FakeProcessor
    fake_transformers.Wav2Vec2ForCTC = FakeModel
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    provider.load_model()

    assert calls == [
        ("processor", str(model_path), str(tmp_path / "downloads")),
        ("model", str(model_path), str(tmp_path / "downloads")),
        ("to", "device:cpu"),
    ]
