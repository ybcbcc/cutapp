import os
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..services.review_service import ClusterReviewService, BAD_SAMPLE_DATA_DIR, is_subpath


router = APIRouter(prefix="/cluster-review", tags=["Cluster Review"])
service = ClusterReviewService(data_dir=BAD_SAMPLE_DATA_DIR)


class LoadClustersRequest(BaseModel):
    cluster_dir: str = Field(..., description="聚类结果目录")
    preview_limit: int = Field(6, ge=1, le=12, description="每类预览视频数量")


class ApplyReviewRequest(BaseModel):
    cluster_dir: str = Field(..., description="聚类结果目录")
    trash_dir: str = Field(..., description="废弃目录根目录")
    selected_clusters: List[str] = Field(default_factory=list)
    mode: Literal["keep_selected", "discard_selected"] = "keep_selected"


class RepairBatchRequest(BaseModel):
    batch_dir: str = Field(..., description="已移动到废弃目录的批次目录")


@router.post("/load")
def load_clusters(request: LoadClustersRequest):
    if not os.path.isdir(request.cluster_dir):
        raise HTTPException(status_code=400, detail="聚类结果目录不存在")
    try:
        return service.load_clusters(request.cluster_dir, request.preview_limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/apply")
def apply_review(request: ApplyReviewRequest, background_tasks: BackgroundTasks):
    if not os.path.isdir(request.cluster_dir):
        raise HTTPException(status_code=400, detail="聚类结果目录不存在")
    if request.mode == "discard_selected" and not request.selected_clusters:
        raise HTTPException(status_code=400, detail="请至少选择一个聚类")

    cluster_dir = Path(request.cluster_dir).resolve()
    trash_dir = Path(request.trash_dir).resolve()
    if is_subpath(trash_dir, cluster_dir):
        raise HTTPException(status_code=400, detail="废弃目录不能位于聚类结果目录内部")

    task_id = service.create_task(request.model_dump())
    background_tasks.add_task(service.run_task, task_id)
    return {
        "message": "聚类结果筛选任务已启动",
        "task_id": task_id,
        "status": service.get_task(task_id),
    }


@router.post("/repair")
def repair_batch(request: RepairBatchRequest):
    if not os.path.isdir(request.batch_dir):
        raise HTTPException(status_code=400, detail="废弃批次目录不存在")
    try:
        return service.repair_batch(request.batch_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
