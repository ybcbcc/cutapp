import csv
import json
import os
import shutil
import traceback
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import threadpoolctl
from sklearn.cluster import KMeans

from api.bad_sample_detection.services.dataset_manager import DatasetManager
from core.repositories import OutputVideoRepository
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


def _patch_threadpoolctl_openblas_version():
    openblas_module = getattr(threadpoolctl, "_OpenBLASModule", None)
    if openblas_module is None:
        return

    original_get_version = openblas_module.get_version
    original_get_extra_info = openblas_module._get_extra_info
    if getattr(original_get_version, "__name__", "") == "safe_openblas_get_version":
        return

    # Some Windows OpenBLAS builds return NULL for openblas_get_config().
    def safe_openblas_get_version(self):
        try:
            return original_get_version(self)
        except AttributeError as exc:
            if "'NoneType' object has no attribute 'split'" in str(exc):
                return None
            raise

    # Some builds also miss optional introspection symbols such as
    # openblas_get_parallel. Threadpool discovery should not fail because of it.
    def safe_openblas_get_extra_info(self):
        try:
            return original_get_extra_info(self)
        except AttributeError as exc:
            if "openblas_get_parallel" in str(exc):
                self.threading_layer = None
                self.architecture = None
                return None
            raise

    openblas_module.get_version = safe_openblas_get_version
    openblas_module._get_extra_info = safe_openblas_get_extra_info


_patch_threadpoolctl_openblas_version()


def normalize_video_path(video_path: str) -> str:
    return str(Path(video_path).resolve()).lower()


def is_subpath(path: Path, parent: Path) -> bool:
    try:
        return Path(os.path.commonpath([str(path), str(parent)])) == parent
    except ValueError:
        return False


