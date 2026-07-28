from fastapi import APIRouter, HTTPException, BackgroundTasks
from pydantic import BaseModel
from typing import List, Optional
import os
import json

from ..services.learner_provider import DATA_DIR, MODEL_PATH, PATH_MAP_FILE, PROJECT_ROOT, get_learner

router = APIRouter(prefix="/bad-sample-detection", tags=["Bad Sample Detection"])
def resolve_video_path(video_path: str) -> Optional[str]:
    if not video_path:
        return None
    if os.path.exists(video_path):
        return video_path

    if os.path.exists(PATH_MAP_FILE):
        try:
            with open(PATH_MAP_FILE, "r", encoding="utf-8") as f:
                mapping = json.load(f)

            if isinstance(mapping, dict):
                items = list(mapping.items())
            elif isinstance(mapping, list):
                items = [(m.get("from"), m.get("to")) for m in mapping if isinstance(m, dict)]
            else:
                items = []

            for src, dst in items:
                if not src or not dst:
                    continue
                if video_path.lower().startswith(str(src).lower()):
                    candidate = str(dst) + video_path[len(str(src)):]
                    if os.path.exists(candidate):
                        return candidate
        except Exception:
            pass

    return None


def _sanitize_candidates(raw_candidates, mark_missing_deleted: bool = False):
    learner = get_learner()
    dm = learner.dataset_manager
    result = []
    missing_ids = []
    for uid, prob, path in raw_candidates:
        resolved = resolve_video_path(path) if path else None
        if resolved is None:
            if mark_missing_deleted:
                missing_ids.append(uid)
            continue
        result.append({
            "clip_id": uid,
            "probability": float(prob) if prob is not None else 0.0,
            "video_path": resolved,
            "filename": os.path.basename(resolved),
            "preview_url": f"/bad-sample-detection/preview/{uid}"
        })

    if mark_missing_deleted and missing_ids:
        updated = 0
        with learner.data_lock:
            dm.reload_metadata()
            for uid in missing_ids:
                if uid in dm.metadata and dm.metadata[uid].get("status") != "deleted":
                    dm.metadata[uid]["status"] = "deleted"
                    updated += 1
            if updated > 0:
                dm.save_metadata_with_timestamp_backup(reason="missing_cleanup")
    return result

class ScanRequest(BaseModel):
    video_dir: str

class LabelRequest(BaseModel):
    clip_id: str
    is_bad: bool

class BatchLabelRequest(BaseModel):
    clip_ids: List[str]
    is_bad: bool

class ReviewBatchRequest(BaseModel):
    bad_clip_ids: List[str] = []
    good_clip_ids: List[str] = []

class TrainRequest(BaseModel):
    epochs: int = 10

class ExtractLowRequest(BaseModel):
    max_bad_percent: float
    dest_dir: Optional[str] = None

class ExtractHighRequest(BaseModel):
    min_bad_percent: float
    dest_dir: Optional[str] = None

def scan_multiple_dirs(learner, dirs: List[str]):
    """Helper to scan multiple directories sequentially."""
    total_new = 0
    for d in dirs:
        print(f"Scanning directory: {d}")
        try:
            count = learner.scan_and_extract(d)
            total_new += count
        except Exception as e:
            print(f"Error scanning {d}: {e}")
    print(f"Total new samples added from all directories: {total_new}")

@router.post("/scan")
def scan_videos(request: ScanRequest, background_tasks: BackgroundTasks):
    """
    Scan a directory (or multiple comma-separated directories) for videos and extract embeddings in background.
    """
    # Split by comma and strip whitespace
    dirs = [d.strip() for d in request.video_dir.split(',') if d.strip()]
    
    if not dirs:
        raise HTTPException(status_code=400, detail="No valid directories provided")
    
    # Validate existence
    missing = [d for d in dirs if not os.path.exists(d)]
    if missing:
        raise HTTPException(status_code=400, detail=f"Directories not found: {', '.join(missing)}")
    
    learner = get_learner()
    
    # Run in background to avoid blocking
    background_tasks.add_task(scan_multiple_dirs, learner, dirs)
    
    return {"message": f"Scanning started for {len(dirs)} directories in background"}

