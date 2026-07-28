import re
import traceback
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from core.fs.file_ops import make_unique_file_path, move_file
from core.fs.jsonio import atomic_write_json
from core.fs.video_scanner import scan_video_files
from core.tasking import InMemoryTaskStore


MP4_SUFFIX = ".mp4"
ID_SUFFIX_PATTERN = re.compile(
    r"^(?P<base>.+?-\d+)_(?P<clip_id>[0-9a-zA-Z]{6,64})(?:_(?P<dup>\d+))?$"
)


class MP4FlattenMoveService:
    def __init__(self):
        self._task_store = InMemoryTaskStore()

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "任务已创建，等待执行",
            "source_dir": str(request_data["source_dir"]).strip(),
            "output_dir": str(request_data["output_dir"]).strip(),
            "total_files": 0,
            "processed_files": 0,
            "moved_files": 0,
            "renamed_files": 0,
            "conflict_renamed_files": 0,
            "skipped_files": 0,
            "failed_files": 0,
            "summary_json": None,
            "failed_json": None,
            "results": [],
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

    def run_task(self, task_id: str):
        task = self.get_task(task_id)
        if not task:
            return

        started_at = datetime.now()
        results: List[dict] = []
        failed_items: List[dict] = []
        summary_paths = {"summary_json": None, "failed_json": None}

        try:
            source_dir = Path(task["source_dir"]).resolve()
            output_dir = Path(task["output_dir"]).resolve()
            output_dir.mkdir(parents=True, exist_ok=True)

            self._update_task(
                task_id,
                status="running",
                phase="scanning",
                message="正在扫描 MP4 文件",
                started_at=started_at.isoformat(timespec="seconds"),
                progress_percent=5.0,
            )

            files = self._scan_mp4_files(source_dir)
            total_files = len(files)
            self._update_task(
                task_id,
                total_files=total_files,
                message=f"扫描完成，共找到 {total_files} 个 MP4 文件",
                progress_percent=10.0,
            )
            self._append_log(task_id, f"扫描目录完成，共找到 {total_files} 个 MP4 文件")

            if total_files == 0:
                raise ValueError("输入目录及其子目录中未找到 .mp4 文件")

            self._update_task(
                task_id,
                phase="moving",
                message="正在搬移并重命名 MP4 文件",
                progress_percent=15.0,
            )

            moved_files = 0
            renamed_files = 0
            conflict_renamed_files = 0
            skipped_files = 0

            for index, src_path in enumerate(files, start=1):
                original_name = src_path.name
                cleaned_name = self._build_clean_name(src_path.name)
                target_path = output_dir / cleaned_name

                try:
                    if src_path.parent == output_dir and src_path.name == cleaned_name:
                        skipped_files += 1
                        result_item = {
                            "source_path": str(src_path),
                            "target_path": str(src_path),
                            "original_name": original_name,
                            "final_name": src_path.name,
                            "renamed": False,
                            "conflict_renamed": False,
                            "action": "skipped",
                            "reason": "already_in_output_root",
                        }
                        results.append(result_item)
                        self._append_log(task_id, f"已跳过 {original_name}，文件已在输出目录根层")
                    else:
                        unique_target_path, has_conflict_suffix = self._make_unique_file_path(target_path, src_path)
                        move_file(src_path, unique_target_path)

                        renamed = original_name != unique_target_path.name
                        if renamed:
                            renamed_files += 1
                        if has_conflict_suffix:
                            conflict_renamed_files += 1
                        moved_files += 1

                        result_item = {
                            "source_path": str(src_path),
                            "target_path": str(unique_target_path),
                            "original_name": original_name,
                            "final_name": unique_target_path.name,
                            "renamed": renamed,
                            "conflict_renamed": has_conflict_suffix,
                            "action": "moved",
                            "reason": None,
                        }
                        results.append(result_item)
                        self._append_log(task_id, f"已移动 {original_name} -> {unique_target_path.name}")
                except Exception as exc:
                    failed_items.append(
                        {
                            "source_path": str(src_path),
                            "original_name": original_name,
                            "reason": str(exc),
                        }
                    )
                    self._append_log(task_id, f"处理失败 {original_name}: {exc}")

                progress = round(15.0 + (index / total_files) * 80.0, 2)
                self._update_task(
                    task_id,
                    processed_files=index,
                    moved_files=moved_files,
                    renamed_files=renamed_files,
                    conflict_renamed_files=conflict_renamed_files,
                    skipped_files=skipped_files,
                    failed_files=len(failed_items),
                    results=results,
                    failed_items=failed_items,
                    progress_percent=progress,
                )

            summary_paths = self._write_summary_files(
                output_dir=output_dir,
                task_id=task_id,
                source_dir=source_dir,
                results=results,
                failed_items=failed_items,
            )

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            self._update_task(
                task_id,
                status="completed",
                phase="completed",
                message="MP4 扁平搬移任务完成",
                moved_files=moved_files,
                renamed_files=renamed_files,
                conflict_renamed_files=conflict_renamed_files,
                skipped_files=skipped_files,
                failed_files=len(failed_items),
                summary_json=summary_paths["summary_json"],
                failed_json=summary_paths["failed_json"],
                results=results,
                failed_items=failed_items,
                progress_percent=100.0,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )
            self._append_log(
                task_id,
                (
                    f"任务完成，成功移动 {moved_files} 个文件，"
                    f"重命名 {renamed_files} 个，失败 {len(failed_items)} 个"
                ),
            )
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
                summary_json=summary_paths.get("summary_json"),
                failed_json=summary_paths.get("failed_json"),
                results=results,
                failed_items=failed_items,
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=duration_seconds,
            )

    def _scan_mp4_files(self, source_dir: Path) -> List[Path]:
        return scan_video_files(source_dir, extensions={MP4_SUFFIX})

    def _build_clean_name(self, filename: str) -> str:
        path = Path(filename)
        stem = path.stem
        match = ID_SUFFIX_PATTERN.match(stem)
        cleaned_stem = match.group("base") if match else stem
        return f"{cleaned_stem}{path.suffix.lower()}"

    def _make_unique_file_path(self, target_path: Path, source_path: Path) -> tuple[Path, bool]:
        return make_unique_file_path(target_path, source_path)

    def _write_summary_files(
        self,
        output_dir: Path,
        task_id: str,
        source_dir: Path,
        results: List[dict],
        failed_items: List[dict],
    ) -> Dict[str, str]:
        summary_json_path = output_dir / "mp4_flatten_move_summary.json"
        failed_json_path = output_dir / "mp4_flatten_move_failed.json"
        summary = {
            "task_id": task_id,
            "source_dir": str(source_dir),
            "output_dir": str(output_dir),
            "total_files": len(results) + len(failed_items),
            "moved_files": sum(1 for item in results if item.get("action") == "moved"),
            "renamed_files": sum(1 for item in results if item.get("renamed")),
            "conflict_renamed_files": sum(1 for item in results if item.get("conflict_renamed")),
            "skipped_files": sum(1 for item in results if item.get("action") == "skipped"),
            "failed_files": len(failed_items),
            "results": results,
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

    def _append_log(self, task_id: str, message: str):
        self._task_store.append_log(task_id, message)

    def _update_task(self, task_id: str, **kwargs):
        self._task_store.update_task(task_id, **kwargs)
