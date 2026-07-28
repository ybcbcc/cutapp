from __future__ import annotations

import re
import socket
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from core.fs.jsonio import read_json
from core.fs.path_safety import is_subpath
from features.mobile_workflow.services import (
    MOBILE_OUTPUT_ROOT,
    MOBILE_REVIEW_PREVIEW_VERSION,
    MobileLibraryBrowser,
    MobileLibraryError,
    MobileWorkflowError,
    MobileWorkflowPreviewError,
    MobileWorkflowService,
    TERMINAL_STATUSES,
)


router = APIRouter()
library_browser = MobileLibraryBrowser()
workflow_service = MobileWorkflowService(library_browser=library_browser)
TASK_ID_RE = re.compile(r"^[0-9a-f]{12}$")


class StartMobileWorkflowRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    artist: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=40)
    song_id: str = Field(min_length=1, max_length=300)
    video_library_dir: str = Field(min_length=1, max_length=2000)
    selected_libraries: list[str] = Field(min_length=1, max_length=200)
    candidate_limit: int = Field(default=30, ge=1, le=30)
    review_lyric_segments: bool = True
    overwrite: bool = False
    timeout: float = Field(default=60.0, ge=3.0, le=120.0)


class LockCandidateRequest(BaseModel):
    line_num: int = Field(ge=0)
    candidate_id: str = Field(min_length=1, max_length=80)


class CompleteReviewRequest(BaseModel):
    selections: list[LockCandidateRequest] = Field(min_length=1, max_length=2000)
    deletions: list[LockCandidateRequest] = Field(default_factory=list, max_length=2000)
    confirmed_deletions: bool = False
    commit_id: str | None = Field(default=None, min_length=1, max_length=80)


class DeleteCandidateRequest(BaseModel):
    line_num: int = Field(ge=0)
    candidate_id: str = Field(min_length=1, max_length=80)
    confirmed: bool = False

class SelectFirstRemainingResponse(BaseModel):
    ok: bool
    selected_count: int = Field(ge=0)
    selected_line_nums: list[int]
    reviewed_count: int = Field(ge=0)
    total_lines: int = Field(ge=0)
    all_confirmed: bool
    review: dict



class LyricReviewLineRequest(BaseModel):
    original_line_num: int = Field(ge=1)
    segments: list[str] = Field(min_length=1, max_length=80)


class CompleteLyricReviewRequest(BaseModel):
    lines: list[LyricReviewLineRequest] = Field(min_length=1, max_length=2000)


class CompleteSegmentReviewRequest(BaseModel):
    start_time: float = Field(ge=0)
    end_time: float = Field(gt=0)
    request_id: str | None = Field(default=None, min_length=1, max_length=80)


def _with_video_url(task: dict) -> dict:
    response = dict(task)
    if response.get("status") == "completed":
        response.setdefault("phase", "completed")
        response.setdefault("progress_percent", 100.0)
        response.setdefault("message", "成片已生成，可在手机上预览或下载")
    if response.get("final_video_path"):
        response["final_video_url"] = f"/api/mobile/workflows/{response['task_id']}/video"
    return response


def _schedule_recovered_task(task: dict | None, background_tasks: BackgroundTasks) -> None:
    if not task:
        return
    task_id = str(task.get("task_id") or "")
    action = workflow_service.claim_recovery(task_id)
    if action == "matching":
        background_tasks.add_task(workflow_service.continue_after_segment, task_id)
    elif action == "composing":
        background_tasks.add_task(workflow_service.resume_task, task_id)


def _manifest_for_task(task_id: str) -> dict:
    if not TASK_ID_RE.fullmatch(task_id):
        return {}
    manifest_path = MOBILE_OUTPUT_ROOT / task_id / "manifest.json"
    payload = read_json(manifest_path, default={})
    return payload if isinstance(payload, dict) else {}


@router.get("/api/mobile/health")
def mobile_health() -> dict:
    # This endpoint is deliberately public so the Android client can verify
    # that it reached a CutPilot server before pairing. Keep the response
    # minimal: hostnames and runtime details are not needed for that check.
    return {"ok": True}