@router.post("/train")
def train_model(request: TrainRequest, background_tasks: BackgroundTasks):
    """
    Train the classifier on labeled data.
    """
    learner = get_learner()
    background_tasks.add_task(learner.train_iteration, request.epochs)
    return {"message": f"Training started in background for {request.epochs} epochs"}

@router.post("/predict")
def predict_unlabeled(background_tasks: BackgroundTasks):
    """
    Run prediction on all unlabeled samples.
    """
    learner = get_learner()
    background_tasks.add_task(learner.predict_unlabeled)
    return {"message": "Prediction started in background"}

@router.get("/candidates")
def get_candidates(limit: int = 10, strategy: str = "mix", seed: Optional[int] = None, max_bad_percent: Optional[float] = None):
    """
    Get top N candidates for labeling (most likely bad).
    """
    if strategy not in {"mix", "top", "low"}:
        raise HTTPException(status_code=400, detail="Invalid strategy, use 'mix', 'top' or 'low'")
    learner = get_learner()
    max_prob = None
    if strategy == "low":
        if max_bad_percent is None:
            max_bad_percent = 20.0
        if max_bad_percent < 0 or max_bad_percent > 100:
            raise HTTPException(status_code=400, detail="max_bad_percent must be between 0 and 100")
        max_prob = float(max_bad_percent) / 100.0

    candidates = learner.get_candidates(limit, strategy=strategy, seed=seed, max_prob=max_prob)
    return _sanitize_candidates(candidates, mark_missing_deleted=True)

@router.get("/low-candidates")
def get_low_candidates(max_bad_percent: float, page: int = 1):
    if max_bad_percent < 0 or max_bad_percent > 100:
        raise HTTPException(status_code=400, detail="max_bad_percent must be between 0 and 100")
    if page < 1:
        raise HTTPException(status_code=400, detail="page must be >= 1")

    learner = get_learner()
    page_size = 50
    max_prob = float(max_bad_percent) / 100.0
    all_candidates, _ = learner.get_low_candidates_page(max_prob=max_prob, page=1, page_size=100000000)
    sanitized = _sanitize_candidates(all_candidates, mark_missing_deleted=True)
    total = len(sanitized)
    total_pages = (int(total) + page_size - 1) // page_size if total > 0 else 0
    start = (int(page) - 1) * page_size
    end = min(total, start + page_size)
    result = sanitized[start:end] if start < total else []
    return {
        "items": result,
        "total": int(total),
        "page": int(page),
        "page_size": page_size,
        "total_pages": int(total_pages)
    }

@router.post("/extract-low")
def extract_low_candidates(request: ExtractLowRequest, background_tasks: BackgroundTasks):
    if request.max_bad_percent < 0 or request.max_bad_percent > 100:
        raise HTTPException(status_code=400, detail="max_bad_percent must be between 0 and 100")

    import datetime

    dest_dir = request.dest_dir
    if dest_dir is None or str(dest_dir).strip() == "":
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        dest_dir = os.path.join(DATA_DIR, "extracted_low", timestamp)

    learner = get_learner()
    max_prob = float(request.max_bad_percent) / 100.0
    background_tasks.add_task(learner.extract_low_candidates, max_prob, dest_dir, resolve_video_path)
    return {"message": f"Move started: max_bad_percent={request.max_bad_percent}, dest_dir={dest_dir}"}

@router.post("/extract-high")
def extract_high_candidates(request: ExtractHighRequest, background_tasks: BackgroundTasks):
    if request.min_bad_percent < 0 or request.min_bad_percent > 100:
        raise HTTPException(status_code=400, detail="min_bad_percent must be between 0 and 100")

    import datetime

    dest_dir = request.dest_dir
    if dest_dir is None or str(dest_dir).strip() == "":
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        dest_dir = os.path.join(DATA_DIR, "extracted_high", timestamp)

    learner = get_learner()
    min_prob = float(request.min_bad_percent) / 100.0
    background_tasks.add_task(learner.extract_high_candidates, min_prob, dest_dir, resolve_video_path)
    return {"message": f"Move started: min_bad_percent={request.min_bad_percent}, dest_dir={dest_dir}"}

