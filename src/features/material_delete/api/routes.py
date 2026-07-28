import re
from pathlib import Path
from typing import Optional, List, Dict
from fastapi import APIRouter, Form
from fastapi.responses import JSONResponse, FileResponse
from pydantic import BaseModel

from core.constants import VIDEO_EXTENSIONS
from core.fs.jsonio import atomic_write_json, read_json
from core.fs.path_safety import is_subpath, normalize_video_path, resolve_path
from core.paths import OUTPUT_ROOT
from core.repositories import OutputVideoRepository

from features.bad_sample_detection.services.learner_provider import get_learner

router = APIRouter()

TARGET_DIR: Optional[str] = None
# Store candidates for review mode: list of dicts with clip_id, video_path, etc.
REVIEW_CANDIDATES: List[Dict] = []

CONFIG_FILE = Path.cwd() / "video_swiper_config.json"
PROGRESS_FILE_NAME = ".video_swiper_progress.json"
OUTPUTS_VIDEO_DIR = OUTPUT_ROOT / "video"
LIST_FILE_EXTENSIONS = frozenset({".json", *VIDEO_EXTENSIONS})
CLUSTER_CLIP_ID_PATTERN = re.compile(r"_(?P<clip_id>[0-9a-f]{16})$")

class CandidatesRequest(BaseModel):
    candidates: List[Dict]

class ReviewActionRequest(BaseModel):
    clip_id: str
    action: str # 'good' or 'bad'


def _extract_cluster_clip_id(filename: str) -> Optional[str]:
    stem = Path(filename).stem
    match = CLUSTER_CLIP_ID_PATTERN.search(stem)
    return match.group("clip_id") if match else None


def _config_file_path() -> Path:
    return Path(CONFIG_FILE)


def _read_json_dict(path: str | Path) -> dict:
    data = read_json(path, default={})
    return data if isinstance(data, dict) else {}


def _write_json(path: str | Path, payload: dict) -> None:
    atomic_write_json(path, payload)


def _resolve_existing_dir(raw_path: str | Path | None) -> Optional[Path]:
    if not raw_path:
        return None
    try:
        path = resolve_path(str(raw_path).strip())
    except Exception:
        return None
    return path if path.exists() and path.is_dir() else None


def _current_target_dir() -> Optional[Path]:
    return _resolve_existing_dir(TARGET_DIR)


def _resolve_target_file(filename: str) -> Optional[Path]:
    target_dir = _current_target_dir()
    if target_dir is None or not filename:
        return None

    raw_filename = Path(filename)
    if raw_filename.is_absolute():
        return None

    try:
        candidate = (target_dir / raw_filename).resolve()
    except Exception:
        return None

    if candidate == target_dir or not is_subpath(candidate, target_dir):
        return None
    return candidate


def _list_target_files(target_dir: Path) -> List[str]:
    files = [
        path.name
        for path in target_dir.iterdir()
        if path.is_file() and path.suffix.lower() in LIST_FILE_EXTENSIONS
    ]
    return sorted(set(files))


def _resolve_existing_file(raw_path: str | Path | None) -> Optional[Path]:
    if not raw_path:
        return None
    try:
        path = resolve_path(str(raw_path).strip())
    except Exception:
        return None
    return path if path.exists() and path.is_file() else None


def _delete_existing_file(raw_path: str | Path | None) -> bool:
    path = _resolve_existing_file(raw_path)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except Exception:
        return False


def _media_type_for_video(path: Path) -> str:
    media_types = {
        ".avi": "video/x-msvideo",
        ".mov": "video/quicktime",
    }
    return media_types.get(path.suffix.lower(), "video/mp4")


def _metadata_video_path_for_clip_id(clip_id: Optional[str]) -> Optional[str]:
    if not clip_id:
        return None
    try:
        learner = get_learner()
        dm = learner.dataset_manager
        dm.reload_metadata()
        meta = dm.metadata.get(clip_id)
        if isinstance(meta, dict):
            return meta.get("video_path")
    except Exception:
        return None
    return None


def _find_related_output_jsons(video_paths: List[str]) -> List[Path]:
    repository = OutputVideoRepository(OUTPUTS_VIDEO_DIR)
    return repository.find_by_file_paths(video_paths)

@router.post("/api/set-candidates")
def set_candidates(req: CandidatesRequest):
    global REVIEW_CANDIDATES
    REVIEW_CANDIDATES = req.candidates
    return JSONResponse({"status": "success", "count": len(REVIEW_CANDIDATES)})

@router.get("/api/review-list")
def get_review_list():
    # Return list of clip_ids to be used as filenames in frontend
    return JSONResponse([c["clip_id"] for c in REVIEW_CANDIDATES])

@router.get("/api/review-item/{clip_id}")
def get_review_item(clip_id: str):
    # Find candidate
    candidate = next((c for c in REVIEW_CANDIDATES if c["clip_id"] == clip_id), None)
    if not candidate:
        return JSONResponse(status_code=404, content={"error": "Candidate not found"})
    
    return JSONResponse({
        "file_path": candidate["video_path"],
        "source": "Review Candidate",
        "clip_id": clip_id,
        "visual_tags": {},
        "semantic_summary": f"Probability: {candidate.get('probability', 0):.2f}"
    })