@router.get("/api/mobile/system")
def mobile_system() -> dict:
    return {
        "ok": True,
        "server_name": socket.gethostname(),
        "output_root": str(MOBILE_OUTPUT_ROOT.resolve()),
        "features": [
            "song_search",
            "library_browser",
            "library_selection",
            "semantic_match",
            "candidate_review",
            "compose",
            "preview",
        ],
    }


@router.get("/api/mobile/library/browse")
def browse_mobile_library(path: str | None = None) -> dict:
    try:
        return library_browser.browse(path)
    except MobileLibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/mobile/library/sources")
def list_mobile_library_sources(path: str) -> dict:
    try:
        return library_browser.list_sources(path)
    except MobileLibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/mobile/library/default")
def default_mobile_library() -> dict:
    try:
        return library_browser.default_selection()
    except MobileLibraryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/mobile/workflows/start", status_code=202)
def start_mobile_workflow(
    request: StartMobileWorkflowRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    latest = workflow_service.get_task()
    if latest and latest.get("status") not in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="已有工作流正在执行或等待审核，请先完成或停止")
    request_data = request.model_dump() if hasattr(request, "model_dump") else request.dict()
    try:
        validated_request = workflow_service._validate_request(request_data)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    task_id = workflow_service.create_task(validated_request)
    background_tasks.add_task(workflow_service.run_task, task_id)
    task = workflow_service.get_task(task_id)
    return _with_video_url(task or {"task_id": task_id, "status": "queued"})


@router.get("/api/mobile/workflows/latest")
def latest_mobile_workflow(background_tasks: BackgroundTasks) -> dict:
    task = workflow_service.get_task()
    if task is None:
        recent_outputs = workflow_service.list_recent_outputs(1)
        task = recent_outputs[0] if recent_outputs else None
    _schedule_recovered_task(task, background_tasks)
    return {"task": _with_video_url(task) if task else None}


@router.get("/api/mobile/workflows/{task_id}")
def get_mobile_workflow(task_id: str, background_tasks: BackgroundTasks) -> dict:
    task = workflow_service.get_task(task_id)
    if task is None:
        historical = _manifest_for_task(task_id)
        if historical:
            return _with_video_url(historical)
        raise HTTPException(status_code=404, detail="工作流任务不存在")
    _schedule_recovered_task(task, background_tasks)
    return _with_video_url(task)


@router.post("/api/mobile/workflows/{task_id}/cancel")
def cancel_mobile_workflow(task_id: str) -> dict:
    task = workflow_service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="工作流任务不存在")
    accepted = workflow_service.cancel_task(task_id)
    return {"ok": accepted, "task": _with_video_url(workflow_service.get_task(task_id) or task)}


