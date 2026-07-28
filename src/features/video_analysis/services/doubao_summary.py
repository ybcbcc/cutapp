from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import json
import base64
import mimetypes

from core.ai import (
    ARK_PROTOCOL_CHAT_COMPLETIONS,
    ARK_PROTOCOL_RESPONSES,
    ArkResponseFormatError,
    ark_request,
    chat_body_to_responses,
    extract_message_content,
    parse_json_content,
    require_strict_ark_config,
)


def _required_base_url(base_url: str) -> str:
    configured = str(base_url or "").strip()
    return configured or require_strict_ark_config().base_url


def encode_image(image_path: str) -> str:
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode("utf-8")


def image_data_url(image_path: str) -> str:
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
    if not mime_type.startswith("image/"):
        mime_type = "image/jpeg"
    return f"data:{mime_type};base64,{encode_image(image_path)}"


def extract_captions(json_path: str) -> Tuple[List[str], str]:
    p = Path(json_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    frames = data.get("frames", [])
    captions: List[str] = []
    for f in frames:
        c = str(f.get("caption", "")).strip()
        if c:
            captions.append(c)
    message = max(captions, key=len) if captions else ""
    return captions, message


def call_doubao(
    message: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Dict:
    base_url = _required_base_url(base_url)
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": "你是一个英文翻译专家"},
            {"role": "user", "content": "将下面的英文并翻译成中文\n\n" + message},
        ],
    }
    return _do_request(base_url, api_key, body, protocol=protocol)


def extract_entities_from_lyrics(
    text: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> str:
    debug = extract_entities_from_lyrics_debug(text, model_id, api_key, base_url, protocol)
    return str(debug.get("keyword") or "")


def extract_entities_from_lyrics_debug(
    text: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Dict[str, Any]:
    base_url = _required_base_url(base_url)
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": "你是一个歌词实体提取助手。请提取歌词中的可视化的实体名词（如：路、泡沫、微风、天空、城市、人、树等）。"},
            {"role": "user", "content": f"请提取下面这句歌词中的实体的物(不能是人)，多个实体随机选一个。如果没有具体的实物，请直接返回空字符串。不要包含任何解释性文字，只返回实体。\n\n歌词：{text}"},
        ],
    }
    debug: Dict[str, Any] = {
        "request_body": body,
        "raw_response": None,
        "raw_content": "",
        "keyword": "",
        "error": "",
    }
    resp = _do_request(base_url, api_key, body, protocol=protocol)
    content = parse_summary(resp)
    if not content:
        raise ArkResponseFormatError("火山引擎未返回歌词实体内容")
    debug["raw_response"] = resp
    debug["raw_content"] = content
    debug["keyword"] = content.strip()
    return debug


