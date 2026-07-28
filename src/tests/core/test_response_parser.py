from __future__ import annotations

import pytest

from core.ai.response_parser import extract_message_content, parse_json_content, strip_markdown_json_wrapper


def test_extract_message_content_reads_choice_message_content() -> None:
    response = {"choices": [{"message": {"content": "  hello  "}}]}

    assert extract_message_content(response) == "hello"


def test_extract_message_content_reads_text_parts_and_output_text() -> None:
    response = {
        "choices": [
            {
                "message": {
                    "content": [
                        {"type": "text", "text": " first "},
                        {"type": "image_url", "image_url": {"url": "ignored"}},
                        {"type": "text", "text": "second"},
                    ]
                }
            }
        ]
    }

    assert extract_message_content(response) == "first\nsecond"
    assert extract_message_content({"output_text": " fallback "}) == "fallback"


def test_extract_message_content_reads_raw_responses_output() -> None:
    response = {
        "output": [
            {"type": "reasoning", "content": []},
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": " first "},
                    {"type": "refusal", "refusal": "ignored"},
                    {"type": "output_text", "text": "second"},
                ],
            },
        ]
    }

    assert extract_message_content(response) == "first\nsecond"


def test_strip_markdown_json_wrapper_handles_fenced_and_loose_markers() -> None:
    assert strip_markdown_json_wrapper('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip_markdown_json_wrapper('```JSON\n[1, 2]\n```') == "[1, 2]"
    assert strip_markdown_json_wrapper('```json {"a": 1} ```') == '{"a": 1}'


def test_parse_json_content_loads_cleaned_json() -> None:
    assert parse_json_content('```json\n{"score": 88}\n```') == {"score": 88}

    with pytest.raises(ValueError):
        parse_json_content("not json")
