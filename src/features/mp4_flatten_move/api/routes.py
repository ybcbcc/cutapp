import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..services.move_service import MP4FlattenMoveService


router = APIRouter(prefix="/mp4-flatten-move", tags=["MP4 Flatten Move"])
service = MP4FlattenMoveService()


class StartMoveRequest(BaseModel):
    source_dir: str = Field(..., description="待扫描的输入目录")
    output_dir: str = Field(..., description="扁平输出目录")


@router.post("/start")
def start_task(request: StartMoveRequest, background_tasks: BackgroundTasks):
    if not os.path.isdir(request.source_dir):
        raise HTTPException(status_code=400, detail="输入目录不存在")

    output_dir = str(request.output_dir).strip()
    if not output_dir:
        raise HTTPException(status_code=400, detail="请输入输出目录")

    task_id = service.create_task(request.model_dump())
    background_tasks.add_task(service.run_task, task_id)
    return {
        "message": "MP4 扁平搬移任务已启动",
        "task_id": task_id,
        "status": service.get_task(task_id),
    }


@router.get("/status")
def get_status(task_id: Optional[str] = None):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到对应任务")
    return task


@router.get("/result")
def get_result(task_id: Optional[str] = None):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到对应任务")
    if task["status"] not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="任务尚未完成")
    return task
