from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from core.tasking import InMemoryTaskStore, TaskStatus


def test_create_task_sets_defaults_and_latest() -> None:
    store = InMemoryTaskStore(
        task_id_factory=lambda: "task-001",
        created_at_factory=lambda: "2026-07-08T10:00:00",
    )

    task_id = store.create_task({"source_dir": "input"})

    assert task_id == "task-001"
    assert store.latest_task_id == "task-001"
    assert store.task_count == 1

    task = store.get_task()
    assert task == {
        "task_id": "task-001",
        "status": TaskStatus.QUEUED.value,
        "phase": TaskStatus.QUEUED.value,
        "logs": [],
        "created_at": "2026-07-08T10:00:00",
        "source_dir": "input",
    }


def test_create_task_accepts_explicit_status_and_task_id() -> None:
    store = InMemoryTaskStore(created_at_factory=lambda: "2026-07-08T10:00:00")

    task_id = store.create_task(
        {"task_id": "payload-id", "status": TaskStatus.RUNNING.value},
        task_id="explicit-id",
    )

    assert task_id == "explicit-id"
    assert store.get_task(task_id)["status"] == TaskStatus.RUNNING.value


def test_create_task_rejects_duplicate_id() -> None:
    store = InMemoryTaskStore()

    store.create_task(task_id="task-001")

    with pytest.raises(ValueError):
        store.create_task(task_id="task-001")


def test_get_task_returns_deep_copy() -> None:
    store = InMemoryTaskStore()
    task_id = store.create_task({"nested": {"items": []}}, task_id="task-001")

    task = store.get_task(task_id)
    task["nested"]["items"].append("changed")
    task["logs"].append("changed")

    fresh_task = store.get_task(task_id)
    assert fresh_task["nested"]["items"] == []
    assert fresh_task["logs"] == []


def test_update_task_and_append_log_trim_logs() -> None:
    store = InMemoryTaskStore(max_logs=2, log_timestamp_factory=lambda: "10:00:00")
    task_id = store.create_task(task_id="task-001")

    assert store.update_task(task_id, status=TaskStatus.RUNNING.value, phase="scanning")
    assert store.append_log(task_id, "one")
    assert store.append_log(task_id, "two")
    assert store.append_log(task_id, "three")

    task = store.get_task(task_id)
    assert task["status"] == TaskStatus.RUNNING.value
    assert task["phase"] == "scanning"
    assert task["logs"] == ["[10:00:00] two", "[10:00:00] three"]


def test_task_store_handles_concurrent_updates() -> None:
    store = InMemoryTaskStore(max_logs=500, log_timestamp_factory=lambda: "10:00:00")
    task_id = store.create_task(task_id="task-001")

    def update_from_worker(worker_id: int) -> None:
        for index in range(25):
            assert store.update_task(task_id, status=TaskStatus.RUNNING.value)
            assert store.append_log(task_id, f"worker-{worker_id}-{index}")

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(update_from_worker, range(8)))

    task = store.get_task(task_id)
    assert task["status"] == TaskStatus.RUNNING.value
    assert len(task["logs"]) == 200
    assert all(log.startswith("[10:00:00] worker-") for log in task["logs"])
