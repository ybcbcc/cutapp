from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from core.model_cache import easyocr_cache_dir


DEFAULT_EASYOCR_LANGUAGES = ("ch_sim", "en")
DEFAULT_EASYOCR_GPU = True


@dataclass
class EasyOCRProvider:
    languages: Sequence[str] = field(default_factory=lambda: DEFAULT_EASYOCR_LANGUAGES)
    gpu: bool = DEFAULT_EASYOCR_GPU
    reader_kwargs: dict[str, Any] = field(default_factory=dict)
    _reader: Any = field(default=None, init=False, repr=False)

    def get_reader(self):
        if self._reader is None:
            import easyocr

            cache_dir = easyocr_cache_dir()
            model_dir = cache_dir / "model"
            user_network_dir = cache_dir / "user_network"
            model_dir.mkdir(parents=True, exist_ok=True)
            user_network_dir.mkdir(parents=True, exist_ok=True)
            kwargs = dict(self.reader_kwargs)
            kwargs.setdefault("model_storage_directory", str(model_dir))
            kwargs.setdefault("user_network_directory", str(user_network_dir))
            self._reader = easyocr.Reader(
                list(self.languages),
                gpu=self.gpu,
                **kwargs,
            )
        return self._reader


_DEFAULT_PROVIDER: EasyOCRProvider | None = None


def get_easyocr_provider() -> EasyOCRProvider:
    global _DEFAULT_PROVIDER
    if _DEFAULT_PROVIDER is None:
        _DEFAULT_PROVIDER = EasyOCRProvider()
    return _DEFAULT_PROVIDER


def reset_easyocr_provider(provider: EasyOCRProvider | None = None) -> None:
    global _DEFAULT_PROVIDER
    _DEFAULT_PROVIDER = provider


__all__ = [
    "DEFAULT_EASYOCR_GPU",
    "DEFAULT_EASYOCR_LANGUAGES",
    "EasyOCRProvider",
    "get_easyocr_provider",
    "reset_easyocr_provider",
]
