from __future__ import annotations

import json
import math
import os
import re
import subprocess
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Optional

from core.fs.jsonio import atomic_write_json, read_json
from core.fs.path_safety import is_subpath
from core.media.ffmpeg import get_ffmpeg_exe, get_video_duration
from core.paths import OUTPUT_ROOT
from core.tasking import InMemoryTaskStore, finish_failed_task
from features.song_alignment.services.hybrid_aligner import (
    align_lrc,
    build_preview_cues,
    normalize_text,
    parse_lrc_bytes,
)
from features.song_alignment.services.song_fetcher import (
    DownloadedSong,
    SongCandidate,
    candidate_output_paths,
    download_candidate_with_retry,
    resolve_candidate,
    safe_filename,
)
from features.song_alignment.services.vocal_separator import (
    VocalSeparationError,
    separate_vocals,
)

from .library_browser import MobileLibraryBrowser, MobileLibraryError


MOBILE_OUTPUT_ROOT = OUTPUT_ROOT / "mobile_workflow"
MOBILE_REVIEW_PREVIEW_VERSION = 3
MOBILE_REVIEW_PREVIEW_DIRECTORY = (
    f"mobile_review_previews_v{MOBILE_REVIEW_PREVIEW_VERSION}"
)
MOBILE_REVIEW_PREVIEW_MAX_SECONDS = 30.0
REVIEW_COMMIT_JOURNAL_FILENAME = "review_commit_journal.json"
SEGMENT_COMMIT_RECEIPT_FILENAME = "segment_review_commit.json"
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
AWAITING_REVIEW_STATUS = "awaiting_review"
AWAITING_LYRICS_REVIEW_STATUS = "awaiting_lyrics_review"
AWAITING_SEGMENT_REVIEW_STATUS = "awaiting_segment_review"
MINIMUM_SONG_SEGMENT_SECONDS = 3.0
MATERIAL_MARKER_PATTERN = re.compile(r"(?<![0-9A-Za-z\u4e00-\u9fff])([人景物])-")
INSTRUMENTAL_METADATA_FIELDS = (
    "original_line_num",
    "gap_type",
    "beat_count",
    "beat_times",
    "split_source",
    "bpm",
)


class MobileWorkflowError(RuntimeError):
    pass


class MobileWorkflowPreviewError(MobileWorkflowError):
    pass


class MobileWorkflowCancelled(MobileWorkflowError):
    pass


