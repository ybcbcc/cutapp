from __future__ import annotations

from pathlib import Path

import global_network_retry_runner as retry_runner
from cli.shared import network_retry
from cli.shared.report_writer import json_dump


def test_global_retry_runner_uses_shared_network_retry_helpers():
    assert retry_runner.RetryItem is network_retry.RetryItem
    assert retry_runner.RetryTaskSpec is network_retry.RetryTaskSpec
    assert retry_runner.scan_retry_items is network_retry.scan_retry_items
    assert retry_runner.collect_worker_outputs is network_retry.collect_worker_outputs
    assert retry_runner.load_worker_mapping is network_retry.load_worker_mapping
    assert retry_runner.replace_reason_paths is network_retry.replace_reason_paths


def test_scan_retry_items_collects_retryable_network_failures(tmp_path):
    source_dir = tmp_path / "title-a" / "2026-07-10_10-00-00"
    source_dir.mkdir(parents=True)
    retry_video = source_dir / "nested" / "retry.mp4"
    retry_video.parent.mkdir()
    retry_video.write_text("video", encoding="utf-8")
    non_network_video = source_dir / "non-network.mp4"
    non_network_video.write_text("video", encoding="utf-8")

    result_dir = source_dir / "op_fail" / "run1"
    result_dir.mkdir(parents=True)
    json_dump(
        result_dir / "task_meta.json",
        {
            "source_dir": str(source_dir),
            "score_threshold": 91,
        },
    )
    json_dump(
        result_dir / "failed_files.json",
        [
            {"video_path": str(retry_video), "reason": "connection reset by peer"},
            {"video_path": str(non_network_video), "reason": "validation failed"},
            {"video_path": str(source_dir / "missing.mp4"), "reason": "request timed out"},
        ],
    )

    task_specs, items_by_threshold, task_summaries = network_retry.scan_retry_items(tmp_path)

    assert list(task_specs) == ["r0001"]
    spec = task_specs["r0001"]
    assert spec.result_dir == result_dir.resolve()
    assert spec.source_dir == source_dir.resolve()
    assert spec.score_threshold == 91
    assert spec.title_name == "title-a"

    retry_items = items_by_threshold[91]
    assert len(retry_items) == 1
    assert retry_items[0].original_path == retry_video.resolve()
    assert retry_items[0].relative_path == Path("nested") / "retry.mp4"
    assert retry_items[0].size_bytes == len("video")

    assert task_summaries == [
        {
            "task_key": "r0001",
            "title_name": "title-a",
            "result_dir": str(result_dir.resolve()),
            "source_dir": str(source_dir.resolve()),
            "score_threshold": 91,
            "retryable_count": 1,
        }
    ]


def test_collect_worker_outputs_restores_original_paths(tmp_path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    success_original = source_dir / "success.mp4"
    failed_original = source_dir / "failed.mp4"
    success_original.write_text("success", encoding="utf-8")
    failed_original.write_text("failed", encoding="utf-8")

    worker_root = tmp_path / "worker"
    linked_success = worker_root / "src" / "r0001" / "success.mp4"
    linked_failed = worker_root / "src" / "r0001" / "failed.mp4"
    linked_success.parent.mkdir(parents=True)
    linked_success.write_text("success", encoding="utf-8")
    linked_failed.write_text("failed", encoding="utf-8")
    result_dir = worker_root / "out" / "2026-07-10_10-00-00"
    result_dir.mkdir(parents=True)
    manifest_path = worker_root / "manifest.json"

    json_dump(
        manifest_path,
        {
            "items": [
                {
                    "task_key": "r0001",
                    "result_dir": str(tmp_path / "original_result"),
                    "source_dir": str(source_dir),
                    "score_threshold": 90,
                    "original_path": str(success_original),
                    "linked_path": str(linked_success.resolve()),
                    "relative_path": "success.mp4",
                    "size_bytes": 7,
                },
                {
                    "task_key": "r0001",
                    "result_dir": str(tmp_path / "original_result"),
                    "source_dir": str(source_dir),
                    "score_threshold": 90,
                    "original_path": str(failed_original),
                    "linked_path": str(linked_failed.resolve()),
                    "relative_path": "failed.mp4",
                    "size_bytes": 6,
                },
            ]
        },
    )
    json_dump(
        result_dir / "review_result.json",
        {
            "results": [
                {
                    "video_path": str(linked_success.resolve()),
                    "review_label": "matched",
                    "score": 95,
                },
                {
                    "video_path": str(worker_root / "src" / "unmapped.mp4"),
                    "review_label": "matched",
                    "score": 88,
                },
            ]
        },
    )
    json_dump(
        result_dir / "failed_files.json",
        [
            {
                "video_path": str(linked_failed.resolve()),
                "reason": f"request timed out: {linked_failed.resolve()}",
            }
        ],
    )

    retry_results, retry_failures = network_retry.collect_worker_outputs(
        [
            {
                "manifest_path": manifest_path,
                "result_dir": result_dir,
            }
        ]
    )

    success_key = str(success_original.resolve())
    failed_key = str(failed_original.resolve())
    assert list(retry_results) == [success_key]
    assert retry_results[success_key]["video_path"] == success_key
    assert retry_results[success_key]["relative_path"] == "success.mp4"
    assert retry_results[success_key]["file_name"] == "success.mp4"
    assert retry_results[success_key]["source_dir"] == str(source_dir.resolve())
    assert retry_results[success_key]["result_dir"] == str(tmp_path / "original_result")

    assert list(retry_failures) == [failed_key]
    assert retry_failures[failed_key] == {
        "video_path": failed_key,
        "reason": f"request timed out: {failed_original}",
        "source_dir": str(source_dir.resolve()),
        "result_dir": str(tmp_path / "original_result"),
    }
