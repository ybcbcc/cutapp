import csv
import json
import os
import shutil
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.tasking import InMemoryTaskStore
from core.ai import (
    ArkProviderError,
    ArkResponseFormatError,
    extract_message_content,
    parse_json_content,
)
from core.media.ffmpeg import extract_frames, get_video_duration
from .review_ai_client import call_review_ai, require_ark_review_config


SUPPORTED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".flv",
    ".wmv",
    ".m4v",
    ".webm",
}

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ai_video_review"

REVIEW_PROMPT = """请根据提供的多张同一视频的抽帧图片，判断该视频是否适合用于“二次元歌曲混剪视频”的唯美向画面素材筛选。

请重点关注：
1. 画面是否具有唯美感、氛围感、意境感。多给出视频不符合的原因，哪怕很完美也要调一些问题出来，不能存在太完美的视频
2. 画面如果是静态，变化比较小，就要关注画面是否唯美或画面是否是人的日常场景
3. 画面如果是动态，变化比较大，就要关注画面是否适合情绪表达（愤怒、暴躁不要）
4. 不要有日常对话的场景，除非是难过悲伤或者是开心
5. 是否存在破坏唯美感的因素，如模糊、噪点、水印、字幕干扰、构图杂乱、内容低俗、暴力惊悚、过于日常平淡等。
6. 是否存在画面变化太快会很突兀
7. 是否存在战斗场面
8. 关注视频是否传递一种意境（舒适、开心或悲伤）
9. 是否存在远景人物占比较小的问题
10. 是否存在图片多帧无变化的情况
11.是否存在多帧为黑白帧问题
12.不用在乎人物是否占比过多，人物也会传递唯美意境

输出要求：
1. 只返回标准 JSON，不要包含 Markdown 代码块，不要有任何解释性前后缀。
2. JSON 必须包含以下字段：
{
  "review_label": "matched|unmatched|manual_review",
  "score": 0,
  "reason_summary": "一句中文简述",
  "reasons": ["原因1", "原因2"],
  "risk_flags": ["风险1", "风险2"],
  "style_tags": ["标签1", "标签2"]
}
3. `review_label` 含义：
   - matched：明显符合唯美向二次元歌曲混剪要求
   - unmatched：明显不符合
   - manual_review：边界情况，建议人工复核
4. `score` 必须是 0 到 100 的整数。
5. `reasons`、`risk_flags`、`style_tags` 必须是数组；没有内容时返回空数组。
6. 请尽量简洁、稳定、结构化。"""


def is_subpath(path: Path, parent: Path) -> bool:
    try:
        return Path(os.path.commonpath([str(path), str(parent)])) == parent
    except ValueError:
        return False


def _safe_list(value) -> List[str]:
    if isinstance(value, list):
        result = []
        for item in value:
            text = str(item).strip()
            if text:
                result.append(text)
        return result
    return []


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(round(float(value)))
    except Exception:
        return default


def _clamp_score(score: int) -> int:
    return max(0, min(100, int(score)))


def _label_from_score(score: int, score_threshold: int) -> str:
    manual_threshold = max(0, score_threshold - 20)
    if score >= score_threshold:
        return "matched"
    if score >= manual_threshold:
        return "manual_review"
    return "unmatched"


