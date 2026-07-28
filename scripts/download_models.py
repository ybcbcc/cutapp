"""Optionally pre-download CutAPP model weights into one shared cache."""

from __future__ import annotations

import argparse
import gc
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPOSITORY_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from core.model_cache import (  # noqa: E402
    MODEL_CACHE_ENV,
    demucs_cache_dir,
    huggingface_cache_dir,
    model_cache_root,
    whisper_cache_dir,
)


BERT_MODEL_NAME = "hfl/chinese-bert-wwm"
CLIP_MODEL_NAME = "openai/clip-vit-base-patch32"
CORE_MODELS = ("bert", "wav2vec2", "whisper")
ALL_MODELS = (*CORE_MODELS, "clip", "easyocr", "demucs")


def _release_model(model: object) -> None:
    del model
    gc.collect()


def download_bert() -> None:
    from transformers import AutoModel, AutoTokenizer

    cache_dir = huggingface_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    AutoTokenizer.from_pretrained(BERT_MODEL_NAME, cache_dir=str(cache_dir))
    model = AutoModel.from_pretrained(BERT_MODEL_NAME, cache_dir=str(cache_dir))
    _release_model(model)


def download_wav2vec2() -> None:
    from features.song_alignment.services.wav2vec2_provider import (
        DEFAULT_WAV2VEC2_MODEL_NAME,
    )
    from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor

    cache_dir = huggingface_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    Wav2Vec2Processor.from_pretrained(
        DEFAULT_WAV2VEC2_MODEL_NAME,
        cache_dir=str(cache_dir),
    )
    model = Wav2Vec2ForCTC.from_pretrained(
        DEFAULT_WAV2VEC2_MODEL_NAME,
        cache_dir=str(cache_dir),
    )
    _release_model(model)


def download_whisper() -> None:
    import whisper

    from features.song_alignment.services.hybrid_aligner import DEFAULT_WHISPER_MODEL

    cache_dir = whisper_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    model = whisper.load_model(DEFAULT_WHISPER_MODEL, download_root=str(cache_dir))
    _release_model(model)


def download_clip() -> None:
    from transformers import CLIPModel, CLIPProcessor

    cache_dir = huggingface_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    CLIPProcessor.from_pretrained(CLIP_MODEL_NAME, cache_dir=str(cache_dir))
    model = CLIPModel.from_pretrained(CLIP_MODEL_NAME, cache_dir=str(cache_dir))
    _release_model(model)


def download_easyocr() -> None:
    from features.subtitle_detection.services.easyocr_provider import EasyOCRProvider

    reader = EasyOCRProvider(gpu=False).get_reader()
    _release_model(reader)


def download_demucs() -> None:
    from demucs.pretrained import get_model
    from features.song_alignment.services.vocal_separator import DEFAULT_DEMUCS_MODEL

    cache_dir = demucs_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["TORCH_HOME"] = str(cache_dir)
    model = get_model(DEFAULT_DEMUCS_MODEL)
    _release_model(model)


MODEL_DOWNLOADERS: dict[str, Callable[[], None]] = {
    "bert": download_bert,
    "wav2vec2": download_wav2vec2,
    "whisper": download_whisper,
    "clip": download_clip,
    "easyocr": download_easyocr,
    "demucs": download_demucs,
}


def selected_models(profile: str) -> tuple[str, ...]:
    normalized = str(profile).strip().casefold()
    if normalized == "core":
        return CORE_MODELS
    if normalized in {"all", "full"}:
        return ALL_MODELS
    raise ValueError(f"Unknown model profile: {profile}")


def download_profile(profile: str) -> None:
    for name in selected_models(profile):
        print(f"[models] downloading {name}...")
        MODEL_DOWNLOADERS[name]()
        print(f"[models] ready: {name}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download optional model weights outside the source tree.",
    )
    parser.add_argument(
        "--profile",
        choices=("core", "all", "full"),
        default="core",
        help="core downloads primary workflow models; all/full downloads every model.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="Override the default repository .cache/models directory.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    previous_cache = os.environ.get(MODEL_CACHE_ENV)
    if args.cache_dir is not None:
        os.environ[MODEL_CACHE_ENV] = str(args.cache_dir.expanduser().resolve())
    try:
        cache_root = model_cache_root()
        cache_root.mkdir(parents=True, exist_ok=True)
        print(f"[models] cache: {cache_root}")
        download_profile(args.profile)
    except Exception as exc:
        print(f"[models] failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if args.cache_dir is not None:
            if previous_cache is None:
                os.environ.pop(MODEL_CACHE_ENV, None)
            else:
                os.environ[MODEL_CACHE_ENV] = previous_cache
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
