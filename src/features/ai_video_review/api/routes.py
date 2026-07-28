import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..services.review_service import AIVideoReviewService
from ..services.score_removal_service import AIVideoScoreRemovalService, BAD_SAMPLE_DATA_DIR, is_subpath


router = APIRouter(prefix="/ai-video-review", tags=["AI Video Review"])
service = AIVideoReviewService()
score_removal_service = AIVideoScoreRemovalService(data_dir=BAD_SAMPLE_DATA_DIR)


class StartReviewRequest(BaseModel):
    source_dir: str = Field(..., description="待评价视频根目录")
    recursive: bool = Field(True, description="是否递归扫描子目录")
    output_dir: str = Field("", description="结果输出根目录，可为空")
    resume_output_dir: str = Field("", description="断点续跑结果目录，可为空；填写后继续写入该目录")
    score_threshold: int = Field(80, ge=0, le=100, description="符合阈值")
    max_files: int = Field(0, ge=0, le=20000, description="单次最大处理数量，0 表示不限制")
    delay_every_n_videos: int = Field(0, ge=0, le=5000, description="每处理多少个视频后延迟一次，0 表示不启用")
    delay_minutes: int = Field(0, ge=0, le=1440, description="每次延迟分钟数，0 表示不启用")


class StartScoreRemovalRequest(BaseModel):
    review_result_path: str = Field(..., description="评价结果目录或 review_result.json 文件路径")
    trash_dir: str = Field(..., description="废弃目录根目录")
    min_score: int = Field(0, ge=0, le=100, description="移除评分下限，包含边界")
    max_score: int = Field(100, ge=0, le=100, description="移除评分上限，包含边界")


class PreviewScoreRemovalRequest(BaseModel):
    review_result_path: str = Field(..., description="评价结果目录或 review_result.json 文件路径")
    min_score: int = Field(0, ge=0, le=100, description="预览评分下限，包含边界")
    max_score: int = Field(100, ge=0, le=100, description="预览评分上限，包含边界")


@router.post("/start")
def start_review(request: StartReviewRequest, background_tasks: BackgroundTasks):
    if not os.path.isdir(request.source_dir):
        raise HTTPException(status_code=400, detail="视频目录不存在")
    if request.resume_output_dir and not os.path.isdir(request.resume_output_dir):
        raise HTTPException(status_code=400, detail="断点续跑目录不存在")
    if (request.delay_every_n_videos == 0) != (request.delay_minutes == 0):
        raise HTTPException(status_code=400, detail="启用延迟配置时，必须同时提供每执行 N 个视频数和延迟分钟数")

    task_id = service.create_task(request.model_dump())
    background_tasks.add_task(service.run_task, task_id)
    return {
        "message": "AI 视频唯美评价任务已启动",
        "task_id": task_id,
        "status": service.get_task(task_id),
    }


@router.post("/score-removal/start")
def start_score_removal(request: StartScoreRemovalRequest, background_tasks: BackgroundTasks):
    review_result_path = Path(request.review_result_path).resolve()
    if review_result_path.is_dir():
        review_result_path = review_result_path / "review_result.json"
    if not review_result_path.exists():
        raise HTTPException(status_code=400, detail="评价结果目录或 review_result.json 文件不存在")
    if request.min_score > request.max_score:
        raise HTTPException(status_code=400, detail="评分下限不能大于评分上限")

    review_dir = review_result_path.parent
    trash_dir = Path(request.trash_dir).resolve()
    if is_subpath(trash_dir, review_dir):
        raise HTTPException(status_code=400, detail="废弃目录不能位于评价结果目录内部")

    task_id = score_removal_service.create_task(request.model_dump())
    background_tasks.add_task(score_removal_service.run_task, task_id)
    return {
        "message": "按 AI 评分范围移除任务已启动",
        "task_id": task_id,
        "status": score_removal_service.get_task(task_id),
    }


@router.post("/score-removal/preview")
def preview_score_removal(request: PreviewScoreRemovalRequest):
    review_result_path = Path(request.review_result_path).resolve()
    if review_result_path.is_dir():
        review_result_path = review_result_path / "review_result.json"
    if not review_result_path.exists():
        raise HTTPException(status_code=400, detail="评价结果目录或 review_result.json 文件不存在")
    if request.min_score > request.max_score:
        raise HTTPException(status_code=400, detail="评分下限不能大于评分上限")

    try:
        preview = score_removal_service.build_preview(
            review_result_path=str(review_result_path),
            min_score=request.min_score,
            max_score=request.max_score,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "message": "待移除视频预览已生成",
        **preview,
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


@router.get("/score-removal/status")
def get_score_removal_status(task_id: Optional[str] = None):
    task = score_removal_service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到对应任务")
    return task


@router.get("/score-removal/result")
def get_score_removal_result(task_id: Optional[str] = None):
    task = score_removal_service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="未找到对应任务")
    if task["status"] not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="任务尚未完成")
    return task
