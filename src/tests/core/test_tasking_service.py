from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from core.tasking import InMemoryTaskStore, finish_failed_task, run_with_task_guard


def test_finish_failed_task_updates_status_logs_and_extra_fields() -> None:
    started_at = datetime(2026, 7, 8, 10, 0, 0)
    finished_at = started_at + timedelta(seconds=2.3456)
    store = InMemoryTaskStore(log_timestamp_factory=lambda: "10:00:00")
    task_id = store.create_task({"failed_items": []}, task_id="task-001")
    exc = RuntimeError("boom")

    state = finish_failed_task(
        store,
        task_id,
        exc,
        started_at,
        clock=lambda: finished_at,
        failure_updates={"failed_items": [{"reason": "boom"}], "summary_json": "summary.json"},
    )

    task = store.get_task(task_id)
    assert state.exception is exc
    assert state.finished_at == finished_at
    assert state.duration_seconds == 2.346
    assert task["status"] == "failed"
    assert task["phase"] == "failed"
    assert task["message"] == "boom"
    assert task["finished_at"] == "2026-07-08T10:00:02"
    assert task["duration_seconds"] == 2.346
    assert task["failed_items"] == [{"reason": "boom"}]
    assert task["summary_json"] == "summary.json"
    assert task["logs"][0] == "[10:00:00] 任务失败: boom"
    assert "RuntimeError: boom" in task["logs"][1]


def test_run_with_task_guard_returns_success_without_finishing_task() -> None:
    started_at = datetime(2026, 7, 8, 10, 0, 0)
    store = InMemoryTaskStore()
    task_id = store.create_task(task_id="task-001")

    result = run_with_task_guard(store, task_id, lambda: "ok", started_at=started_at)

    task = store.get_task(task_id)
    assert result.ok is True
    assert result.value == "ok"
    assert result.exception is None
    assert result.started_at == started_at
    assert result.finished_at is None
    assert result.duration_seconds is None
    assert task["status"] == "queued"
    assert task["phase"] == "queued"


def test_run_with_task_guard_captures_failure_and_callable_updates() -> None:
    started_at = datetime(2026, 7, 8, 10, 0, 0)
    finished_at = started_at + timedelta(seconds=1)
    store = InMemoryTaskStore(log_timestamp_factory=lambda: "10:00:00")
    task_id = store.create_task(task_id="task-001")

    def fail() -> None:
        raise ValueError("bad input")

    result = run_with_task_guard(
        store,
        task_id,
        fail,
        started_at=started_at,
        clock=lambda: finished_at,
        log_traceback=False,
        failure_updates=lambda exc: {"error_type": type(exc).__name__},
    )

    task = store.get_task(task_id)
    assert result.ok is False
    assert isinstance(result.exception, ValueError)
    assert result.finished_at == finished_at
    assert result.duration_seconds == 1.0
    assert task["status"] == "failed"
    assert task["phase"] == "failed"
    assert task["message"] == "bad input"
    assert task["error_type"] == "ValueError"
    assert task["logs"] == ["[10:00:00] 任务失败: bad input"]


def test_run_with_task_guard_can_reraise_after_finishing_task() -> None:
    started_at = datetime(2026, 7, 8, 10, 0, 0)
    finished_at = started_at + timedelta(seconds=1)
    store = InMemoryTaskStore(log_timestamp_factory=lambda: "10:00:00")
    task_id = store.create_task(task_id="task-001")

    def fail() -> None:
        raise LookupError("missing")

    with pytest.raises(LookupError):
        run_with_task_guard(
            store,
            task_id,
            fail,
            started_at=started_at,
            clock=lambda: finished_at,
            reraise=True,
            log_traceback=False,
        )

    task = store.get_task(task_id)
    assert task["status"] == "failed"
    assert task["phase"] == "failed"
    assert task["duration_seconds"] == 1.0
    assert task["logs"] == ["[10:00:00] 任务失败: missing"]
