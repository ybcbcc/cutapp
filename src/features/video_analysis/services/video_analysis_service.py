from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional

from core.ai import load_strict_ark_config, require_strict_ark_config
from core.fs.jsonio import atomic_write_json

from .analyzer import analyze_video_vision


SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS = frozenset({".mp4", ".avi", ".mov"})
UNSUPPORTED_VIDEO_ERROR = "\u4ec5\u652f\u6301MP4/AVI/MOV"
MISSING_FILE_ERROR = "\u6587\u4ef6\u4e0d\u5b58\u5728"
MISSING_DIRECTORY_ERROR = "\u76ee\u5f55\u4e0d\u5b58\u5728"
MISSING_AI_CONFIG_ERROR = "使用视觉模型必须配置唯一的火山引擎 ark-code-latest Coding Plan 接口"

AnalyzeVideo = Callable[[str, str, str, str, str, float], dict]


@dataclass(frozen=True)
class ArkVisionConfig:
    model_id: str
    api_key: str
    base_url: str
    protocol: str


class VideoAnalysisServiceError(ValueError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def load_ark_vision_config(env: Mapping[str, str] | None = None) -> ArkVisionConfig | None:
    config = load_strict_ark_config(os.environ if env is None else env)
    if config is None:
        return None
    return ArkVisionConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


def normalize_vision_interval(interval: Optional[float]) -> float:
    try:
        value = float(interval) if interval else 0.0
    except Exception:
        value = 0.0
    return value if value and value != 1.0 else 0.5


def require_video_path(video_path: str | Path) -> Path:
    path = Path(video_path)
    if not path.exists() or not path.is_file():
        raise VideoAnalysisServiceError(404, MISSING_FILE_ERROR)
    if path.suffix.lower() not in SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS:
        raise VideoAnalysisServiceError(400, UNSUPPORTED_VIDEO_ERROR)
    return path


def require_ark_vision_config(env: Mapping[str, str] | None = None) -> ArkVisionConfig:
    try:
        config = require_strict_ark_config(os.environ if env is None else env)
    except (RuntimeError, ValueError) as exc:
        raise VideoAnalysisServiceError(400, str(exc) or MISSING_AI_CONFIG_ERROR) from exc
    return ArkVisionConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


def write_video_analysis_result(
    result: dict,
    *,
    output_stem: str,
    output_dir: str | Path | None = None,
) -> Path:
    target_dir = Path(output_dir) if output_dir else Path.cwd() / "outputs" / "video"
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / f"{output_stem}.json"
    atomic_write_json(output_path, result)
    return output_path


def analyze_video_file(
    video_path: str | Path,
    *,
    interval: Optional[float] = 1.0,
    config: ArkVisionConfig | None = None,
    output_dir: str | Path | None = None,
    output_stem: str | None = None,
    analyze: AnalyzeVideo | None = None,
) -> dict:
    path = require_video_path(video_path)
    vision_config = config or require_ark_vision_config()
    vision_interval = normalize_vision_interval(interval)
    analyze_func = analyze or analyze_video_vision
    result = analyze_func(
        str(path),
        vision_config.model_id,
        vision_config.api_key,
        vision_config.base_url,
        vision_config.protocol,
        vision_interval,
    )
    output_path = write_video_analysis_result(
        result,
        output_stem=output_stem or path.stem,
        output_dir=output_dir,
    )
    result["saved_path"] = str(output_path)
    return result


def analyze_video_batch(
    directory: str | Path,
    *,
    interval: Optional[float] = 1.0,
    output_dir: str | Path | None = None,
    analyze: AnalyzeVideo | None = None,
) -> list[dict]:
    base = Path(directory)
    if not base.exists() or not base.is_dir():
        raise VideoAnalysisServiceError(400, MISSING_DIRECTORY_ERROR)

    files = [path for path in base.iterdir() if path.suffix.lower() in SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS]
    results: list[dict] = []
    config = require_ark_vision_config()
    for video_path in files:
        item: dict = {"original": str(video_path)}
        analysis = analyze_video_file(
            video_path,
            interval=interval,
            config=config,
            output_dir=output_dir,
            analyze=analyze,
        )
        item["analysis_json"] = str(analysis.get("saved_path") or "")
        item["summary"] = analysis.get("summary", "")
        results.append(item)
    return results


__all__ = [
    "ArkVisionConfig",
    "MISSING_AI_CONFIG_ERROR",
    "MISSING_DIRECTORY_ERROR",
    "MISSING_FILE_ERROR",
    "SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS",
    "UNSUPPORTED_VIDEO_ERROR",
    "VideoAnalysisServiceError",
    "analyze_video_batch",
    "analyze_video_file",
    "load_ark_vision_config",
    "normalize_vision_interval",
    "require_ark_vision_config",
    "require_video_path",
    "write_video_analysis_result",
]
