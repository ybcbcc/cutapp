from __future__ import annotations

import os
import mimetypes
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from api.vedio_analysis.services.doubao_summary import encode_image, image_data_url
from core.ai import ark_request, load_strict_ark_config, require_strict_ark_config


MAX_REVIEW_FRAMES = 12
MISSING_REVIEW_AI_CONFIG_ERROR = "未配置唯一的火山引擎 ark-code-latest Coding Plan 接口，无法调用 AI 复核"

ImageEncoder = Callable[[str], str]
ReviewRequest = Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class ArkReviewConfig:
    model_id: str
    api_key: str
    base_url: str
    protocol: str


def load_ark_review_config(env: Mapping[str, str] | None = None) -> ArkReviewConfig | None:
    config = load_strict_ark_config(os.environ if env is None else env)
    if config is None:
        return None
    return ArkReviewConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


def require_ark_review_config(env: Mapping[str, str] | None = None) -> ArkReviewConfig:
    config = require_strict_ark_config(os.environ if env is None else env)
    return ArkReviewConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


def select_review_image_paths(
    image_paths: Sequence[str],
    *,
    max_frames: int = MAX_REVIEW_FRAMES,
) -> list[str]:
    selected_paths = list(image_paths)
    if max_frames > 0 and len(selected_paths) > max_frames:
        step = len(selected_paths) / max_frames
        selected_paths = [selected_paths[int(i * step)] for i in range(max_frames)]
    return selected_paths


def build_review_request_body(
    image_paths: Sequence[str],
    *,
    model_id: str,
    prompt: str,
    max_frames: int = MAX_REVIEW_FRAMES,
    image_encoder: ImageEncoder | None = None,
) -> dict[str, Any]:
    encoder = image_encoder or encode_image
    content_list: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for image_path in select_review_image_paths(image_paths, max_frames=max_frames):
        if image_encoder is None:
            data_url = image_data_url(str(image_path))
        else:
            mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
            if not mime_type.startswith("image/"):
                mime_type = "image/jpeg"
            data_url = f"data:{mime_type};base64,{encoder(str(image_path))}"
        content_list.append(
            {
                "type": "image_url",
                "image_url": {"url": data_url},
            }
        )

    return {
        "model": model_id,
        "messages": [
            {
                "role": "user",
                "content": content_list,
            }
        ],
    }


def call_review_ai(
    image_paths: Sequence[str],
    *,
    model_id: str,
    api_key: str,
    prompt: str,
    base_url: str,
    protocol: str,
    max_frames: int = MAX_REVIEW_FRAMES,
    image_encoder: ImageEncoder | None = None,
    request: ReviewRequest | None = None,
) -> dict[str, Any]:
    body = build_review_request_body(
        image_paths,
        model_id=model_id,
        prompt=prompt,
        max_frames=max_frames,
        image_encoder=image_encoder,
    )
    send = request or ark_request
    return send(
        body,
        api_key=api_key,
        base_url=base_url,
        protocol=protocol,
    )


__all__ = [
    "ArkReviewConfig",
    "MAX_REVIEW_FRAMES",
    "MISSING_REVIEW_AI_CONFIG_ERROR",
    "build_review_request_body",
    "call_review_ai",
    "load_ark_review_config",
    "require_ark_review_config",
    "select_review_image_paths",
]
