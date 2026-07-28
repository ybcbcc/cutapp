from __future__ import annotations

import json

import pytest

from core.ai import (
    ARK_CODING_BASE_URL,
    ARK_MODEL_ID,
    ARK_PROTOCOL_CHAT_COMPLETIONS,
    ARK_PROTOCOL_RESPONSES,
    ArkResponseFormatError,
    ark_request,
    chat_body_to_responses,
    load_strict_ark_config,
    require_strict_ark_config,
)


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


def valid_env() -> dict[str, str]:
    return {
        "ARK_MODEL_ID": ARK_MODEL_ID,
        "ARK_API_KEY": "test-secret",
        "ARK_BASE_URL": f"{ARK_CODING_BASE_URL}/",
        "ARK_PROTOCOL": ARK_PROTOCOL_RESPONSES,
    }


def test_load_strict_ark_config_returns_none_when_any_field_is_missing() -> None:
    env = valid_env()
    for key in tuple(env):
        incomplete = dict(env)
        incomplete[key] = ""
        assert load_strict_ark_config(incomplete) is None


def test_load_strict_ark_config_accepts_only_the_pinned_runtime() -> None:
    config = load_strict_ark_config(valid_env())

    assert config is not None
    assert config.model_id == ARK_MODEL_ID
    assert config.api_key == "test-secret"
    assert config.base_url == ARK_CODING_BASE_URL
    assert config.protocol == ARK_PROTOCOL_RESPONSES
    assert "test-secret" not in repr(config)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("ARK_MODEL_ID", "low-end-model", "ARK_MODEL_ID"),
        ("ARK_BASE_URL", "https://other.example/v3", "ARK_BASE_URL"),
        ("ARK_PROTOCOL", ARK_PROTOCOL_CHAT_COMPLETIONS, "ARK_PROTOCOL"),
    ],
)
def test_load_strict_ark_config_rejects_provider_drift(
    key: str,
    value: str,
    message: str,
) -> None:
    env = valid_env()
    env[key] = value

    with pytest.raises(ValueError, match=message):
        load_strict_ark_config(env)


def test_require_strict_ark_config_reports_incomplete_configuration() -> None:
    with pytest.raises(ValueError, match="ARK_MODEL_ID.*ARK_API_KEY.*ARK_BASE_URL.*ARK_PROTOCOL"):
        require_strict_ark_config({})


def test_chat_body_to_responses_extracts_system_and_plain_text() -> None:
    result = chat_body_to_responses(
        {
            "model": ARK_MODEL_ID,
            "messages": [
                {"role": "system", "content": "Follow the rules."},
                {"role": "user", "content": "Analyze this."},
            ],
            "max_tokens": 256,
            "temperature": 0.1,
        }
    )

    assert result == {
        "model": ARK_MODEL_ID,
        "instructions": "Follow the rules.",
        "input": "Analyze this.",
        "max_output_tokens": 256,
        "temperature": 0.1,
    }


def test_chat_body_to_responses_converts_visual_content() -> None:
    result = chat_body_to_responses(
        {
            "model": ARK_MODEL_ID,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe the frame."},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/jpeg;base64,AAAA",
                                "detail": "low",
                            },
                        },
                    ],
                }
            ],
        }
    )

    assert result == {
        "model": ARK_MODEL_ID,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Describe the frame."},
                    {
                        "type": "input_image",
                        "image_url": "data:image/jpeg;base64,AAAA",
                        "detail": "low",
                    },
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    "body",
    [
        {"messages": "not-a-list"},
        {"messages": [{"role": "tool", "content": "result"}]},
        {"messages": [{"role": "user", "content": []}]},
        {
            "messages": [
                {"role": "user", "content": [{"type": "audio", "data": "..."}]}
            ]
        },
    ],
)
def test_chat_body_to_responses_rejects_lossy_or_invalid_conversion(body) -> None:
    with pytest.raises(ArkResponseFormatError):
        chat_body_to_responses(body)


def test_ark_request_converts_and_posts_only_to_pinned_responses_endpoint() -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse(b'{"id":"resp-strict","output":[]}')

    result = ark_request(
        {
            "model": ARK_MODEL_ID,
            "messages": [{"role": "user", "content": "hello"}],
        },
        api_key="test-secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
        timeout=9,
        urlopen=fake_urlopen,
    )

    assert result["id"] == "resp-strict"
    assert captured == {
        "url": f"{ARK_CODING_BASE_URL}/responses",
        "timeout": 9,
        "body": {"model": ARK_MODEL_ID, "input": "hello"},
    }


@pytest.mark.parametrize(
    ("model", "base_url", "protocol", "message"),
    [
        ("low-end-model", ARK_CODING_BASE_URL, ARK_PROTOCOL_RESPONSES, "model"),
        (ARK_MODEL_ID, "https://other.example/v3", ARK_PROTOCOL_RESPONSES, "ARK_BASE_URL"),
        (ARK_MODEL_ID, ARK_CODING_BASE_URL, ARK_PROTOCOL_CHAT_COMPLETIONS, "ARK_PROTOCOL"),
    ],
)
def test_ark_request_rejects_model_provider_or_protocol_drift(
    model: str,
    base_url: str,
    protocol: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        ark_request(
            {"model": model, "input": "hello"},
            api_key="test-secret",
            base_url=base_url,
            protocol=protocol,
        )