@router.post("/api/review-action")
def review_action(req: ReviewActionRequest):
    global REVIEW_CANDIDATES
    
    # Label the sample
    learner = get_learner()
    is_bad = (req.action == 'bad')
    learner.label_sample(req.clip_id, is_bad)
    
    # Remove from local list
    REVIEW_CANDIDATES = [c for c in REVIEW_CANDIDATES if c["clip_id"] != req.clip_id]
    
    return JSONResponse({"status": "success", "remaining": len(REVIEW_CANDIDATES)})


@router.get("/api/load-progress")
def load_progress() -> JSONResponse:
    config_path = _config_file_path()
    if not config_path.exists():
        return JSONResponse({})
    return JSONResponse(_read_json_dict(config_path))


@router.post("/api/save-progress")
def save_progress(path: Optional[str] = Form(None), filename: Optional[str] = Form(None)) -> JSONResponse:
    dir_path = path or TARGET_DIR
    target_dir = _resolve_existing_dir(dir_path)
    if target_dir is not None:
        try:
            _write_json(target_dir / PROGRESS_FILE_NAME, {"last_filename": filename})
        except Exception as exc:
            return JSONResponse(status_code=500, content={"error": f"save directory progress failed: {exc}"})

    config_path = _config_file_path()
    config = _read_json_dict(config_path)
    config["last_dir"] = dir_path or ""
    config["last_filename"] = filename or ""
    try:
        _write_json(config_path, config)
    except Exception:
        pass
    return JSONResponse({"status": "success"})


@router.post("/api/set-dir")
def set_dir(path: str = Form(...)) -> JSONResponse:
    global TARGET_DIR
    target_dir = _resolve_existing_dir(path)
    if target_dir is None:
        return JSONResponse(status_code=400, content={"error": "directory does not exist"})

    TARGET_DIR = path
    progress = _read_json_dict(target_dir / PROGRESS_FILE_NAME)
    return JSONResponse({"status": "success", "path": TARGET_DIR, "last_filename": progress.get("last_filename")})


@router.get("/api/list")
def api_list() -> JSONResponse:
    target_dir = _current_target_dir()
    if target_dir is None:
        return JSONResponse([])
    return JSONResponse(_list_target_files(target_dir))


@router.get("/api/item/{filename}")
def api_item(filename: str) -> JSONResponse:
    if not TARGET_DIR:
        return JSONResponse(status_code=400, content={"error": "target directory is not set"})

    path = _resolve_target_file(filename)
    if path is None:
        return JSONResponse(status_code=400, content={"error": "invalid filename"})
    if not path.exists() or not path.is_file():
        return JSONResponse(status_code=404, content={"error": "file does not exist"})

    if path.suffix.lower() == ".json":
        data = read_json(path, default=None)
        if not isinstance(data, dict):
            return JSONResponse(status_code=500, content={"error": "invalid json file"})
        return JSONResponse(data)

    return JSONResponse({
        "file_path": str(path),
        "source": "Local File",
        "clip_id": filename,
        "visual_tags": {},
        "semantic_summary": filename,
    })


@router.get("/api/video")
def api_video(path: str):
    if not path or not Path(path).is_absolute():
        return JSONResponse(status_code=400, content={"error": "absolute video path is required"})

    video_path = _resolve_existing_file(path)
    if video_path is None:
        return JSONResponse(status_code=404, content={"error": "video file does not exist"})

    return FileResponse(video_path, media_type=_media_type_for_video(video_path))


@router.post("/api/delete")
def api_delete(filename: str = Form(...)) -> JSONResponse:
    if not TARGET_DIR:
        return JSONResponse(status_code=400, content={"error": "target directory is not set"})

    path = _resolve_target_file(filename)
    if path is None:
        return JSONResponse(status_code=400, content={"error": "invalid filename"})

    try:
        if path.suffix.lower() == ".json":
            if not path.exists() or not path.is_file():
                return JSONResponse(status_code=404, content={"error": "json file does not exist"})

            content = _read_json_dict(path)
            video_path = content.get("file_path")
            path.unlink()
            if video_path:
                _delete_existing_file(video_path)
            return JSONResponse({"status": "success", "deleted": filename})

        if not path.exists() or not path.is_file():
            return JSONResponse(status_code=404, content={"error": "file does not exist"})

        related_video_paths = [str(path)]
        source_video_path = _metadata_video_path_for_clip_id(_extract_cluster_clip_id(filename))
        if source_video_path:
            related_video_paths.append(source_video_path)

        related_json_files = _find_related_output_jsons(related_video_paths)
        deleted_source_files = []
        deleted_json_files = []

        for json_file in related_json_files:
            try:
                content = _read_json_dict(json_file)
                source_video_path = content.get("file_path")

                if (
                    source_video_path
                    and normalize_video_path(source_video_path) != normalize_video_path(path)
                    and _delete_existing_file(source_video_path)
                ):
                    deleted_source_files.append(source_video_path)

                json_file.unlink()
                deleted_json_files.append(str(json_file))
            except Exception:
                continue

        if path.exists():
            path.unlink()

        return JSONResponse({
            "status": "success",
            "deleted": filename,
            "deleted_source_files": deleted_source_files,
            "deleted_json_files": deleted_json_files,
        })
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})
