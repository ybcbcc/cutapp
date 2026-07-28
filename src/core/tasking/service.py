from __future__ import annotations

import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic, Protocol, TypeVar

from .models import TaskStatus


T = TypeVar("T")
FailureUpdates = Mapping[str, Any] | Callable[[BaseException], Mapping[str, Any]]


class TaskStateWriter(Protocol):
    def append_log(self, task_id: str, message: str) -> bool:
        ...

    def update_task(self, task_id: str, **updates: Any) -> bool:
        ...


@dataclass(frozen=True)
class FailedTaskState:
    exception: BaseException
    finished_at: datetime
    duration_seconds: float


@dataclass(frozen=True)
class TaskRunResult(Generic[T]):
    ok: bool
    value: T | None
    exception: BaseException | None
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None


def finish_failed_task(
    task_store: TaskStateWriter,
    task_id: str,
    exc: BaseException,
    started_at: datetime,
    *,
    failure_updates: FailureUpdates | None = None,
    clock: Callable[[], datetime] = datetime.now,
    failed_status: str = TaskStatus.FAILED.value,
    failed_phase: str = TaskStatus.FAILED.value,
    log_traceback: bool = True,
) -> FailedTaskState:
    finished_at = clock()
    duration_seconds = round((finished_at - started_at).total_seconds(), 3)
    extra_updates = _resolve_failure_updates(exc, failure_updates)

    task_store.append_log(task_id, f"任务失败: {exc}")
    if log_traceback:
        task_store.append_log(task_id, "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))

    task_store.update_task(
        task_id,
        status=failed_status,
        phase=failed_phase,
        message=str(exc),
        finished_at=finished_at.isoformat(timespec="seconds"),
        duration_seconds=duration_seconds,
        **extra_updates,
    )

    return FailedTaskState(
        exception=exc,
        finished_at=finished_at,
        duration_seconds=duration_seconds,
    )


def run_with_task_guard(
    task_store: TaskStateWriter,
    task_id: str,
    task_func: Callable[[], T],
    *,
    started_at: datetime | None = None,
    failure_updates: FailureUpdates | None = None,
    clock: Callable[[], datetime] = datetime.now,
    reraise: bool = False,
    log_traceback: bool = True,
) -> TaskRunResult[T]:
    final_started_at = started_at or clock()

    try:
        value = task_func()
    except Exception as exc:
        failed_state = finish_failed_task(
            task_store,
            task_id,
            exc,
            final_started_at,
            failure_updates=failure_updates,
            clock=clock,
            log_traceback=log_traceback,
        )
        if reraise:
            raise
        return TaskRunResult(
            ok=False,
            value=None,
            exception=exc,
            started_at=final_started_at,
            finished_at=failed_state.finished_at,
            duration_seconds=failed_state.duration_seconds,
        )

    return TaskRunResult(
        ok=True,
        value=value,
        exception=None,
        started_at=final_started_at,
        finished_at=None,
        duration_seconds=None,
    )


def _resolve_failure_updates(
    exc: BaseException,
    failure_updates: FailureUpdates | None,
) -> dict[str, Any]:
    if failure_updates is None:
        return {}
    if callable(failure_updates):
        return dict(failure_updates(exc))
    return dict(failure_updates)
