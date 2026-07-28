from __future__ import annotations

import sys
from pathlib import Path

current_dir = Path(__file__).resolve().parent
if str(current_dir) not in sys.path:
    sys.path.insert(0, str(current_dir))

from app.main import app, create_app  # noqa: E402

__all__ = ["app", "create_app"]
