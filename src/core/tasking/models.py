from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum


DEFAULT_TASK_LOG_LIMIT = 200
DEFAULT_TASK_ID_LENGTH = 12


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    AWAITING_MISSING_FEATURE_DECISION = "awaiting_missing_feature_decision"


def new_task_id(length: int = DEFAULT_TASK_ID_LENGTH) -> str:
    return uuid.uuid4().hex[:length]


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def now_log_time() -> str:
    return datetime.now().strftime("%H:%M:%S")
