from __future__ import annotations

from pathlib import Path

from cli import LegacyScript
from cli.legacy_scripts import (
    DEPRECATED,
    KEEP,
    LEGACY_SCRIPT_STATUS_VALUES,
    MIGRATE,
    get_legacy_script,
    iter_legacy_scripts,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def test_legacy_script_registry_imports_without_loading_scripts():
    script = get_legacy_script("move_and_update_library.py")

    assert isinstance(script, LegacyScript)
    assert script.status == MIGRATE
    assert script.replacement == "future src/cli/commands/material_library_migration.py"


def test_every_root_python_script_has_explicit_l008_status():
    root_scripts = {path.name for path in PROJECT_ROOT.glob("*.py")}
    registered = {script.filename for script in iter_legacy_scripts()}

    assert root_scripts == registered


def test_l008_status_values_are_limited_to_keep_migrate_deprecated():
    scripts = iter_legacy_scripts()

    assert scripts == tuple(sorted(scripts, key=lambda script: script.filename))
    assert {script.status for script in scripts} <= LEGACY_SCRIPT_STATUS_VALUES
    assert {KEEP, MIGRATE, DEPRECATED} <= {script.status for script in scripts}


def test_l008_migration_script_decisions_are_explicit():
    assert get_legacy_script("move_and_update_library.py").status == MIGRATE
    assert get_legacy_script("migrate_mixed_batch_to_library.py").status == DEPRECATED
    assert get_legacy_script("batch_video_clustering_cli.py").status == KEEP
    assert get_legacy_script("rebalance_existing_worker.py").status == KEEP
def test_l008_status_document_mentions_registered_scripts():
    document = (PROJECT_ROOT / "src" / "docs" / "迁移类脚本状态清单.md").read_text(encoding="utf-8")

    assert "保留" in document
    assert "迁移" in document
    assert "废弃" in document
    for script in iter_legacy_scripts():
        assert script.filename in document
