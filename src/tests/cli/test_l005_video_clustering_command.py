from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from cli.commands import VIDEO_CLUSTERING_COMMAND


def test_video_clustering_command_descriptor_loads_migrated_main():
    command_module = importlib.import_module("cli.commands.video_clustering")

    assert VIDEO_CLUSTERING_COMMAND.name == "video-clustering"
    assert VIDEO_CLUSTERING_COMMAND.module == "cli.commands.video_clustering"
    assert VIDEO_CLUSTERING_COMMAND.load_main() is command_module.main


def test_video_clustering_root_script_re_exports_migrated_command():
    root_module = importlib.import_module("video_clustering_cli")
    command_module = importlib.import_module("cli.commands.video_clustering")
    feature_module = importlib.import_module("features.video_clustering.services.clustering_service")

    assert root_module.main is command_module.main
    assert root_module.build_parser is command_module.build_parser
    assert root_module.validate_args is command_module.validate_args
    assert root_module.VideoClusteringService is feature_module.VideoClusteringService


def test_video_clustering_command_uses_repository_root_paths():
    command_module = importlib.import_module("cli.commands.video_clustering")
    project_root = Path(__file__).resolve().parents[3]

    assert command_module.PROJECT_ROOT == project_root
    assert command_module.SRC_DIR == project_root / "src"


def test_video_clustering_new_and_legacy_help_entrypoints_work():
    project_root = Path(__file__).resolve().parents[3]

    legacy_result = subprocess.run(
        [sys.executable, str(project_root / "video_clustering_cli.py"), "--help"],
        cwd=project_root,
        capture_output=True,
    )
    command_result = subprocess.run(
        [sys.executable, str(project_root / "src" / "cli" / "commands" / "video_clustering.py"), "--help"],
        cwd=project_root,
        capture_output=True,
    )

    assert legacy_result.returncode == 0
    assert command_result.returncode == 0
    assert b"--missing-feature" in legacy_result.stdout
    assert b"--missing-feature" in command_result.stdout
