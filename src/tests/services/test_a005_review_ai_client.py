from __future__ import annotations

import pytest

from api.ai_video_review.services import review_ai_client
from api.ai_video_review.services import review_service as review_module
from api.ai_video_review.services.review_service import AIVideoReviewService
from core.ai import (
    ARK_CODING_BASE_URL,
    ARK_MODEL_ID,
    ARK_PROTOCOL_CHAT_COMPLETIONS,
    ARK_PROTOCOL_RESPONSES,
    chat_body_to_responses,
)


def _strict_env() -> dict[str, str]:
    return {
        "ARK_MODEL_ID": ARK_MODEL_ID,
        "ARK_API_KEY": "test-secret",
        "ARK_BASE_URL": ARK_CODING_BASE_URL,
        "ARK_PROTOCOL": ARK_PROTOCOL_RESPONSES,
    }


def _strict_config() -> review_ai_client.ArkReviewConfig:
    return review_ai_client.ArkReviewConfig(
        model_id=ARK_MODEL_ID,
        api_key="test-secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
    )


def test_review_ai_config_loader_accepts_only_all_four_strict_values() -> None:
    assert review_ai_client.load_ark_review_config({}) is None
    assert review_ai_client.load_ark_review_config(
        {"ARK_MODEL_ID": ARK_MODEL_ID, "ARK_API_KEY": "test-secret"}
    ) is None
    assert review_ai_client.load_ark_review_config(_strict_env()) == _strict_config()

    with pytest.raises(ValueError, match="ARK_MODEL_ID.*ARK_API_KEY.*ARK_BASE_URL.*ARK_PROTOCOL"):
        review_ai_client.require_ark_review_config({})


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("ARK_MODEL_ID", "doubao-lite", "ARK_MODEL_ID"),
        ("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3", "ARK_BASE_URL"),
        ("ARK_PROTOCOL", ARK_PROTOCOL_CHAT_COMPLETIONS, "ARK_PROTOCOL"),
    ],
)
def test_review_ai_config_rejects_low_end_or_legacy_ark_values(
    key: str,
    value: str,
    message: str,
) -> None:
    env = _strict_env()
    env[key] = value

    with pytest.raises(ValueError, match=message):
        review_ai_client.load_ark_review_config(env)


def test_select_review_image_paths_keeps_sampling_rule() -> None:
    paths = [f"frame-{index}.jpg" for index in range(24)]

    selected = review_ai_client.select_review_image_paths(paths)

    assert selected == [f"frame-{index}.jpg" for index in range(0, 24, 2)]


def test_build_review_request_body_keeps_model_and_multimodal_chat_shape() -> None:
    body = review_ai_client.build_review_request_body(
        ["a.jpg", "b.jpg"],
        model_id=ARK_MODEL_ID,
        prompt="prompt",
        image_encoder=lambda path: f"encoded-{path}",
    )

    assert body == {
        "model": ARK_MODEL_ID,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "prompt"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64,encoded-a.jpg"},
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64,encoded-b.jpg"},
                    },
                ],
            }
        ],
    }


def test_call_review_ai_injects_ark_request_and_builds_exact_responses_input() -> None:
    captured = {}

    def fake_ark_request(body, *, api_key, base_url, protocol):
        captured.update(
            {
                "body": chat_body_to_responses(body),
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
            }
        )
        return {"id": "resp-review", "output": []}

    result = review_ai_client.call_review_ai(
        ["frame.jpg"],
        model_id=ARK_MODEL_ID,
        api_key="test-secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
        prompt="prompt",
        image_encoder=lambda _: "encoded",
        request=fake_ark_request,
    )

    assert result == {"id": "resp-review", "output": []}
    assert captured == {
        "body": {
            "model": ARK_MODEL_ID,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "prompt"},
                        {
                            "type": "input_image",
                            "image_url": "data:image/jpeg;base64,encoded",
                        },
                    ],
                }
            ],
        },
        "api_key": "test-secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
    }


def test_review_service_delegates_all_strict_fields_with_existing_prompt(monkeypatch) -> None:
    captured = {}

    def fake_call_review_ai(
        image_paths,
        *,
        model_id,
        api_key,
        base_url,
        protocol,
        prompt,
    ):
        captured.update(
            {
                "image_paths": image_paths,
                "model_id": model_id,
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
                "prompt": prompt,
            }
        )
        return {"ok": True}

    monkeypatch.setattr(review_module, "call_review_ai", fake_call_review_ai)

    result = AIVideoReviewService()._call_review_ai(
        ["frame.jpg"],
        ARK_MODEL_ID,
        "test-secret",
        ARK_CODING_BASE_URL,
        ARK_PROTOCOL_RESPONSES,
    )

    assert result == {"ok": True}
    assert captured == {
        "image_paths": ["frame.jpg"],
        "model_id": ARK_MODEL_ID,
        "api_key": "test-secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
        "prompt": review_module.REVIEW_PROMPT,
    }
