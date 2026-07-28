from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .report_writer import json_load
from .review_summary import is_retryable_network_failure


@dataclass
class RetryTaskSpec:
    task_key: str
    result_dir: Path
    source_dir: Path
    score_threshold: int
    title_name: str


@dataclass
class RetryItem:
    task_key: str
    result_dir: Path
    source_dir: Path
    score_threshold: int
    original_path: Path
    relative_path: Path
    size_bytes: int


def replace_reason_paths(reason: str, mapping: dict[str, dict[str, Any]]) -> str:
    text = str(reason or "")
    for linked_path, item in mapping.items():
        text = text.replace(linked_path, item["original_path"])
    return text


def scan_retry_items(root: Path) -> tuple[dict[str, RetryTaskSpec], dict[int, list[RetryItem]], list[dict[str, Any]]]:
    task_specs: dict[str, RetryTaskSpec] = {}
    items_by_threshold: dict[int, list[RetryItem]] = {}
    task_summaries: list[dict[str, Any]] = []
    task_index = 0

    for task_meta_path in root.rglob("task_meta.json"):
        result_dir = task_meta_path.parent.resolve()
        if result_dir.parent.name != "op_fail":
            continue

        task_meta = json_load(task_meta_path, {})
        failed_items = json_load(result_dir / "failed_files.json", [])
        if not isinstance(task_meta, dict) or not isinstance(failed_items, list):
            continue

        source_dir = Path(str(task_meta.get("source_dir") or "")).resolve()
        if not source_dir.exists():
            continue

        retryable_items = [item for item in failed_items if is_retryable_network_failure(item.get("reason", ""))]
        if not retryable_items:
            continue

        task_index += 1
        task_key = f"r{task_index:04d}"
        score_threshold = int(task_meta.get("score_threshold") or 80)
        title_name = source_dir.parent.name
        spec = RetryTaskSpec(
            task_key=task_key,
            result_dir=result_dir,
            source_dir=source_dir,
            score_threshold=score_threshold,
            title_name=title_name,
        )
        task_specs[task_key] = spec

        current_retry_items: list[RetryItem] = []
        for item in retryable_items:
            original_path = Path(str(item.get("video_path") or "")).resolve()
            if not original_path.exists():
                continue
            try:
                relative_path = original_path.relative_to(source_dir)
            except Exception:
                continue
            size_bytes = 0
            try:
                size_bytes = original_path.stat().st_size
            except Exception:
                pass
            retry_item = RetryItem(
                task_key=task_key,
                result_dir=result_dir,
                source_dir=source_dir,
                score_threshold=score_threshold,
                original_path=original_path,
                relative_path=relative_path,
                size_bytes=size_bytes,
            )
            current_retry_items.append(retry_item)
            items_by_threshold.setdefault(score_threshold, []).append(retry_item)

        task_summaries.append(
            {
                "task_key": task_key,
                "title_name": title_name,
                "result_dir": str(result_dir),
                "source_dir": str(source_dir),
                "score_threshold": score_threshold,
                "retryable_count": len(current_retry_items),
            }
        )
    return task_specs, items_by_threshold, task_summaries


def load_worker_mapping(worker: dict[str, Any]) -> dict[str, dict[str, Any]]:
    manifest = json_load(worker["manifest_path"], {})
    mapping = {}
    for item in manifest.get("items", []):
        mapping[str(Path(item["linked_path"]).resolve())] = item
    return mapping


def collect_worker_outputs(workers: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    retry_results: dict[str, dict[str, Any]] = {}
    retry_failures: dict[str, dict[str, Any]] = {}

    for worker in workers:
        mapping = load_worker_mapping(worker)
        review_json = worker["result_dir"] / "review_result.json"
        failed_json = worker["result_dir"] / "failed_files.json"
        review_data = json_load(review_json, {})
        failed_items = json_load(failed_json, [])

        for item in review_data.get("results", []):
            linked_path = str(Path(item["video_path"]).resolve())
            mapped_item = mapping.get(linked_path)
            if not mapped_item:
                continue
            original_path = str(Path(mapped_item["original_path"]).resolve())
            source_dir = str(Path(mapped_item["source_dir"]).resolve())
            merged = dict(item)
            merged["video_path"] = original_path
            merged["relative_path"] = str(Path(mapped_item["relative_path"]))
            merged["file_name"] = Path(original_path).name
            merged["source_dir"] = source_dir
            merged["result_dir"] = mapped_item["result_dir"]
            retry_results[original_path] = merged
            retry_failures.pop(original_path, None)

        for item in failed_items:
            linked_path = str(Path(item["video_path"]).resolve())
            mapped_item = mapping.get(linked_path)
            if not mapped_item:
                continue
            original_path = str(Path(mapped_item["original_path"]).resolve())
            retry_failures[original_path] = {
                "video_path": original_path,
                "reason": replace_reason_paths(item.get("reason", ""), mapping),
                "source_dir": str(Path(mapped_item["source_dir"]).resolve()),
                "result_dir": mapped_item["result_dir"],
            }
    return retry_results, retry_failures


__all__ = [
    "RetryItem",
    "RetryTaskSpec",
    "collect_worker_outputs",
    "load_worker_mapping",
    "replace_reason_paths",
    "scan_retry_items",
]
