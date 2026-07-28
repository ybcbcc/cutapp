import os

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

from ..services.detector import process_videos


router = APIRouter(prefix="/subtitle-detection", tags=["Subtitle Detection"])


class ProcessRequest(BaseModel):
    input_dir: str
    output_dir: str
    max_workers: int = 4


PROCESSING_STATUSES = {"starting", "running", "stopping"}

current_status = {
    "status": "idle",
    "total": 0,
    "processed": 0,
    "moved": 0,
    "current_file": "",
    "error": None,
    "stop_requested": False,
}


def update_status(new_status: dict):
    current_status.update(new_status)


def should_stop() -> bool:
    return bool(current_status.get("stop_requested"))


@router.post("/process")
async def start_process(request: ProcessRequest, background_tasks: BackgroundTasks):
    """Start the subtitle detection and move process in the background."""
    if current_status["status"] in PROCESSING_STATUSES:
        raise HTTPException(status_code=400, detail="A task is already running")

    if not os.path.exists(request.input_dir):
        raise HTTPException(status_code=400, detail="Input directory does not exist")

    update_status(
        {
            "status": "starting",
            "total": 0,
            "processed": 0,
            "moved": 0,
            "current_file": "",
            "error": None,
            "stop_requested": False,
        }
    )

    background_tasks.add_task(
        process_videos,
        request.input_dir,
        request.output_dir,
        update_status,
        request.max_workers,
        should_stop,
    )

    return {"message": "Processing started", "status": current_status}


@router.get("/status")
async def get_status():
    """Get the current processing status."""
    return current_status


@router.post("/stop")
async def stop_process():
    """Request the current subtitle detection process to stop gracefully."""
    if current_status["status"] in {"starting", "running"}:
        update_status(
            {
                "status": "stopping",
                "stop_requested": True,
                "current_file": "Stopping after current batch...",
            }
        )
        return {"message": "Stop requested", "status": current_status}

    if current_status["status"] == "stopping":
        return {"message": "Stop already requested", "status": current_status}

    return {"message": "No task running", "status": current_status}