from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.model_cache import huggingface_cache_dir


DEFAULT_WAV2VEC2_MODEL_NAME = "jonatasgrosman/wav2vec2-large-xlsr-53-chinese-zh-cn"
DEFAULT_WAV2VEC2_MODEL_DIR_NAME = "wav2vec2-large-xlsr-53-chinese-zh-cn"
WAV2VEC2_MODEL_PATH_ENV = "WAV2VEC2_MODEL_PATH"


@dataclass(frozen=True)
class Wav2Vec2Runtime:
    processor: Any
    model: Any
    device: Any


def default_wav2vec2_model_dir() -> Path:
    return huggingface_cache_dir()


class Wav2Vec2Provider:
    def __init__(
        self,
        *,
        model_name: str | None = None,
        model_cache_dir: str | Path | None = None,
    ) -> None:
        configured_model = str(os.environ.get(WAV2VEC2_MODEL_PATH_ENV) or "").strip()
        self.model_name = str(model_name or configured_model or DEFAULT_WAV2VEC2_MODEL_NAME)
        self.model_cache_dir = Path(model_cache_dir) if model_cache_dir else default_wav2vec2_model_dir()
        self._runtime: Wav2Vec2Runtime | None = None
        self._torch = None
        self._torchaudio_functional = None

    def model_dir(self) -> str:
        configured_path = Path(self.model_name).expanduser()
        if configured_path.is_dir():
            return str(configured_path.resolve())
        return str(self.model_cache_dir)

    def torch(self):
        if self._torch is None:
            import torch

            self._torch = torch
        return self._torch

    def torchaudio_functional(self):
        if self._torchaudio_functional is None:
            import torchaudio.functional as functional

            self._torchaudio_functional = functional
        return self._torchaudio_functional

    def device(self):
        torch = self.torch()
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")

    def load_model(self) -> Wav2Vec2Runtime:
        if self._runtime is not None:
            return self._runtime

        from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor

        cache = self.model_cache_dir
        cache.mkdir(parents=True, exist_ok=True)
        device = self.device()
        processor = Wav2Vec2Processor.from_pretrained(self.model_name, cache_dir=str(cache))
        model = Wav2Vec2ForCTC.from_pretrained(self.model_name, cache_dir=str(cache)).to(device)
        self._runtime = Wav2Vec2Runtime(processor=processor, model=model, device=device)
        return self._runtime

    def prepare_waveform(self, wav_bytes: bytes):
        import soundfile as sf
        import torchaudio

        torch = self.torch()
        with io.BytesIO(wav_bytes) as bio:
            audio, sample_rate = sf.read(bio)
        waveform = torch.from_numpy(audio).float()
        if waveform.ndim == 1:
            waveform = waveform.unsqueeze(0)
        else:
            waveform = waveform.t()
        if sample_rate != 16000:
            waveform = torchaudio.transforms.Resample(sample_rate, 16000)(waveform)
            sample_rate = 16000
        if waveform.shape[0] > 1:
            waveform = waveform.mean(dim=0, keepdim=True)
        return waveform.squeeze(), sample_rate


_DEFAULT_PROVIDER: Wav2Vec2Provider | None = None


def get_wav2vec2_provider() -> Wav2Vec2Provider:
    global _DEFAULT_PROVIDER
    if _DEFAULT_PROVIDER is None:
        _DEFAULT_PROVIDER = Wav2Vec2Provider()
    return _DEFAULT_PROVIDER


def reset_wav2vec2_provider(provider: Wav2Vec2Provider | None = None) -> None:
    global _DEFAULT_PROVIDER
    _DEFAULT_PROVIDER = provider


__all__ = [
    "DEFAULT_WAV2VEC2_MODEL_DIR_NAME",
    "DEFAULT_WAV2VEC2_MODEL_NAME",
    "Wav2Vec2Provider",
    "Wav2Vec2Runtime",
    "WAV2VEC2_MODEL_PATH_ENV",
    "default_wav2vec2_model_dir",
    "get_wav2vec2_provider",
    "reset_wav2vec2_provider",
]
