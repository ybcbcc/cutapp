from __future__ import annotations

import importlib
from pathlib import Path
import sys

import pytest


SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


RUNTIME_DEPENDENCIES = {
    "cv2",
    "dotenv",
    "easyocr",
    "fastapi",
    "ffmpeg",
    "imageio_ffmpeg",
    "librosa",
    "numpy",
    "pandas",
    "PIL",
    "pydantic",
    "pypinyin",
    "sklearn",
    "soundfile",
    "threadpoolctl",
    "torch",
    "torchaudio",
    "torchvision",
    "tqdm",
    "transformers",
    "transnetv2_pytorch",
    "yaml",
}


def import_app_or_skip():
    try:
        return importlib.import_module("app")
    except ModuleNotFoundError as exc:
        if exc.name in RUNTIME_DEPENDENCIES:
            pytest.skip(f"runtime dependency is not installed: {exc.name}")
        raise