def analyze_line_with_context_debug(
    line_text: str,
    context_text: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Dict[str, Any]:
    base_url = _required_base_url(base_url)
    
    system_prompt = """你是一个专业的歌词分析助手。请结合给定的【整段歌词背景】，分析指定的【目标歌词行】，判断其最适合的视觉画面类型，并提取核心关键词。

规则：
1. **优先提取具体的“物”（Object）**：如果歌词中包含具体的、非人类的实体（如：天空、雨、车、吉他、猫、树等），请标记为 `object`，并提取该实体名词。
2. **其次提取具体的“动作”（Action）**：如果歌词中有人物非常具体的行为或动作（如：奔跑、哭泣、拥抱、回头等），请标记为 `action`，并提取动作描述。注意：不要提取抽象的情绪动作（如：思念、热爱）。
3. **最后提取“情绪”（Emotion）**：如果歌词非常抽象，没有具体物体也没有具体动作，仅表达心情或氛围，请标记为 `emotion`，并提取情绪词（如：悲伤、快乐、孤独、平静等）。
4. **字数限制**：提取的关键词（keyword）必须非常简练，控制在 2-3 个字以内。
5. **背景感知**：请务必结合【整段歌词背景】来总结，确保提炼词符合歌曲的整体意境。

输出格式要求：
请返回一个 JSON 对象，包含以下字段：
- `type`: 只能是 "object", "action", "emotion" 其中之一
- `keyword`: 提取的核心词（2-3个字）

示例输出：
{"type": "object", "keyword": "落日"}
"""
    user_prompt = f"【整段歌词背景】：\n{context_text}\n\n【目标歌词行】：\n{line_text}\n\n请分析该目标行并返回 JSON。"
    
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    debug: Dict[str, Any] = {
        "request_body": body,
        "raw_response": None,
        "raw_content": "",
        "parsed_result": {},
        "error": "",
    }
    resp = _do_request(base_url, api_key, body, protocol=protocol)
    content = parse_summary(resp)
    if not content:
        raise ArkResponseFormatError("火山引擎未返回歌词分析内容")
    debug["raw_response"] = resp
    debug["raw_content"] = content

    try:
        result = parse_json_content(content)
    except Exception as exc:
        raise ArkResponseFormatError("火山引擎歌词分析返回了无效 JSON") from exc
    if not isinstance(result, dict):
        raise ArkResponseFormatError("火山引擎歌词分析结果不是 JSON 对象")
    debug["parsed_result"] = result
    return debug


def analyze_lyrics_lines(
    lyrics_text: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> List[Dict[str, str]]:
    debug = analyze_lyrics_lines_debug(lyrics_text, model_id, api_key, base_url, protocol)
    parsed = debug.get("parsed_results")
    return parsed if isinstance(parsed, list) else []


def analyze_lyrics_lines_debug(
    lyrics_text: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Dict[str, Any]:
    base_url = _required_base_url(base_url)
    system_prompt = """你是一个专业的歌词分析助手。请分析给定的歌词文本，逐行判断每句歌词最适合的视觉画面类型，并提取核心关键词。

规则：
1. **优先提取具体的“物”（Object）**：如果歌词中包含具体的、非人类的实体（如：天空、雨、车、吉他、猫、树等），请标记为 `object`，并提取该实体名词。
2. **其次在有人的情况下才提取具体的“动作”（Action）**：如果歌词中有人有非常具体的行为或动作，不要是有情绪的动作（如：思念、热爱、仇恨）请标记为 `action`，并提取动作描述（如：奔跑、哭泣、拥抱、回头等）。
3. **最后没有人没有物情况下提取“情绪”（Emotion）**：如果歌词非常抽象，没有具体物体也没有具体动作，仅表达心情或氛围，请标记为 `emotion`，并提取情绪词（如：悲伤、快乐、孤独、平静等）。
4. **不是在歌词中选择字，而是考虑每句歌词和上下两句后总结出来的**

输出格式要求：
请返回一个 JSON 数组，数组中每个元素对应一行歌词（忽略空行）。
每个元素包含三个字段：
- `line_num`: 行号（从1开始）
- `type`: 只能是 "object", "action", "emotion" 其中之一
- `keyword`: 提取的核心词

例如：
[
  {"line_num": 1, "type": "object", "keyword": "天空"},
  {"line_num": 2, "type": "action", "keyword": "奔跑"},
  {"line_num": 3, "type": "emotion", "keyword": "悲伤"}
]

请确保 JSON 格式合法，不要包含 Markdown 代码块标记。
"""
    user_prompt = f"请分析以下歌词：\n\n{lyrics_text}"
    body = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    debug: Dict[str, Any] = {
        "request_body": body,
        "raw_response": None,
        "raw_content": "",
        "parsed_results": [],
        "error": "",
    }
    resp = _do_request(base_url, api_key, body, protocol=protocol)
    content = parse_summary(resp)
    if not content:
        raise ArkResponseFormatError("火山引擎未返回逐行歌词分析内容")
    debug["raw_response"] = resp
    debug["raw_content"] = content
    try:
        results = parse_json_content(content)
    except Exception as exc:
        raise ArkResponseFormatError("火山引擎逐行歌词分析返回了无效 JSON") from exc
    if not isinstance(results, list):
        raise ArkResponseFormatError("火山引擎逐行歌词分析结果不是 JSON 数组")
    debug["parsed_results"] = results
    return debug


def _normalize_ark_protocol(protocol: str) -> str:
    value = str(protocol or "").strip().lower().replace("-", "_")
    if value in {"chat", "chat_completions"}:
        return ARK_PROTOCOL_CHAT_COMPLETIONS
    if value in {"response", "responses", "responses_api"}:
        return ARK_PROTOCOL_RESPONSES
    raise ValueError(f"Unsupported Ark protocol: {protocol}")


def _responses_body_from_chat(body: Dict) -> Dict:
    return chat_body_to_responses(body)


def _request_body_for_protocol(body: Dict, protocol: str) -> Dict:
    if _normalize_ark_protocol(protocol) == ARK_PROTOCOL_RESPONSES:
        return _responses_body_from_chat(body)
    return dict(body)


def _do_request(
    url: str,
    api_key: str,
    body: Dict,
    protocol: str = ARK_PROTOCOL_RESPONSES,
    timeout: int | float = 120,
) -> Dict:
    return ark_request(
        body,
        api_key=api_key,
        base_url=url,
        protocol=protocol,
        timeout=timeout,
    )


def call_doubao_vision(
    image_paths: List[str],
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Dict:
    base_url = _required_base_url(base_url)
    max_frames = 20
    selected_paths = image_paths
    if len(image_paths) > max_frames:
        step = len(image_paths) / max_frames
        selected_paths = [image_paths[int(i * step)] for i in range(max_frames)]
    content_list = []
    content_list.append({
        "type": "text",
        "text": """请根据提供的多张视频帧图片，分析视频内容并返回标准JSON格式数据。
输出格式要求：
1. 必须返回标准JSON格式数据
2. 严格限制：
   - 所有描述字段都必须是两个汉字。
   - 直接输出JSON结果，不要包含Markdown标记或其他寒暄语。
   - 不要有多余的返回，只有json内容
3. JSON结构包含以下字段：
   - "persons": 数组类型
   - "actions": 数组类型
   - "objects": 数组类型
   - "scene": 数组类型
   - "emotion": 数组类型
   - "atmosphere": 数组类型
"""
    })
    for p in selected_paths:
        content_list.append({
            "type": "image_url",
            "image_url": {"url": image_data_url(p)}
        })
    body = {"model": model_id, "messages": [{"role": "user", "content": content_list}]}
    return _do_request(base_url, api_key, body, protocol=protocol, timeout=60)

def parse_summary(resp: Dict) -> Optional[str]:
    return extract_message_content(resp)


def write_result(json_path: str, summary: Optional[str], message: str, error: Optional[str] = None) -> Path:
    src = Path(json_path)
    examples_dir = Path.cwd() / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    out = examples_dir / f"{src.stem}_analysis_back.json"
    data = {"summary": summary if summary else "总结失败", "message": message, "json_path": str(src)}
    if error:
        data["error"] = error
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def process_and_summarize(
    json_path: str,
    model_id: str,
    api_key: str,
    base_url: str = "",
    protocol: str = ARK_PROTOCOL_RESPONSES,
) -> Tuple[str, str, Path]:
    caps, msg = extract_captions(json_path)
    resp = call_doubao(
        msg,
        model_id=model_id,
        api_key=api_key,
        base_url=base_url,
        protocol=protocol,
    )
    summary_text = parse_summary(resp)
    if not summary_text:
        raise ArkResponseFormatError("火山引擎未返回视频摘要内容")
    out_path = write_result(json_path, summary_text, msg)
    return summary_text, msg, out_path
