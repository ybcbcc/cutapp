from pathlib import Path
from typing import Dict
import hashlib
from core.media.ffmpeg import extract_frames, get_video_duration
from core.ai import ArkResponseFormatError, extract_message_content, parse_json_content
from .doubao_summary import call_doubao_vision


def _calculate_file_hash(file_path: str) -> str:
    hash_md5 = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def analyze_video_vision(
    video_path: str,
    model_id: str,
    api_key: str,
    base_url: str,
    protocol: str,
    interval: float = 0.5,
) -> Dict:
    vp = Path(video_path)
    base_dir = vp.parent
    out_dir = base_dir / f"{vp.stem}_frames_vision"
    frames = extract_frames(video_path, output_dir=str(out_dir), interval_sec=interval)
    image_paths = [fp for fp, ts in frames]
    if not image_paths:
        raise RuntimeError("未能从视频中提取有效画面，已停止火山引擎视觉分析")
    duration = get_video_duration(video_path)
    clip_id = _calculate_file_hash(video_path)
    source = base_dir.name
    summary_data: Dict = {}
    summary_raw = ""
    resp: Dict = {}
    resp = call_doubao_vision(
        image_paths,
        model_id,
        api_key,
        base_url=base_url,
        protocol=protocol,
    )
    summary_raw = extract_message_content(resp) or ""
    if not summary_raw:
        raise ArkResponseFormatError("火山引擎未返回视频画面分析内容")
    try:
        parsed = parse_json_content(summary_raw)
    except Exception as exc:
        raise ArkResponseFormatError("火山引擎视频画面分析返回了无效 JSON") from exc
    if not isinstance(parsed, dict):
        raise ArkResponseFormatError("火山引擎视频画面分析结果不是 JSON 对象")
    summary_data = parsed
    simple_summary = ""
    if isinstance(summary_data, dict):
        if summary_data.get("persons"):
            p_desc = ",".join(summary_data["persons"][:2])
            a_desc = ",".join(summary_data.get("actions", [])[:2])
            desc = f"{p_desc}{',' + a_desc if a_desc else ''}"
            simple_summary = f"人-{desc}"
        elif summary_data.get("objects"):
            simple_summary = f"物-{','.join(summary_data['objects'][:3])}"
        elif summary_data.get("scene"):
            simple_summary = f"景-{','.join(summary_data['scene'][:3])}"
    if not simple_summary and isinstance(summary_raw, str):
        simple_summary = summary_raw
    result = {
        "clip_id": clip_id,
        "source": source,
        "file_path": str(vp.absolute()),
        "duration": duration,
        "summary": simple_summary,
        "raw_response": resp,
        "model_output": summary_raw,
        "ai_provider": "volcengine_ark",
        "ai_model": model_id,
        "ai_protocol": protocol,
        "ai_endpoint": "/api/coding/v3/responses",
    }
    if isinstance(summary_data, dict):
        result.update(summary_data)
    return result