class VideoClusteringService:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.dataset_manager = DatasetManager(data_dir=str(self.data_dir))
        self._task_store = InMemoryTaskStore()

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "任务已创建，等待执行",
            "source_dir": request_data["source_dir"],
            "output_root_dir": request_data["output_dir"],
            "output_dir": None,
            "cluster_count": int(request_data["cluster_count"]),
            "output_mode": request_data.get("output_mode", "copy"),
            "total_videos": 0,
            "processed_videos": 0,
            "matched_videos": 0,
            "failed_videos": 0,
            "copied_videos": 0,
            "progress_percent": 0.0,
            "clusters": [],
            "summary_json": None,
            "summary_csv": None,
            "failed_json": None,
            "failed_items": [],
            "missing_feature_items": [],
            "missing_feature_videos": 0,
            "missing_feature_decision": "pending",
            "missing_feature_discard_dir": None,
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

    def apply_missing_feature_decision(self, task_id: str, keep_missing_feature_videos: bool):
        task = self.get_task(task_id)
        if not task:
            raise ValueError("未找到对应任务")
        if task.get("status") != "awaiting_missing_feature_decision":
            raise ValueError("当前任务不处于等待缺特征视频处理决策状态")

        started_at = self._parse_task_datetime(task.get("started_at")) or datetime.now()
        output_dir = Path(task["output_dir"]).resolve()
        source_dir = Path(task["source_dir"]).resolve()
        failed_items = deepcopy(task.get("failed_items") or [])
        missing_feature_items = [item for item in failed_items if item.get("reason") == "feature_not_found"]
        discard_dir: Optional[Path] = None

        self._update_task(
            task_id,
            status="running",
            phase="applying_missing_feature_decision",
            message="正在处理缺特征视频保留/舍掉决策",
            progress_percent=max(96.0, float(task.get("progress_percent") or 96.0)),
        )

        if keep_missing_feature_videos:
            for item in failed_items:
                if item.get("reason") == "feature_not_found":
                    item["missing_feature_decision"] = "kept"
            self._append_log(task_id, f"已保留 {len(missing_feature_items)} 个缺特征视频，未执行移动")
            decision = "kept"
        else:
            discard_dir = output_dir / "feature_not_found_discarded"
            discarded_count = 0
            failed_move_count = 0
            for item in failed_items:
                if item.get("reason") != "feature_not_found":
                    continue
                video_path = str(item.get("video_path") or "").strip()
                if not video_path:
                    item["missing_feature_decision"] = "discard_move_failed"
                    item["discard_reason"] = "missing_video_path"
                    failed_move_count += 1
                    continue

                src_path = Path(video_path).resolve()
                try:
                    if not src_path.exists() or not src_path.is_file():
                        raise FileNotFoundError("源视频不存在")
                    target_path = self._build_missing_feature_target_path(source_dir, discard_dir, src_path)
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path = self._make_unique_path(target_path)
                    shutil.move(str(src_path), str(target_path))
                    item["original_video_path"] = str(src_path)
                    item["video_path"] = str(target_path)
                    item["discarded_path"] = str(target_path)
                    item["missing_feature_decision"] = "discarded"
                    discarded_count += 1
                except Exception as exc:
                    item["missing_feature_decision"] = "discard_move_failed"
                    item["discard_reason"] = str(exc)
                    failed_move_count += 1
            self._append_log(
                task_id,
                f"缺特征视频处理完成，已移入废弃目录 {discarded_count} 个，失败 {failed_move_count} 个",
            )
            decision = "discarded"

        summary_paths = self._write_summary_files(
            task_id=task_id,
            output_dir=output_dir,
            source_dir=source_dir,
            cluster_count=int(task["cluster_count"]),
            matched_items=[],
            failed_items=failed_items,
            clusters=task.get("clusters") or [],
            output_mode=task["output_mode"],
            status="completed",
            missing_feature_decision=decision,
            success_videos_override=int(task.get("copied_videos") or 0),
            total_videos_override=int(task.get("total_videos") or 0),
        )

        finished_at = datetime.now()
        duration_seconds = round((finished_at - started_at).total_seconds(), 3)
        self._update_task(
            task_id,
            status="completed",
            phase="completed",
            message=(
                "聚类任务完成，缺特征视频已保留"
                if keep_missing_feature_videos
                else "聚类任务完成，缺特征视频已移入 feature_not_found_discarded"
            ),
            failed_items=failed_items,
            missing_feature_items=[item for item in failed_items if item.get("reason") == "feature_not_found"],
            missing_feature_decision=decision,
            missing_feature_discard_dir=str(discard_dir) if discard_dir else None,
            failed_json=summary_paths["failed_json"],
            summary_json=summary_paths["summary_json"],
            summary_csv=summary_paths["summary_csv"],
            failed_videos=len(failed_items),
            progress_percent=100.0,
            finished_at=finished_at.isoformat(timespec="seconds"),
            duration_seconds=duration_seconds,
        )

    def run_task(self, task_id: str):
        task = self.get_task(task_id)
        if not task:
            return

        started_at = datetime.now()
        try:
            self._update_task(
                task_id,
                status="running",
                phase="scanning",
                message="正在扫描视频目录",
                started_at=started_at.isoformat(timespec="seconds"),
            )
            source_dir = Path(task["source_dir"]).resolve()
            output_root_dir = Path(task["output_root_dir"]).resolve()
            output_dir = output_root_dir / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            output_dir.mkdir(parents=True, exist_ok=True)
            self._update_task(task_id, output_dir=str(output_dir))

            video_files = self._scan_videos(source_dir, output_root_dir)
            self._append_log(task_id, f"扫描完成，共发现 {len(video_files)} 个视频")
            self._update_task(
                task_id,
                total_videos=len(video_files),
                message=f"扫描完成，共发现 {len(video_files)} 个视频",
            )

            if not video_files:
                raise ValueError("源目录下未找到支持的视频文件")

            self._update_task(
                task_id,
                phase="loading_features",
                message="正在读取坏样本检测模块中的 517 维特征",
            )
            matched_items, failed_items = self._load_feature_items(task_id, video_files)
            missing_feature_items = self._collect_missing_feature_items(failed_items)
            self._update_task(
                task_id,
                matched_videos=len(matched_items),
                failed_videos=len(failed_items),
                missing_feature_items=missing_feature_items,
                missing_feature_videos=len(missing_feature_items),
                processed_videos=len(video_files),
            )

            if not matched_items:
                raise ValueError("所有视频均未匹配到有效 517 维特征")

            cluster_count = int(task["cluster_count"])
            if len(matched_items) < cluster_count:
                raise ValueError(
                    f"有效特征视频数不足，当前仅有 {len(matched_items)} 个，无法执行 {cluster_count} 类聚类"
                )

            self._update_task(
                task_id,
                phase="clustering",
                message="正在执行 KMeans 聚类",
                progress_percent=65.0,
            )
            self._cluster_items(matched_items, cluster_count)
            self._append_log(task_id, "聚类完成")

            self._update_task(
                task_id,
                phase="writing_output",
                message=f"正在以{('移动' if task['output_mode'] == 'move' else '复制')}方式写入聚类结果文件夹",
                progress_percent=75.0,
            )
            clusters = self._write_cluster_outputs(
                task_id,
                output_dir,
                matched_items,
                failed_items,
                output_mode=task["output_mode"],
            )
            successful_items = [item for item in matched_items if item.get("output_path")]

            summary_paths = self._write_summary_files(
                task_id=task_id,
                output_dir=output_dir,
                source_dir=source_dir,
                cluster_count=cluster_count,
                matched_items=successful_items,
                failed_items=failed_items,
                clusters=clusters,
                output_mode=task["output_mode"],
                status="awaiting_missing_feature_decision" if missing_feature_items else "completed",
                missing_feature_decision="pending" if missing_feature_items else "not_needed",
            )

            if missing_feature_items:
                self._update_task(
                    task_id,
                    status="awaiting_missing_feature_decision",
                    phase="awaiting_missing_feature_decision",
                    message=(
                        f"聚类结果已输出，发现 {len(missing_feature_items)} 个未匹配到特征的视频。"
                        "请选择保留，或移入当前任务目录下的 feature_not_found_discarded 文件夹。"
                    ),
                    clusters=clusters,
                    summary_json=summary_paths["summary_json"],
                    summary_csv=summary_paths["summary_csv"],
                    failed_json=summary_paths["failed_json"],
                    failed_items=failed_items,
                    missing_feature_items=missing_feature_items,
                    missing_feature_videos=len(missing_feature_items),
                    missing_feature_decision="pending",
                    copied_videos=len(successful_items),
                    progress_percent=98.0,
                )
                self._append_log(task_id, f"等待用户决定 {len(missing_feature_items)} 个缺特征视频是否保留")
                return

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._update_task(
                task_id,
                status="completed",
                phase="completed",
                message="聚类任务完成",
                clusters=clusters,
                summary_json=summary_paths["summary_json"],
                summary_csv=summary_paths["summary_csv"],
                failed_json=summary_paths["failed_json"],
                failed_items=failed_items,
                missing_feature_items=missing_feature_items,
                missing_feature_videos=len(missing_feature_items),
                missing_feature_decision="not_needed",
                matched_videos=len(matched_items),
                failed_videos=len(failed_items),
                copied_videos=len(successful_items),
                progress_percent=100.0,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )
            self._append_log(task_id, f"任务完成，耗时 {duration_seconds} 秒")
        except Exception as exc:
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

    def _scan_videos(self, source_dir: Path, output_root_dir: Path) -> List[str]:
        video_files: List[str] = []
        skip_output_tree = is_subpath(output_root_dir, source_dir)
        for root, dirs, files in os.walk(source_dir):
            root_path = Path(root).resolve()
            if skip_output_tree and is_subpath(root_path, output_root_dir):
                dirs[:] = []
                continue

            for file_name in files:
                ext = Path(file_name).suffix.lower()
                if ext in SUPPORTED_VIDEO_EXTENSIONS:
                    video_files.append(str((root_path / file_name).resolve()))

        video_files.sort()
        return video_files

    def _load_feature_items(self, task_id: str, video_files: List[str]):
        self.dataset_manager.reload_metadata()
        self.dataset_manager.reload_embeddings()

        metadata_by_path: Dict[str, str] = {}
        metadata_by_filename: Dict[str, List[str]] = {}
        for clip_id, meta in self.dataset_manager.metadata.items():
            video_path = meta.get("video_path")
            if video_path:
                normalized = normalize_video_path(video_path)
                metadata_by_path[normalized] = clip_id
                filename_key = Path(video_path).name.lower()
                metadata_by_filename.setdefault(filename_key, []).append(clip_id)

        matched_items = []
        failed_items = []
        total = len(video_files)

        for index, video_path in enumerate(video_files, start=1):
            clip_id = self.dataset_manager.make_clip_id(video_path)
            embedding = self.dataset_manager.embeddings.get(clip_id)
            match_source = "clip_id"
            if embedding is None:
                fallback_clip_id = metadata_by_path.get(normalize_video_path(video_path))
                if fallback_clip_id:
                    clip_id = fallback_clip_id
                    embedding = self.dataset_manager.embeddings.get(clip_id)
                    match_source = "metadata_path"
            if embedding is None:
                filename_key = Path(video_path).name.lower()
                filename_clip_ids = metadata_by_filename.get(filename_key, [])
                if filename_clip_ids:
                    valid_clip_ids = []
                    for candidate_clip_id in filename_clip_ids:
                        candidate_embedding = self.dataset_manager.embeddings.get(candidate_clip_id)
                        if candidate_embedding is None:
                            continue
                        candidate_array = np.asarray(candidate_embedding, dtype=np.float32)
                        if candidate_array.shape == (517,):
                            valid_clip_ids.append(candidate_clip_id)

                    if len(valid_clip_ids) == 1:
                        clip_id = valid_clip_ids[0]
                        embedding = self.dataset_manager.embeddings.get(clip_id)
                        match_source = "filename"
                    elif len(valid_clip_ids) > 1:
                        clip_id = valid_clip_ids[0]
                        embedding = self.dataset_manager.embeddings.get(clip_id)
                        match_source = "filename_ambiguous"
                        self._append_log(
                            task_id,
                            f"文件名匹配发现重复项，已取第一个可用特征：{Path(video_path).name} -> {clip_id}，候选数 {len(valid_clip_ids)}",
                        )

            if embedding is None:
                failed_items.append(
                    {
                        "video_path": video_path,
                        "reason": "feature_not_found",
                    }
                )
            else:
                embedding_array = np.asarray(embedding, dtype=np.float32)
                if embedding_array.shape != (517,):
                    failed_items.append(
                        {
                            "video_path": video_path,
                            "clip_id": clip_id,
                            "reason": f"invalid_feature_shape:{list(embedding_array.shape)}",
                        }
                    )
                else:
                    matched_items.append(
                        {
                            "clip_id": clip_id,
                            "original_video_path": video_path,
                            "video_path": video_path,
                            "feature": embedding_array,
                            "feature_match_source": match_source,
                        }
                    )

            if index == total or index % 20 == 0:
                progress = 10.0 + (index / total) * 50.0
                self._update_task(
                    task_id,
                    processed_videos=index,
                    matched_videos=len(matched_items),
                    failed_videos=len(failed_items),
                    progress_percent=round(progress, 2),
                )
                self._append_log(
                    task_id,
                    f"特征读取进度 {index}/{total}，有效 {len(matched_items)}，失败 {len(failed_items)}",
                )

        return matched_items, failed_items

    def _collect_missing_feature_items(self, failed_items: List[dict]) -> List[dict]:
        return [deepcopy(item) for item in failed_items if item.get("reason") == "feature_not_found"]

    def _cluster_items(self, matched_items: List[dict], cluster_count: int):
        features = np.stack([item["feature"] for item in matched_items], axis=0)
        model = KMeans(n_clusters=cluster_count, random_state=42, n_init=10)
        labels = model.fit_predict(features)
        for item, label in zip(matched_items, labels):
            item["cluster_id"] = int(label)
            item["cluster_name"] = f"cluster_{int(label):03d}"

    def _write_cluster_outputs(
        self,
        task_id: str,
        output_dir: Path,
        matched_items: List[dict],
        failed_items: List[dict],
        output_mode: str,
    ) -> List[dict]:
        cluster_counts: Dict[int, int] = {}
        total = len(matched_items)
        moved_items: List[dict] = []

        for index, item in enumerate(matched_items, start=1):
            cluster_name = item["cluster_name"]
            cluster_dir = output_dir / cluster_name
            cluster_dir.mkdir(parents=True, exist_ok=True)

            src_path = Path(item["video_path"])
            try:
                target_name = self._build_target_name(item["clip_id"], src_path.name)
                target_path = self._make_unique_path(cluster_dir / target_name)
                if output_mode == "move":
                    shutil.move(str(src_path), str(target_path))
                    item["video_path"] = str(target_path)
                    moved_items.append(item)
                else:
                    shutil.copy2(src_path, target_path)
                item["output_path"] = str(target_path)
                cluster_counts[item["cluster_id"]] = cluster_counts.get(item["cluster_id"], 0) + 1
            except Exception as exc:
                failed_items.append(
                    {
                        "video_path": item["video_path"],
                        "clip_id": item["clip_id"],
                        "reason": f"copy_failed:{exc}",
                    }
                )
                item["output_path"] = None

            progress = 75.0 + (index / total) * 20.0
            self._update_task(
                task_id,
                copied_videos=len([m for m in matched_items if m.get("output_path")]),
                failed_videos=len(failed_items),
                progress_percent=round(progress, 2),
            )
            if index == total or index % 20 == 0:
                self._append_log(task_id, f"结果输出进度 {index}/{total}")

        if output_mode == "move" and moved_items:
            self._sync_move_side_effects(task_id, moved_items)

        clusters = [
            {
                "cluster_id": cluster_id,
                "cluster_name": f"cluster_{cluster_id:03d}",
                "video_count": count,
            }
            for cluster_id, count in sorted(cluster_counts.items())
        ]
        if failed_items:
            self._append_log(task_id, f"共有 {len(failed_items)} 个视频未能参与聚类")
        return clusters

    def _sync_move_side_effects(self, task_id: str, moved_items: List[dict]):
        metadata_changed = False
        output_json_changed = False

        for item in moved_items:
            old_path = item.get("original_video_path") or item.get("video_path")
            new_path = item.get("output_path")
            clip_id = item.get("clip_id")
            if not old_path or not new_path or not clip_id:
                continue

            if self._update_bad_sample_metadata_path(clip_id, old_path, new_path):
                metadata_changed = True
            if self._update_outputs_video_json_path(old_path, new_path, clip_id=clip_id):
                output_json_changed = True

        if metadata_changed:
            self.dataset_manager.save_metadata_with_timestamp_backup(reason="video_clustering_move")
            self._append_log(task_id, "已同步更新坏样本检测 metadata.json 中的视频路径")
        if output_json_changed:
            self._append_log(task_id, "outputs/video JSON paths synced")


    def _update_bad_sample_metadata_path(self, clip_id: str, old_path: str, new_path: str) -> bool:
        meta = self.dataset_manager.metadata.get(clip_id)
        if meta is not None:
            meta["video_path"] = str(new_path)
            return True

        old_normalized = normalize_video_path(old_path)
        for metadata_clip_id, metadata in self.dataset_manager.metadata.items():
            video_path = metadata.get("video_path")
            if video_path and normalize_video_path(video_path) == old_normalized:
                metadata["video_path"] = str(new_path)
                return True
        return False

    def _get_outputs_video_dirs(self) -> List[Path]:
        candidates = [
            Path.cwd() / "outputs" / "video",
            OUTPUTS_VIDEO_DIR,
            PROJECT_ROOT.parent / "outputs" / "video",
        ]
        existing_dirs: List[Path] = []
        seen = set()
        for path in candidates:
            resolved = path.resolve()
            key = str(resolved).lower()
            if key in seen or not resolved.exists() or not resolved.is_dir():
                continue
            seen.add(key)
            existing_dirs.append(resolved)
        return existing_dirs

    def _update_outputs_video_json_path(
        self,
        old_path: str,
        new_path: str,
        output_json_dirs: Optional[List[Path]] = None,
        clip_id: Optional[str] = None,
    ) -> bool:
        repository = OutputVideoRepository(output_json_dirs or self._get_outputs_video_dirs())
        result = repository.update_file_path(old_path, new_path, clip_id=clip_id)
        return result.updated

    def _write_summary_files(
        self,
        task_id: str,
        output_dir: Path,
        source_dir: Path,
        cluster_count: int,
        matched_items: List[dict],
        failed_items: List[dict],
        clusters: List[dict],
        output_mode: str,
        status: str = "completed",
        missing_feature_decision: str = "not_needed",
        success_videos_override: Optional[int] = None,
        total_videos_override: Optional[int] = None,
    ) -> Dict[str, str]:
        summary_json_path = output_dir / "cluster_summary.json"
        summary_csv_path = output_dir / "cluster_summary.csv"
        failed_json_path = output_dir / "failed_files.json"
        missing_feature_items = [item for item in failed_items if item.get("reason") == "feature_not_found"]

        success_videos = int(success_videos_override) if success_videos_override is not None else len(matched_items)
        total_videos = int(total_videos_override) if total_videos_override is not None else success_videos + len(failed_items)
        summary = {
            "task_id": task_id,
            "status": status,
            "source_dir": str(source_dir),
            "output_dir": str(output_dir),
            "cluster_count": cluster_count,
            "total_videos": total_videos,
            "success_videos": success_videos,
            "failed_videos": len(failed_items),
            "missing_feature_videos": len(missing_feature_items),
            "missing_feature_decision": missing_feature_decision,
            "clusters": clusters,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "output_mode": output_mode,
        }

        with open(summary_json_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)

        with open(failed_json_path, "w", encoding="utf-8") as f:
            json.dump(failed_items, f, ensure_ascii=False, indent=2)

        with open(summary_csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "clip_id",
                    "cluster_id",
                    "cluster_name",
                    "video_path",
                    "output_path",
                ],
            )
            writer.writeheader()
            for item in matched_items:
                writer.writerow(
                    {
                        "clip_id": item["clip_id"],
                        "cluster_id": item["cluster_id"],
                        "cluster_name": item["cluster_name"],
                        "video_path": item["video_path"],
                        "output_path": item.get("output_path", ""),
                    }
                )

        self._append_log(task_id, "汇总文件已生成")
        return {
            "summary_json": str(summary_json_path),
            "summary_csv": str(summary_csv_path),
            "failed_json": str(failed_json_path),
        }

    def _build_missing_feature_target_path(self, source_dir: Path, discard_dir: Path, src_path: Path) -> Path:
        try:
            return discard_dir / src_path.resolve().relative_to(source_dir.resolve())
        except Exception:
            return discard_dir / src_path.name

    def _build_target_name(self, clip_id: str, original_name: str) -> str:
        return Path(original_name).name

    def _make_unique_path(self, path: Path) -> Path:
        if not path.exists():
            return path

        index = 1
        while True:
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            if not candidate.exists():
                return candidate
            index += 1

    def _append_log(self, task_id: str, message: str):
        self._task_store.append_log(task_id, message)

    def _update_task(self, task_id: str, **kwargs):
        self._task_store.update_task(task_id, **kwargs)

    def _parse_task_datetime(self, value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value))
        except Exception:
            return None
