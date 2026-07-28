"""Migrated CLI command modules live in this package."""

from cli.contracts import CliCommand
from cli.registry import register_command

AI_VIDEO_REVIEW_COMMAND = register_command(
    CliCommand(
        name="ai-video-review",
        module="cli.commands.ai_video_review",
        description="Run AI video review from the command line.",
    ),
    replace=True,
)

VIDEO_CLUSTERING_COMMAND = register_command(
    CliCommand(
        name="video-clustering",
        module="cli.commands.video_clustering",
        description="Run video clustering from the command line.",
    ),
    replace=True,
)

__all__ = ["AI_VIDEO_REVIEW_COMMAND", "CliCommand", "VIDEO_CLUSTERING_COMMAND"]