@router.get("/api/mobile/workflows/{task_id}/lyrics-review")
def get_mobile_workflow_lyrics_review(task_id: str) -> dict:
    try:
        return workflow_service.get_lyrics_review(task_id)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/api/mobile/workflows/{task_id}/lyrics-review/complete",
    status_code=202,
)
def complete_mobile_workflow_lyrics_review(
    task_id: str,
    request: CompleteLyricReviewRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    lines = [
        item.model_dump() if hasattr(item, "model_dump") else item.dict()
        for item in request.lines
    ]
    try:
        task = workflow_service.confirm_lyrics_review(task_id, lines)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background_tasks.add_task(workflow_service.continue_after_lyrics, task_id)
    return {"ok": True, "task": _with_video_url(task)}


@router.get("/api/mobile/workflows/{task_id}/segment-review")
def get_mobile_workflow_segment_review(task_id: str) -> dict:
    try:
        return workflow_service.get_segment_review(task_id)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/api/mobile/workflows/{task_id}/segment-review/complete",
    status_code=202,
)
def complete_mobile_workflow_segment_review(
    task_id: str,
    request: CompleteSegmentReviewRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    try:
        task = workflow_service.confirm_segment_review(
            task_id,
            request.start_time,
            request.end_time,
            request.request_id,
        )
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not task.get("segment_commit_replayed"):
        background_tasks.add_task(workflow_service.continue_after_segment, task_id)
    return {
        "ok": True,
        "task": _with_video_url(task),
        "segment": {
            "start_time": task.get("segment_start_seconds"),
            "end_time": task.get("segment_end_seconds"),
            "duration_seconds": task.get("segment_duration_seconds"),
        },
    }


@router.api_route(
    "/api/mobile/workflows/{task_id}/source-audio",
    methods=["GET", "HEAD"],
)
def mobile_workflow_source_audio(task_id: str) -> FileResponse:
    try:
        path = workflow_service.get_source_audio_path(task_id)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="audio/mpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get("/api/mobile/workflows/{task_id}/review")
def get_mobile_workflow_review(task_id: str) -> dict:
    try:
        return workflow_service.get_review(task_id)
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/mobile/workflows/{task_id}/review/lock")
def lock_mobile_workflow_candidate(task_id: str, request: LockCandidateRequest) -> dict:
    try:
        result = workflow_service.lock_candidate(task_id, request.line_num, request.candidate_id)
        return {"ok": True, **result}
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.post(
    "/api/mobile/workflows/{task_id}/review/select-first-remaining",
    response_model=SelectFirstRemainingResponse,
)
def select_first_remaining_mobile_workflow_candidates(task_id: str) -> dict:
    try:
        result = workflow_service.select_first_remaining_candidates(task_id)
        return {"ok": True, **result}
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



@router.post("/api/mobile/workflows/{task_id}/review/delete")
def delete_mobile_workflow_candidate(task_id: str, request: DeleteCandidateRequest) -> dict:
    if not request.confirmed:
        raise HTTPException(status_code=400, detail="删除候选视频前必须明确确认")
    try:
        result = workflow_service.delete_candidate(
            task_id,
            request.line_num,
            request.candidate_id,
            confirmed=request.confirmed,
        )
        return {"ok": True, **result}
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/mobile/workflows/{task_id}/review/complete", status_code=202)
def complete_mobile_workflow_review(
    task_id: str,
    background_tasks: BackgroundTasks,
    request: CompleteReviewRequest | None = None,
) -> dict:
    selections = None
    deletions = None
    confirmed_deletions = False
    if request is not None:
        selections = [
            item.model_dump() if hasattr(item, "model_dump") else item.dict()
            for item in request.selections
        ]
        deletions = [
            item.model_dump() if hasattr(item, "model_dump") else item.dict()
            for item in request.deletions
        ]
        confirmed_deletions = request.confirmed_deletions
    try:
        task = workflow_service.complete_review(
            task_id,
            selections,
            deletions=deletions,
            confirmed_deletions=confirmed_deletions,
            commit_id=request.commit_id if request is not None else None,
        )
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if task.get("review_resume_required") and workflow_service.claim_review_resume(task_id):
        background_tasks.add_task(workflow_service.resume_task, task_id)
    return {"ok": True, "task": _with_video_url(task)}


@router.api_route(
    "/api/mobile/workflows/{task_id}/review/{line_num}/candidates/{candidate_id}/video",
    methods=["GET", "HEAD"],
)
def mobile_workflow_candidate_video(task_id: str, line_num: int, candidate_id: str) -> FileResponse:
    try:
        path = workflow_service.get_candidate_preview_path(
            task_id,
            line_num,
            candidate_id,
        )
    except MobileWorkflowPreviewError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MobileWorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path,
        media_type="video/mp4",
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-CutPilot-Preview-Version": str(MOBILE_REVIEW_PREVIEW_VERSION),
        },
    )


@router.get("/api/mobile/workflows/{task_id}/video")
def mobile_workflow_video(task_id: str) -> FileResponse:
    task = workflow_service.get_task(task_id) or _manifest_for_task(task_id)
    path = Path(str(task.get("final_video_path") or "")).expanduser().resolve()
    if not task or not path.is_file() or not is_subpath(path, MOBILE_OUTPUT_ROOT):
        raise HTTPException(status_code=404, detail="成片文件不存在")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@router.get("/api/mobile/outputs")
def recent_mobile_outputs(limit: int = 12) -> dict:
    items = []
    for item in workflow_service.list_recent_outputs(limit):
        public_item = dict(item)
        public_item["final_video_url"] = f"/api/mobile/workflows/{item['task_id']}/video"
        items.append(public_item)
    return {"items": items}


__all__ = [
    "DeleteCandidateRequest",
    "CompleteSegmentReviewRequest",
    "LockCandidateRequest",
    "SelectFirstRemainingResponse",
    "StartMobileWorkflowRequest",
    "library_browser",
    "router",
    "workflow_service",
]
