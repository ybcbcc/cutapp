"""Central path definitions for the application.

Historically, service modules used ``PROJECT_ROOT`` to mean the ``src``
directory. Keep that compatibility so existing ``data`` and ``outputs``
locations do not move during refactoring.
"""

from __future__ import annotations

from pathlib import Path


SRC_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = SRC_ROOT.parent

# Compatibility alias for existing services. In this project, application data
# currently lives under src/data and src/outputs.
PROJECT_ROOT = SRC_ROOT

DATA_ROOT = PROJECT_ROOT / "data"
OUTPUT_ROOT = PROJECT_ROOT / "outputs"
UPLOAD_ROOT = PROJECT_ROOT / "uploads"
TEMPLATES_ROOT = PROJECT_ROOT / "templates"
DOCS_ROOT = PROJECT_ROOT / "docs"


__all__ = [
    "DATA_ROOT",
    "DOCS_ROOT",
    "OUTPUT_ROOT",
    "PROJECT_ROOT",
    "REPOSITORY_ROOT",
    "SRC_ROOT",
    "TEMPLATES_ROOT",
    "UPLOAD_ROOT",
]

