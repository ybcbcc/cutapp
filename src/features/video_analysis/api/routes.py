import re
import uuid
from pathlib import Path
from typing import Optional, List, Dict

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse

from ..services.video_analysis_service import (
    SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS,
    UNSUPPORTED_VIDEO_ERROR,
    VideoAnalysisServiceError,
    analyze_video_batch,
    analyze_video_file,
)
from api.vedio_json_match.services.tag_indexer import TagIndexer, get_analysis_data_root, iter_analysis_json_files

router = APIRouter()


def _service_error_response(exc: VideoAnalysisServiceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"error": exc.message})


def _sanitize_filename(name: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|]", "", name).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:100] if len(s) > 100 else s


def _extract_cn(summary: str) -> str:
    m = re.search(r"中文翻译[:：]\s*(.+)", summary)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"中文[:：]\s*(.+)", summary)
    if m2:
        return m2.group(1).strip()
    parts = summary.splitlines()
    if len(parts) >= 2:
        return parts[-1].strip()
    return summary.strip()


@router.post("/api/video/analyze")
def api_video_analyze(
    video: UploadFile = File(...),
    interval: Optional[float] = Form(1.0),
    use_vision: bool = Form(False),
) -> JSONResponse:
    name = video.filename or "video.mp4"
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_ANALYSIS_VIDEO_EXTENSIONS:
        return JSONResponse(status_code=400, content={"error": UNSUPPORTED_VIDEO_ERROR})

    vid_dir = Path.cwd() / "uploads" / uuid.uuid4().hex
    vid_dir.mkdir(parents=True, exist_ok=True)
    video_path = vid_dir / name
    video_path.write_bytes(video.file.read())

    try:
        result = analyze_video_file(video_path, interval=interval, output_stem=Path(name).stem)
        return JSONResponse(result)
    except VideoAnalysisServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@router.post("/api/video/analyze_path")
def api_video_analyze_path(
    path: str = Form(...),
    interval: Optional[float] = Form(1.0),
    use_vision: bool = Form(False),
) -> JSONResponse:
    try:
        result = analyze_video_file(path, interval=interval)
        return JSONResponse(result)
    except VideoAnalysisServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@router.post("/api/video/batch")
def api_video_batch(dir: str = Form(...), interval: Optional[float] = Form(1.0), use_vision: bool = Form(False)) -> JSONResponse:
    try:
        results = analyze_video_batch(dir, interval=interval)
        return JSONResponse({"count": len(results), "results": results})
    except VideoAnalysisServiceError as exc:
        return _service_error_response(exc)
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@router.post("/api/video/update_db")
def api_video_update_db() -> JSONResponse:
    try:
        output_dir = get_analysis_data_root()
        json_files = list(iter_analysis_json_files(output_dir)) if output_dir.exists() else []
        before_indexer = TagIndexer(index_dir=".")
        try:
            before_indexer.load_index()
        except Exception:
            pass
        def _stats(ix: TagIndexer) -> Dict[str, int]:
            obj_refs = sum(len(v) for v in (ix.object_file_map or {}).values())
            emo_refs = sum(len(v) for v in (ix.emotion_file_map or {}).values())
            act_refs = sum(len(v) for v in (ix.action_file_map or {}).values())
            return {
                "objects": len(ix.object_tags or []),
                "emotions": len(ix.emotion_tags or []),
                "actions": len(ix.action_tags or []),
                "object_refs": obj_refs,
                "emotion_refs": emo_refs,
                "action_refs": act_refs,
            }
        before = _stats(before_indexer)
        indexer = TagIndexer(index_dir=".")
        if output_dir.exists():
            indexer.build_index(str(output_dir))
        else:
            indexer.object_tags = []
            indexer.emotion_tags = []
            indexer.action_tags = []
            indexer.object_vectors = None
            indexer.emotion_vectors = None
            indexer.action_vectors = None
            indexer.object_file_map = {}
            indexer.emotion_file_map = {}
            indexer.action_file_map = {}
            indexer.save_index()
        after = _stats(indexer)
        changed = before != after
        msg = "索引无变化" if not changed else "索引已更新"
        return JSONResponse({
            "changed": changed,
            "message": msg,
            "json_file_count": len(json_files),
            "before": before,
            "after": after
        })
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
