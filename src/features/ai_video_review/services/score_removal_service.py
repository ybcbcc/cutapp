import json
import os
import re
import shutil
import traceback
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.fs.file_ops import make_unique_dir_path, make_unique_file_path
from core.fs.jsonio import atomic_write_json
from core.repositories import MetadataRepository, OutputVideoRepository
from core.tasking import InMemoryTaskStore


PROJECT_ROOT = Path(__file__).resolve().parents[3]
BAD_SAMPLE_DATA_DIR = PROJECT_ROOT / "data" / "bad_samples"
OUTPUTS_VIDEO_DIR = PROJECT_ROOT / "outputs" / "video"
CLIP_ID_FILENAME_PATTERN = re.compile(r"^(?P<base>.+)_(?P<clip_id>[0-9a-f]{16,32})(?:_(?P<dup>\d+))?$")


def normalize_video_path(video_path: str) -> str:
    return str(Path(video_path).resolve()).lower()


def is_subpath(path: Path, parent: Path) -> bool:
    try:
        return Path(os.path.commonpath([str(path), str(parent)])) == parent
    except ValueError:
        return False


class AIVideoScoreRemovalService:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.metadata_repository = MetadataRepository(self.data_dir)
        self.metadata_file = self.metadata_repository.metadata_file
        self.metadata: Dict[str, dict] = {}
        self._task_store = InMemoryTaskStore()

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        min_score = int(request_data.get("min_score", 0))
        max_score = int(request_data.get("max_score", 100))
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "任务已创建，等待执行",
            "review_result_path": str(request_data["review_result_path"]).strip(),
            "resolved_review_result_json": None,
            "trash_dir": str(request_data["trash_dir"]).strip(),
            "trash_batch_dir": None,
            "min_score": min_score,
            "max_score": max_score,
            "total_results": 0,
            "review_failed_items": 0,
            "score_matched_videos": 0,
            "target_videos": 0,
            "processed_videos": 0,
            "moved_videos": 0,
            "failed_videos": 0,
            "json_updates": 0,
            "metadata_updates": 0,
            "summary_json": None,
            "failed_json": None,
            "moved_items": [],
            "failed_items": [],
            "logs": [],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "started_at": None,
            "finished_at": None,
            "duration_seconds": None,
            "progress_percent": 0.0,
        }
        task_id = self._task_store.create_task(task)
        self._append_log(task_id, "任务已创建")
        return task_id

    def get_task(self, task_id: Optional[str] = None) -> Optional[dict]:
        return self._task_store.get_task(task_id)

    def build_preview(self, review_result_path: str, min_score: int, max_score: int) -> dict:
        review_result_json = self._resolve_review_result_json_path(review_result_path)
        review_data = self._load_json_file(review_result_json)
        results = review_data.get("results")
        if not isinstance(results, list):
            raise ValueError("评价结果文件中缺少有效的 results 数组")

        score_candidates = self._filter_candidates(results, min_score, max_score)
        failed_review_items = self._load_failed_review_items(review_result_json.parent / "failed_files.json")
        preview_items = self._sort_candidates_by_score(score_candidates + failed_review_items)
        return {
            "resolved_review_result_json": str(review_result_json),
            "total_results": len(results) + len(failed_review_items),
            "review_failed_items": len(failed_review_items),
            "score_matched_videos": len(score_candidates),
            "target_videos": len(preview_items),
            "preview_items": preview_items,
        }

    def run_task(self, task_id: str):
        task = self.get_task(task_id)
        if not task:
            return

        started_at = datetime.now()
        moved_items: List[dict] = []
        failed_items: List[dict] = []
        json_updates = 0
        metadata_updates = 0
        metadata_dirty = False
        summary_paths = {
            "summary_json": None,
            "failed_json": None,
        }
        review_result_json: Optional[Path] = None
        batch_dir: Optional[Path] = None

        try:
            self._update_task(
                task_id,
                status="running",
                phase="loading_review_result",
                message="正在读取唯美评价结果",
                started_at=started_at.isoformat(timespec="seconds"),
                progress_percent=5.0,
            )

            review_result_json = self._resolve_review_result_json_path(task["review_result_path"])
            review_data = self._load_json_file(review_result_json)
            results = review_data.get("results")
            if not isinstance(results, list):
                raise ValueError("评价结果文件中缺少有效的 results 数组")
            failed_review_items = self._load_failed_review_items(review_result_json.parent / "failed_files.json")

            source_dir_raw = str(review_data.get("source_dir") or "").strip()
            source_dir = Path(source_dir_raw).resolve() if source_dir_raw else None
            trash_root = Path(task["trash_dir"]).resolve()
            if source_dir and is_subpath(trash_root, source_dir):
                raise ValueError("废弃目录不能位于原始视频目录内部")

            score_candidates = self._filter_candidates(results, task["min_score"], task["max_score"])
            candidates = self._sort_candidates_by_score(score_candidates + failed_review_items)
            self._update_task(
                task_id,
                resolved_review_result_json=str(review_result_json),
                total_results=len(results) + len(failed_review_items),
                review_failed_items=len(failed_review_items),
                score_matched_videos=len(score_candidates),
                target_videos=len(candidates),
                message=(
                    f"已读取成功评价 {len(results)} 条、失败 {len(failed_review_items)} 条，"
                    f"评分命中 {len(score_candidates)} 条，合计待移除 {len(candidates)} 条"
                ),
                progress_percent=15.0,
            )
            self._append_log(
                task_id,
                (
                    f"评分范围 {task['min_score']}-{task['max_score']} 命中 {len(score_candidates)} 个视频，"
                    f"评价失败 {len(failed_review_items)} 个视频将一并移入废弃目录"
                ),
            )
            if not candidates:
                raise ValueError("当前评分范围内没有可移入废弃目录的视频")

            batch_dir = self._make_unique_dir_path(trash_root / datetime.now().strftime("%Y-%m-%d_%H-%M-%S"))
            batch_dir.mkdir(parents=True, exist_ok=True)
            self._update_task(task_id, trash_batch_dir=str(batch_dir))

            self._reload_metadata()
            metadata_path_index = self._build_metadata_path_index()
            self._update_task(
                task_id,
                phase="moving_videos",
                message="正在按评分范围移动视频到废弃目录",
                progress_percent=20.0,
            )

            total_candidates = len(candidates)
            for index, item in enumerate(candidates, start=1):
                src_path_raw = str(item.get("video_path") or "").strip()
                if not src_path_raw:
                    failed_items.append(
                        {
                            "file_name": item.get("file_name") or "",
                            "score": item.get("score"),
                            "reason": "missing_video_path",
                        }
                    )
                else:
                    src_path = Path(src_path_raw).resolve()
                    try:
                        if not src_path.exists() or not src_path.is_file():
                            raise FileNotFoundError("源视频不存在")

                        target_path = self._build_target_path(
                            batch_dir=batch_dir,
                            item=item,
                            source_dir=source_dir,
                            src_path=src_path,
                        )
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        target_path = self._make_unique_file_path(target_path)
                        shutil.move(str(src_path), str(target_path))

                        clip_id, _ = self._parse_cluster_filename(src_path.name)
                        json_updates += self._update_outputs_video_json_path(
                            old_path=src_path,
                            new_path=target_path,
                            clip_id=clip_id,
                        )
                        metadata_update_count = self._update_bad_sample_metadata_path(
                            clip_id=clip_id,
                            old_path=src_path,
                            new_path=target_path,
                            metadata_path_index=metadata_path_index,
                        )
                        metadata_updates += metadata_update_count
                        metadata_dirty = metadata_dirty or metadata_update_count > 0

                        moved_items.append(
                            {
                                "source_type": item.get("source_type") or "score_range",
                                "file_name": item.get("file_name") or src_path.name,
                                "score": item.get("score"),
                                "reason": item.get("reason"),
                                "source_path": str(src_path),
                                "trash_path": str(target_path),
                            }
                        )
                        self._append_log(
                            task_id,
                            self._format_move_log(src_path.name, target_path, item),
                        )
                    except Exception as exc:
                        failed_items.append(
                            {
                                "source_type": item.get("source_type") or "score_range",
                                "file_name": item.get("file_name") or src_path.name,
                                "score": item.get("score"),
                                "video_path": str(src_path),
                                "reason": str(exc),
                            }
                        )
                        self._append_log(task_id, f"移动失败 {src_path.name}: {exc}")

                progress = round(20.0 + (index / total_candidates) * 70.0, 2)
                self._update_task(
                    task_id,
                    processed_videos=index,
                    moved_videos=len(moved_items),
                    failed_videos=len(failed_items),
                    json_updates=json_updates,
                    metadata_updates=metadata_updates,
                    moved_items=moved_items,
                    failed_items=failed_items,
                    progress_percent=progress,
                )

            if metadata_dirty:
                self._save_metadata_with_backup(reason="ai_video_score_removal")

            summary_paths = self._write_summary_files(
                batch_dir=batch_dir,
                task_id=task_id,
                review_result_json=review_result_json,
                min_score=task["min_score"],
                max_score=task["max_score"],
                moved_items=moved_items,
                failed_items=failed_items,
            )

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._update_task(
                task_id,
                status="completed",
                phase="completed",
                message="按 AI 评分范围移除完成",
                processed_videos=len(candidates),
                moved_videos=len(moved_items),
                failed_videos=len(failed_items),
                json_updates=json_updates,
                metadata_updates=metadata_updates,
                summary_json=summary_paths["summary_json"],
                failed_json=summary_paths["failed_json"],
                moved_items=moved_items,
                failed_items=failed_items,
                progress_percent=100.0,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )
            self._append_log(task_id, f"任务完成，成功移动 {len(moved_items)} 个视频")
        except Exception as exc:
            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._append_log(task_id, f"任务失败: {exc}")
            self._append_log(task_id, traceback.format_exc())
            if batch_dir is not None and batch_dir.exists() and review_result_json is not None:
                try:
                    summary_paths = self._write_summary_files(
                        batch_dir=batch_dir,
                        task_id=task_id,
                        review_result_json=review_result_json,
                        min_score=task["min_score"],
                        max_score=task["max_score"],
                        moved_items=moved_items,
                        failed_items=failed_items,
                    )
                except Exception:
                    pass
            self._update_task(
                task_id,
                status="failed",
                phase="failed",
                message=str(exc),
                moved_videos=len(moved_items),
                failed_videos=len(failed_items),
                json_updates=json_updates,
                metadata_updates=metadata_updates,
                summary_json=summary_paths.get("summary_json"),
                failed_json=summary_paths.get("failed_json"),
                moved_items=moved_items,
                failed_items=failed_items,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )

    def _resolve_review_result_json_path(self, input_path: str) -> Path:
        path = Path(str(input_path).strip()).resolve()
        if path.is_dir():
            path = path / "review_result.json"
        if not path.exists() or not path.is_file():
            raise ValueError("评价结果目录或 review_result.json 文件不存在")
        if path.name.lower() != "review_result.json":
            raise ValueError("请输入评价结果目录，或直接指定 review_result.json 文件")
        return path

    def _filter_candidates(self, results: List[dict], min_score: int, max_score: int) -> List[dict]:
        candidates: List[dict] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            try:
                score = int(item.get("score"))
            except Exception:
                continue
            if min_score <= score <= max_score:
                candidate = dict(item)
                candidate["source_type"] = "score_range"
                candidates.append(candidate)
        return candidates

    def _sort_candidates_by_score(self, items: List[dict]) -> List[dict]:
        def sort_key(item: dict):
            score = item.get("score")
            try:
                numeric_score = int(score)
                return (0, numeric_score, str(item.get("file_name") or item.get("video_path") or ""))
            except Exception:
                # 评价失败项通常没有 score，统一放到已评分视频之后。
                return (1, 10**9, str(item.get("file_name") or item.get("video_path") or ""))

        return sorted(items, key=sort_key)

    def _load_failed_review_items(self, failed_json_path: Path) -> List[dict]:
        failed_items = self._load_json_file_or_list(failed_json_path)
        if not isinstance(failed_items, list):
            return []

        result: List[dict] = []
        for item in failed_items:
            if not isinstance(item, dict):
                continue
            video_path = str(item.get("video_path") or "").strip()
            if not video_path:
                continue
            candidate = dict(item)
            candidate["source_type"] = "review_failed"
            candidate.setdefault("score", None)
            candidate.setdefault("file_name", Path(video_path).name)
            result.append(candidate)
        return result

    def _format_move_log(self, file_name: str, target_path: Path, item: dict) -> str:
        if item.get("source_type") == "review_failed":
            return f"已移动评价失败视频 {file_name} -> {target_path}"
        return f"已移动 {file_name} -> {target_path} ({item.get('score')}分)"

    def _build_target_path(self, batch_dir: Path, item: dict, source_dir: Optional[Path], src_path: Path) -> Path:
        relative_path_raw = str(item.get("relative_path") or "").strip()
        if relative_path_raw:
            relative_candidate = Path(relative_path_raw)
            if not relative_candidate.is_absolute() and ".." not in relative_candidate.parts:
                return batch_dir / relative_candidate
        if source_dir:
            try:
                return batch_dir / src_path.relative_to(source_dir)
            except Exception:
                pass
        return batch_dir / src_path.name

    def _load_json_file(self, path: Path):
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _load_json_file_or_list(self, path: Path):
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def _atomic_write_json(self, path: Path, data):
        atomic_write_json(path, data)

    def _write_summary_files(
        self,
        batch_dir: Path,
        task_id: str,
        review_result_json: Path,
        min_score: int,
        max_score: int,
        moved_items: List[dict],
        failed_items: List[dict],
    ) -> Dict[str, str]:
        summary_json_path = batch_dir / "score_removal_summary.json"
        failed_json_path = batch_dir / "score_removal_failed.json"
        summary = {
            "task_id": task_id,
            "review_result_json": str(review_result_json),
            "trash_batch_dir": str(batch_dir),
            "min_score": min_score,
            "max_score": max_score,
            "moved_videos": len(moved_items),
            "failed_videos": len(failed_items),
            "moved_items": moved_items,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._atomic_write_json(summary_json_path, summary)
        self._atomic_write_json(failed_json_path, failed_items)
        return {
            "summary_json": str(summary_json_path),
            "failed_json": str(failed_json_path),
        }

    def _reload_metadata(self):
        self.metadata = self.metadata_repository.load()
        return self.metadata

    def _build_metadata_path_index(self) -> Dict[str, str]:
        index: Dict[str, str] = {}
        for clip_id, meta in self.metadata.items():
            video_path = meta.get("video_path")
            if video_path:
                index[normalize_video_path(video_path)] = clip_id
        return index

    def _parse_cluster_filename(self, filename: str) -> Tuple[Optional[str], List[str]]:
        stem = Path(filename).stem
        match = CLIP_ID_FILENAME_PATTERN.match(stem)
        if not match:
            return None, [stem]
        base_stem = match.group("base")
        clip_id = match.group("clip_id")
        return clip_id, [base_stem]

    def _derive_output_json_candidates(self, filename: str) -> List[Path]:
        _, stems = self._parse_cluster_filename(filename)
        return [OUTPUTS_VIDEO_DIR / f"{stem}.json" for stem in stems]

    def _update_outputs_video_json_path(self, old_path: Path, new_path: Path, clip_id: Optional[str]) -> int:
        repository = OutputVideoRepository(OUTPUTS_VIDEO_DIR)
        result = repository.update_file_path(
            old_path,
            new_path,
            clip_id=clip_id,
            candidate_name=old_path.name,
            scan_fallback=False,
        )
        return 1 if result.updated else 0

    def _update_bad_sample_metadata_path(
        self,
        clip_id: Optional[str],
        old_path: Path,
        new_path: Path,
        metadata_path_index: Dict[str, str],
    ) -> int:
        old_normalized = normalize_video_path(str(old_path))
        new_normalized = normalize_video_path(str(new_path))
        resolved_clip_id = clip_id
        if not resolved_clip_id:
            resolved_clip_id = metadata_path_index.get(old_normalized)
        if not resolved_clip_id:
            return 0

        meta = self.metadata.get(resolved_clip_id)
        if meta is None:
            return 0

        current_path = meta.get("video_path")
        if current_path and normalize_video_path(current_path) == new_normalized:
            return 0

        meta["video_path"] = str(new_path)
        metadata_path_index.pop(old_normalized, None)
        metadata_path_index[new_normalized] = resolved_clip_id
        return 1

    def _backup_metadata_with_timestamp(self, reason: str) -> Optional[Path]:
        return self.metadata_repository.backup_with_timestamp(reason)

    def _save_metadata_with_backup(self, reason: str):
        self.metadata_repository.save_with_timestamp_backup(self.metadata, reason=reason)

    def _make_unique_file_path(self, path: Path) -> Path:
        unique_path, _ = make_unique_file_path(path)
        return unique_path

    def _make_unique_dir_path(self, path: Path) -> Path:
        return make_unique_dir_path(path)

    def _append_log(self, task_id: str, message: str):
        self._task_store.append_log(task_id, message)

    def _update_task(self, task_id: str, **kwargs):
        self._task_store.update_task(task_id, **kwargs)
