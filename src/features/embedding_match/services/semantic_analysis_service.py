from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from core.ai import ArkProviderError, ArkResponseFormatError, load_strict_ark_config, require_strict_ark_config
from features.video_analysis.services.doubao_summary import (
    analyze_line_with_context_debug,
    extract_entities_from_lyrics_debug,
)


DEFAULT_LYRIC_ANALYSIS_WORKERS = 10
MISSING_LYRIC_AI_CONFIG_ERROR = "AI 服务未配置唯一的火山引擎 ark-code-latest Coding Plan 接口"
SUPPORTED_QUERY_TYPES = frozenset({"object", "action", "emotion"})

LineAnalyzer = Callable[[str, str, str, str], dict[str, Any]]
FallbackAnalyzer = Callable[[str, str, str], dict[str, Any]]


@dataclass(frozen=True)
class ArkLyricConfig:
    model_id: str
    api_key: str
    base_url: str
    protocol: str


def load_ark_lyrics_config(env: Mapping[str, str] | None = None) -> ArkLyricConfig | None:
    config = load_strict_ark_config(os.environ if env is None else env)
    if config is None:
        return None
    return ArkLyricConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


def require_ark_lyrics_config(env: Mapping[str, str] | None = None) -> ArkLyricConfig:
    try:
        config = require_strict_ark_config(os.environ if env is None else env)
    except (RuntimeError, ValueError) as exc:
        raise RuntimeError(str(exc) or MISSING_LYRIC_AI_CONFIG_ERROR) from exc
    return ArkLyricConfig(
        model_id=config.model_id,
        api_key=config.api_key,
        base_url=config.base_url,
        protocol=config.protocol,
    )


INSTRUMENTAL_QUERIES = {
    "intro": {"type": "emotion", "keyword": "唯美氛围 空镜 开场"},
    "interlude": {"type": "action", "keyword": "节奏感 转场 动态画面"},
    "outro": {"type": "emotion", "keyword": "余韵 唯美空镜 收尾"},
}


def _is_instrumental_line(raw: Mapping[str, Any]) -> bool:
    return bool(raw.get("is_instrumental")) or str(raw.get("segment_type") or "").strip().lower() == "instrumental"


def _instrumental_query(gap_type: str) -> dict[str, str]:
    return dict(INSTRUMENTAL_QUERIES.get(gap_type, INSTRUMENTAL_QUERIES["interlude"]))


def normalize_lyric_line_inputs(lines: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    ordered_lines: list[dict[str, Any]] = []
    for raw in lines:
        line_num = int(raw.get("line_num", 0))
        text = str(raw.get("text", "")).strip()
        instrumental = _is_instrumental_line(raw)
        if not text and not instrumental:
            continue
        ordered_lines.append(
            {
                "line_num": line_num,
                "text": text,
                "segment_type": "instrumental" if instrumental else "lyric",
                "gap_type": str(raw.get("gap_type") or "").strip().lower(),
                "is_instrumental": instrumental,
            }
        )
    return ordered_lines


def analyze_line_queries(
    lines: Sequence[Mapping[str, Any]],
    *,
    config: ArkLyricConfig | None = None,
    env: Mapping[str, str] | None = None,
    analyze_line: LineAnalyzer | None = None,
    fallback_analyze: FallbackAnalyzer | None = None,
    max_workers: int = DEFAULT_LYRIC_ANALYSIS_WORKERS,
) -> tuple[dict[int, dict[str, str]], dict[str, Any]]:
    ordered_lines = normalize_lyric_line_inputs(lines)
    if not ordered_lines:
        return {}, {"lyrics_text": "", "analyze_lines": {}, "line_debug": []}

    lyric_lines = [item for item in ordered_lines if not item["is_instrumental"]]
    lyrics_text = "\n".join(item["text"] for item in lyric_lines)
    analysis_by_line: dict[int, dict[str, Any]] = {}

    if lyric_lines:
        lyric_config = config or require_ark_lyrics_config(env)

        def process_line(item: Mapping[str, Any]) -> dict[str, Any]:
            if analyze_line is not None:
                return analyze_line(item["text"], lyrics_text, lyric_config.model_id, lyric_config.api_key)
            return analyze_line_with_context_debug(
                item["text"],
                lyrics_text,
                lyric_config.model_id,
                lyric_config.api_key,
                base_url=lyric_config.base_url,
                protocol=lyric_config.protocol,
            )

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            results = list(executor.map(process_line, lyric_lines))
        analysis_by_line = {
            item["line_num"]: results[index]
            for index, item in enumerate(lyric_lines)
        }
    else:
        lyric_config = config

    queries: dict[int, dict[str, str]] = {}
    line_debug: list[dict[str, Any]] = []

    for item in ordered_lines:
        if item["is_instrumental"]:
            direct_query = _instrumental_query(item["gap_type"])
            queries[item["line_num"]] = direct_query
            line_debug.append(
                {
                    "line_num": item["line_num"],
                    "text": item["text"],
                    "analysis_result": None,
                    "used_fallback": False,
                    "fallback_debug": None,
                    "is_instrumental": True,
                    "direct_instrumental_query": True,
                    "final_query": direct_query,
                }
            )
            continue

        analysis_debug = analysis_by_line.get(item["line_num"]) or {}
        analysis_error = str(analysis_debug.get("error") or "").strip()
        if analysis_error:
            raise ArkProviderError(f"火山引擎歌词分析失败：{analysis_error}")
        analysis = analysis_debug.get("parsed_result") or {}
        category = str(analysis.get("type", "")).strip().lower()
        keyword = str(analysis.get("keyword", "")).strip()
        line_info: dict[str, Any] = {
            "line_num": item["line_num"],
            "text": item["text"],
            "analysis_result": analysis_debug,
            "used_fallback": False,
            "fallback_debug": None,
            "is_instrumental": False,
        }

        if category not in SUPPORTED_QUERY_TYPES or not keyword:
            if lyric_config is None:
                lyric_config = require_ark_lyrics_config(env)
            if fallback_analyze is not None:
                fallback_debug = fallback_analyze(
                    item["text"],
                    lyric_config.model_id,
                    lyric_config.api_key,
                )
            else:
                fallback_debug = extract_entities_from_lyrics_debug(
                    item["text"],
                    lyric_config.model_id,
                    lyric_config.api_key,
                    base_url=lyric_config.base_url,
                    protocol=lyric_config.protocol,
                )
            fallback_error = str(fallback_debug.get("error") or "").strip()
            if fallback_error:
                raise ArkProviderError(f"火山引擎歌词修复请求失败：{fallback_error}")
            keyword = str(fallback_debug.get("keyword") or "").strip()
            if not keyword:
                raise ArkResponseFormatError(
                    f"火山引擎未能为第 {item['line_num']} 行歌词生成有效关键词"
                )
            category = "object"
            line_info["used_fallback"] = True
            line_info["fallback_debug"] = fallback_debug

        queries[item["line_num"]] = {"type": category, "keyword": keyword}
        line_info["final_query"] = {"type": category, "keyword": keyword}
        line_debug.append(line_info)

    raw_data = {
        "lyrics_text": lyrics_text,
        "line_debug": line_debug,
    }
    return queries, raw_data


__all__ = [
    "ArkLyricConfig",
    "DEFAULT_LYRIC_ANALYSIS_WORKERS",
    "MISSING_LYRIC_AI_CONFIG_ERROR",
    "INSTRUMENTAL_QUERIES",
    "SUPPORTED_QUERY_TYPES",
    "analyze_line_queries",
    "load_ark_lyrics_config",
    "normalize_lyric_line_inputs",
    "require_ark_lyrics_config",
]
