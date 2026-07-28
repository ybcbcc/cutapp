import os
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..services.clustering_service import BAD_SAMPLE_DATA_DIR, VideoClusteringService


router = APIRouter(prefix="/video-clustering", tags=["Video Clustering"])
service = VideoClusteringService(data_dir=BAD_SAMPLE_DATA_DIR)


class StartClusteringRequest(BaseModel):
    source_dir: str = Field(..., description="待聚类视频根目录")
    output_dir: str = Field(..., description="聚类结果输出根目录")
    cluster_count: int = Field(10, ge=1, le=999, description="聚类数量")
    output_mode: Literal["copy", "move"] = "copy"


class MissingFeatureDecisionRequest(BaseModel):
    task_id: str = Field(..., description="聚类任务 ID")
    keep_missing_feature_videos: bool = Field(..., description="是否保留找不到特征的视频")


@router.post("/start")
def start_clustering(request: StartClusteringRequest, background_tasks: BackgroundTasks):
    if not os.path.isdir(request.source_dir):
        raise HTTPException(status_code=400, detail="视频源目录不存在")

    output_parent = os.path.dirname(request.output_dir) or request.output_dir
    if output_parent and not os.path.exists(output_parent):
        raise HTTPException(status_code=400, detail="聚类结果输出目录的父目录不存在")

    task_id = service.create_task(request.model_dump())
    background_tasks.add_task(service.run_task, task_id)
    return {
        "message": "聚类任务已启动",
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


@router.post("/missing-feature-decision")
def apply_missing_feature_decision(request: MissingFeatureDecisionRequest, background_tasks: BackgroundTasks):
    task = service.get_task(request.task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到对应任务")
    if task.get("status") != "awaiting_missing_feature_decision":
        raise HTTPException(status_code=400, detail="当前任务不处于等待缺特征视频处理决策状态")

    background_tasks.add_task(
        service.apply_missing_feature_decision,
        request.task_id,
        request.keep_missing_feature_videos,
    )
    return {
        "message": "缺特征视频处理任务已启动",
        "task_id": request.task_id,
        "status": service.get_task(request.task_id),
    }
