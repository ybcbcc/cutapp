"""JSON file IO helpers.

These helpers match the current project convention: reads are tolerant and
return a supplied default on missing or invalid files, while writes create
parent directories automatically.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def read_json(file_path: str | Path, default: Any = None) -> Any:
    path = Path(file_path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(
    file_path: str | Path,
    payload: Any,
    *,
    ensure_ascii: bool = False,
    indent: int | None = 2,
) -> Path:
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent),
        encoding="utf-8",
    )
    return path


def atomic_write_json(
    file_path: str | Path,
    payload: Any,
    *,
    ensure_ascii: bool = False,
    indent: int | None = 2,
) -> Path:
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent),
        encoding="utf-8",
    )
    os.replace(tmp_path, path)
    return path


__all__ = [
    "atomic_write_json",
    "read_json",
    "write_json",
]

