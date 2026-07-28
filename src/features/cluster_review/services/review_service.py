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


SUPPORTED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".flv",
    ".wmv",
    ".m4v",
}

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BAD_SAMPLE_DATA_DIR = PROJECT_ROOT / "data" / "bad_samples"
OUTPUTS_VIDEO_DIR = PROJECT_ROOT / "outputs" / "video"
CLUSTER_NAME_PATTERN = re.compile(r"^cluster_(\d+)$")
CLIP_ID_FILENAME_PATTERN = re.compile(r"^(?P<base>.+)_(?P<clip_id>[0-9a-f]{16,32})(?:_(?P<dup>\d+))?$")


def normalize_video_path(video_path: str) -> str:
    return str(Path(video_path).resolve()).lower()


def is_subpath(path: Path, parent: Path) -> bool:
    try:
        return Path(os.path.commonpath([str(path), str(parent)])) == parent
    except ValueError:
        return False


class ClusterReviewService:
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

    def load_clusters(self, cluster_dir: str, preview_limit: int = 6) -> dict:
        cluster_root = Path(cluster_dir).resolve()
        if not cluster_root.is_dir():
            raise ValueError("聚类结果目录不存在")

        clusters = self._scan_clusters(cluster_root, preview_limit=max(1, preview_limit))
        if not clusters:
            raise ValueError("聚类结果目录下未找到有效的 cluster_xxx 子文件夹")

        total_videos = sum(cluster["video_count"] for cluster in clusters)
        return {
            "cluster_dir": str(cluster_root),
            "cluster_count": len(clusters),
            "total_videos": total_videos,
            "clusters": clusters,
            "loaded_at": datetime.now().isoformat(timespec="seconds"),
        }

    def create_task(self, request_data: dict) -> str:
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "任务已创建，等待执行",
            "cluster_dir": request_data["cluster_dir"],
            "trash_dir": request_data["trash_dir"],
            "trash_batch_dir": None,
            "mode": request_data["mode"],
            "selected_clusters": request_data["selected_clusters"],
            "total_clusters": 0,
            "selected_cluster_count": len(request_data["selected_clusters"]),
            "target_cluster_count": 0,
            "processed_clusters": 0,
            "total_videos": 0,
            "moved_videos": 0,
            "failed_videos": 0,
            "json_updates": 0,
            "metadata_updates": 0,
            "retained_clusters": [],
            "discarded_clusters": [],
            "failed_items": [],
            "cluster_results": [],
            "summary_json": None,
            "failed_json": None,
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

    def repair_batch(self, batch_dir: str) -> dict:
        batch_root = Path(batch_dir).resolve()
        if not batch_root.is_dir():
            raise ValueError("废弃批次目录不存在")

        self._reload_metadata()
        metadata_path_index = self._build_metadata_path_index()
        repaired_videos = 0
        json_updates = 0
        metadata_updates = 0
        failed_items: List[dict] = []

        for cluster_dir in sorted(batch_root.iterdir(), key=lambda item: item.name):
            if not cluster_dir.is_dir() or not CLUSTER_NAME_PATTERN.match(cluster_dir.name):
                continue
            for file_path in sorted(cluster_dir.iterdir(), key=lambda item: item.name):
                if not file_path.is_file() or file_path.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
                    continue
                try:
                    clip_id, _ = self._parse_cluster_filename(file_path.name)
                    json_updates += self._repair_outputs_video_json_path(file_path, clip_id)
                    metadata_updates += self._repair_bad_sample_metadata_path(file_path, clip_id, metadata_path_index)
                    repaired_videos += 1
                except Exception as exc:
                    failed_items.append(
                        {
                            "video_path": str(file_path),
                            "reason": str(exc),
                        }
                    )

        if metadata_updates > 0:
            self._save_metadata_with_backup(reason="cluster_review_repair")

        return {
            "batch_dir": str(batch_root),
            "repaired_videos": repaired_videos,
            "json_updates": json_updates,
            "metadata_updates": metadata_updates,
            "failed_items": failed_items,
        }

    def run_task(self, task_id: str):
        task = self.get_task(task_id)
        if not task:
            return

        started_at = datetime.now()
        metadata_dirty = False
        try:
            self._update_task(
                task_id,
                status="running",
                phase="loading_clusters",
                message="正在读取聚类结果目录",
                started_at=started_at.isoformat(timespec="seconds"),
                progress_percent=5.0,
            )
            cluster_root = Path(task["cluster_dir"]).resolve()
            trash_root = Path(task["trash_dir"]).resolve()
            if not cluster_root.is_dir():
                raise ValueError("聚类结果目录不存在")

            if is_subpath(trash_root, cluster_root):
                raise ValueError("废弃目录不能位于聚类结果目录内部")

            clusters = self._scan_clusters(cluster_root, preview_limit=6, include_all_videos=True)
            if not clusters:
                raise ValueError("聚类结果目录下未找到有效的 cluster_xxx 子文件夹")

            all_cluster_names = [cluster["cluster_name"] for cluster in clusters]
            invalid_names = sorted(set(task["selected_clusters"]) - set(all_cluster_names))
            if invalid_names:
                raise ValueError(f"存在无效聚类名称: {', '.join(invalid_names)}")

            selected = set(task["selected_clusters"])
            if task["mode"] == "discard_selected":
                target_clusters = [cluster for cluster in clusters if cluster["cluster_name"] in selected]
                retained_clusters = [cluster["cluster_name"] for cluster in clusters if cluster["cluster_name"] not in selected]
            else:
                target_clusters = [cluster for cluster in clusters if cluster["cluster_name"] not in selected]
                retained_clusters = [cluster["cluster_name"] for cluster in clusters if cluster["cluster_name"] in selected]

            target_videos = sum(cluster["video_count"] for cluster in target_clusters)
            self._update_task(
                task_id,
                total_clusters=len(clusters),
                target_cluster_count=len(target_clusters),
                total_videos=target_videos,
                retained_clusters=retained_clusters,
                discarded_clusters=[cluster["cluster_name"] for cluster in target_clusters],
                message="聚类目录加载完成",
                progress_percent=15.0,
            )
            self._append_log(task_id, f"共识别 {len(clusters)} 个聚类，待处理 {len(target_clusters)} 个")

            if not target_clusters:
                raise ValueError("当前选择不会产生任何需要移动到废弃目录的聚类")

            batch_dir = trash_root / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            batch_dir.mkdir(parents=True, exist_ok=True)
            self._update_task(task_id, trash_batch_dir=str(batch_dir))

            self._update_task(
                task_id,
                phase="moving_clusters",
                message="正在移动聚类视频到废弃目录",
                progress_percent=20.0,
            )

            self._reload_metadata()
            metadata_path_index = self._build_metadata_path_index()

            moved_videos = 0
            failed_videos = 0
            json_updates = 0
            metadata_updates = 0
            failed_items: List[dict] = []
            cluster_results: List[dict] = []

            total_clusters = len(target_clusters)
            for index, cluster in enumerate(target_clusters, start=1):
                result, cluster_failed, cluster_json_updates, cluster_metadata_updates, cluster_moved = self._move_cluster(
                    task_id=task_id,
                    cluster=cluster,
                    batch_dir=batch_dir,
                    metadata_path_index=metadata_path_index,
                )
                cluster_results.append(result)
                failed_items.extend(cluster_failed)
                moved_videos += cluster_moved
                failed_videos += len(cluster_failed)
                json_updates += cluster_json_updates
                metadata_updates += cluster_metadata_updates
                metadata_dirty = metadata_dirty or cluster_metadata_updates > 0

                if cluster_metadata_updates > 0:
                    self._save_metadata_with_backup(reason=f"cluster_review_{cluster['cluster_name']}")
                    metadata_dirty = False
                    self._append_log(task_id, f"已保存 {cluster['cluster_name']} 的 metadata 路径更新")

                progress = 20.0 + (index / total_clusters) * 70.0
                self._update_task(
                    task_id,
                    processed_clusters=index,
                    moved_videos=moved_videos,
                    failed_videos=failed_videos,
                    json_updates=json_updates,
                    metadata_updates=metadata_updates,
                    failed_items=failed_items,
                    cluster_results=cluster_results,
                    progress_percent=round(progress, 2),
                )

            summary_paths = self._write_summary_files(
                batch_dir=batch_dir,
                task_id=task_id,
                cluster_root=cluster_root,
                trash_root=trash_root,
                mode=task["mode"],
                retained_clusters=retained_clusters,
                discarded_clusters=[cluster["cluster_name"] for cluster in target_clusters],
                cluster_results=cluster_results,
                failed_items=failed_items,
            )

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._update_task(
                task_id,
                status="completed",
                phase="completed",
                message="聚类结果筛选任务完成",
                moved_videos=moved_videos,
                failed_videos=failed_videos,
                json_updates=json_updates,
                metadata_updates=metadata_updates,
                failed_items=failed_items,
                cluster_results=cluster_results,
                summary_json=summary_paths["summary_json"],
                failed_json=summary_paths["failed_json"],
                progress_percent=100.0,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )
            self._append_log(task_id, f"任务完成，耗时 {duration_seconds} 秒")
        except Exception as exc:
            if metadata_dirty:
                try:
                    self._save_metadata_with_backup(reason="cluster_review_failure_recovery")
                except Exception:
                    pass
            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._append_log(task_id, f"任务失败: {exc}")
            self._append_log(task_id, traceback.format_exc())
            self._update_task(
                task_id,
                status="failed",
                phase="failed",
                message=str(exc),
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )

    def _scan_clusters(self, cluster_root: Path, preview_limit: int, include_all_videos: bool = False) -> List[dict]:
        clusters: List[dict] = []
        for child in sorted(cluster_root.iterdir(), key=lambda item: item.name):
            if not child.is_dir() or not CLUSTER_NAME_PATTERN.match(child.name):
                continue

            videos = []
            for file_path in sorted(child.iterdir(), key=lambda item: item.name):
                if file_path.is_file() and file_path.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS:
                    videos.append(str(file_path.resolve()))

            cluster_info = {
                "cluster_name": child.name,
                "cluster_path": str(child.resolve()),
                "video_count": len(videos),
                "sample_videos": self._pick_preview_videos(videos, preview_limit),
            }
            if include_all_videos:
                cluster_info["videos"] = videos
            clusters.append(cluster_info)
        return clusters

    def _pick_preview_videos(self, videos: List[str], preview_limit: int) -> List[str]:
        total = len(videos)
        if total <= preview_limit:
            return videos
        if preview_limit <= 1:
            return [videos[0]] if videos else []

        last_index = total - 1
        selected_indexes = []
        for i in range(preview_limit):
            index = round(i * last_index / (preview_limit - 1))
            if selected_indexes and index <= selected_indexes[-1]:
                index = selected_indexes[-1] + 1
            remaining_slots = preview_limit - i - 1
            max_index = last_index - remaining_slots
            index = min(index, max_index)
            selected_indexes.append(index)
        return [videos[index] for index in selected_indexes]

    def _move_cluster(
        self,
        task_id: str,
        cluster: dict,
        batch_dir: Path,
        metadata_path_index: Dict[str, str],
    ) -> Tuple[dict, List[dict], int, int, int]:
        cluster_name = cluster["cluster_name"]
        source_cluster_dir = Path(cluster["cluster_path"]).resolve()
        target_cluster_dir = self._make_unique_dir_path(batch_dir / cluster_name)
        self._append_log(task_id, f"开始处理 {cluster_name}")

        source_videos = [Path(video_path).resolve() for video_path in cluster.get("videos", [])]
        moved_count = 0
        json_updates = 0
        metadata_updates = 0
        failed_items: List[dict] = []
        fast_move_used = False

        try:
            if source_cluster_dir.exists() and self._can_fast_move_cluster(source_cluster_dir, target_cluster_dir):
                shutil.move(str(source_cluster_dir), str(target_cluster_dir))
                fast_move_used = True
                for src_path in source_videos:
                    target_path = target_cluster_dir / src_path.name
                    try:
                        moved_count += 1
                        clip_id, _ = self._parse_cluster_filename(src_path.name)
                        json_updates += self._update_outputs_video_json_path(
                            old_path=src_path,
                            new_path=target_path,
                            clip_id=clip_id,
                        )
                        metadata_updates += self._update_bad_sample_metadata_path(
                            clip_id=clip_id,
                            old_path=src_path,
                            new_path=target_path,
                            metadata_path_index=metadata_path_index,
                        )
                    except Exception as exc:
                        failed_items.append(
                            {
                                "cluster_name": cluster_name,
                                "video_path": str(target_path),
                                "reason": f"sync_failed:{exc}",
                            }
                        )
            else:
                target_cluster_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self._append_log(task_id, f"{cluster_name} 整类快速移动失败，已回退逐文件处理：{exc}")
            fast_move_used = False
            target_cluster_dir.mkdir(parents=True, exist_ok=True)

        if not fast_move_used:
            for src_path in source_videos:
                try:
                    target_path = self._make_unique_file_path(target_cluster_dir / src_path.name)
                    shutil.move(str(src_path), str(target_path))
                    moved_count += 1

                    clip_id, _ = self._parse_cluster_filename(src_path.name)
                    json_updates += self._update_outputs_video_json_path(
                        old_path=src_path,
                        new_path=target_path,
                        clip_id=clip_id,
                    )
                    metadata_updates += self._update_bad_sample_metadata_path(
                        clip_id=clip_id,
                        old_path=src_path,
                        new_path=target_path,
                        metadata_path_index=metadata_path_index,
                    )
                except Exception as exc:
                    failed_items.append(
                        {
                            "cluster_name": cluster_name,
                            "video_path": str(src_path),
                            "reason": f"move_failed:{exc}",
                        }
                    )
            self._remove_empty_dir_safe(source_cluster_dir, task_id, cluster_name)

        result = {
            "cluster_name": cluster_name,
            "source_cluster_path": cluster["cluster_path"],
            "trash_cluster_path": str(target_cluster_dir),
            "video_count": cluster["video_count"],
            "moved_videos": moved_count,
            "failed_videos": len(failed_items),
            "status": "partial_failed" if failed_items else "discarded",
            "move_mode": "fast_dir_move" if fast_move_used else "per_file_move",
        }
        self._append_log(task_id, f"{cluster_name} 处理完成，成功 {moved_count}，失败 {len(failed_items)}")
        return result, failed_items, json_updates, metadata_updates, moved_count

    def _build_metadata_path_index(self) -> Dict[str, str]:
        return self.metadata_repository.build_path_index(self.metadata)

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
        candidates: List[Path] = []
        for stem in stems:
            candidates.append(OUTPUTS_VIDEO_DIR / f"{stem}.json")
        return candidates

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

    def _repair_outputs_video_json_path(self, new_path: Path, clip_id: Optional[str]) -> int:
        repository = OutputVideoRepository(OUTPUTS_VIDEO_DIR)
        result = repository.repair_file_path(
            new_path,
            clip_id=clip_id,
            candidate_name=new_path.name,
        )
        return 1 if result.updated else 0

    def _update_bad_sample_metadata_path(
        self,
        clip_id: Optional[str],
        old_path: Path,
        new_path: Path,
        metadata_path_index: Dict[str, str],
    ) -> int:
        updated = self.metadata_repository.update_video_path(
            self.metadata,
            old_path=old_path,
            new_path=new_path,
            clip_id=clip_id,
            path_index=metadata_path_index,
        )
        return 1 if updated else 0

    def _repair_bad_sample_metadata_path(
        self,
        new_path: Path,
        clip_id: Optional[str],
        metadata_path_index: Dict[str, str],
    ) -> int:
        repaired = self.metadata_repository.repair_video_path(
            self.metadata,
            new_path=new_path,
            clip_id=clip_id,
            path_index=metadata_path_index,
        )
        return 1 if repaired else 0

    def _write_summary_files(
        self,
        batch_dir: Path,
        task_id: str,
        cluster_root: Path,
        trash_root: Path,
        mode: str,
        retained_clusters: List[str],
        discarded_clusters: List[str],
        cluster_results: List[dict],
        failed_items: List[dict],
    ) -> Dict[str, str]:
        summary_json_path = batch_dir / "cluster_review_summary.json"
        failed_json_path = batch_dir / "cluster_review_failed.json"

        summary = {
            "task_id": task_id,
            "cluster_dir": str(cluster_root),
            "trash_root_dir": str(trash_root),
            "trash_batch_dir": str(batch_dir),
            "mode": mode,
            "retained_clusters": retained_clusters,
            "discarded_clusters": discarded_clusters,
            "cluster_results": cluster_results,
            "failed_videos": len(failed_items),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._atomic_write_json(summary_json_path, summary)
        self._atomic_write_json(failed_json_path, failed_items)
        return {
            "summary_json": str(summary_json_path),
            "failed_json": str(failed_json_path),
        }

    def _atomic_write_json(self, path: Path, data):
        atomic_write_json(path, data)

    def _load_json_file(self, path: Path):
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _reload_metadata(self):
        self.metadata = self.metadata_repository.load()
        return self.metadata

    def _backup_metadata_with_timestamp(self, reason: str) -> Optional[Path]:
        return self.metadata_repository.backup_with_timestamp(reason)

    def _save_metadata_with_backup(self, reason: str):
        self.metadata_repository.save_with_timestamp_backup(self.metadata, reason=reason)

    def _remove_empty_dir_safe(self, dir_path: Path, task_id: str, cluster_name: str):
        if not dir_path.exists():
            return
        try:
            if not any(dir_path.iterdir()):
                dir_path.rmdir()
        except Exception as exc:
            self._append_log(task_id, f"{cluster_name} 源目录删除失败，已忽略：{exc}")

    def _can_fast_move_cluster(self, source_dir: Path, target_dir: Path) -> bool:
        return source_dir.drive.lower() == target_dir.drive.lower()

    def _make_unique_file_path(self, path: Path) -> Path:
        unique_path, _ = make_unique_file_path(path)
        return unique_path

    def _make_unique_dir_path(self, path: Path) -> Path:
        return make_unique_dir_path(path)

    def _append_log(self, task_id: str, message: str):
        self._task_store.append_log(task_id, message)

    def _update_task(self, task_id: str, **kwargs):
        self._task_store.update_task(task_id, **kwargs)
