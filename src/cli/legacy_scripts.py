from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class LegacyScript:
    filename: str
    status: str
    category: str
    reason: str
    replacement: str = ""
    notes: tuple[str, ...] = ()


KEEP = "keep"
MIGRATE = "migrate"
DEPRECATED = "deprecated"

LEGACY_SCRIPT_STATUS_VALUES = frozenset({KEEP, MIGRATE, DEPRECATED})

LEGACY_SCRIPTS: tuple[LegacyScript, ...] = (
    LegacyScript(
        filename="ai_video_review_cli.py",
        status=KEEP,
        category="compatibility-wrapper",
        reason="Root entrypoint is retained for existing shell scripts; implementation lives in src/cli/commands.",
        replacement="src/cli/commands/ai_video_review.py",
    ),
    LegacyScript(
        filename="balanced_ai_video_review_runner.py",
        status=KEEP,
        category="active-runner",
        reason="Operational multi-worker runner with shared helper extraction already in progress.",
        replacement="src/cli/shared",
    ),
    LegacyScript(
        filename="batch_video_clustering_cli.py",
        status=KEEP,
        category="batch-cli",
        reason="Still useful as a thin batch orchestrator over the migrated video clustering CLI.",
        replacement="video_clustering_cli.py",
    ),
    LegacyScript(
        filename="global_network_retry_runner.py",
        status=KEEP,
        category="active-runner",
        reason="Operational retry runner; retry scanning and worker-output merge are shared helpers.",
        replacement="src/cli/shared/network_retry.py",
    ),
    LegacyScript(
        filename="migrate_mixed_batch_to_library.py",
        status=DEPRECATED,
        category="one-off-migration",
        reason="Date-specific material-library migration with hard-coded local roots; keep only as historical reference.",
    ),
    LegacyScript(
        filename="move_and_update_library.py",
        status=MIGRATE,
        category="material-library-migration",
        reason="Still represents a useful ingestion workflow, but hard-coded roots and category config must become parameters before normal reuse.",
        replacement="future src/cli/commands/material_library_migration.py",
        notes=(
            "Do not call automatically from app routes or tests.",
            "Keep root script until the workflow is parameterized and covered by dry-run tests.",
        ),
    ),
    LegacyScript(
        filename="rebalance_existing_worker.py",
        status=KEEP,
        category="operational-recovery",
        reason="Manual recovery utility for existing balanced runner output; depends on root runner artifacts.",
        replacement="balanced_ai_video_review_runner.py",
    ),
    LegacyScript(
        filename="video_clustering_cli.py",
        status=KEEP,
        category="compatibility-wrapper",
        reason="Root entrypoint is retained for existing shell scripts; implementation lives in src/cli/commands.",
        replacement="src/cli/commands/video_clustering.py",
    ),
)

_LEGACY_SCRIPTS_BY_NAME = {script.filename: script for script in LEGACY_SCRIPTS}


def get_legacy_script(filename: str) -> LegacyScript:
    return _LEGACY_SCRIPTS_BY_NAME[filename]


def iter_legacy_scripts(status: str | None = None) -> tuple[LegacyScript, ...]:
    scripts: Iterable[LegacyScript] = LEGACY_SCRIPTS
    if status is not None:
        scripts = (script for script in scripts if script.status == status)
    return tuple(sorted(scripts, key=lambda script: script.filename))


__all__ = [
    "DEPRECATED",
    "KEEP",
    "LEGACY_SCRIPT_STATUS_VALUES",
    "LEGACY_SCRIPTS",
    "LegacyScript",
    "MIGRATE",
    "get_legacy_script",
    "iter_legacy_scripts",
]
