from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Mapping
from typing import Any

from .models import DEFAULT_TASK_LOG_LIMIT, TaskStatus, new_task_id, now_iso, now_log_time


class InMemoryTaskStore:
    def __init__(
        self,
        *,
        max_logs: int = DEFAULT_TASK_LOG_LIMIT,
        task_id_factory: Callable[[], str] = new_task_id,
        created_at_factory: Callable[[], str] = now_iso,
        log_timestamp_factory: Callable[[], str] = now_log_time,
    ) -> None:
        if max_logs < 1:
            raise ValueError("max_logs must be at least 1")

        self._max_logs = max_logs
        self._task_id_factory = task_id_factory
        self._created_at_factory = created_at_factory
        self._log_timestamp_factory = log_timestamp_factory
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._latest_task_id: str | None = None

    @property
    def latest_task_id(self) -> str | None:
        with self._lock:
            return self._latest_task_id

    @property
    def task_count(self) -> int:
        with self._lock:
            return len(self._tasks)

    def create_task(
        self,
        task_data: Mapping[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> str:
        data = copy.deepcopy(dict(task_data or {}))
        final_task_id = task_id or str(data.get("task_id") or self._task_id_factory())

        task: dict[str, Any] = {
            "task_id": final_task_id,
            "status": TaskStatus.QUEUED.value,
            "phase": TaskStatus.QUEUED.value,
            "logs": [],
            "created_at": self._created_at_factory(),
        }
        task.update(data)
        task["task_id"] = final_task_id
        task.setdefault("logs", [])

        with self._lock:
            if final_task_id in self._tasks:
                raise ValueError(f"task already exists: {final_task_id}")
            self._tasks[final_task_id] = task
            self._latest_task_id = final_task_id

        return final_task_id

    def get_task(self, task_id: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            final_task_id = task_id or self._latest_task_id
            if final_task_id is None:
                return None

            task = self._tasks.get(final_task_id)
            if task is None:
                return None

            return copy.deepcopy(task)

    def update_task(self, task_id: str, **updates: Any) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False

            task.update(updates)
            return True

    def append_log(self, task_id: str, message: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False

            logs = task.setdefault("logs", [])
            logs.append(f"[{self._log_timestamp_factory()}] {message}")
            if len(logs) > self._max_logs:
                del logs[:-self._max_logs]

            return True
