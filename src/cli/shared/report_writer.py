from __future__ import annotations

from pathlib import Path
from typing import Any

from core.fs.jsonio import read_json, write_json


def load_report(file_path: str | Path, default: Any = None) -> Any:
    return read_json(file_path, default)


def write_report(file_path: str | Path, payload: Any) -> Path:
    return write_json(file_path, payload)


def json_load(file_path: str | Path, default: Any = None) -> Any:
    return load_report(file_path, default)


def json_dump(file_path: str | Path, payload: Any) -> None:
    write_report(file_path, payload)


__all__ = [
    "json_dump",
    "json_load",
    "load_report",
    "write_report",
]