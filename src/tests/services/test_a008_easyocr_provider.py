from __future__ import annotations

import builtins
import importlib
import sys
from types import ModuleType

from api.subtitle_detection.services import easyocr_provider
from core.model_cache import MODEL_CACHE_ENV


def test_subtitle_detector_import_keeps_easyocr_and_cv2_lazy(monkeypatch) -> None:
    for module_name in [
        "api.subtitle_detection.services.detector",
        "api.subtitle_detection.services.easyocr_provider",
    ]:
        sys.modules.pop(module_name, None)

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        root_name = name.split(".", 1)[0]
        if root_name in {"easyocr", "cv2"}:
            raise AssertionError(f"lazy import violated: {name}")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)

    detector_module = importlib.import_module("api.subtitle_detection.services.detector")
    detector = detector_module.SubtitleDetector(provider=object())

    assert detector.provider is not None


def test_easyocr_provider_loads_reader_once_with_gpu_parameter(tmp_path, monkeypatch) -> None:
    calls = []
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))

    class FakeReader:
        def __init__(self, languages, gpu=True, **kwargs):
            calls.append({"languages": languages, "gpu": gpu, "kwargs": kwargs})

    fake_easyocr = ModuleType("easyocr")
    fake_easyocr.Reader = FakeReader
    monkeypatch.setitem(sys.modules, "easyocr", fake_easyocr)

    provider = easyocr_provider.EasyOCRProvider(languages=("ch_sim", "en"), gpu=False, reader_kwargs={"verbose": False})

    first_reader = provider.get_reader()
    second_reader = provider.get_reader()

    assert first_reader is second_reader
    assert calls == [
        {
            "languages": ["ch_sim", "en"],
            "gpu": False,
            "kwargs": {
                "verbose": False,
                "model_storage_directory": str(tmp_path / "easyocr" / "model"),
                "user_network_directory": str(tmp_path / "easyocr" / "user_network"),
            },
        }
    ]


def test_subtitle_detector_init_does_not_load_reader() -> None:
    from api.subtitle_detection.services.detector import SubtitleDetector

    class FailingProvider:
        def get_reader(self):
            raise AssertionError("reader should not be loaded during detector init")

    detector = SubtitleDetector(provider=FailingProvider())

    assert detector.provider.__class__.__name__ == "FailingProvider"


def test_subtitle_detector_uses_provider_reader_during_detection(monkeypatch) -> None:
    from api.subtitle_detection.services.detector import SubtitleDetector

    class FakeFrame:
        shape = (100, 200, 3)

        def __getitem__(self, key):
            return ("roi", key)

    class FakeCapture:
        def __init__(self, path):
            self.path = path
            self.index = 0
            self.released = False

        def isOpened(self):
            return True

        def get(self, prop):
            return 10

        def set(self, prop, value):
            self.index = value

        def read(self):
            return True, FakeFrame()

        def release(self):
            self.released = True

    class FakeReader:
        def __init__(self):
            self.calls = []

        def readtext(self, roi, detail=0):
            self.calls.append({"roi": roi, "detail": detail})
            return ["字幕"]

    class FakeProvider:
        def __init__(self):
            self.reader = FakeReader()

        def get_reader(self):
            return self.reader

    fake_cv2 = ModuleType("cv2")
    fake_cv2.CAP_PROP_FRAME_COUNT = 7
    fake_cv2.CAP_PROP_POS_FRAMES = 1
    fake_cv2.VideoCapture = FakeCapture
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    provider = FakeProvider()

    detected = SubtitleDetector(provider=provider).detect_subtitle("video.mp4", sample_count=2)

    assert detected is True
    assert len(provider.reader.calls) == 2
    assert provider.reader.calls[0]["detail"] == 0