def _normalize_video_path(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except Exception:
        return str(Path(path))


class AIVideoReviewService:
    def __init__(self):
        self._task_store = InMemoryTaskStore()

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        score_threshold = _clamp_score(request_data.get("score_threshold", 80))
        max_files = int(request_data.get("max_files") or 0)
        delay_every_n_videos = int(request_data.get("delay_every_n_videos") or 0)
        delay_minutes = int(request_data.get("delay_minutes") or 0)
        resume_output_dir = str(request_data.get("resume_output_dir") or "").strip()
        output_root_dir = request_data.get("output_dir") or str(DEFAULT_OUTPUT_DIR)
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "任务已创建，等待执行",
            "source_dir": request_data["source_dir"],
            "recursive": bool(request_data.get("recursive", True)),
            "output_root_dir": output_root_dir,
            "output_dir": None,
            "resume_output_dir": resume_output_dir,
            "resumed_from_checkpoint": False,
            "skipped_existing_videos": 0,
            "score_threshold": score_threshold,
            "max_files": max_files,
            "delay_every_n_videos": max(0, delay_every_n_videos),
            "delay_minutes": max(0, delay_minutes),
            "total_videos": 0,
            "processed_videos": 0,
            "completed_videos": 0,
            "matched_videos": 0,
            "unmatched_videos": 0,
            "manual_review_videos": 0,
            "failed_videos": 0,
            "average_score": 0.0,
            "progress_percent": 0.0,
            "review_result_json": None,
            "review_result_csv": None,
            "failed_json": None,
            "task_meta_json": None,
            "results": [],
            "failed_items": [],
            "logs": [],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "started_at": None,
            "finished_at": None,
            "duration_seconds": None,
        }
        task_id = self._task_store.create_task(task)
        self._append_log(task_id, "任务已创建")
        return task_id

    def get_task(self, task_id: Optional[str] = None) -> Optional[dict]:
        return self._task_store.get_task(task_id)

    def _safe_read_json(self, file_path: Path, default):
        try:
            if not file_path.exists():
                return default
            return json.loads(file_path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write_json_atomic(self, file_path: Path, data):
        tmp_path = file_path.with_suffix(file_path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, file_path)

    def _compute_stats(self, results: List[dict], failed_items: List[dict]) -> Dict[str, float]:
        matched_videos = sum(1 for item in results if item.get("review_label") == "matched")
        unmatched_videos = sum(1 for item in results if item.get("review_label") == "unmatched")
        manual_review_videos = sum(1 for item in results if item.get("review_label") == "manual_review")
        average_score = round(sum(item.get("score", 0) for item in results) / len(results), 2) if results else 0.0
        return {
            "matched_videos": matched_videos,
            "unmatched_videos": unmatched_videos,
            "manual_review_videos": manual_review_videos,
            "failed_videos": len(failed_items),
            "average_score": average_score,
        }

    def _load_checkpoint(self, output_dir: Path) -> Tuple[List[dict], List[dict], dict]:
        review_result_json = output_dir / "review_result.json"
        failed_json = output_dir / "failed_files.json"
        task_meta_json = output_dir / "task_meta.json"
        review_data = self._safe_read_json(review_result_json, {})
        failed_items = self._safe_read_json(failed_json, [])
        task_meta = self._safe_read_json(task_meta_json, {})
        results = review_data.get("results") if isinstance(review_data, dict) else []
        if not isinstance(results, list):
            results = []
        if not isinstance(failed_items, list):
            failed_items = []
        if not isinstance(task_meta, dict):
            task_meta = {}
        return results, failed_items, task_meta

    def _write_summary_files(
        self,
        task_id: str,
        output_dir: Path,
        source_dir: Path,
        score_threshold: int,
        results: List[dict],
        failed_items: List[dict],
        status: str,
        recursive: bool,
        total_videos: int,
        processed_videos: int,
        max_files: int,
        delay_every_n_videos: int,
        delay_minutes: int,
        resumed_from_checkpoint: bool,
        skipped_existing_videos: int,
    ) -> Dict[str, str]:
        review_result_json = output_dir / "review_result.json"
        review_result_csv = output_dir / "review_result.csv"
        failed_json = output_dir / "failed_files.json"
        task_meta_json = output_dir / "task_meta.json"
        stats = self._compute_stats(results, failed_items)

        summary = {
            "task_id": task_id,
            "status": status,
            "source_dir": str(source_dir),
            "result_dir": str(output_dir),
            "score_threshold": score_threshold,
            "total_videos": total_videos,
            "processed_videos": processed_videos,
            "success_videos": len(results),
            "failed_videos": len(failed_items),
            "matched_videos": stats["matched_videos"],
            "unmatched_videos": stats["unmatched_videos"],
            "manual_review_videos": stats["manual_review_videos"],
            "average_score": stats["average_score"],
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "results": results,
        }
        task_meta = {
            "task_id": task_id,
            "status": status,
            "source_dir": str(source_dir),
            "result_dir": str(output_dir),
            "score_threshold": score_threshold,
            "recursive": recursive,
            "max_files": max_files,
            "delay_every_n_videos": delay_every_n_videos,
            "delay_minutes": delay_minutes,
            "total_videos": total_videos,
            "processed_videos": processed_videos,
            "success_videos": len(results),
            "failed_videos": len(failed_items),
            "resumed_from_checkpoint": resumed_from_checkpoint,
            "skipped_existing_videos": skipped_existing_videos,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }

        self._write_json_atomic(review_result_json, summary)
        self._write_json_atomic(failed_json, failed_items)
        self._write_json_atomic(task_meta_json, task_meta)

        fieldnames = [
            "video_path",
            "relative_path",
            "file_name",
            "duration",
            "review_label",
            "score",
            "reason_summary",
            "reasons",
            "risk_flags",
            "style_tags",
            "review_status",
        ]
        with open(review_result_csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for item in results:
                row = dict(item)
                row["reasons"] = " | ".join(item.get("reasons") or [])
                row["risk_flags"] = " | ".join(item.get("risk_flags") or [])
                row["style_tags"] = " | ".join(item.get("style_tags") or [])
                row.pop("model_output", None)
                writer.writerow(row)

        return {
            "review_result_json": str(review_result_json),
            "review_result_csv": str(review_result_csv),
            "failed_json": str(failed_json),
            "task_meta_json": str(task_meta_json),
        }

    def run_task(self, task_id: str):
        task = self.get_task(task_id)
        if not task:
            return

        started_at = datetime.now()
        source_dir = Path(task["source_dir"]).resolve()
        output_root_dir = Path(task["output_root_dir"]).resolve()
        resume_output_dir_raw = str(task.get("resume_output_dir") or "").strip()
        output_dir: Optional[Path] = None
        results: List[dict] = []
        failed_items: List[dict] = []
        total_videos = 0
        processed_videos = 0
        resumed_from_checkpoint = False
        skipped_existing_videos = 0
        delay_every_n_videos = max(0, int(task.get("delay_every_n_videos") or 0))
        delay_minutes = max(0, int(task.get("delay_minutes") or 0))
        summary_paths = {
            "review_result_json": None,
            "review_result_csv": None,
            "failed_json": None,
            "task_meta_json": None,
        }
        try:
            self._update_task(
                task_id,
                status="running",
                phase="scanning",
                message="正在扫描视频目录",
                started_at=started_at.isoformat(timespec="seconds"),
                progress_percent=5.0,
            )

            review_ai_config = require_ark_review_config()
            model_id = review_ai_config.model_id
            api_key = review_ai_config.api_key
            base_url = review_ai_config.base_url
            protocol = review_ai_config.protocol

            if resume_output_dir_raw:
                output_dir = Path(resume_output_dir_raw).resolve()
                output_dir.mkdir(parents=True, exist_ok=True)
                results, failed_items, task_meta = self._load_checkpoint(output_dir)
                resumed_from_checkpoint = bool(results or failed_items or task_meta)
                if task_meta.get("source_dir"):
                    checkpoint_source_dir = Path(str(task_meta["source_dir"])).resolve()
                    if checkpoint_source_dir != source_dir:
                        raise ValueError("断点续跑目录对应的原始视频目录与当前输入目录不一致")
            else:
                output_dir = output_root_dir / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                output_dir.mkdir(parents=True, exist_ok=True)

            stats = self._compute_stats(results, failed_items)
            processed_videos = len(results) + len(failed_items)
            self._update_task(task_id, output_dir=str(output_dir))
            self._append_log(
                task_id,
                f"扫描配置 source_dir={source_dir} recursive={bool(task['recursive'])} output_root_dir={output_root_dir} output_dir={output_dir}",
            )
            if resumed_from_checkpoint:
                self._append_log(
                    task_id,
                    f"检测到断点续跑数据，已恢复成功 {len(results)} 条、失败 {len(failed_items)} 条",
                )
                self._update_task(
                    task_id,
                    resumed_from_checkpoint=True,
                    completed_videos=len(results),
                    matched_videos=stats["matched_videos"],
                    unmatched_videos=stats["unmatched_videos"],
                    manual_review_videos=stats["manual_review_videos"],
                    failed_videos=len(failed_items),
                    average_score=stats["average_score"],
                    results=results,
                    failed_items=failed_items,
                )

            video_files = self._scan_videos(
                source_dir=source_dir,
                recursive=bool(task["recursive"]),
                skip_dir=output_dir,
            )
            if task["max_files"] > 0:
                video_files = video_files[: task["max_files"]]
                self._append_log(task_id, f"已按最大处理数量限制截取前 {len(video_files)} 个视频")

            processed_paths = {
                _normalize_video_path(item.get("video_path", ""))
                for item in results + failed_items
                if item.get("video_path")
            }
            pending_video_files = [path for path in video_files if _normalize_video_path(path) not in processed_paths]
            skipped_existing_videos = len(video_files) - len(pending_video_files)
            total_videos = len(video_files)
            self._update_task(
                task_id,
                total_videos=total_videos,
                processed_videos=processed_videos,
                completed_videos=len(results),
                matched_videos=stats["matched_videos"],
                unmatched_videos=stats["unmatched_videos"],
                manual_review_videos=stats["manual_review_videos"],
                failed_videos=len(failed_items),
                average_score=stats["average_score"],
                skipped_existing_videos=skipped_existing_videos,
                message=f"扫描完成，共发现 {total_videos} 个视频",
                progress_percent=12.0 if total_videos == 0 else round(15.0 + (processed_videos / total_videos) * 75.0, 2),
            )
            self._append_log(task_id, f"扫描完成，共发现 {total_videos} 个视频")
            if total_videos:
                preview_files = " | ".join(Path(path).name for path in video_files[:5])
                self._append_log(task_id, f"扫描样例: {preview_files}")
            if skipped_existing_videos:
                self._append_log(task_id, f"断点续跑已跳过 {skipped_existing_videos} 个已处理视频")

            if not total_videos:
                raise ValueError("输入目录下未找到支持的视频文件")

            self._update_task(
                task_id,
                phase="reviewing",
                message="正在调用项目当前 AI 进行视频唯美评价",
                progress_percent=round(15.0 + (processed_videos / total_videos) * 75.0, 2),
            )

            frames_root = output_dir / "_frames_cache"
            for video_path in pending_video_files:
                try:
                    result = self._review_single_video(
                        video_path=Path(video_path),
                        source_dir=source_dir,
                        frames_root=frames_root,
                        model_id=model_id,
                        api_key=api_key,
                        base_url=base_url,
                        protocol=protocol,
                        score_threshold=int(task["score_threshold"]),
                    )
                    results.append(result)
                    self._append_log(
                        task_id,
                        f"已评价 {result['file_name']} -> {result['review_label']} ({result['score']}分)",
                    )
                except (ArkProviderError, ArkResponseFormatError):
                    raise
                except Exception as exc:
                    failed_items.append(
                        {
                            "video_path": str(Path(video_path).resolve()),
                            "reason": str(exc),
                        }
                    )
                    self._append_log(task_id, f"评价失败 {Path(video_path).name}: {exc}")

                stats = self._compute_stats(results, failed_items)
                processed_videos = len(results) + len(failed_items)
                progress = round(15.0 + (processed_videos / total_videos) * 75.0, 2)
                self._update_task(
                    task_id,
                    processed_videos=processed_videos,
                    completed_videos=len(results),
                    matched_videos=stats["matched_videos"],
                    unmatched_videos=stats["unmatched_videos"],
                    manual_review_videos=stats["manual_review_videos"],
                    failed_videos=len(failed_items),
                    average_score=stats["average_score"],
                    results=results,
                    failed_items=failed_items,
                    progress_percent=round(progress, 2),
                )
                summary_paths = self._write_summary_files(
                    task_id=task_id,
                    output_dir=output_dir,
                    source_dir=source_dir,
                    score_threshold=int(task["score_threshold"]),
                    results=results,
                    failed_items=failed_items,
                    status="running",
                    recursive=bool(task["recursive"]),
                    total_videos=total_videos,
                    processed_videos=processed_videos,
                    max_files=int(task["max_files"]),
                    delay_every_n_videos=delay_every_n_videos,
                    delay_minutes=delay_minutes,
                    resumed_from_checkpoint=resumed_from_checkpoint,
                    skipped_existing_videos=skipped_existing_videos,
                )
                self._update_task(
                    task_id,
                    review_result_json=summary_paths["review_result_json"],
                    review_result_csv=summary_paths["review_result_csv"],
                    failed_json=summary_paths["failed_json"],
                    task_meta_json=summary_paths["task_meta_json"],
                )

                if (
                    delay_every_n_videos > 0
                    and delay_minutes > 0
                    and processed_videos < total_videos
                    and processed_videos % delay_every_n_videos == 0
                ):
                    delay_seconds = delay_minutes * 60
                    delay_message = (
                        f"已处理 {processed_videos} 个视频，按配置暂停 {delay_minutes} 分钟后继续"
                    )
                    self._append_log(task_id, delay_message)
                    self._update_task(
                        task_id,
                        phase="delaying",
                        message=delay_message,
                    )
                    time.sleep(delay_seconds)
                    self._update_task(
                        task_id,
                        phase="reviewing",
                        message="延迟结束，继续调用项目当前 AI 进行视频唯美评价",
                    )

            summary_paths = self._write_summary_files(
                task_id=task_id,
                output_dir=output_dir,
                source_dir=source_dir,
                score_threshold=int(task["score_threshold"]),
                results=results,
                failed_items=failed_items,
                status="completed",
                recursive=bool(task["recursive"]),
                total_videos=total_videos,
                processed_videos=len(results) + len(failed_items),
                max_files=int(task["max_files"]),
                delay_every_n_videos=delay_every_n_videos,
                delay_minutes=delay_minutes,
                resumed_from_checkpoint=resumed_from_checkpoint,
                skipped_existing_videos=skipped_existing_videos,
            )

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            stats = self._compute_stats(results, failed_items)
            self._update_task(
                task_id,
                status="completed",
                phase="completed",
                message="AI 视频唯美评价任务完成",
                processed_videos=len(results) + len(failed_items),
                completed_videos=len(results),
                matched_videos=stats["matched_videos"],
                unmatched_videos=stats["unmatched_videos"],
                manual_review_videos=stats["manual_review_videos"],
                failed_videos=len(failed_items),
                average_score=stats["average_score"],
                review_result_json=summary_paths["review_result_json"],
                review_result_csv=summary_paths["review_result_csv"],
                failed_json=summary_paths["failed_json"],
                task_meta_json=summary_paths["task_meta_json"],
                results=results,
                failed_items=failed_items,
                progress_percent=100.0,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
                resumed_from_checkpoint=resumed_from_checkpoint,
                skipped_existing_videos=skipped_existing_videos,
            )
            self._append_log(task_id, f"任务完成，耗时 {duration_seconds} 秒")
        except Exception as exc:
            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._append_log(task_id, f"任务失败: {exc}")
            self._append_log(task_id, traceback.format_exc())
            if output_dir is not None and output_dir.exists():
                try:
                    summary_paths = self._write_summary_files(
                        task_id=task_id,
                        output_dir=output_dir,
                        source_dir=source_dir,
                        score_threshold=int(task["score_threshold"]),
                        results=results,
                        failed_items=failed_items,
                        status="failed",
                        recursive=bool(task["recursive"]),
                        total_videos=total_videos,
                        processed_videos=len(results) + len(failed_items),
                        max_files=int(task["max_files"]),
                        delay_every_n_videos=delay_every_n_videos,
                        delay_minutes=delay_minutes,
                        resumed_from_checkpoint=resumed_from_checkpoint,
                        skipped_existing_videos=skipped_existing_videos,
                    )
                except Exception:
                    pass
            self._update_task(
                task_id,
                status="failed",
                phase="failed",
                message=str(exc),
                output_dir=str(output_dir) if output_dir else None,
                review_result_json=summary_paths.get("review_result_json"),
                review_result_csv=summary_paths.get("review_result_csv"),
                failed_json=summary_paths.get("failed_json"),
                task_meta_json=summary_paths.get("task_meta_json"),
                results=results,
                failed_items=failed_items,
                processed_videos=len(results) + len(failed_items),
                completed_videos=len(results),
                total_videos=total_videos,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
                resumed_from_checkpoint=resumed_from_checkpoint,
                skipped_existing_videos=skipped_existing_videos,
            )

    def _scan_videos(self, source_dir: Path, recursive: bool, skip_dir: Optional[Path] = None) -> List[str]:
        source_dir = source_dir.resolve()
        skip_dir = skip_dir.resolve() if skip_dir else None
        if not source_dir.exists() or not source_dir.is_dir():
            return []

        matched_files = set()
        iterator = source_dir.rglob("*") if recursive else source_dir.glob("*")

        for candidate in iterator:
            try:
                candidate_path = candidate.resolve()
            except Exception:
                continue
            if not candidate_path.is_file():
                continue
            if skip_dir and is_subpath(candidate_path, skip_dir):
                continue
            if candidate_path.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS:
                matched_files.add(str(candidate_path))

        return sorted(matched_files)

    def _review_single_video(
        self,
        video_path: Path,
        source_dir: Path,
        frames_root: Path,
        model_id: str,
        api_key: str,
        base_url: str,
        protocol: str,
        score_threshold: int,
    ) -> dict:
        video_path = video_path.resolve()
        relative_path = os.path.relpath(str(video_path), str(source_dir))
        frame_dir = frames_root / f"{video_path.stem}_{uuid.uuid4().hex[:8]}"
        raw_content = ""

        try:
            frame_infos = extract_frames(str(video_path), str(frame_dir), interval_sec=1.2, width=640)
            image_paths = [frame_path for frame_path, _ in frame_infos]
            if not image_paths:
                raise RuntimeError("未能从视频中提取有效帧")

            response = self._call_review_ai(
                image_paths,
                model_id,
                api_key,
                base_url,
                protocol,
            )
            raw_content = extract_message_content(response) or ""
            if not raw_content:
                raise ArkResponseFormatError("火山引擎 AI 复核未返回可解析内容")

            try:
                parsed = parse_json_content(raw_content)
            except Exception as exc:
                raise ArkResponseFormatError("火山引擎 AI 复核返回了无效 JSON") from exc
            if not isinstance(parsed, dict):
                raise ArkResponseFormatError("火山引擎 AI 复核结果不是 JSON 对象")

            score = _clamp_score(_safe_int(parsed.get("score"), 0))
            raw_label = str(parsed.get("review_label") or "").strip()
            final_label = _label_from_score(score, score_threshold)
            risk_flags = _safe_list(parsed.get("risk_flags"))
            if raw_label and raw_label not in {"matched", "unmatched", "manual_review"}:
                risk_flags.append(f"模型标签异常:{raw_label}")
            elif raw_label and raw_label != final_label:
                risk_flags.append("模型标签与评分阈值不一致，已按评分归一化")

            reasons = _safe_list(parsed.get("reasons"))
            reason_summary = str(parsed.get("reason_summary") or "").strip()
            if not reason_summary:
                reason_summary = "；".join(reasons[:2]) if reasons else "未提供原因说明"

            result = {
                "video_path": str(video_path),
                "relative_path": relative_path,
                "file_name": video_path.name,
                "duration": round(get_video_duration(str(video_path)), 3),
                "review_label": final_label,
                "score": score,
                "reason_summary": reason_summary,
                "reasons": reasons,
                "risk_flags": risk_flags,
                "style_tags": _safe_list(parsed.get("style_tags")),
                "review_status": "success",
                "model_output": raw_content,
                "ai_provider": "volcengine_ark",
                "ai_model": model_id,
                "ai_protocol": protocol,
                "ai_endpoint": "/api/coding/v3/responses",
            }
            return result
        finally:
            if frame_dir.exists():
                shutil.rmtree(frame_dir, ignore_errors=True)

    def _call_review_ai(
        self,
        image_paths: List[str],
        model_id: str,
        api_key: str,
        base_url: str,
        protocol: str,
    ) -> Dict:
        return call_review_ai(
            image_paths,
            model_id=model_id,
            api_key=api_key,
            base_url=base_url,
            protocol=protocol,
            prompt=REVIEW_PROMPT,
        )

    def _append_log(self, task_id: str, message: str):
        self._task_store.append_log(task_id, message)

    def _update_task(self, task_id: str, **kwargs):
        self._task_store.update_task(task_id, **kwargs)
