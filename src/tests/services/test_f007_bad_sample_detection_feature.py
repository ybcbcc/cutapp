from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace

from core.model_cache import MODEL_CACHE_ENV
from features.bad_sample_detection import FEATURE


def test_bad_sample_detection_feature_descriptor_documents_legacy_surface():
    assert FEATURE.name == "bad_sample_detection"
    assert FEATURE.legacy_package == "api.bad_sample_detection"
    assert FEATURE.api_prefixes == ("/bad-sample-detection",)


def test_bad_sample_detection_routes_use_lazy_feature_provider():
    for module_name in [
        "api.bad_sample_detection.api.routes",
        "features.bad_sample_detection.api.routes",
        "features.bad_sample_detection.services.active_learner",
        "features.bad_sample_detection.services.learner_provider",
    ]:
        sys.modules.pop(module_name, None)

    legacy_routes = importlib.import_module("api.bad_sample_detection.api.routes")
    feature_routes = importlib.import_module("features.bad_sample_detection.api.routes")
    provider_module = importlib.import_module("features.bad_sample_detection.services.learner_provider")

    assert legacy_routes.router is feature_routes.router
    assert legacy_routes.get_learner is feature_routes.get_learner
    assert feature_routes.get_learner is provider_module.get_learner
    assert feature_routes.DATA_DIR == provider_module.DATA_DIR
    assert "features.bad_sample_detection.services.active_learner" not in sys.modules

    route_paths = {route.path for route in legacy_routes.router.routes}
    assert {
        "/bad-sample-detection/status",
        "/bad-sample-detection/scan",
        "/bad-sample-detection/candidates",
        "/bad-sample-detection/label",
        "/bad-sample-detection/preview/{clip_id}",
    } <= route_paths


def test_bad_sample_detection_legacy_service_modules_alias_feature_modules():
    legacy_dataset = importlib.import_module("api.bad_sample_detection.services.dataset_manager")
    feature_dataset = importlib.import_module("features.bad_sample_detection.services.dataset_manager")
    legacy_provider = importlib.import_module("api.bad_sample_detection.services.learner_provider")
    feature_provider = importlib.import_module("features.bad_sample_detection.services.learner_provider")
    legacy_package = importlib.import_module("api.bad_sample_detection.services")

    assert legacy_dataset is feature_dataset
    assert legacy_provider is feature_provider
    assert legacy_package.dataset_manager is feature_dataset
    assert legacy_package.learner_provider is feature_provider


def test_bad_sample_detection_provider_lazily_initializes_learner_once(tmp_path, monkeypatch):
    provider_module = importlib.import_module("features.bad_sample_detection.services.learner_provider")
    fake_active_module = ModuleType("features.bad_sample_detection.services.active_learner")
    calls = []

    class FakeActiveLearner:
        def __init__(self, data_dir, model_path):
            calls.append({"data_dir": data_dir, "model_path": model_path})

    fake_active_module.ActiveLearner = FakeActiveLearner
    monkeypatch.setitem(sys.modules, "features.bad_sample_detection.services.active_learner", fake_active_module)

    data_dir = tmp_path / "data"
    model_path = data_dir / "classifier.pth"
    provider = provider_module.ActiveLearnerProvider(data_dir=str(data_dir), model_path=str(model_path))

    first = provider.get_learner()
    second = provider.get_learner()

    assert first is second
    assert data_dir.exists()
    assert calls == [{"data_dir": str(data_dir), "model_path": str(model_path)}]


def test_clip_provider_uses_shared_huggingface_cache(tmp_path, monkeypatch):
    module_name = "features.bad_sample_detection.services.feature_extractor"
    sys.modules.pop(module_name, None)
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))
    calls = []

    fake_torch = ModuleType("torch")
    fake_torch.cuda = SimpleNamespace(is_available=lambda: False)
    fake_cv2 = ModuleType("cv2")
    fake_numpy = ModuleType("numpy")
    fake_pil = ModuleType("PIL")
    fake_pil.Image = object()

    class FakeModel:
        @classmethod
        def from_pretrained(cls, name, **kwargs):
            calls.append(("model", name, kwargs))
            return cls()

        def to(self, device):
            calls.append(("to", device))
            return self

        def eval(self):
            calls.append(("eval",))

    class FakeProcessor:
        @classmethod
        def from_pretrained(cls, name, **kwargs):
            calls.append(("processor", name, kwargs))
            return cls()

    fake_transformers = ModuleType("transformers")
    fake_transformers.CLIPModel = FakeModel
    fake_transformers.CLIPProcessor = FakeProcessor
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    monkeypatch.setitem(sys.modules, "numpy", fake_numpy)
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    try:
        module = importlib.import_module(module_name)
        module.FeatureExtractor(device="cpu")
    finally:
        sys.modules.pop(module_name, None)

    expected_cache = str(tmp_path / "huggingface" / "hub")
    assert calls == [
        (
            "model",
            "openai/clip-vit-base-patch32",
            {"cache_dir": expected_cache},
        ),
        ("to", "cpu"),
        (
            "processor",
            "openai/clip-vit-base-patch32",
            {"cache_dir": expected_cache},
        ),
        ("eval",),
    ]


def test_bad_sample_detection_vedio_delete_keeps_legacy_get_learner_import():
    delete_routes = importlib.import_module("api.vedio_delete.api.routes")

    assert delete_routes.get_learner.__module__ == "features.bad_sample_detection.services.learner_provider"
