from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from cli.commands import AI_VIDEO_REVIEW_COMMAND


def test_ai_video_review_command_descriptor_loads_migrated_main():
    command_module = importlib.import_module("cli.commands.ai_video_review")

    assert AI_VIDEO_REVIEW_COMMAND.name == "ai-video-review"
    assert AI_VIDEO_REVIEW_COMMAND.module == "cli.commands.ai_video_review"
    assert AI_VIDEO_REVIEW_COMMAND.load_main() is command_module.main


def test_ai_video_review_root_script_re_exports_migrated_command():
    root_module = importlib.import_module("ai_video_review_cli")
    command_module = importlib.import_module("cli.commands.ai_video_review")
    feature_review = importlib.import_module("features.ai_video_review.services.review_service")

    assert root_module.main is command_module.main
    assert root_module.build_parser is command_module.build_parser
    assert root_module.validate_args is command_module.validate_args
    assert root_module.AIVideoReviewService is feature_review.AIVideoReviewService


def test_ai_video_review_command_uses_repository_root_paths():
    command_module = importlib.import_module("cli.commands.ai_video_review")
    project_root = Path(__file__).resolve().parents[3]

    assert command_module.PROJECT_ROOT == project_root
    assert command_module.SRC_DIR == project_root / "src"


def test_ai_video_review_new_and_legacy_help_entrypoints_work():
    project_root = Path(__file__).resolve().parents[3]

    legacy_result = subprocess.run(
        [sys.executable, str(project_root / "ai_video_review_cli.py"), "--help"],
        cwd=project_root,
        capture_output=True,
    )
    command_result = subprocess.run(
        [sys.executable, str(project_root / "src" / "cli" / "commands" / "ai_video_review.py"), "--help"],
        cwd=project_root,
        capture_output=True,
    )

    assert legacy_result.returncode == 0
    assert command_result.returncode == 0
    assert b"--retry-network-failures-once" in legacy_result.stdout
    assert b"--retry-network-failures-once" in command_result.stdout
