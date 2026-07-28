from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.fs.jsonio import atomic_write_json
from features.mobile_workflow.services import workflow_service as workflow_module
from features.mobile_workflow.services.library_browser import MobileLibraryBrowser
from features.mobile_workflow.services.workflow_service import (
    MOBILE_REVIEW_PREVIEW_DIRECTORY,
    MobileWorkflowPreviewError,
    MobileWorkflowService,
)


def _seed_preview_task(
    tmp_path: Path,
    *,
    duration: float = 4.25,
) -> tuple[MobileWorkflowService, str, Path, Path, MobileLibraryBrowser]:
    media_root = tmp_path / "media"
    media_root.mkdir()
    source_path = media_root / "high10-source.mp4"
    source_path.write_bytes(b"source-video-v1")
    output_root = tmp_path / "outputs"
    browser = MobileLibraryBrowser([media_root])
    service = MobileWorkflowService(output_root, browser)
    task_id = service.create_task(
        {
            "query": "preview",
            "source": "netease",
            "song_id": "song-1",
            "video_library_dir": str(media_root),
            "selected_libraries": ["."],
        }
    )
    task_dir = output_root / task_id
    candidates_path = task_dir / "candidates.json"
    selections_path = task_dir / "review_selections.json"
    timeline_path = task_dir / "timeline.json"
    atomic_write_json(
        candidates_path,
        {
            "lines": [
                {
                    "line_num": 1,
                    "text": "preview",
                    "start_time": 0.0,
                    "end_time": 4.0,
                    "candidates": [
                        {
                            "candidate_id": "preview-candidate",
                            "path": str(source_path),
                            "duration": duration,
                            "required_duration": 4.0,
                        }
                    ],
                }
            ]
        },
    )
    atomic_write_json(selections_path, {})
    atomic_write_json(timeline_path, [])
    service._task_store.update_task(
        task_id,
        status="awaiting_review",
        phase="reviewing",
        candidates_json=str(candidates_path),
        review_selections_json=str(selections_path),
        timeline_json=str(timeline_path),
    )
    return service, task_id, source_path, output_root, browser


def test_mobile_preview_command_cache_reuse_and_source_stat_invalidation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    service, task_id, source_path, output_root, browser = _seed_preview_task(
        tmp_path,
        duration=42.0,
    )
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command: list[str], **kwargs):
        calls.append((list(command), dict(kwargs)))
        output_path = Path(command[-1])
        input_path = Path(command[command.index("-i") + 1])
        output_path.write_bytes(b"preview:" + input_path.read_bytes())
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(workflow_module.subprocess, "run", fake_run)

    first = service.get_candidate_preview_path(task_id, 1, "preview-candidate")
    second = service.get_candidate_preview_path(task_id, 1, "preview-candidate")

    assert first == second
    assert first.parent == output_root / task_id / MOBILE_REVIEW_PREVIEW_DIRECTORY
    assert first.read_bytes() == b"preview:source-video-v1"
    assert source_path.read_bytes() == b"source-video-v1"
    assert len(calls) == 1
    command, run_options = calls[0]
    assert command[command.index("-t") + 1] == "30.000"
    assert "scale=960:540" in command[command.index("-vf") + 1]
    assert "fps=30" in command[command.index("-vf") + 1]
    assert "format=yuv420p" in command[command.index("-vf") + 1]
    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-profile:v") + 1] == "main"
    assert command[command.index("-level:v") + 1] == "3.1"
    assert command[command.index("-pix_fmt") + 1] == "yuv420p"
    assert command[command.index("-movflags") + 1] == "+faststart"
    assert "-an" in command
    assert run_options["check"] is False

    restored = MobileWorkflowService(output_root, browser)
    assert (
        restored.get_candidate_preview_path(task_id, 1, "preview-candidate")
        == first
    )
    assert len(calls) == 1

    source_path.write_bytes(b"source-video-v2-with-new-size")
    regenerated = restored.get_candidate_preview_path(
        task_id,
        1,
        "preview-candidate",
    )
    assert regenerated == first
    assert regenerated.read_bytes() == b"preview:source-video-v2-with-new-size"
    assert len(calls) == 2


def test_mobile_preview_failure_removes_partial_file(
    tmp_path: Path,
    monkeypatch,
) -> None:
    service, task_id, source_path, output_root, _ = _seed_preview_task(tmp_path)

    def failing_run(command: list[str], **_):
        Path(command[-1]).write_bytes(b"partial-preview")
        return subprocess.CompletedProcess(
            command,
            9,
            stdout="",
            stderr="encoder exploded",
        )

    monkeypatch.setattr(workflow_module.subprocess, "run", failing_run)

    with pytest.raises(
        MobileWorkflowPreviewError,
        match="encoder exploded",
    ):
        service.get_candidate_preview_path(task_id, 1, "preview-candidate")

    preview_dir = output_root / task_id / MOBILE_REVIEW_PREVIEW_DIRECTORY
    assert source_path.read_bytes() == b"source-video-v1"
    assert list(preview_dir.glob("*.mp4")) == []
    assert list(preview_dir.glob("*.json")) == []
    assert list(preview_dir.glob(".*.tmp.mp4")) == []


def test_concurrent_mobile_preview_requests_transcode_once(
    tmp_path: Path,
    monkeypatch,
) -> None:
    service, task_id, _, _, _ = _seed_preview_task(tmp_path)
    calls = 0
    calls_lock = threading.Lock()

    def slow_run(command: list[str], **_):
        nonlocal calls
        with calls_lock:
            calls += 1
        time.sleep(0.1)
        Path(command[-1]).write_bytes(b"one-atomic-preview")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(workflow_module.subprocess, "run", slow_run)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                service.get_candidate_preview_path,
                task_id,
                1,
                "preview-candidate",
            )
            for _ in range(2)
        ]
        paths = [future.result(timeout=5) for future in futures]

    assert paths[0] == paths[1]
    assert paths[0].read_bytes() == b"one-atomic-preview"
    assert calls == 1