class _PersistentMobileTaskStore(InMemoryTaskStore):
    """Persist mobile task metadata so a backend restart does not lose reviews."""

    STATE_FILENAME = "task_state.json"

    def __init__(self, output_root: Path, *, max_logs: int) -> None:
        self._output_root = Path(output_root)
        self._persistence_lock = threading.RLock()
        super().__init__(max_logs=max_logs)
        self._load_snapshots()

    def _load_snapshots(self) -> None:
        paths = sorted(
            self._output_root.glob(f"*/{self.STATE_FILENAME}"),
            key=lambda item: item.stat().st_mtime,
        )
        for path in paths:
            payload = read_json(path, default={})
            if not isinstance(payload, dict):
                continue
            task_id = str(payload.get("task_id") or "").strip()
            if task_id != path.parent.name or not re.fullmatch(r"[0-9a-f]{12}", task_id):
                continue
            status = str(payload.get("status") or "queued")
            phase = str(payload.get("phase") or "")
            recoverable_action = None
            if status in {"queued", "running"} and phase == "matching":
                recoverable_action = "matching"
            elif status in {"queued", "running"} and phase in {"composing", "muxing"}:
                recoverable_action = "composing"
            if recoverable_action:
                payload.update(
                    status="queued",
                    recovery_pending=True,
                    recovery_action=recoverable_action,
                    message="The backend restarted at a recoverable checkpoint; resuming shortly.",
                    finished_at=None,
                )
            elif status not in TERMINAL_STATUSES | {
                AWAITING_REVIEW_STATUS,
                AWAITING_LYRICS_REVIEW_STATUS,
                AWAITING_SEGMENT_REVIEW_STATUS,
            }:
                payload.update(
                    status="failed",
                    phase="interrupted",
                    message=(
                        "The backend restarted before reaching a recoverable review "
                        "checkpoint. Please start this workflow again."
                    ),
                    finished_at=datetime.now().isoformat(timespec="seconds"),
                )
            try:
                super().create_task(payload, task_id=task_id)
            except ValueError:
                continue

    def _persist(self, task_id: str, *, strict: bool = False) -> bool:
        task = super().get_task(task_id)
        if task is None:
            return False
        try:
            with self._persistence_lock:
                state_path = self._output_root / task_id / self.STATE_FILENAME
                atomic_write_json(state_path, task)
                persisted = read_json(state_path, default=None)
                if persisted != task:
                    raise OSError("task snapshot verification failed")
            return True
        except (OSError, TypeError, ValueError):
            if strict:
                raise
            return False

    def create_task(
        self,
        task_data: Mapping[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> str:
        created_task_id = super().create_task(task_data, task_id=task_id)
        self._persist(created_task_id)
        return created_task_id

    def update_task(self, task_id: str, **updates: Any) -> bool:
        updated = super().update_task(task_id, **updates)
        if updated:
            self._persist(task_id, strict=True)
        return updated

    def restore_task(self, task_id: str, snapshot: Mapping[str, Any]) -> None:
        restored = deepcopy(dict(snapshot))
        restored["task_id"] = task_id
        with self._lock:
            if task_id not in self._tasks:
                raise KeyError(task_id)
            self._tasks[task_id] = restored
        self._persist(task_id, strict=True)

    def append_log(self, task_id: str, message: str) -> bool:
        appended = super().append_log(task_id, message)
        if appended:
            self._persist(task_id)
        return appended


class MobileWorkflowService:
    def __init__(
        self,
        output_root: str | Path = MOBILE_OUTPUT_ROOT,
        library_browser: MobileLibraryBrowser | None = None,
    ) -> None:
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self._task_store = _PersistentMobileTaskStore(self.output_root, max_logs=300)
        self.library_browser = library_browser or MobileLibraryBrowser()
        self._review_lock = threading.RLock()
        self._review_cache_lock = threading.RLock()
        self._review_payload_cache: OrderedDict[
            str,
            tuple[tuple[object, ...], dict],
        ] = OrderedDict()
        self._mobile_preview_locks_guard = threading.Lock()
        self._mobile_preview_locks: dict[str, threading.Lock] = {}
        self._recovery_claims: set[str] = set()
        self._recover_commit_checkpoints()
        self._recover_latest_orphaned_review()

    @staticmethod
    def _payload_hash(payload: Mapping[str, object]) -> str:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return sha256(encoded).hexdigest()

    def _review_journal_path(self, task_id: str) -> Path:
        return self.output_root / task_id / REVIEW_COMMIT_JOURNAL_FILENAME

    def _segment_receipt_path(self, task_id: str) -> Path:
        return self.output_root / task_id / SEGMENT_COMMIT_RECEIPT_FILENAME

    def _recover_commit_checkpoints(self) -> None:
        """Reconcile commit receipts before exposing restored tasks to callers."""

        for task_dir in sorted(path for path in self.output_root.iterdir() if path.is_dir()):
            task_id = task_dir.name
            if not re.fullmatch(r"[0-9a-f]{12}", task_id):
                continue
            review_journal = read_json(
                task_dir / REVIEW_COMMIT_JOURNAL_FILENAME,
                default=None,
            )
            if isinstance(review_journal, dict):
                try:
                    if bool(review_journal.get("accepted")):
                        self._ensure_accepted_review_commit(
                            task_id,
                            review_journal,
                            force_recovery=True,
                        )
                    else:
                        self._rollback_review_commit(task_id, review_journal)
                except Exception:
                    # Keep the journal intact. The next startup or commit replay can
                    # finish the same idempotent reconciliation.
                    pass
            segment_receipt = read_json(
                task_dir / SEGMENT_COMMIT_RECEIPT_FILENAME,
                default=None,
            )
            if isinstance(segment_receipt, dict) and segment_receipt.get("accepted"):
                try:
                    self._ensure_accepted_segment_commit(
                        task_id,
                        segment_receipt,
                        force_recovery=True,
                    )
                except Exception:
                    pass
            elif isinstance(segment_receipt, dict):
                try:
                    paths = dict(segment_receipt.get("paths") or {})
                    original = dict(segment_receipt.get("original") or {})
                    atomic_write_json(
                        Path(str(paths["timeline_json"])),
                        original.get("timeline") or [],
                    )
                    atomic_write_json(
                        Path(str(paths["segment_review_json"])),
                        original.get("segment_review") or {},
                    )
                    previous_task = segment_receipt.get("previous_task")
                    if isinstance(previous_task, dict):
                        if self._task_store.get_task(task_id) is None:
                            self._task_store.create_task(previous_task, task_id=task_id)
                        else:
                            self._task_store.restore_task(task_id, previous_task)
                    (task_dir / SEGMENT_COMMIT_RECEIPT_FILENAME).unlink(missing_ok=True)
                except Exception:
                    pass

    def _rollback_review_commit(self, task_id: str, journal: Mapping[str, object]) -> None:
        paths = dict(journal.get("paths") or {})
        original = dict(journal.get("original") or {})
        candidates_path = Path(str(paths.get("candidates_json") or ""))
        review_path = Path(str(paths.get("review_selections_json") or ""))
        selection_path = Path(str(paths.get("selection_json") or ""))
        if str(candidates_path):
            atomic_write_json(candidates_path, original.get("candidates") or {})
        if str(review_path):
            atomic_write_json(review_path, original.get("review_selections") or {})
        if bool(original.get("selection_existed")):
            atomic_write_json(selection_path, original.get("selection") or {})
        else:
            selection_path.unlink(missing_ok=True)
        staged = [
            {
                "path": item.get("path"),
                "staged_path": item.get("staged_path"),
            }
            for item in journal.get("deletions") or []
            if isinstance(item, dict)
        ]
        restore_errors = self._restore_staged_review_deletions(staged)
        if restore_errors:
            raise OSError("; ".join(restore_errors))
        previous_task = journal.get("previous_task")
        if isinstance(previous_task, dict):
            if self._task_store.get_task(task_id) is None:
                self._task_store.create_task(previous_task, task_id=task_id)
            else:
                self._task_store.restore_task(task_id, previous_task)
        self._review_journal_path(task_id).unlink(missing_ok=True)

    def _ensure_accepted_review_commit(
        self,
        task_id: str,
        journal: Mapping[str, object],
        *,
        force_recovery: bool = False,
    ) -> None:
        paths = dict(journal.get("paths") or {})
        committed = dict(journal.get("committed") or {})
        atomic_write_json(
            Path(str(paths["candidates_json"])),
            committed.get("candidates") or {},
        )
        atomic_write_json(
            Path(str(paths["review_selections_json"])),
            committed.get("review_selections") or {},
        )
        atomic_write_json(
            Path(str(paths["selection_json"])),
            committed.get("selection") or {},
        )
        task = self.get_task(task_id)
        task_updates = dict(journal.get("task_updates") or {})
        if task is None:
            previous_task = journal.get("previous_task")
            if not isinstance(previous_task, dict):
                raise MobileWorkflowError("review commit has no recoverable task snapshot")
            self._task_store.create_task(previous_task, task_id=task_id)
            task = self.get_task(task_id)
        if task and task.get("status") not in {"completed", "cancelled"}:
            needs_recovery = force_recovery or task.get("status") in {
                AWAITING_REVIEW_STATUS,
                "failed",
            }
            if needs_recovery:
                task_updates.update(
                    status="queued",
                    phase="composing",
                    recovery_pending=True,
                    recovery_action="composing",
                    review_resume_dispatched=False,
                    finished_at=None,
                )
            else:
                for key in (
                    "status",
                    "phase",
                    "message",
                    "progress_percent",
                    "review_resume_dispatched",
                    "recovery_pending",
                    "recovery_action",
                    "finished_at",
                ):
                    task_updates.pop(key, None)
            self._task_store.update_task(task_id, **task_updates)
        deletion_warnings = self._finalize_staged_review_deletions(
            task_id,
            [dict(item) for item in journal.get("deletions") or [] if isinstance(item, dict)],
        )
        recovered = dict(journal)
        recovered.update(
            accepted=True,
            phase="finalized",
            finalized_at=datetime.now().isoformat(timespec="seconds"),
        )
        if deletion_warnings:
            recovered["deletion_warnings"] = deletion_warnings
        atomic_write_json(self._review_journal_path(task_id), recovered)

    def _ensure_accepted_segment_commit(
        self,
        task_id: str,
        receipt: Mapping[str, object],
        *,
        force_recovery: bool = False,
    ) -> None:
        paths = dict(receipt.get("paths") or {})
        committed = dict(receipt.get("committed") or {})
        atomic_write_json(Path(str(paths["timeline_json"])), committed.get("timeline") or [])
        atomic_write_json(
            Path(str(paths["segment_review_json"])),
            committed.get("segment_review") or {},
        )
        task = self.get_task(task_id)
        if task is None:
            previous_task = receipt.get("previous_task")
            if not isinstance(previous_task, dict):
                raise MobileWorkflowError("segment commit has no recoverable task snapshot")
            self._task_store.create_task(previous_task, task_id=task_id)
            task = self.get_task(task_id)
        if task and task.get("status") not in {
            AWAITING_REVIEW_STATUS,
            "completed",
            "cancelled",
        }:
            updates = dict(receipt.get("task_updates") or {})
            if force_recovery or task.get("status") == "failed":
                updates.update(
                    status="queued",
                    phase="matching",
                    recovery_pending=True,
                    recovery_action="matching",
                    finished_at=None,
                )
            else:
                for key in (
                    "status",
                    "phase",
                    "message",
                    "progress_percent",
                    "recovery_pending",
                    "recovery_action",
                    "finished_at",
                ):
                    updates.pop(key, None)
            self._task_store.update_task(task_id, **updates)

    def claim_recovery(self, task_id: str) -> str | None:
        """Claim one recovered background continuation for this process."""

        with self._review_lock:
            task = self.get_task(task_id)
            action = str((task or {}).get("recovery_action") or "")
            if (
                not task
                or not task.get("recovery_pending")
                or action not in {"matching", "composing"}
                or task_id in self._recovery_claims
            ):
                return None
            self._recovery_claims.add(task_id)
            updates: dict[str, object] = {"recovery_pending": False}
            if action == "composing":
                # The recovered job owns the same composition continuation that
                # an idempotent review POST replay could otherwise claim.
                updates["review_resume_dispatched"] = True
            self._task_store.update_task(task_id, **updates)
            return action

    def claim_review_resume(self, task_id: str) -> bool:
        """Prevent duplicate composition jobs for repeated commit responses."""

        with self._review_lock:
            task = self.get_task(task_id)
            if (
                not task
                or task.get("status") != "queued"
                or task.get("phase") != "composing"
                or task.get("review_resume_dispatched")
            ):
                return False
            # A replayed accepted commit can also carry a startup-recovery claim.
            # This request is taking ownership of the continuation now, so clear
            # that claim atomically; otherwise the next polling GET could enqueue
            # a second composition job while this one is already running.
            self._task_store.update_task(
                task_id,
                review_resume_dispatched=True,
                recovery_pending=False,
                recovery_action=None,
            )
            return True

    def _recover_latest_orphaned_review(self) -> None:
        """Re-register the newest pre-snapshot review without rerunning matching."""

        current = self.get_task()
        if current and current.get("status") not in TERMINAL_STATUSES:
            return
        task_dirs = sorted(
            (path for path in self.output_root.iterdir() if path.is_dir()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for task_dir in task_dirs:
            task_id = task_dir.name
            if not re.fullmatch(r"[0-9a-f]{12}", task_id):
                continue
            if self._task_store.get_task(task_id) is not None:
                continue
            candidates_json = task_dir / "candidates.json"
            timeline_json = task_dir / "timeline.json"
            review_selections_json = task_dir / "review_selections.json"
            if not (
                candidates_json.is_file()
                and timeline_json.is_file()
                and review_selections_json.is_file()
            ):
                continue
            candidate_payload = read_json(candidates_json, default={})
            timeline = read_json(timeline_json, default=[])
            selected = read_json(review_selections_json, default={})
            if (
                not isinstance(candidate_payload, dict)
                or not isinstance(candidate_payload.get("lines"), list)
                or not candidate_payload["lines"]
                or not isinstance(timeline, list)
                or not timeline
                or not isinstance(selected, dict)
            ):
                continue
            library_root = self._candidate_library_root(candidate_payload)
            if library_root is None:
                continue
            try:
                self.library_browser.resolve_allowed(library_root)
            except MobileLibraryError:
                continue
            alignment_report_json = task_dir / "alignment_report.json"
            alignment = read_json(alignment_report_json, default={})
            if not isinstance(alignment, dict):
                alignment = {}
            song = alignment.get("song") if isinstance(alignment.get("song"), dict) else {}
            if not all(
                str(song.get(field) or "").strip()
                for field in ("source", "song_id", "name", "artist")
            ):
                continue
            candidate = SongCandidate(
                source=str(song.get("source") or ""),
                song_id=str(song.get("song_id") or ""),
                name=str(song.get("name") or ""),
                artist=str(song.get("artist") or ""),
                audio_url="",
                lrc_url="",
                link=str(song.get("link") or ""),
            )
            mp3_path, lrc_path = candidate_output_paths(candidate)
            if not mp3_path.is_file() or not lrc_path.is_file():
                continue
            total_lines = len(candidate_payload["lines"])
            valid_selected = self._valid_review_selections(candidate_payload, selected)
            valid_selected = {
                line_num: candidate_id
                for line_num, candidate_id in valid_selected.items()
                if self._recovered_selection_is_available(
                    candidate_payload,
                    library_root,
                    line_num,
                    candidate_id,
                )
            }
            created_at = datetime.fromtimestamp(task_dir.stat().st_ctime).isoformat(
                timespec="seconds"
            )
            candidate_limit = max(
                1,
                min(30, int(candidate_payload.get("candidate_limit") or 30)),
            )
            request = {
                "query": candidate.name,
                "artist": candidate.artist,
                "source": candidate.source,
                "song_id": candidate.song_id,
                "video_library_dir": str(library_root),
                "selected_libraries": ["."],
                "candidate_limit": candidate_limit,
                "match_pool_size": max(30, min(100, candidate_limit * 3)),
                "review_lyric_segments": (task_dir / "lyrics_review.json").is_file(),
                "overwrite": False,
                "timeout": 60.0,
            }
            self._task_store.create_task(
                {
                    "status": AWAITING_REVIEW_STATUS,
                    "phase": "reviewing",
                    "message": (
                        f"Recovered review progress: {len(valid_selected)}/{total_lines} "
                        "segments confirmed"
                    ),
                    "progress_percent": 68.0,
                    "request": request,
                    "cancel_requested": False,
                    "song": dict(song),
                    "mp3_path": str(mp3_path),
                    "lrc_path": str(lrc_path),
                    "lyrics_review_json": str(task_dir / "lyrics_review.json")
                    if (task_dir / "lyrics_review.json").is_file()
                    else None,
                    "lyric_segments_json": str(task_dir / "lyric_segments.json")
                    if (task_dir / "lyric_segments.json").is_file()
                    else None,
                    "timeline_json": str(timeline_json),
                    "alignment_report_json": str(alignment_report_json)
                    if alignment_report_json.is_file()
                    else None,
                    "coverage": alignment.get("coverage") or {},
                    "candidates_json": str(candidates_json),
                    "review_selections_json": str(review_selections_json),
                    "selection_json": str(task_dir / "selections.json")
                    if (task_dir / "selections.json").is_file()
                    else None,
                    "matched_lines": total_lines,
                    "reviewed_lines": len(valid_selected),
                    "total_lines": total_lines,
                    "compose_path": None,
                    "final_video_path": None,
                    "manifest_path": None,
                    "finished_at": None,
                    "duration_seconds": None,
                    "started_at": created_at,
                    "created_at": created_at,
                    "logs": [
                        "[recovery] Restored this review from its on-disk checkpoint"
                    ],
                },
                task_id=task_id,
            )
            return

    @classmethod
    def _candidate_library_root(cls, payload: dict) -> Path | None:
        paths = [
            str(candidate.get("path") or "").strip()
            for line in payload.get("lines") or []
            for candidate in line.get("candidates") or []
            if str(candidate.get("path") or "").strip()
        ]
        if not paths:
            return None
        try:
            root = Path(os.path.commonpath(paths)).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        return root.parent if root.is_file() else root

    @classmethod
    def _recovered_selection_is_available(
        cls,
        payload: dict,
        library_root: Path,
        line_num: str,
        candidate_id: str,
    ) -> bool:
        try:
            candidate = cls._find_candidate_in_payload(
                payload,
                int(line_num),
                candidate_id,
            )
        except (ValueError, MobileWorkflowError):
            return False
        path = cls._resolved_path(candidate.get("path"))
        return bool(
            path is not None
            and path.is_file()
            and is_subpath(path, library_root)
        )

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        task_id = self._task_store.create_task(
            {
                "status": "queued",
                "phase": "queued",
                "message": "任务已创建，等待执行",
                "progress_percent": 0.0,
                "request": dict(request_data),
                "cancel_requested": False,
                "song": None,
                "lyrics_review_json": None,
                "lyric_segments_json": None,
                "aligned_timeline_json": None,
                "segment_review_json": None,
                "segment_start_seconds": None,
                "segment_end_seconds": None,
                "segment_duration_seconds": None,
                "timeline_json": None,
                "alignment_report_json": None,
                "candidates_json": None,
                "review_selections_json": None,
                "review_commit_id": None,
                "segment_request_id": None,
                "selection_json": None,
                "matched_lines": 0,
                "reviewed_lines": 0,
                "total_lines": 0,
                "compose_path": None,
                "final_video_path": None,
                "manifest_path": None,
                "finished_at": None,
                "duration_seconds": None,
                "started_at": None,
            }
        )
        self._task_store.append_log(task_id, "移动端工作流已排队")
        return task_id

    def get_task(self, task_id: str | None = None) -> dict | None:
        return self._task_store.get_task(task_id)

    def cancel_task(self, task_id: str) -> bool:
        task = self.get_task(task_id)
        if task is None or task.get("status") in TERMINAL_STATUSES:
            return False
        if task.get("status") in {
            AWAITING_REVIEW_STATUS,
            AWAITING_LYRICS_REVIEW_STATUS,
            AWAITING_SEGMENT_REVIEW_STATUS,
        }:
            finished_at = datetime.now()
            started_at = self._task_started_at(task)
            self._task_store.update_task(
                task_id,
                status="cancelled",
                phase="cancelled",
                cancel_requested=True,
                message="任务已由手机端停止",
                finished_at=finished_at.isoformat(timespec="seconds"),
                duration_seconds=round((finished_at - started_at).total_seconds(), 3),
            )
            self._task_store.append_log(task_id, "人工审核已取消")
            return True
        self._task_store.update_task(
            task_id,
            cancel_requested=True,
            message="已请求停止，将在当前阶段结束后停止",
        )
        self._task_store.append_log(task_id, "收到停止请求")
        return True

    def run_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            return
        started_at = datetime.now()
        self._task_store.update_task(task_id, started_at=started_at.isoformat(timespec="seconds"))
        task_dir = self.output_root / task_id
        task_dir.mkdir(parents=True, exist_ok=True)

        try:
            request = dict(task.get("request") or {})
            self._set_phase(task_id, "validating", "正在检查工作流参数", 2)
            validated = self._validate_request(request)
            self._task_store.update_task(task_id, request=validated)
            self._check_cancel(task_id)

            self._set_phase(task_id, "downloading", "正在确认候选并获取 MP3/LRC", 10)
            candidate = self._resolve_song(validated)
            downloaded = self._download_song(candidate, validated)
            candidate = downloaded.candidate
            self._task_store.update_task(
                task_id,
                song=candidate.to_public_dict(),
                mp3_path=str(downloaded.mp3_path),
                lrc_path=str(downloaded.lrc_path),
            )
            if downloaded.attempts > 1:
                self._task_store.append_log(
                    task_id,
                    f"远端下载地址已刷新，第 {downloaded.attempts} 次尝试成功；歌曲版本保持不变",
                )
            self._task_store.append_log(
                task_id,
                f"歌曲已准备: {candidate.name} - {candidate.artist}"
                + ("（复用本地文件）" if downloaded.reused else ""),
            )
            self._check_cancel(task_id)
            if validated["review_lyric_segments"]:
                self._prepare_lyrics_review(task_id, downloaded.lrc_path)
                return
            self._continue_downloaded_song(task_id, downloaded, validated)
        except MobileWorkflowCancelled as exc:
            self._finish_cancelled(task_id, exc, started_at)
        except Exception as exc:
            finish_failed_task(
                self._task_store,
                task_id,
                exc,
                started_at,
                failure_updates={"progress_percent": float((self.get_task(task_id) or {}).get("progress_percent") or 0)},
            )

    def _continue_downloaded_song(
        self,
        task_id: str,
        downloaded: DownloadedSong,
        request: dict,
    ) -> None:
        task_dir = self.output_root / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        self._set_phase(task_id, "aligning", "正在生成人声级歌词时间轴", 28)
        alignment_report_json = task_dir / "alignment_report.json"
        try:
            timeline = self._build_timeline(downloaded, request)
        except Exception as exc:
            atomic_write_json(
                alignment_report_json,
                {
                    "version": 1,
                    "task_id": task_id,
                    "status": "failed",
                    "song": downloaded.candidate.to_public_dict(),
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                },
            )
            self._task_store.update_task(
                task_id,
                alignment_report_json=str(alignment_report_json),
            )
            raise
        lines = list(timeline["lines"])
        if not lines:
            raise MobileWorkflowError("歌词时间轴为空")
        coverage = timeline.get("coverage") or {}
        aligned_timeline_json = task_dir / "aligned_timeline.json"
        timeline_json = task_dir / "timeline.json"
        atomic_write_json(aligned_timeline_json, lines)
        atomic_write_json(timeline_json, lines)
        atomic_write_json(
            alignment_report_json,
            {
                "version": 1,
                "task_id": task_id,
                "status": "completed",
                "song": downloaded.candidate.to_public_dict(),
                "timeline": {
                    "line_count": len(lines),
                    "instrumental_segment_count": sum(
                        1 for line in lines if bool(line.get("is_instrumental"))
                    ),
                },
                "coverage": coverage,
            },
        )
        self._task_store.update_task(
            task_id,
            aligned_timeline_json=str(aligned_timeline_json),
            timeline_json=str(timeline_json),
            alignment_report_json=str(alignment_report_json),
            total_lines=len(lines),
            coverage=coverage,
        )
        self._task_store.append_log(task_id, f"时间轴完成，共 {len(lines)} 个画面段")
        self._check_cancel(task_id)

        self._prepare_segment_review(task_id, lines, downloaded.mp3_path)

    def _continue_segment_selection(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        request = dict(task.get("request") or {})
        lines = read_json(task.get("timeline_json"), default=[])
        if not isinstance(lines, list) or not lines:
            raise MobileWorkflowError("歌曲片段内没有可匹配的歌词")
        task_dir = self.output_root / task_id

        self._set_phase(task_id, "matching", "正在按歌词语义检索视频素材", 48)
        matches = self._match_lines(lines, request)
        self._check_cancel(task_id)

        self._set_phase(task_id, "selecting", "正在筛选时长合格的候选视频", 62)
        candidate_payload = self._build_review_candidates(
            lines,
            matches,
            self._video_duration,
            limit=request["candidate_limit"],
        )
        candidates_json = task_dir / "candidates.json"
        review_selections_json = task_dir / "review_selections.json"
        atomic_write_json(candidates_json, candidate_payload)
        atomic_write_json(review_selections_json, {})
        self._task_store.update_task(
            task_id,
            status=AWAITING_REVIEW_STATUS,
            phase="reviewing",
            message="候选视频已准备，请在手机上逐段确认",
            progress_percent=68.0,
            matched_lines=len(candidate_payload["lines"]),
            reviewed_lines=0,
            candidates_json=str(candidates_json),
            review_selections_json=str(review_selections_json),
        )
        self._task_store.append_log(
            task_id,
            f"已生成 {len(candidate_payload['lines'])} 段候选，等待手机端确认",
        )

    def _prepare_segment_review(
        self,
        task_id: str,
        lines: list[dict],
        song_path: Path,
    ) -> None:
        song_duration = float(self._song_duration(song_path))
        if not math.isfinite(song_duration) or song_duration <= 0:
            raise MobileWorkflowError("无法读取歌曲时长，不能选择高潮片段")
        payload = {
            "version": 1,
            "duration_seconds": round(song_duration, 3),
            "min_duration_seconds": MINIMUM_SONG_SEGMENT_SECONDS,
            "step_seconds": 0.1,
            "start_time": 0.0,
            "end_time": round(song_duration, 3),
            "audio_url": f"/api/mobile/workflows/{task_id}/source-audio",
            "lyrics": [
                {
                    "line_num": int(line.get("line_num") or index),
                    "original_line_num": int(
                        line.get("original_line_num")
                        or line.get("line_num")
                        or index
                    ),
                    "text": str(line.get("text") or ""),
                    "start_time": round(float(line.get("start_time") or 0.0), 3),
                    "end_time": round(float(line.get("end_time") or 0.0), 3),
                }
                for index, line in enumerate(lines, start=1)
            ],
        }
        segment_review_json = self.output_root / task_id / "segment_review.json"
        atomic_write_json(segment_review_json, payload)
        self._task_store.update_task(
            task_id,
            status=AWAITING_SEGMENT_REVIEW_STATUS,
            phase="segment_review",
            message="歌词时间轴已完成，请选择成片使用的歌曲开始和结束时间",
            progress_percent=44.0,
            segment_review_json=str(segment_review_json),
        )
        self._task_store.append_log(
            task_id,
            f"歌曲时长 {song_duration:.3f} 秒，等待选择高潮片段",
        )

    def _prepare_lyrics_review(self, task_id: str, lrc_path: Path) -> None:
        task_dir = self.output_root / task_id
        lines = parse_lrc_bytes(lrc_path.read_bytes())
        preview = build_preview_cues(lines)
        preview_by_line: dict[int, list[dict]] = {}
        for cue in preview:
            preview_by_line.setdefault(int(cue.original_line_num), []).append(
                {
                    "text": cue.text,
                    "start_time": cue.start_time,
                    "end_time": cue.end_time,
                }
            )
        review_lines = []
        for line in lines:
            original_line_num = line.index + 1
            timed_segments = preview_by_line.get(original_line_num) or []
            review_lines.append(
                {
                    "original_line_num": original_line_num,
                    "original_text": line.text,
                    "start_time": line.start,
                    "end_time": line.end,
                    "segments": [item["text"] for item in timed_segments],
                    "preview": timed_segments,
                }
            )
        payload = {"version": 1, "lines": review_lines}
        review_path = task_dir / "lyrics_review.json"
        atomic_write_json(review_path, payload)
        self._task_store.update_task(
            task_id,
            status=AWAITING_LYRICS_REVIEW_STATUS,
            phase="lyrics_review",
            message="短句已自动划分，请确认歌词断句边界",
            progress_percent=20.0,
            lyrics_review_json=str(review_path),
            total_lyric_lines=len(review_lines),
        )
        self._task_store.append_log(
            task_id,
            f"已生成 {len(review_lines)} 行歌词的短句预览，等待人工校验",
        )

    def get_lyrics_review(self, task_id: str) -> dict:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        payload = read_json(task.get("lyrics_review_json"), default={})
        if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
            raise MobileWorkflowError("歌词断句预览不存在")
        result = dict(payload)
        result.update(
            {
                "task_id": task_id,
                "status": task.get("status"),
                "song": dict(task.get("song") or {}),
            }
        )
        return result

    def confirm_lyrics_review(self, task_id: str, submitted_lines: list[dict]) -> dict:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        if task.get("status") != AWAITING_LYRICS_REVIEW_STATUS:
            raise MobileWorkflowError("当前任务不在歌词断句校验阶段")
        payload = self.get_lyrics_review(task_id)
        source_lines = {
            int(item["original_line_num"]): item
            for item in payload.get("lines") or []
        }
        submitted: dict[int, list[str]] = {}
        for item in submitted_lines:
            try:
                line_num = int(item.get("original_line_num"))
            except (TypeError, ValueError) as exc:
                raise MobileWorkflowError("歌词行号无效") from exc
            if line_num in submitted:
                raise MobileWorkflowError(f"第 {line_num} 行歌词重复提交")
            raw_segments = item.get("segments")
            if not isinstance(raw_segments, list):
                raise MobileWorkflowError(f"第 {line_num} 行歌词断句格式无效")
            segments = [str(value).strip() for value in raw_segments if str(value).strip()]
            if not segments or len(segments) > 80:
                raise MobileWorkflowError(f"第 {line_num} 行至少保留一个有效短句")
            if any(len(segment) > 200 or not normalize_text(segment) for segment in segments):
                raise MobileWorkflowError(f"第 {line_num} 行包含无效短句")
            submitted[line_num] = segments
        if set(submitted) != set(source_lines):
            raise MobileWorkflowError("必须逐行确认全部歌词，不能跨行移动字符")
        for line_num, source in source_lines.items():
            joined = "".join(submitted[line_num])
            if normalize_text(joined) != normalize_text(str(source.get("original_text") or "")):
                raise MobileWorkflowError(
                    f"第 {line_num} 行字符与原歌词不一致，请只调整分隔位置"
                )

        selected_payload = {
            "version": 1,
            "segments_by_line": {
                str(line_num): submitted[line_num]
                for line_num in sorted(submitted)
            },
        }
        selected_path = self.output_root / task_id / "lyric_segments.json"
        atomic_write_json(selected_path, selected_payload)
        request = dict(task.get("request") or {})
        request["_lyric_segments_by_line"] = selected_payload["segments_by_line"]
        self._task_store.update_task(
            task_id,
            status="queued",
            phase="aligning",
            message="歌词断句已确认，正在准备人声级时间对齐",
            progress_percent=24.0,
            request=request,
            lyric_segments_json=str(selected_path),
        )
        self._task_store.append_log(task_id, "歌词断句边界已人工确认")
        return self.get_task(task_id) or {"task_id": task_id, "status": "queued"}

    def continue_after_lyrics(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            return
        started_at = self._task_started_at(task)
        try:
            self._check_cancel(task_id)
            request = dict(task.get("request") or {})
            song = dict(task.get("song") or {})
            mp3_path = Path(str(task.get("mp3_path") or ""))
            lrc_path = Path(str(task.get("lrc_path") or ""))
            if not mp3_path.is_file() or not lrc_path.is_file():
                raise MobileWorkflowError("歌曲或 LRC 缓存不存在，无法继续对齐")
            candidate = SongCandidate(
                source=str(song.get("source") or request.get("source") or ""),
                song_id=str(song.get("song_id") or request.get("song_id") or ""),
                name=str(song.get("name") or request.get("query") or ""),
                artist=str(song.get("artist") or request.get("artist") or ""),
                audio_url="",
                lrc_url="",
                link=str(song.get("link") or ""),
            )
            downloaded = DownloadedSong(
                candidate=candidate,
                mp3_path=mp3_path,
                lrc_path=lrc_path,
                mp3_size=mp3_path.stat().st_size,
                lrc_size=lrc_path.stat().st_size,
                reused=True,
            )
            self._continue_downloaded_song(task_id, downloaded, request)
        except MobileWorkflowCancelled as exc:
            self._finish_cancelled(task_id, exc, started_at)
        except Exception as exc:
            finish_failed_task(
                self._task_store,
                task_id,
                exc,
                started_at,
                failure_updates={
                    "progress_percent": float(
                        (self.get_task(task_id) or {}).get("progress_percent") or 0
                    )
                },
            )

    def get_segment_review(self, task_id: str) -> dict:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        payload = read_json(task.get("segment_review_json"), default={})
        if not isinstance(payload, dict) or not isinstance(payload.get("lyrics"), list):
            raise MobileWorkflowError("歌曲片段选择数据不存在")
        result = dict(payload)
        result.update(
            {
                "task_id": task_id,
                "status": task.get("status"),
                "song": dict(task.get("song") or {}),
            }
        )
        return result

    def confirm_segment_review(
        self,
        task_id: str,
        start_seconds: float,
        end_seconds: float,
        request_id: str | None = None,
    ) -> dict:
        with self._review_lock:
            task = self.get_task(task_id)
            if task is None:
                raise MobileWorkflowError("工作流任务不存在")
            normalized_request_id = str(request_id or "").strip() or None
            request_hash = self._payload_hash(
                {
                    "start_time": round(float(start_seconds), 6),
                    "end_time": round(float(end_seconds), 6),
                }
            )
            receipt_path = self._segment_receipt_path(task_id)
            existing_receipt = read_json(receipt_path, default=None)
            if (
                normalized_request_id
                and isinstance(existing_receipt, dict)
                and existing_receipt.get("accepted")
                and existing_receipt.get("request_id") == normalized_request_id
            ):
                if existing_receipt.get("payload_hash") != request_hash:
                    raise MobileWorkflowError("同一个片段提交编号不能用于不同的时间范围")
                self._ensure_accepted_segment_commit(task_id, existing_receipt)
                restored = self.get_task(task_id) or task
                return {**restored, "segment_commit_replayed": True}
            if task.get("status") != AWAITING_SEGMENT_REVIEW_STATUS:
                raise MobileWorkflowError("当前任务不在歌曲片段选择阶段")
            review = self.get_segment_review(task_id)
            try:
                start = float(start_seconds)
                end = float(end_seconds)
                song_duration = float(review["duration_seconds"])
            except (KeyError, TypeError, ValueError) as exc:
                raise MobileWorkflowError("歌曲片段时间无效") from exc
            if not all(math.isfinite(value) for value in (start, end, song_duration)):
                raise MobileWorkflowError("歌曲片段时间必须是有限数值")
            if start < 0 or end > song_duration + 0.001:
                raise MobileWorkflowError(
                    f"歌曲片段必须位于 0 到 {song_duration:.3f} 秒之间"
                )
            if end <= start:
                raise MobileWorkflowError("歌曲片段结束时间必须晚于开始时间")
            duration = end - start
            if duration + 0.001 < MINIMUM_SONG_SEGMENT_SECONDS:
                raise MobileWorkflowError(
                    f"歌曲片段不能短于 {MINIMUM_SONG_SEGMENT_SECONDS:.0f} 秒"
                )

            aligned_lines = read_json(task.get("aligned_timeline_json"), default=[])
            if not isinstance(aligned_lines, list) or not aligned_lines:
                raise MobileWorkflowError("完整歌词时间轴不存在，无法截取歌曲片段")
            clipped_lines: list[dict] = []
            for source_line in aligned_lines:
                source_start = float(source_line.get("start_time") or 0.0)
                source_end = float(source_line.get("end_time") or source_start)
                overlap_start = max(start, source_start)
                overlap_end = min(end, source_end)
                # Sub-frame boundary remnants cannot produce a safe video segment.
                if overlap_end - overlap_start < 0.1 - 0.0005:
                    continue
                line = dict(source_line)
                source_line_num = int(source_line.get("line_num") or len(clipped_lines) + 1)
                line["source_line_num"] = source_line_num
                line["original_line_num"] = int(
                    source_line.get("original_line_num") or source_line_num
                )
                line["line_num"] = len(clipped_lines) + 1
                line["start_time"] = round(overlap_start - start, 3)
                line["end_time"] = round(overlap_end - start, 3)
                clipped_lines.append(line)
            if not clipped_lines:
                raise MobileWorkflowError("所选歌曲片段内没有足够长的歌词，请调整开始和结束时间")

            start = round(start, 3)
            end = round(end, 3)
            duration = round(end - start, 3)
            self._validate_segment_timeline(clipped_lines, duration)
            timeline_json = self.output_root / task_id / "timeline.json"
            segment_review_json = Path(str(task["segment_review_json"]))
            original_timeline = read_json(timeline_json, default=[])
            original_review = read_json(segment_review_json, default={})
            stored_review = dict(review)
            stored_review.pop("task_id", None)
            stored_review.pop("status", None)
            stored_review.pop("song", None)
            stored_review.update(
                start_time=start,
                end_time=end,
                selected_duration_seconds=duration,
                selected_line_count=len(clipped_lines),
            )
            task_updates = {
                "status": "queued",
                "phase": "matching",
                "message": "歌曲片段已确认，正在准备对应歌词的视频候选",
                "progress_percent": 46.0,
                "timeline_json": str(timeline_json),
                "segment_review_json": str(segment_review_json),
                "segment_start_seconds": start,
                "segment_end_seconds": end,
                "segment_duration_seconds": duration,
                "segment_request_id": normalized_request_id,
                "total_lines": len(clipped_lines),
            }
            receipt = {
                "version": 1,
                "kind": "segment_review",
                "task_id": task_id,
                "request_id": normalized_request_id,
                "payload_hash": request_hash,
                "accepted": False,
                "phase": "prepared",
                "previous_task": task,
                "paths": {
                    "timeline_json": str(timeline_json),
                    "segment_review_json": str(segment_review_json),
                },
                "original": {
                    "timeline": original_timeline,
                    "segment_review": original_review,
                },
                "committed": {
                    "timeline": clipped_lines,
                    "segment_review": stored_review,
                },
                "task_updates": task_updates,
            }
            atomic_write_json(receipt_path, receipt)
            try:
                atomic_write_json(timeline_json, clipped_lines)
                receipt["phase"] = "timeline_written"
                atomic_write_json(receipt_path, receipt)
                atomic_write_json(segment_review_json, stored_review)
                receipt["phase"] = "files_written"
                atomic_write_json(receipt_path, receipt)
                self._task_store.update_task(task_id, **task_updates)
                receipt.update(
                    accepted=True,
                    phase="accepted",
                    accepted_at=datetime.now().isoformat(timespec="seconds"),
                )
                atomic_write_json(receipt_path, receipt)
            except Exception as exc:
                atomic_write_json(timeline_json, original_timeline)
                atomic_write_json(segment_review_json, original_review)
                self._task_store.restore_task(task_id, task)
                receipt_path.unlink(missing_ok=True)
                raise MobileWorkflowError(
                    f"Unable to commit the selected song segment: {exc}"
                ) from exc
            self._task_store.append_log(
                task_id,
                f"已选择歌曲 {start:.3f}-{end:.3f} 秒，共 {len(clipped_lines)} 段歌词",
            )
            return self.get_task(task_id) or {"task_id": task_id, "status": "queued"}

    @staticmethod
    def _validate_segment_timeline(lines: list[dict], duration: float) -> None:
        previous_end = -1.0
        for index, line in enumerate(lines, start=1):
            try:
                start = float(line["start_time"])
                end = float(line["end_time"])
            except (KeyError, TypeError, ValueError) as exc:
                raise MobileWorkflowError(f"第 {index} 段歌词时间无效") from exc
            if (
                not math.isfinite(start)
                or not math.isfinite(end)
                or start < -0.001
                or end > duration + 0.001
                or end - start < 0.1 - 0.0005
                or start < previous_end - 0.001
            ):
                raise MobileWorkflowError(f"第 {index} 段歌词时间轴不连续或过短")
            previous_end = end

    def get_source_audio_path(self, task_id: str) -> Path:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        path = self._resolved_path(task.get("mp3_path"))
        if path is None or not path.is_file():
            raise MobileWorkflowError("歌曲源音频不存在")
        return path

    def continue_after_segment(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            return
        started_at = self._task_started_at(task)
        try:
            self._check_cancel(task_id)
            self._continue_segment_selection(task_id)
        except MobileWorkflowCancelled as exc:
            self._finish_cancelled(task_id, exc, started_at)
        except Exception as exc:
            finish_failed_task(
                self._task_store,
                task_id,
                exc,
                started_at,
                failure_updates={
                    "progress_percent": float(
                        (self.get_task(task_id) or {}).get("progress_percent") or 0
                    )
                },
            )

    @staticmethod
    def _review_file_signature(value: object) -> tuple[str, int, int]:
        path = Path(str(value or ""))
        try:
            stat = path.stat()
        except OSError:
            return (str(path), -1, -1)
        return (str(path), int(stat.st_mtime_ns), int(stat.st_size))

    def _review_cache_fingerprint(self, task: Mapping[str, object]) -> tuple[object, ...]:
        return (
            str(task.get("status") or ""),
            self._review_file_signature(task.get("candidates_json")),
            self._review_file_signature(task.get("review_selections_json")),
        )

    def get_review(self, task_id: str) -> dict:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        fingerprint = self._review_cache_fingerprint(task)
        with self._review_cache_lock:
            cached = self._review_payload_cache.get(task_id)
            if cached and cached[0] == fingerprint:
                self._review_payload_cache.move_to_end(task_id)
                return deepcopy(cached[1])

        review = self._build_review(task_id, task)
        with self._review_cache_lock:
            self._review_payload_cache[task_id] = (fingerprint, review)
            self._review_payload_cache.move_to_end(task_id)
            while len(self._review_payload_cache) > 6:
                self._review_payload_cache.popitem(last=False)
        return deepcopy(review)

    def _build_review(self, task_id: str, task: dict | None = None) -> dict:
        task = task or self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        payload = self._read_candidate_payload(task)
        selected = self._read_review_selections(task)
        library = self._task_library_path(task)
        lines = []
        reviewed_count = 0
        for line in payload["lines"]:
            line_num = int(line["line_num"])
            selected_candidate_id = selected.get(str(line_num))
            candidates = []
            selected_candidate_is_valid = False
            selected_candidate_is_ready = False
            for item in line.get("candidates") or []:
                public_item = {key: value for key, value in item.items() if key != "path"}
                candidate_id = str(item.get("candidate_id") or "")
                is_selected_here = candidate_id == selected_candidate_id
                selected_candidate_is_valid = selected_candidate_is_valid or is_selected_here
                path = self._resolved_path(item.get("path"))
                exists_in_library = bool(
                    path is not None
                    and library is not None
                    and path.is_file()
                    and is_subpath(path, library)
                )
                source_video_bytes = 0
                if exists_in_library and path is not None:
                    try:
                        source_video_bytes = max(0, int(path.stat().st_size))
                    except OSError:
                        exists_in_library = False
                if not exists_in_library:
                    availability = "missing"
                    unavailable_reason = "missing_file"

                elif is_selected_here:
                    availability = "selected_here"
                    unavailable_reason = None
                else:
                    availability = "available"
                    unavailable_reason = None
                if is_selected_here and availability == "selected_here":
                    selected_candidate_is_ready = True
                locked_by_line_num = line_num if is_selected_here else None
                public_item.update(
                    {
                        "available": availability in {"available", "selected_here"},
                        "availability": availability,
                        "unavailable_reason": unavailable_reason,
                        "locked_by_line_num": locked_by_line_num,
                        "is_selected_here": is_selected_here,
                        # The transcoded preview does not exist until first use.
                        # Keep this value stable so native cache signatures do not
                        # repeatedly rebuild as previews are generated.
                        "video_bytes": 0,
                        "source_video_bytes": source_video_bytes,
                        "preview_version": MOBILE_REVIEW_PREVIEW_VERSION,
                    }
                )
                public_item["video_url"] = (
                    f"/api/mobile/workflows/{task_id}/review/{line_num}/"
                    f"candidates/{item['candidate_id']}/video"
                    f"?preview=v{MOBILE_REVIEW_PREVIEW_VERSION}"
                )
                candidates.append(public_item)
            is_instrumental = self._is_instrumental_or_blank(line)
            public_line = {
                "line_num": line_num,
                "text": line.get("text") or "",
                "start_time": float(line.get("start_time") or 0),
                "end_time": float(line.get("end_time") or 0),
                "segment_type": line.get("segment_type")
                or ("instrumental" if is_instrumental else "lyric"),
                "is_instrumental": is_instrumental,
                "query": line.get("query") or "",
                "selected_candidate_id": selected_candidate_id
                if selected_candidate_is_valid
                else None,
                "candidates": candidates,
            }
            for field in INSTRUMENTAL_METADATA_FIELDS:
                if field in line:
                    public_line[field] = line[field]
            lines.append(public_line)
            if selected_candidate_is_ready:
                reviewed_count += 1
        return {
            "task_id": task_id,
            "status": task.get("status"),
            "candidate_limit": max(
                1,
                min(
                    30,
                    int(
                        payload.get("candidate_limit")
                        or (task.get("request") or {}).get("candidate_limit")
                        or 30
                    ),
                ),
            ),
            "reviewed_count": reviewed_count,
            "total_lines": len(lines),
            "all_confirmed": len(lines) > 0 and reviewed_count == len(lines),
            "lines": lines,
        }

    def get_candidate_path(self, task_id: str, line_num: int, candidate_id: str) -> Path:
        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        candidate = self._find_candidate(task, line_num, candidate_id)
        return self._validated_candidate_path(task, candidate)

    def get_candidate_preview_path(
        self,
        task_id: str,
        line_num: int,
        candidate_id: str,
    ) -> Path:
        """Return a persistent Android-compatible preview without changing source media."""

        task = self.get_task(task_id)
        if task is None:
            raise MobileWorkflowError("工作流任务不存在")
        candidate = self._find_candidate(task, line_num, candidate_id)
        source_path = self._validated_candidate_path(task, candidate)
        duration = self._mobile_preview_duration(candidate)
        lock_key = f"{task_id}:{candidate_id}"
        with self._mobile_preview_locks_guard:
            preview_lock = self._mobile_preview_locks.setdefault(
                lock_key,
                threading.Lock(),
            )
        with preview_lock:
            return self._get_or_create_mobile_preview(
                task_id=task_id,
                candidate_id=str(candidate_id),
                source_path=source_path,
                duration=duration,
            )

    @staticmethod
    def _mobile_preview_duration(candidate: Mapping[str, object]) -> float:
        raw_duration = candidate.get("duration") or candidate.get("required_duration")
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError) as exc:
            raise MobileWorkflowPreviewError(
                "候选视频缺少有效时长，无法生成手机预览"
            ) from exc
        if not math.isfinite(duration) or duration <= 0:
            raise MobileWorkflowPreviewError(
                "候选视频缺少有效时长，无法生成手机预览"
            )
        return min(duration, MOBILE_REVIEW_PREVIEW_MAX_SECONDS)

    @staticmethod
    def _mobile_preview_source_signature(source_path: Path) -> dict[str, object]:
        try:
            stat = source_path.stat()
        except OSError as exc:
            raise MobileWorkflowPreviewError(
                "候选素材已不可用，无法生成手机预览"
            ) from exc
        return {
            "source_path": str(source_path),
            "source_size": int(stat.st_size),
            "source_mtime_ns": int(stat.st_mtime_ns),
        }

    @staticmethod
    def _mobile_preview_cache_matches(
        preview_path: Path,
        metadata_path: Path,
        expected_metadata: Mapping[str, object],
    ) -> bool:
        try:
            if not preview_path.is_file() or preview_path.stat().st_size <= 0:
                return False
        except OSError:
            return False
        metadata = read_json(metadata_path, default={})
        return isinstance(metadata, dict) and all(
            metadata.get(key) == value for key, value in expected_metadata.items()
        )

    def _get_or_create_mobile_preview(
        self,
        *,
        task_id: str,
        candidate_id: str,
        source_path: Path,
        duration: float,
    ) -> Path:
        preview_dir = self.output_root / task_id / MOBILE_REVIEW_PREVIEW_DIRECTORY
        preview_dir.mkdir(parents=True, exist_ok=True)
        cache_name = sha256(candidate_id.encode("utf-8")).hexdigest()[:24]
        preview_path = preview_dir / f"{cache_name}.mp4"
        metadata_path = preview_dir / f"{cache_name}.json"

        for attempt in range(2):
            source_signature = self._mobile_preview_source_signature(source_path)
            expected_metadata = {
                "preview_version": MOBILE_REVIEW_PREVIEW_VERSION,
                "task_id": task_id,
                "candidate_id": candidate_id,
                "duration_millis": int(round(duration * 1000)),
                **source_signature,
            }
            if self._mobile_preview_cache_matches(
                preview_path,
                metadata_path,
                expected_metadata,
            ):
                return preview_path

            temp_path = preview_dir / (
                f".{cache_name}.{uuid.uuid4().hex}.tmp.mp4"
            )
            try:
                self._transcode_mobile_preview(
                    source_path=source_path,
                    output_path=temp_path,
                    duration=duration,
                    candidate_id=candidate_id,
                )
                if not temp_path.is_file() or temp_path.stat().st_size <= 0:
                    raise MobileWorkflowPreviewError(
                        f"手机预览转码未生成有效文件（候选 {candidate_id}）"
                    )
                if (
                    self._mobile_preview_source_signature(source_path)
                    != source_signature
                ):
                    temp_path.unlink(missing_ok=True)
                    if attempt == 0:
                        continue
                    raise MobileWorkflowPreviewError(
                        f"生成手机预览时素材发生变化，请重试（候选 {candidate_id}）"
                    )
                os.replace(temp_path, preview_path)
                try:
                    atomic_write_json(metadata_path, expected_metadata)
                except Exception:
                    preview_path.unlink(missing_ok=True)
                    raise
                return preview_path
            except MobileWorkflowPreviewError:
                temp_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                temp_path.unlink(missing_ok=True)
                raise MobileWorkflowPreviewError(
                    f"手机预览转码失败（候选 {candidate_id}）：{exc}"
                ) from exc

        raise MobileWorkflowPreviewError(
            f"生成手机预览时素材持续变化，请重试（候选 {candidate_id}）"
        )

    @staticmethod
    def _transcode_mobile_preview(
        *,
        source_path: Path,
        output_path: Path,
        duration: float,
        candidate_id: str,
    ) -> None:
        command = [
            get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(source_path),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-t",
            f"{duration:.3f}",
            "-vf",
            (
                "setpts=PTS-STARTPTS,"
                "scale=960:540:force_original_aspect_ratio=decrease:"
                "force_divisible_by=2,"
                "fps=30,format=yuv420p"
            ),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "27",
            "-profile:v",
            "main",
            "-level:v",
            "3.1",
            "-pix_fmt",
            "yuv420p",
            "-tag:v",
            "avc1",
            "-map_metadata",
            "-1",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(output_path),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(60.0, duration * 20.0),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise MobileWorkflowPreviewError(
                f"无法启动手机预览转码（候选 {candidate_id}）：{exc}"
            ) from exc
        if result.returncode != 0:
            detail = " ".join(str(result.stderr or "").split())
            if len(detail) > 400:
                detail = detail[-400:]
            if not detail:
                detail = f"ffmpeg 退出码 {result.returncode}"
            raise MobileWorkflowPreviewError(
                f"手机预览转码失败（候选 {candidate_id}）：{detail}"
            )

    def lock_candidate(self, task_id: str, line_num: int, candidate_id: str) -> dict:
        with self._review_lock:
            task = self.get_task(task_id)
            if task is None:
                raise MobileWorkflowError("工作流任务不存在")
            if task.get("status") != AWAITING_REVIEW_STATUS:
                raise MobileWorkflowError("当前任务不在候选审核阶段")
            payload = self._read_candidate_payload(task)
            candidate = self._find_candidate_in_payload(payload, line_num, candidate_id)
            self._validated_candidate_path(task, candidate)
            selected = self._read_review_selections(task)
            selected[str(int(line_num))] = candidate_id
            atomic_write_json(task["review_selections_json"], selected)
            review = self.get_review(task_id)
            total = int(review["total_lines"])
            reviewed = int(review["reviewed_count"])
            self._task_store.update_task(
                task_id,
                reviewed_lines=reviewed,
                message=f"已锁定 {reviewed}/{total} 段视频",
            )
            self._task_store.append_log(task_id, f"第 {line_num} 段已锁定候选 {candidate_id}")
            return {
                "reviewed_count": reviewed,
                "total_lines": total,
                "all_confirmed": bool(review["all_confirmed"]),
                "review": review,
            }

    def select_first_remaining_candidates(self, task_id: str) -> dict:
        """Lock the first usable candidate for every unlocked line.

        The complete selection is planned before the review file is replaced so a
        line without an eligible candidate cannot leave a partially updated review.
        """
        with self._review_lock:
            task = self.get_task(task_id)
            if task is None:
                raise MobileWorkflowError("\u5de5\u4f5c\u6d41\u4efb\u52a1\u4e0d\u5b58\u5728")
            if task.get("status") != AWAITING_REVIEW_STATUS:
                raise MobileWorkflowError("\u5f53\u524d\u4efb\u52a1\u4e0d\u5728\u5019\u9009\u5ba1\u6838\u9636\u6bb5")

            payload = self._read_candidate_payload(task)
            current = self._read_review_selections(task)
            proposed: dict[str, str] = {}
            pending_lines: list[dict] = []

            for line in payload["lines"]:
                line_num = int(line["line_num"])
                candidate_id = current.get(str(line_num))
                if not candidate_id:
                    pending_lines.append(line)
                    continue
                try:
                    candidate = self._find_candidate_in_payload(
                        payload,
                        line_num,
                        candidate_id,
                    )
                    self._validated_candidate_path(task, candidate)
                except MobileWorkflowError:
                    # A deleted/moved candidate is no longer a valid lock. Treat the
                    # line as pending so the batch operation can repair it.
                    pending_lines.append(line)
                    continue
                proposed[str(line_num)] = str(candidate_id)

            newly_selected_line_nums: list[int] = []
            unavailable_line_nums: list[int] = []
            for line in pending_lines:
                line_num = int(line["line_num"])
                chosen_candidate_id: str | None = None
                for candidate in line.get("candidates") or []:
                    candidate_id = str(candidate.get("candidate_id") or "").strip()
                    if not candidate_id:
                        continue
                    try:
                        self._validated_candidate_path(task, candidate)
                    except MobileWorkflowError:
                        continue
                    chosen_candidate_id = candidate_id
                    break
                if chosen_candidate_id is None:
                    unavailable_line_nums.append(line_num)
                    continue
                proposed[str(line_num)] = chosen_candidate_id
                newly_selected_line_nums.append(line_num)

            if unavailable_line_nums:
                line_list = "\u3001".join(str(line_num) for line_num in unavailable_line_nums)
                raise MobileWorkflowError(
                    "\u65e0\u6cd5\u4e00\u952e\u5168\u9009\uff1a"
                    f"\u7b2c {line_list} \u6bb5\u6ca1\u6709\u6587\u4ef6\u6709\u6548\u7684\u5019\u9009\u89c6\u9891\uff1b"
                    "\u672a\u4fdd\u5b58\u4efb\u4f55\u65b0\u9009\u62e9"
                )

            atomic_write_json(task["review_selections_json"], proposed)
            review = self.get_review(task_id)
            total = int(review["total_lines"])
            reviewed = int(review["reviewed_count"])
            selected_count = len(newly_selected_line_nums)
            self._task_store.update_task(
                task_id,
                reviewed_lines=reviewed,
                message=(
                    f"\u5df2\u4e00\u952e\u9009\u62e9\u5269\u4f59 {selected_count} \u6bb5\uff0c"
                    f"\u5df2\u9501\u5b9a {reviewed}/{total} \u6bb5\u89c6\u9891"
                ),
            )
            self._task_store.append_log(
                task_id,
                f"\u4e00\u952e\u9009\u62e9\u5269\u4f59\u5019\u9009\u5b8c\u6210\uff1a\u65b0\u589e\u9501\u5b9a {selected_count} \u6bb5",
            )
            return {
                "selected_count": selected_count,
                "selected_line_nums": newly_selected_line_nums,
                "reviewed_count": reviewed,
                "total_lines": total,
                "all_confirmed": bool(review["all_confirmed"]),
                "review": review,
            }

    @classmethod
    def _validated_review_submission(
        cls,
        payload: dict,
        submission: list[Mapping[str, object]],
    ) -> dict[str, str]:
        selected: dict[str, str] = {}
        duplicates: set[int] = set()
        for item in submission:
            try:
                line_num = int(item.get("line_num"))
            except (TypeError, ValueError) as exc:
                raise MobileWorkflowError(
                    "\u6279\u91cf\u9009\u7247\u4e2d\u5305\u542b\u65e0\u6548\u7684\u6b4c\u8bcd\u6bb5\u7f16\u53f7"
                ) from exc
            line_key = str(line_num)
            if line_key in selected:
                duplicates.add(line_num)
                continue
            candidate_id = str(item.get("candidate_id") or "").strip()
            if not candidate_id:
                raise MobileWorkflowError(
                    f"\u7b2c {line_num} \u6bb5\u6ca1\u6709\u9009\u62e9\u5019\u9009\u89c6\u9891"
                )
            selected[line_key] = candidate_id
        if duplicates:
            raise MobileWorkflowError(
                "\u6279\u91cf\u9009\u7247\u4e2d\u5b58\u5728\u91cd\u590d\u6b4c\u8bcd\u6bb5: "
                + ", ".join(map(str, sorted(duplicates)))
            )

        expected = {int(line["line_num"]) for line in payload["lines"]}
        submitted = {int(line_num) for line_num in selected}
        unexpected = sorted(submitted - expected)
        if unexpected:
            raise MobileWorkflowError(
                "\u6279\u91cf\u9009\u7247\u5305\u542b\u4e0d\u5c5e\u4e8e\u5f53\u524d\u4efb\u52a1\u7684\u6b4c\u8bcd\u6bb5: "
                + ", ".join(map(str, unexpected))
            )
        missing = sorted(expected - submitted)
        if missing:
            raise MobileWorkflowError(
                "\u4ecd\u6709\u672a\u786e\u8ba4\u7684\u6b4c\u8bcd\u6bb5: "
                + ", ".join(map(str, missing))
            )

        for line_num in expected:
            cls._find_candidate_in_payload(
                payload,
                line_num,
                selected[str(line_num)],
            )
        return selected

    @classmethod
    def _validated_review_deletion_plan(
        cls,
        task: dict,
        payload: dict,
        selected: dict[str, str],
        deletions: list[Mapping[str, object]],
        *,
        confirmed: bool,
    ) -> list[dict[str, object]]:
        if deletions and not confirmed:
            raise MobileWorkflowError(
                "\u6279\u91cf\u5220\u9664\u5019\u9009\u89c6\u9891\u524d\u5fc5\u987b\u660e\u786e\u786e\u8ba4"
            )

        plan_by_path: dict[str, dict[str, object]] = {}
        for item in deletions:
            try:
                line_num = int(item.get("line_num"))
            except (TypeError, ValueError) as exc:
                raise MobileWorkflowError(
                    "\u6279\u91cf\u5220\u9664\u4e2d\u5305\u542b\u65e0\u6548\u7684\u6b4c\u8bcd\u6bb5\u7f16\u53f7"
                ) from exc
            candidate_id = str(item.get("candidate_id") or "").strip()
            candidate = cls._find_candidate_in_payload(
                payload,
                line_num,
                candidate_id,
            )
            path = cls._validated_candidate_path(task, candidate)
            path_key = cls._path_key(path)
            plan_by_path.setdefault(
                path_key,
                {
                    "path": path,
                    "path_key": path_key,
                    "candidate_ids": set(),
                },
            )

        if not plan_by_path:
            return []

        for line in payload["lines"]:
            for candidate in line.get("candidates") or []:
                path_key = cls._path_key(candidate.get("path"))
                planned = plan_by_path.get(path_key)
                if planned is not None:
                    candidate_ids = planned["candidate_ids"]
                    assert isinstance(candidate_ids, set)
                    candidate_ids.add(str(candidate.get("candidate_id") or ""))

        selected_paths = cls._selected_path_owners(payload, selected)
        conflicts = sorted(
            path_key
            for path_key in plan_by_path
            if selected_paths.get(path_key)
        )
        if conflicts:
            owners = sorted(selected_paths[conflicts[0]])
            raise MobileWorkflowError(
                f"\u7b2c {owners[0]} \u6bb5\u6240\u9009\u89c6\u9891\u540c\u65f6\u5728\u5f85\u5220\u9664\u6e05\u5355\u4e2d"
            )
        return list(plan_by_path.values())

    @classmethod
    def _payload_without_deleted_paths(
        cls,
        payload: dict,
        deleted_path_keys: set[str],
    ) -> dict:
        if not deleted_path_keys:
            return payload
        updated = dict(payload)
        updated_lines: list[dict] = []
        for line in payload["lines"]:
            updated_line = dict(line)
            updated_line["candidates"] = [
                dict(candidate)
                for candidate in line.get("candidates") or []
                if cls._path_key(candidate.get("path")) not in deleted_path_keys
            ]
            updated_lines.append(updated_line)
        updated["lines"] = updated_lines
        return updated

    @classmethod
    def _restore_staged_review_deletions(
        cls,
        staged_deletions: list[dict[str, object]],
    ) -> list[str]:
        errors: list[str] = []
        for item in reversed(staged_deletions):
            source = Path(str(item["path"]))
            staged = Path(str(item["staged_path"]))
            if not staged.exists():
                continue
            try:
                os.replace(staged, source)
            except OSError as exc:
                errors.append(f"{source}: {exc}")
        return errors

    @classmethod
    def _stage_review_deletions(
        cls,
        deletion_plan: list[dict[str, object]],
        on_progress: Callable[[int], None] | None = None,
    ) -> list[dict[str, object]]:
        staged: list[dict[str, object]] = []
        try:
            for planned in deletion_plan:
                source = Path(str(planned["path"]))
                staged_path = Path(
                    str(
                        planned.get("staged_path")
                        or source.with_name(
                            f".{source.name}.{uuid.uuid4().hex}.cutpilot-delete"
                        )
                    )
                )
                if staged_path.exists() and not source.exists():
                    pass
                elif source.exists() and not staged_path.exists():
                    os.replace(source, staged_path)
                else:
                    raise OSError(
                        f"ambiguous staged deletion state: {source} / {staged_path}"
                    )
                staged.append({**planned, "staged_path": staged_path})
                if on_progress is not None:
                    on_progress(len(staged))
        except OSError as exc:
            rollback_errors = cls._restore_staged_review_deletions(staged)
            detail = (
                f"; rollback failed: {'; '.join(rollback_errors)}"
                if rollback_errors
                else ""
            )
            raise MobileWorkflowError(
                f"\u5220\u9664\u5019\u9009\u89c6\u9891\u65f6\u65e0\u6cd5\u79fb\u5165\u5f85\u5220\u9664\u533a: {exc}{detail}"
            ) from exc
        return staged

    def _finalize_staged_review_deletions(
        self,
        task_id: str,
        staged_deletions: list[dict[str, object]],
    ) -> list[str]:
        warnings: list[str] = []
        preview_dir = self.output_root / task_id / MOBILE_REVIEW_PREVIEW_DIRECTORY
        for item in staged_deletions:
            source = Path(str(item["path"]))
            staged_path = Path(str(item["staged_path"]))
            try:
                staged_path.unlink(missing_ok=True)
            except OSError as exc:
                warnings.append(
                    f"\u5df2\u4ece\u7d20\u6750\u5e93\u79fb\u9664\u4f46\u65e0\u6cd5\u6e05\u7406\u5f85\u5220\u9664\u6587\u4ef6 {staged_path}: {exc}"
                )
            self._delete_associated_analysis_jsons(source)
            candidate_ids = item.get("candidate_ids")
            if not isinstance(candidate_ids, (set, list, tuple)):
                continue
            for candidate_id in candidate_ids:
                cache_name = sha256(str(candidate_id).encode("utf-8")).hexdigest()[:24]
                for suffix in (".mp4", ".json"):
                    try:
                        (preview_dir / f"{cache_name}{suffix}").unlink(missing_ok=True)
                    except OSError as exc:
                        warnings.append(
                            f"\u65e0\u6cd5\u6e05\u7406\u5019\u9009\u9884\u89c8 {candidate_id}: {exc}"
                        )
                with self._mobile_preview_locks_guard:
                    self._mobile_preview_locks.pop(
                        f"{task_id}:{candidate_id}",
                        None,
                    )
        return warnings

    def complete_review(
        self,
        task_id: str,
        draft_selections: list[Mapping[str, object]] | None = None,
        *,
        deletions: list[Mapping[str, object]] | None = None,
        confirmed_deletions: bool = False,
        commit_id: str | None = None,
    ) -> dict:
        with self._review_lock:
            task = self.get_task(task_id)
            if task is None:
                raise MobileWorkflowError("工作流任务不存在")
            normalized_commit_id = str(commit_id or "").strip() or None
            normalized_submission = {
                "selections": sorted(
                    (
                        {
                            "line_num": int(item.get("line_num") or 0),
                            "candidate_id": str(item.get("candidate_id") or ""),
                        }
                        for item in (draft_selections or [])
                    ),
                    key=lambda item: (item["line_num"], item["candidate_id"]),
                ),
                "deletions": sorted(
                    (
                        {
                            "line_num": int(item.get("line_num") or 0),
                            "candidate_id": str(item.get("candidate_id") or ""),
                        }
                        for item in (deletions or [])
                    ),
                    key=lambda item: (item["line_num"], item["candidate_id"]),
                ),
                "confirmed_deletions": bool(confirmed_deletions),
            }
            payload_hash = self._payload_hash(normalized_submission)
            journal_path = self._review_journal_path(task_id)
            existing_journal = read_json(journal_path, default=None)
            if (
                normalized_commit_id
                and isinstance(existing_journal, dict)
                and existing_journal.get("accepted")
                and existing_journal.get("commit_id") == normalized_commit_id
            ):
                if existing_journal.get("payload_hash") != payload_hash:
                    raise MobileWorkflowError("同一个候选提交编号不能用于不同的审核结果")
                self._ensure_accepted_review_commit(task_id, existing_journal)
                replayed = self.get_task(task_id) or task
                return {
                    **replayed,
                    "review_commit_replayed": True,
                    "review_resume_required": replayed.get("status") != "completed",
                }
            if task.get("status") != AWAITING_REVIEW_STATUS:
                raise MobileWorkflowError("当前任务不在候选审核阶段")
            existing_commit_id = str(task.get("review_commit_id") or "").strip()
            if existing_commit_id and existing_commit_id != normalized_commit_id:
                raise MobileWorkflowError("当前候选审核已由另一个提交完成")
            payload = self._read_candidate_payload(task)
            previous_selected = self._read_review_selections(task)
            selected = (
                self._validated_review_submission(payload, draft_selections)
                if draft_selections is not None
                else previous_selected
            )
            deletion_plan = self._validated_review_deletion_plan(
                task,
                payload,
                selected,
                deletions or [],
                confirmed=confirmed_deletions,
            )
            missing = [
                int(line["line_num"])
                for line in payload["lines"]
                if not selected.get(str(int(line["line_num"])))
            ]
            if missing:
                raise MobileWorkflowError("仍有未确认的歌词段: " + ", ".join(map(str, missing)))

            selections: dict[str, list[str]] = {}
            for line in payload["lines"]:
                line_num = int(line["line_num"])
                candidate = self._find_candidate_in_payload(
                    payload,
                    line_num,
                    selected[str(line_num)],
                )
                candidate_path = self._validated_candidate_path(task, candidate)
                selections[str(line_num)] = [str(candidate_path)]
            selection_json = self.output_root / task_id / "selections.json"
            updated_payload = self._payload_without_deleted_paths(
                payload,
                {item["path_key"] for item in deletion_plan},
            )
            journal_deletions: list[dict[str, object]] = []
            for item in deletion_plan:
                source = Path(str(item["path"]))
                journal_deletions.append(
                    {
                        **item,
                        "path": str(source),
                        "candidate_ids": sorted(str(value) for value in item["candidate_ids"]),
                        "staged_path": str(
                            source.with_name(
                                f".{source.name}.{uuid.uuid4().hex}.cutpilot-delete"
                            )
                        ),
                    }
                )
            task_updates = {
                "status": "queued",
                "phase": "composing",
                "message": "全部候选已确认，等待开始合成",
                "progress_percent": 70.0,
                "selection_json": str(selection_json),
                "reviewed_lines": len(selections),
                "deleted_candidate_count": len(deletion_plan),
                "review_commit_id": normalized_commit_id,
                "review_resume_dispatched": False,
                "recovery_pending": False,
                "recovery_action": None,
                "finished_at": None,
            }
            original_selection_exists = selection_json.is_file()
            journal: dict[str, object] = {
                "version": 1,
                "kind": "review",
                "task_id": task_id,
                "commit_id": normalized_commit_id,
                "transaction_id": normalized_commit_id or uuid.uuid4().hex,
                "payload_hash": payload_hash,
                "accepted": False,
                "phase": "prepared",
                "staged_count": 0,
                "previous_task": task,
                "paths": {
                    "candidates_json": str(task["candidates_json"]),
                    "review_selections_json": str(task["review_selections_json"]),
                    "selection_json": str(selection_json),
                },
                "original": {
                    "candidates": payload,
                    "review_selections": previous_selected,
                    "selection_existed": original_selection_exists,
                    "selection": read_json(selection_json, default={})
                    if original_selection_exists
                    else {},
                },
                "committed": {
                    "candidates": updated_payload,
                    "review_selections": selected,
                    "selection": selections,
                },
                "deletions": journal_deletions,
                "task_updates": task_updates,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            atomic_write_json(journal_path, journal)
            staged_deletions: list[dict[str, object]] = []
            try:
                def record_staged(count: int) -> None:
                    journal["phase"] = "staging"
                    journal["staged_count"] = count
                    atomic_write_json(journal_path, journal)

                staged_deletions = self._stage_review_deletions(
                    journal_deletions,
                    on_progress=record_staged,
                )
                atomic_write_json(task["candidates_json"], updated_payload)
                journal["phase"] = "candidates_written"
                atomic_write_json(journal_path, journal)
                atomic_write_json(task["review_selections_json"], selected)
                journal["phase"] = "review_selections_written"
                atomic_write_json(journal_path, journal)
                atomic_write_json(selection_json, selections)
                journal["phase"] = "selection_written"
                atomic_write_json(journal_path, journal)
                self._task_store.update_task(task_id, **task_updates)
                journal.update(
                    accepted=True,
                    phase="accepted",
                    accepted_at=datetime.now().isoformat(timespec="seconds"),
                )
                atomic_write_json(journal_path, journal)
            except Exception as exc:
                rollback_error = None
                try:
                    self._rollback_review_commit(task_id, journal)
                except Exception as rollback_exc:
                    rollback_error = rollback_exc
                detail = f"; rollback pending: {rollback_error}" if rollback_error else ""
                raise MobileWorkflowError(
                    f"Unable to commit the completed review: {exc}{detail}"
                ) from exc
            deletion_warnings = self._finalize_staged_review_deletions(
                task_id,
                staged_deletions,
            )
            if deletion_plan:
                try:
                    self._invalidate_embedding_indexes()
                except Exception as exc:
                    deletion_warnings.append(f"index invalidation failed: {exc}")
            if deletion_warnings:
                self._task_store.update_task(
                    task_id,
                    deletion_warning="; ".join(deletion_warnings),
                )
            journal.update(
                phase="finalized",
                finalized_at=datetime.now().isoformat(timespec="seconds"),
            )
            if deletion_warnings:
                journal["deletion_warnings"] = deletion_warnings
            atomic_write_json(journal_path, journal)
            self._task_store.append_log(task_id, "全部候选已确认，准备合成")
            committed_task = self.get_task(task_id) or {
                "task_id": task_id,
                "status": "queued",
            }
            return {
                **committed_task,
                "review_commit_replayed": False,
                "review_resume_required": True,
            }

    def delete_candidate(
        self,
        task_id: str,
        line_num: int,
        candidate_id: str,
        *,
        confirmed: bool,
    ) -> dict:
        if not confirmed:
            raise MobileWorkflowError("删除候选视频前必须明确确认")
        with self._review_lock:
            task = self.get_task(task_id)
            if task is None:
                raise MobileWorkflowError("工作流任务不存在")
            if task.get("status") != AWAITING_REVIEW_STATUS:
                raise MobileWorkflowError("当前任务不在候选审核阶段")

            payload = self._read_candidate_payload(task)
            candidate = self._find_candidate_in_payload(payload, line_num, candidate_id)
            candidate_path = self._validated_candidate_path(task, candidate)
            candidate_path_key = self._path_key(candidate_path)
            selected = self._read_review_selections(task)
            selected_path_owners = self._selected_path_owners(payload, selected)
            owners = sorted(selected_path_owners.get(candidate_path_key, set()))
            if owners:
                raise MobileWorkflowError(
                    f"该视频已被第 {owners[0]} 段锁定，请先改选其他视频"
                )

            updated_payload = dict(payload)
            updated_lines: list[dict] = []
            removed_occurrences = 0
            for line in payload["lines"]:
                updated_line = dict(line)
                kept_candidates = []
                for item in line.get("candidates") or []:
                    if self._path_key(item.get("path")) == candidate_path_key:
                        removed_occurrences += 1
                        continue
                    kept_candidates.append(dict(item))
                updated_line["candidates"] = kept_candidates
                updated_lines.append(updated_line)
            updated_payload["lines"] = updated_lines
            cleaned_selected = self._valid_review_selections(updated_payload, selected)

            candidates_json = task["candidates_json"]
            selections_json = task["review_selections_json"]
            candidates_committed = False
            try:
                atomic_write_json(candidates_json, updated_payload)
                candidates_committed = True
                atomic_write_json(selections_json, cleaned_selected)
            except Exception as exc:
                rollback_warning = ""
                if candidates_committed:
                    try:
                        atomic_write_json(candidates_json, payload)
                    except Exception as rollback_exc:
                        rollback_warning = f"；候选清单回滚也失败: {rollback_exc}"
                raise MobileWorkflowError(
                    f"删除候选前无法提交候选清单: {exc}{rollback_warning}"
                ) from exc
            try:
                candidate_path.unlink()
            except OSError as exc:
                rollback_warning = ""
                try:
                    atomic_write_json(candidates_json, payload)
                    atomic_write_json(selections_json, selected)
                except Exception as rollback_exc:
                    rollback_warning = f"；候选清单回滚也失败: {rollback_exc}"
                raise MobileWorkflowError(
                    f"删除候选视频失败: {exc}{rollback_warning}"
                ) from exc
            deleted_analysis_jsons = self._delete_associated_analysis_jsons(candidate_path)

            index_warning = None
            try:
                self._invalidate_embedding_indexes()
            except Exception as exc:
                index_warning = str(exc)
                self._task_store.append_log(task_id, f"候选已删除，但索引缓存失效失败: {exc}")

            review = self.get_review(task_id)
            reviewed = int(review["reviewed_count"])
            total = int(review["total_lines"])
            self._task_store.update_task(
                task_id,
                reviewed_lines=reviewed,
                message=f"已删除候选视频，已锁定 {reviewed}/{total} 段",
            )
            self._task_store.append_log(
                task_id,
                f"已删除候选 {candidate_id}，并从 {removed_occurrences} 段候选中移除",
            )
            return {
                "deleted_candidate_id": str(candidate_id),
                "deleted_candidate_name": str(candidate.get("name") or candidate_path.name),
                "removed_occurrences": removed_occurrences,
                "deleted_analysis_json_count": len(deleted_analysis_jsons),
                "index_warning": index_warning,
                "reviewed_count": reviewed,
                "total_lines": total,
                "all_confirmed": bool(review["all_confirmed"]),
                "review": review,
            }

    def resume_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if task is None:
            return
        started_at = self._task_started_at(task)
        try:
            self._check_cancel(task_id)
            lines = read_json(task.get("timeline_json"), default=[])
            selections = read_json(task.get("selection_json"), default={})
            if not isinstance(lines, list) or not lines:
                raise MobileWorkflowError("歌词时间轴不存在，无法继续合成")
            if not isinstance(selections, dict) or len(selections) != len(lines):
                raise MobileWorkflowError("候选视频尚未全部确认")

            song = dict(task.get("song") or {})
            song_path = Path(str(task.get("mp3_path") or ""))
            if not song_path.is_file():
                raise MobileWorkflowError("歌曲音频不存在，无法封装成片")
            source_song_duration = self._song_duration(song_path)
            song_duration = float(
                task.get("segment_duration_seconds") or source_song_duration
            )
            if song_duration <= 0:
                raise MobileWorkflowError("无法读取原曲时长，不能保证画面与歌曲时间轴一致")

            composition_lines, composition_selections, composition_summary = (
                self._build_composition_timeline(
                    lines,
                    selections,
                    song_duration,
                    self._video_duration,
                )
            )
            task_dir = self.output_root / task_id
            composition_timeline_json = task_dir / "composition_timeline.json"
            atomic_write_json(composition_timeline_json, composition_lines)
            self._task_store.update_task(
                task_id,
                composition_timeline_json=str(composition_timeline_json),
                composition_summary=composition_summary,
            )
            self._task_store.append_log(
                task_id,
                f"已自动覆盖歌曲空档，合成画面时长 {song_duration:.3f} 秒",
            )

            self._set_phase(task_id, "composing", "正在按已锁定视频拼接画面", 74)
            compose_result = self._compose_video(composition_lines, composition_selections)
            compose_path = Path(str(compose_result.get("path") or ""))
            if not compose_path.is_file():
                raise MobileWorkflowError("拼接完成但没有找到视频文件")
            compose_duration = self._video_duration(str(compose_path))
            self._validate_composition_duration(compose_duration, song_duration)
            self._task_store.update_task(
                task_id,
                compose_path=str(compose_path),
                compose_duration=round(compose_duration, 3),
            )
            self._task_store.append_log(task_id, f"画面拼接完成: {compose_path.name}")
            self._check_cancel(task_id)

            self._set_phase(task_id, "muxing", "正在混入歌曲音轨并封装成片", 90)
            final_name = safe_filename(
                f"{song.get('name') or '未命名'}-{song.get('artist') or '未知歌手'}-手机工作流"
            ) + ".mp4"
            final_path = task_dir / final_name
            self._mux_song_audio(compose_path, song_path, final_path)
            if not final_path.is_file() or final_path.stat().st_size <= 0:
                raise MobileWorkflowError("最终视频没有成功生成")

            finished_at = datetime.now()
            duration_seconds = round((finished_at - started_at).total_seconds(), 3)
            manifest_path = task_dir / "manifest.json"
            request = dict(task.get("request") or {})
            manifest = {
                "task_id": task_id,
                "status": "completed",
                "song": song,
                "video_library_dir": request.get("video_library_dir"),
                "selected_libraries": request.get("selected_libraries") or [],
                "timeline_json": task.get("timeline_json"),
                "alignment_report_json": task.get("alignment_report_json"),
                "coverage": task.get("coverage") or {},
                "segment_review_json": task.get("segment_review_json"),
                "segment_start_seconds": task.get("segment_start_seconds"),
                "segment_end_seconds": task.get("segment_end_seconds"),
                "segment_duration_seconds": task.get("segment_duration_seconds"),
                "candidates_json": task.get("candidates_json"),
                "review_selections_json": task.get("review_selections_json"),
                "selection_json": task.get("selection_json"),
                "compose_path": str(compose_path),
                "compose_duration": round(compose_duration, 3),
                "composition_timeline_json": str(composition_timeline_json),
                "composition_summary": composition_summary,
                "final_video_path": str(final_path),
                "created_at": task.get("created_at"),
                "finished_at": finished_at.isoformat(timespec="seconds"),
                "duration_seconds": duration_seconds,
            }
            atomic_write_json(manifest_path, manifest)
            self._task_store.update_task(
                task_id,
                status="completed",
                phase="completed",
                message="成片已生成，可在手机上预览或下载",
                progress_percent=100.0,
                final_video_path=str(final_path),
                manifest_path=str(manifest_path),
                finished_at=manifest["finished_at"],
                duration_seconds=duration_seconds,
            )
            self._task_store.append_log(task_id, f"工作流完成，耗时 {duration_seconds} 秒")
        except MobileWorkflowCancelled as exc:
            self._finish_cancelled(task_id, exc, started_at)
        except Exception as exc:
            finish_failed_task(
                self._task_store,
                task_id,
                exc,
                started_at,
                failure_updates={"progress_percent": float((self.get_task(task_id) or {}).get("progress_percent") or 0)},
            )

    def list_recent_outputs(self, limit: int = 20) -> list[dict]:
        manifests: list[dict] = []
        if not self.output_root.exists():
            return manifests
        paths = sorted(
            self.output_root.glob("*/manifest.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for path in paths[: max(1, min(100, int(limit)))]:
            data = read_json(path, default={})
            if isinstance(data, dict) and data.get("final_video_path"):
                manifests.append(data)
        return manifests

    def _validate_request(self, request: dict) -> dict:
        query = str(request.get("query") or "").strip()
        source = str(request.get("source") or "").strip()
        song_id = str(request.get("song_id") or "").strip()
        if not query:
            raise MobileWorkflowError("请输入歌曲名")
        if not source or not song_id:
            raise MobileWorkflowError("请先搜索并选择歌曲版本")
        try:
            video_library_dir, selected_libraries = self.library_browser.validate_sources(
                str(request.get("video_library_dir") or "").strip(),
                request.get("selected_libraries") or [],
            )
        except MobileLibraryError as exc:
            raise MobileWorkflowError(str(exc)) from exc

        candidate_limit = max(1, min(30, int(request.get("candidate_limit") or 30)))
        return {
            **request,
            "query": query,
            "artist": str(request.get("artist") or "").strip() or None,
            "source": source,
            "song_id": song_id,
            "video_library_dir": str(video_library_dir),
            "selected_libraries": selected_libraries,
            "candidate_limit": candidate_limit,
            "match_pool_size": max(30, min(100, candidate_limit * 3)),
            "review_lyric_segments": bool(request.get("review_lyric_segments", False)),
            "overwrite": bool(request.get("overwrite", False)),
            "timeout": max(3.0, min(120.0, float(request.get("timeout") or 60.0))),
        }

    def _resolve_song(self, request: dict) -> SongCandidate:
        return resolve_candidate(
            query=request["query"],
            artist=request["artist"],
            source=request["source"],
            song_id=request["song_id"],
            timeout=request["timeout"],
        )

    def _download_song(self, candidate: SongCandidate, request: dict) -> DownloadedSong:
        return download_candidate_with_retry(
            candidate,
            timeout=request["timeout"],
            overwrite=request["overwrite"],
        )

    def _build_timeline(self, downloaded: DownloadedSong, request: dict) -> dict:
        lrc_bytes = downloaded.lrc_path.read_bytes()
        wav_bytes = self._convert_mp3_to_wav_bytes(downloaded.mp3_path)
        vocal_wav_bytes, separation = self._prepare_alignment_vocals(downloaded.mp3_path)
        alignment_options: dict = {"vocal_wav_bytes": vocal_wav_bytes}
        segments_by_line = request.get("_lyric_segments_by_line")
        if isinstance(segments_by_line, dict) and segments_by_line:
            alignment_options["segments_by_line"] = segments_by_line
        hybrid = align_lrc(
            wav_bytes,
            lrc_bytes,
            **alignment_options,
        )
        lines = [
            {
                "line_num": int(line_num),
                "original_line_num": int(line_num),
                "text": str(text),
                "start_time": round(max(0.0, float(start)), 3),
                "end_time": round(max(float(start), float(end)), 3),
                "segment_type": "lyric",
                "is_instrumental": False,
            }
            for line_num, text, start, end in hybrid.aligned_lines
            if str(text).strip()
        ]
        coverage = {
            "enabled": False,
            "timeline_mode": "lyrics_only",
            "generated_segments": 0,
        }
        alignment_summary = hybrid.public_summary()
        alignment_summary["vocal_separation"] = separation
        coverage["alignment"] = alignment_summary
        return {"lines": lines, "coverage": coverage}

    @staticmethod
    def _prepare_alignment_vocals(mp3_path: Path) -> tuple[bytes | None, dict]:
        try:
            result = separate_vocals(mp3_path)
            return result.path.read_bytes(), {
                "engine": result.engine,
                "reused": result.reused,
                "warning": None,
            }
        except (OSError, VocalSeparationError) as exc:
            return None, {
                "engine": "original_mix_fallback",
                "reused": False,
                "warning": str(exc),
            }

    def _match_lines(self, lines: list[dict], request: dict) -> dict:
        from features.embedding_match.api.routes import api_embedding_match

        response = api_embedding_match(
            dir=request["video_library_dir"],
            k=request["match_pool_size"],
            lines_json=json.dumps(lines, ensure_ascii=False),
            exclude_json="[]",
            sources_json=json.dumps(request["selected_libraries"], ensure_ascii=False),
        )
        payload = json.loads(response.body.decode("utf-8"))
        if response.status_code >= 400:
            raise MobileWorkflowError(str(payload.get("error") or "素材匹配失败"))
        matches = dict(payload.get("matches") or {})
        preferred_pool = self._preferred_instrumental_material_items(request)
        if preferred_pool:
            for line in lines:
                if not self._is_instrumental_or_blank(line):
                    continue
                line_num = int(line.get("line_num", 0))
                entry = dict(matches.get(str(line_num)) or matches.get(line_num) or {})
                existing_items = list(entry.get("items") or [])
                seen_paths = {
                    self._path_key(item.get("path"))
                    for item in existing_items
                    if self._path_key(item.get("path"))
                }
                for item in preferred_pool:
                    path_key = self._path_key(item.get("path"))
                    if path_key and path_key not in seen_paths:
                        existing_items.append(dict(item))
                        seen_paths.add(path_key)
                entry["items"] = existing_items
                matches[str(line_num)] = entry
        return matches

    def _build_review_candidates(
        self,
        lines: list[dict],
        matches: dict,
        duration_lookup: Callable[[str], float],
        *,
        limit: int = 30,
    ) -> dict:
        duration_cache: dict[str, float] = {}
        review_lines: list[dict] = []
        max_candidates = max(1, min(30, int(limit)))
        for line in lines:
            line_num = int(line.get("line_num", 0))
            required = max(0.1, float(line.get("end_time", 0)) - float(line.get("start_time", 0)))
            entry = matches.get(str(line_num)) or matches.get(line_num) or {}
            is_instrumental = self._is_instrumental_or_blank(line)
            matched_items = list(entry.get("items") or [])
            if is_instrumental:
                matched_items.sort(
                    key=lambda item: 0
                    if self._is_preferred_instrumental_material(item.get("path"))
                    else 1
                )
            candidates: list[dict] = []
            seen: set[str] = set()
            for item in matched_items:
                raw_path = str(item.get("path") or "").strip()
                if not raw_path:
                    continue
                path = str(Path(raw_path).resolve())
                if path in seen:
                    continue
                seen.add(path)
                if path not in duration_cache:
                    try:
                        duration_cache[path] = max(0.0, float(duration_lookup(path)))
                    except Exception:
                        duration_cache[path] = 0.0
                duration = duration_cache[path]
                ratio = duration / required
                if duration <= 0 or ratio + 1e-9 < 0.75:
                    continue
                speed = ratio if ratio <= 1.25 else 1.25
                candidates.append(
                    {
                        "candidate_id": sha256(path.encode("utf-8")).hexdigest()[:16],
                        "path": path,
                        "name": str(item.get("name") or Path(path).name),
                        "score": round(float(item.get("score") or 0), 6),
                        "duration": round(duration, 3),
                        "required_duration": round(required, 3),
                        "speed": round(speed, 4),
                        "mode": "scale" if ratio <= 1.25 else "crop",
                    }
                )
                if len(candidates) >= max_candidates:
                    break
            if not candidates:
                raise MobileWorkflowError(
                    f"第 {line_num} 段没有时长合格的候选视频，需要源视频至少 {required * 0.75:.2f} 秒"
                )
            review_line = {
                "line_num": line_num,
                "text": str(line.get("text") or ""),
                "start_time": float(line.get("start_time") or 0),
                "end_time": float(line.get("end_time") or 0),
                "segment_type": line.get("segment_type")
                or ("instrumental" if is_instrumental else "lyric"),
                "is_instrumental": is_instrumental,
                "query": entry.get("query") or "",
                "candidates": candidates,
            }
            for field in INSTRUMENTAL_METADATA_FIELDS:
                if field in line:
                    review_line[field] = line[field]
            review_lines.append(review_line)
        return {"version": 1, "candidate_limit": max_candidates, "lines": review_lines}

    def _video_duration(self, path: str) -> float:
        from features.embedding_match.services.editor import duration_of

        return duration_of(path)

    def _song_duration(self, path: Path) -> float:
        return get_video_duration(str(path))

    @staticmethod
    def _validate_composition_duration(
        compose_duration: float,
        song_duration: float,
        *,
        tolerance_seconds: float = 0.15,
    ) -> None:
        actual = float(compose_duration)
        required = float(song_duration)
        if actual <= 0 or actual + max(0.0, float(tolerance_seconds)) < required:
            raise MobileWorkflowError(
                f"合成画面仅 {actual:.3f} 秒，短于原曲 {required:.3f} 秒，已停止封装"
            )

    @staticmethod
    def _build_composition_timeline(
        lines: list[dict],
        selections: dict[str, list[str]],
        song_duration: float,
        duration_lookup: Callable[[str], float],
    ) -> tuple[list[dict], dict[str, list[str]], dict]:
        """Cover the song clock with reviewed lyric videos, without review-only gap rows."""

        duration = float(song_duration)
        if duration <= 0:
            raise MobileWorkflowError("原曲时长无效，无法构建连续画面时间轴")
        ordered = sorted(
            (dict(line) for line in lines),
            key=lambda line: (
                float(line.get("start_time") or 0.0),
                float(line.get("end_time") or 0.0),
                int(line.get("line_num") or 0),
            ),
        )
        if not ordered:
            raise MobileWorkflowError("歌词时间轴为空，无法构建连续画面时间轴")

        starts = [max(0.0, float(line.get("start_time") or 0.0)) for line in ordered]
        if starts[-1] >= duration:
            raise MobileWorkflowError("最后一句歌词超出原曲时长")
        if any(right - left < 0.1 for left, right in zip(starts, starts[1:])):
            raise MobileWorkflowError("相邻歌词起点间隔过短，无法保持原曲时间轴")

        composition_lines: list[dict] = []
        composition_selections: dict[str, list[str]] = {}
        repeated_clips = 0
        seen_line_nums: set[int] = set()
        for index, source_line in enumerate(ordered):
            line_num = int(source_line.get("line_num") or 0)
            if line_num <= 0 or line_num in seen_line_nums:
                raise MobileWorkflowError("歌词时间轴包含无效或重复行号")
            seen_line_nums.add(line_num)

            window_start = 0.0 if index == 0 else starts[index]
            window_end = duration if index == len(ordered) - 1 else starts[index + 1]
            if window_end - window_start < 0.1:
                raise MobileWorkflowError(f"第 {line_num} 段合成窗口过短")

            selected = selections.get(str(line_num)) or selections.get(line_num) or []
            paths = [str(path) for path in selected if str(path).strip()]
            if not paths:
                raise MobileWorkflowError(f"第 {line_num} 段没有已锁定视频")
            source_duration = 0.0
            for path in paths:
                try:
                    source_duration += max(0.0, float(duration_lookup(path)))
                except Exception:
                    continue
            if source_duration <= 0:
                raise MobileWorkflowError(f"第 {line_num} 段已锁定视频时长读取失败")

            required = window_end - window_start
            repetitions = max(
                1,
                int(math.ceil((required * 0.75 - 1e-9) / source_duration)),
            )
            expanded_paths = paths * repetitions
            repeated_clips += len(expanded_paths) - len(paths)
            composition_selections[str(line_num)] = expanded_paths

            line = dict(source_line)
            line["lyric_start_time"] = round(starts[index], 3)
            line["lyric_end_time"] = round(
                max(starts[index], float(source_line.get("end_time") or starts[index])),
                3,
            )
            line["start_time"] = round(window_start, 3)
            line["end_time"] = round(window_end, 3)
            line["segment_type"] = "lyric"
            line["is_instrumental"] = False
            line["composition_source"] = "reviewed_lyric_video_gap_extension"
            composition_lines.append(line)

        composition_duration = sum(
            float(line["end_time"]) - float(line["start_time"])
            for line in composition_lines
        )
        summary = {
            "mode": "reviewed_lyrics_cover_song_timeline",
            "song_duration": round(duration, 3),
            "composition_duration": round(composition_duration, 3),
            "source_line_count": len(lines),
            "composition_line_count": len(composition_lines),
            "generated_instrumental_segments": 0,
            "auto_repeated_clips": repeated_clips,
        }
        return composition_lines, composition_selections, summary

    def _compose_video(self, lines: list[dict], selections: dict[str, list[str]]) -> dict:
        from features.embedding_match.api.routes import api_embedding_compose

        response = api_embedding_compose(
            selections_json=json.dumps(selections, ensure_ascii=False),
            lines_json=json.dumps(lines, ensure_ascii=False),
        )
        payload = json.loads(response.body.decode("utf-8"))
        if response.status_code >= 400:
            raise MobileWorkflowError(str(payload.get("error") or "视频拼接失败"))
        return payload

    def _read_candidate_payload(self, task: dict) -> dict:
        payload = read_json(task.get("candidates_json"), default={})
        if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
            raise MobileWorkflowError("候选视频数据不存在")
        return payload

    @staticmethod
    def _resolved_path(value: str | Path | None) -> Path | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            return Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            return None

    @classmethod
    def _path_key(cls, value: str | Path | None) -> str:
        path = cls._resolved_path(value)
        if path is None:
            return ""
        return os.path.normcase(os.path.normpath(str(path)))

    @classmethod
    def _task_library_path(cls, task: dict) -> Path | None:
        return cls._resolved_path(
            (task.get("request") or {}).get("video_library_dir")
        )

    @classmethod
    def _validated_candidate_path(cls, task: dict, candidate: dict) -> Path:
        path = cls._resolved_path(candidate.get("path"))
        library = cls._task_library_path(task)
        if (
            path is None
            or library is None
            or not path.is_file()
            or not is_subpath(path, library)
        ):
            raise MobileWorkflowError("候选视频不存在或已移出素材库")
        return path

    @staticmethod
    def _is_instrumental_or_blank(line: dict) -> bool:
        return (
            bool(line.get("is_instrumental"))
            or str(line.get("segment_type") or "").strip().lower() == "instrumental"
            or not str(line.get("text") or "").strip()
        )

    @staticmethod
    def _is_preferred_instrumental_material(raw_path: str | Path | None) -> bool:
        raw = str(raw_path or "").strip()
        if not raw:
            return False
        path = Path(raw)
        if "人景物" not in path.parts:
            return False
        markers = set(MATERIAL_MARKER_PATTERN.findall(path.stem))
        return "人" not in markers and bool(markers & {"景", "物"})

    @classmethod
    def _preferred_instrumental_material_items(cls, request: dict) -> list[dict]:
        library = cls._resolved_path(request.get("video_library_dir"))
        if library is None or not library.is_dir():
            return []
        roots: list[tuple[Path, bool]] = []
        for raw_source in request.get("selected_libraries") or []:
            source = str(raw_source or "").strip()
            if source == ".":
                root = library
                recursive = False
            elif source and Path(source).name == source:
                root = (library / source).resolve()
                recursive = True
            else:
                continue
            if (
                "人景物" not in root.parts
                or not root.is_dir()
                or not is_subpath(root, library)
            ):
                continue
            roots.append((root, recursive))

        items: list[dict] = []
        seen: set[str] = set()
        for root, recursive in roots:
            try:
                iterator = root.rglob("*") if recursive else root.iterdir()
                paths = sorted(
                    (
                        path
                        for path in iterator
                        if path.is_file()
                        and path.suffix.lower() in {".mp4", ".avi", ".mov"}
                    ),
                    key=lambda path: str(path).lower(),
                )
            except OSError:
                continue
            for path in paths:
                if not cls._is_preferred_instrumental_material(path):
                    continue
                path_key = cls._path_key(path)
                if not path_key or path_key in seen:
                    continue
                seen.add(path_key)
                items.append(
                    {
                        "path": str(path.resolve()),
                        "name": path.name,
                        "score": 0.0,
                    }
                )
        return items

    @staticmethod
    def _find_candidate_in_payload(
        payload: dict,
        line_num: int,
        candidate_id: str,
    ) -> dict:
        for line in payload["lines"]:
            if int(line.get("line_num", -1)) != int(line_num):
                continue
            for candidate in line.get("candidates") or []:
                if str(candidate.get("candidate_id")) == str(candidate_id):
                    return candidate
            break
        raise MobileWorkflowError("候选视频不属于该歌词段")

    @classmethod
    def _selected_path_owners(
        cls,
        payload: dict,
        selected: dict[str, str],
    ) -> dict[str, set[int]]:
        owners: dict[str, set[int]] = {}
        for raw_line_num, candidate_id in selected.items():
            try:
                line_num = int(raw_line_num)
                candidate = cls._find_candidate_in_payload(
                    payload,
                    line_num,
                    candidate_id,
                )
            except (TypeError, ValueError, MobileWorkflowError):
                continue
            path_key = cls._path_key(candidate.get("path"))
            if path_key:
                owners.setdefault(path_key, set()).add(line_num)
        return owners

    @classmethod
    def _valid_review_selections(
        cls,
        payload: dict,
        selected: dict[str, str],
    ) -> dict[str, str]:
        valid: dict[str, str] = {}
        for raw_line_num, candidate_id in selected.items():
            try:
                line_num = int(raw_line_num)
                cls._find_candidate_in_payload(payload, line_num, candidate_id)
            except (TypeError, ValueError, MobileWorkflowError):
                continue
            valid[str(line_num)] = str(candidate_id)
        return valid

    @classmethod
    def _delete_associated_analysis_jsons(cls, video_path: Path) -> list[Path]:
        filename = f"{video_path.stem}.json"
        candidates = [video_path.parent / "json" / filename]
        if video_path.parent.name.lower() == "video":
            candidates.insert(0, video_path.parent.parent / "json" / filename)
        deleted: list[Path] = []
        seen: set[str] = set()
        video_key = cls._path_key(video_path)
        for json_path in candidates:
            path_key = cls._path_key(json_path)
            if not path_key or path_key in seen or not json_path.is_file():
                continue
            seen.add(path_key)
            content = read_json(json_path, default=None)
            mapped_path = (
                str(content.get("file_path") or "").strip()
                if isinstance(content, dict)
                else ""
            )
            if mapped_path and cls._path_key(mapped_path) != video_key:
                continue
            try:
                json_path.unlink()
                deleted.append(json_path)
            except OSError:
                continue
        return deleted

    @staticmethod
    def _invalidate_embedding_indexes() -> None:
        from features.embedding_match.api import routes as embedding_routes

        embedding_routes._TAG_INDEXER = None
        embedding_routes._clear_scoped_tag_indexers()

    @staticmethod
    def _read_review_selections(task: dict) -> dict[str, str]:
        selected = read_json(task.get("review_selections_json"), default={})
        if not isinstance(selected, dict):
            return {}
        return {str(key): str(value) for key, value in selected.items() if value}

    def _find_candidate(self, task: dict, line_num: int, candidate_id: str) -> dict:
        payload = self._read_candidate_payload(task)
        return self._find_candidate_in_payload(payload, line_num, candidate_id)

    def _convert_mp3_to_wav_bytes(self, mp3_path: Path) -> bytes:
        wav_path = mp3_path.with_name(f".{mp3_path.stem}.{uuid.uuid4().hex}.mobile.wav")
        try:
            command = [
                get_ffmpeg_exe(),
                "-y",
                "-i",
                str(mp3_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                str(wav_path),
            ]
            subprocess.run(command, check=True, capture_output=True)
            return wav_path.read_bytes()
        finally:
            wav_path.unlink(missing_ok=True)

    def _mux_song_audio(self, video_path: Path, song_path: Path, output_path: Path) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = output_path.with_name(f".{output_path.stem}.{uuid.uuid4().hex}.part.mp4")
        task = self.get_task(output_path.parent.name) or {}
        try:
            segment_start = float(task.get("segment_start_seconds") or 0.0)
            segment_duration = float(task.get("segment_duration_seconds") or 0.0)
        except (TypeError, ValueError):
            segment_start = 0.0
            segment_duration = 0.0
        command = [
            get_ffmpeg_exe(),
            "-y",
            "-i",
            str(video_path),
        ]
        if segment_start > 0:
            command.extend(["-ss", f"{segment_start:.3f}"])
        command.extend(
            [
            "-i",
            str(song_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            ]
        )
        if segment_duration > 0:
            command.extend(["-t", f"{segment_duration:.3f}"])
        command.append(str(temp_path))
        try:
            subprocess.run(command, check=True, capture_output=True)
            os.replace(temp_path, output_path)
        finally:
            temp_path.unlink(missing_ok=True)

    def _check_cancel(self, task_id: str) -> None:
        task = self.get_task(task_id) or {}
        if task.get("cancel_requested"):
            raise MobileWorkflowCancelled("任务已由手机端停止")

    def _set_phase(self, task_id: str, phase: str, message: str, progress: float) -> None:
        self._task_store.update_task(
            task_id,
            status="running",
            phase=phase,
            message=message,
            progress_percent=float(progress),
        )
        self._task_store.append_log(task_id, message)

    @staticmethod
    def _task_started_at(task: dict) -> datetime:
        value = task.get("started_at") or task.get("created_at")
        try:
            return datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return datetime.now()

    def _finish_cancelled(self, task_id: str, exc: Exception, started_at: datetime) -> None:
        finished_at = datetime.now()
        self._task_store.update_task(
            task_id,
            status="cancelled",
            phase="cancelled",
            message=str(exc),
            finished_at=finished_at.isoformat(timespec="seconds"),
            duration_seconds=round((finished_at - started_at).total_seconds(), 3),
        )
        self._task_store.append_log(task_id, "任务已停止")


__all__ = [
    "AWAITING_LYRICS_REVIEW_STATUS",
    "AWAITING_REVIEW_STATUS",
    "AWAITING_SEGMENT_REVIEW_STATUS",
    "MINIMUM_SONG_SEGMENT_SECONDS",
    "MOBILE_OUTPUT_ROOT",
    "MOBILE_REVIEW_PREVIEW_VERSION",
    "MobileWorkflowCancelled",
    "MobileWorkflowError",
    "MobileWorkflowPreviewError",
    "MobileWorkflowService",
    "TERMINAL_STATUSES",
]
