from __future__ import annotations

from api.ai_video_review.services import review_ai_client
from api.vedio_analysis.services import doubao_summary
from core.ai import (
    ARK_CODING_BASE_URL,
    ARK_MODEL_ID,
    ARK_PROTOCOL_RESPONSES,
    chat_body_to_responses,
)


def test_doubao_do_request_delegates_only_to_strict_ark_request(monkeypatch) -> None:
    captured = {}

    def fake_ark_request(
        body,
        *,
        api_key,
        base_url,
        protocol,
        timeout=120,
    ):
        captured.update(
            {
                "body": body,
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
                "timeout": timeout,
            }
        )
        return {"id": "resp-test", "output": []}

    monkeypatch.setattr(doubao_summary, "ark_request", fake_ark_request)

    body = {
        "model": ARK_MODEL_ID,
        "messages": [{"role": "user", "content": "hello"}],
    }
    result = doubao_summary._do_request(
        ARK_CODING_BASE_URL,
        "secret",
        body,
        protocol=ARK_PROTOCOL_RESPONSES,
        timeout=9,
    )

    assert result == {"id": "resp-test", "output": []}
    assert captured == {
        "body": body,
        "api_key": "secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
        "timeout": 9,
    }


def test_call_doubao_vision_converts_to_exact_responses_multimodal_input(
    tmp_path,
    monkeypatch,
) -> None:
    image_path = tmp_path / "frame.jpg"
    image_path.write_bytes(b"image")
    captured = {}

    def fake_ark_request(
        body,
        *,
        api_key,
        base_url,
        protocol,
        timeout=120,
    ):
        captured.update(
            {
                "responses_body": chat_body_to_responses(body),
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
                "timeout": timeout,
            }
        )
        return {"id": "resp-vision", "output": []}

    monkeypatch.setattr(doubao_summary, "ark_request", fake_ark_request)

    result = doubao_summary.call_doubao_vision(
        [str(image_path)],
        model_id=ARK_MODEL_ID,
        api_key="secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
    )

    response_body = captured["responses_body"]
    content = response_body["input"][0]["content"]
    assert result == {"id": "resp-vision", "output": []}
    assert response_body["model"] == ARK_MODEL_ID
    assert content[0]["type"] == "input_text"
    assert content[0]["text"].strip()
    assert content[1] == {
        "type": "input_image",
        "image_url": "data:image/jpeg;base64,aW1hZ2U=",
    }
    assert captured["api_key"] == "secret"
    assert captured["base_url"] == ARK_CODING_BASE_URL
    assert captured["protocol"] == ARK_PROTOCOL_RESPONSES
    assert captured["timeout"] == 60


def test_ai_video_review_converts_to_exact_responses_multimodal_input() -> None:
    captured = {}

    def fake_ark_request(
        body,
        *,
        api_key,
        base_url,
        protocol,
    ):
        captured.update(
            {
                "responses_body": chat_body_to_responses(body),
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
            }
        )
        return {"id": "resp-review", "output": []}

    result = review_ai_client.call_review_ai(
        ["frame.jpg"],
        model_id=ARK_MODEL_ID,
        api_key="secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
        prompt="review prompt",
        image_encoder=lambda _: "AAAA",
        request=fake_ark_request,
    )

    assert result == {"id": "resp-review", "output": []}
    assert captured == {
        "responses_body": {
            "model": ARK_MODEL_ID,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "review prompt"},
                        {
                            "type": "input_image",
                            "image_url": "data:image/jpeg;base64,AAAA",
                        },
                    ],
                }
            ],
        },
        "api_key": "secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
    }
