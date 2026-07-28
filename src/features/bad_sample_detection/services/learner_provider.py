"""Lazy ActiveLearner provider for the bad sample detection feature."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .active_learner import ActiveLearner


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
DATA_DIR = os.path.join(PROJECT_ROOT, "data", "bad_samples")
MODEL_PATH = os.path.join(DATA_DIR, "classifier.pth")
PATH_MAP_FILE = os.path.join(DATA_DIR, "path_map.json")


@dataclass
class ActiveLearnerProvider:
    data_dir: str = DATA_DIR
    model_path: str = MODEL_PATH
    _learner: ActiveLearner | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def get_learner(self) -> ActiveLearner:
        if self._learner is None:
            with self._lock:
                if self._learner is None:
                    from .active_learner import ActiveLearner

                    os.makedirs(self.data_dir, exist_ok=True)
                    print("Initializing ActiveLearner...")
                    self._learner = ActiveLearner(data_dir=self.data_dir, model_path=self.model_path)
        return self._learner


_DEFAULT_PROVIDER = ActiveLearnerProvider()


def get_learner() -> ActiveLearner:
    return _DEFAULT_PROVIDER.get_learner()


def reset_learner_provider(provider: ActiveLearnerProvider | None = None) -> None:
    global _DEFAULT_PROVIDER
    _DEFAULT_PROVIDER = provider or ActiveLearnerProvider()


__all__ = [
    "ActiveLearnerProvider",
    "DATA_DIR",
    "MODEL_PATH",
    "PATH_MAP_FILE",
    "PROJECT_ROOT",
    "get_learner",
    "reset_learner_provider",
]