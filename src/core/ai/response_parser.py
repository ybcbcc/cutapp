from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any


FENCED_JSON_PATTERN = re.compile(r"^\s*```(?:json|JSON)?\s*\n(?P<body>.*?)\n?\s*```\s*$", re.DOTALL)


def extract_message_content(response: Mapping[str, Any]) -> str | None:
    choices = response.get("choices")
    if isinstance(choices, Sequence) and not isinstance(choices, (str, bytes)) and choices:
        first_choice = choices[0]
        if isinstance(first_choice, Mapping):
            message = first_choice.get("message")
            if isinstance(message, Mapping):
                content = message.get("content")
                text = _content_to_text(content)
                if text:
                    return text

    output_text = response.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    output = response.get("output")
    if isinstance(output, Sequence) and not isinstance(output, (str, bytes)):
        parts: list[str] = []
        for item in output:
            if not isinstance(item, Mapping):
                continue
            text = _content_to_text(item.get("content"))
            if text:
                parts.append(text)
        if parts:
            return "\n".join(parts)
    return None


def strip_markdown_json_wrapper(text: str) -> str:
    value = str(text or "").strip()
    match = FENCED_JSON_PATTERN.match(value)
    if match:
        return match.group("body").strip()

    return (
        value.replace("```json", "")
        .replace("```JSON", "")
        .replace("```Json", "")
        .replace("```", "")
        .strip()
    )


def parse_json_content(text: str) -> Any:
    return json.loads(strip_markdown_json_wrapper(text))


def _content_to_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content.strip()

    if isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping) and item.get("type") in {"text", "output_text"}:
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        if parts:
            return "\n".join(parts)

    return None


__all__ = [
    "extract_message_content",
    "parse_json_content",
    "strip_markdown_json_wrapper",
]