from fastapi.responses import FileResponse

@router.get("/preview/{clip_id}")
def preview_video(clip_id: str):
    """
    Stream video file for preview.
    """
    learner = get_learner()
    dm = learner.dataset_manager
    dm.reload_metadata()

    meta = dm.metadata.get(clip_id)
    if meta is None:
        found = None
        for uid, m in dm.metadata.items():
            vp = m.get("video_path")
            if not vp:
                continue
            try:
                if os.path.splitext(os.path.basename(vp))[0] == clip_id:
                    found = m
                    break
            except Exception:
                continue
        if found is None:
            raise HTTPException(status_code=404, detail="Clip not found")
        meta = found

    video_path = meta.get("video_path")
    if not video_path:
        raise HTTPException(status_code=404, detail="Video file not found")
    resolved = resolve_video_path(video_path)
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"Video file not found on disk: {video_path}")
        
    return FileResponse(resolved, media_type="video/mp4")

@router.post("/label")
def label_sample(request: LabelRequest):
    """
    Submit a label for a sample.
    """
    learner = get_learner()
    learner.label_sample(request.clip_id, request.is_bad)
    return {"message": f"Sample {request.clip_id} labeled as {'bad' if request.is_bad else 'good'}"}

@router.post("/label/batch")
def batch_label_samples(request: BatchLabelRequest):
    """
    Submit labels for multiple samples in one request.
    """
    if not request.clip_ids:
        raise HTTPException(status_code=400, detail="No clip_ids provided")

    learner = get_learner()
    updated_count = learner.label_samples(request.clip_ids, request.is_bad)

    return {
        "message": f"Updated {updated_count} samples to {'bad' if request.is_bad else 'good'}",
        "updated_count": updated_count
    }

@router.post("/label/review-batch")
def review_batch_label_samples(request: ReviewBatchRequest):
    """
    Resolve the current review batch:
    selected items are labeled bad, unselected items are labeled good.
    """
    if not request.bad_clip_ids and not request.good_clip_ids:
        raise HTTPException(status_code=400, detail="No clip_ids provided")

    learner = get_learner()
    result = learner.label_review_batch(request.bad_clip_ids, request.good_clip_ids)

    return {
        "message": f"本批次已处理 {result['total_count']} 个样本，其中坏样本 {result['bad_count']} 个，好样本 {result['good_count']} 个",
        **result
    }

@router.post("/delete")
def delete_bad_samples():
    """
    Move bad samples to a separate directory organized by timestamp.
    """
    import datetime
    
    learner = get_learner()
    dm = learner.dataset_manager
    bad_samples = [k for k, v in dm.metadata.items() if v["status"] == "bad"]
    
    # Create a batch directory with current timestamp
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    deleted_dir = os.path.join(DATA_DIR, "deleted_clips", timestamp)
    os.makedirs(deleted_dir, exist_ok=True)
    
    count = 0
    for clip_id in bad_samples:
        video_path = dm.metadata[clip_id]["video_path"]
        if os.path.exists(video_path):
            filename = os.path.basename(video_path)
            new_path = os.path.join(deleted_dir, filename)
            try:
                os.rename(video_path, new_path)
                dm.metadata[clip_id]["video_path"] = new_path # Update path in metadata
                dm.metadata[clip_id]["status"] = "deleted" # Mark as deleted
                count += 1
            except Exception as e:
                print(f"Failed to move {video_path}: {e}")
                
    dm.save_metadata()
    return {"message": f"Moved {count} bad samples to {deleted_dir}"}

# Track last status to print only updates
last_status = None

@router.get("/status")
def get_status():
    """
    Get current stats.
    """
    global last_status
    learner = get_learner()
    dm = learner.dataset_manager
    dm.reload_metadata()
    total = len(dm.metadata)
    labeled = len([k for k, v in dm.metadata.items() if v["status"] != "unlabeled"])
    unlabeled = total - labeled
    
    current_status = {
        "total_samples": total,
        "labeled_samples": labeled,
        "unlabeled_samples": unlabeled
    }
    
    # Only print log if status changed
    if last_status != current_status:
        print(f"Status Update: {current_status}")
        last_status = current_status
        
    return current_status
