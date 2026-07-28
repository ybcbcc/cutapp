import argparse
import csv
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from core.fs.file_ops import link_or_copy as core_link_or_copy  # noqa: E402
from cli.shared.network_retry import (  # noqa: E402
    RetryItem,
    RetryTaskSpec,
    collect_worker_outputs,
    load_worker_mapping,
    replace_reason_paths,
    scan_retry_items,
)
from cli.shared.report_writer import json_dump, json_load  # noqa: E402
from cli.shared.review_summary import compute_review_stats as compute_stats, is_retryable_network_failure  # noqa: E402
from cli.shared.worker_partition import partition_by_size_bytes as greedy_partition  # noqa: E402

CLI_PATH = PROJECT_ROOT / "ai_video_review_cli.py"
TIMESTAMP_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")


def default_run_root() -> str:
    configured = (
        os.environ.get("CUTPILOT_RETRY_RUN_ROOT")
        or os.environ.get("CUTPILOT_RUN_ROOT")
    )
    if configured:
        return str(Path(configured).expanduser())
    return str(PROJECT_ROOT / ".runtime" / "network-retry")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="全局网络错误并行补跑脚本")
    parser.add_argument("--root", required=True, help="包含历史审核结果的扫描根目录")
    parser.add_argument("--worker-count", type=int, default=5, help="并发 worker 数")
    parser.add_argument(
        "--run-root",
        default=default_run_root(),
        help=(
            "临时运行目录；默认读取 CUTPILOT_RETRY_RUN_ROOT/"
            "CUTPILOT_RUN_ROOT，否则使用仓库 .runtime/network-retry"
        ),
    )
    parser.add_argument("--print-json", action="store_true", help="结束后打印汇总 JSON")
    return parser



def link_or_copy(source_file: Path, target_file: Path):
    core_link_or_copy(source_file, target_file)


def find_single_result_dir(output_root: Path) -> Path:
    candidates = [path for path in output_root.iterdir() if path.is_dir() and TIMESTAMP_DIR_RE.match(path.name)]
    if not candidates:
        raise ValueError(f"未找到结果目录: {output_root}")
    candidates.sort(key=lambda path: path.name, reverse=True)
    return candidates[0].resolve()




def write_review_csv(file_path: Path, results: list[dict]):
    fieldnames = [
        "video_path",
        "relative_path",
        "file_name",
        "duration",
        "review_label",
        "score",
        "reason_summary",
        "reasons",
        "risk_flags",
        "style_tags",
        "review_status",
    ]
    with open(file_path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in results:
            row = {key: item.get(key) for key in fieldnames}
            row["reasons"] = " | ".join(item.get("reasons") or [])
            row["risk_flags"] = " | ".join(item.get("risk_flags") or [])
            row["style_tags"] = " | ".join(item.get("style_tags") or [])
            writer.writerow(row)


def prepare_worker_sources(phase_root: Path, buckets: list[list[RetryItem]]) -> list[dict]:
    workers = []
    for worker_index, bucket in enumerate(buckets, start=1):
        worker_root = phase_root / f"w{worker_index:02d}"
        worker_source = worker_root / "src"
        worker_output_root = worker_root / "out"
        worker_log = worker_root / "worker.log"
        manifest_path = worker_root / "manifest.json"
        manifest_items = []

        for item in bucket:
            linked_path = worker_source / item.task_key / item.relative_path
            link_or_copy(item.original_path, linked_path)
            manifest_items.append(
                {
                    "task_key": item.task_key,
                    "result_dir": str(item.result_dir),
                    "source_dir": str(item.source_dir),
                    "score_threshold": item.score_threshold,
                    "original_path": str(item.original_path),
                    "linked_path": str(linked_path.resolve()),
                    "relative_path": str(item.relative_path),
                    "size_bytes": item.size_bytes,
                }
            )

        json_dump(
            manifest_path,
            {
                "worker_index": worker_index,
                "item_count": len(manifest_items),
                "items": manifest_items,
            },
        )
        workers.append(
            {
                "worker_index": worker_index,
                "worker_root": worker_root,
                "worker_source": worker_source,
                "worker_output_root": worker_output_root,
                "worker_log": worker_log,
                "manifest_path": manifest_path,
                "item_count": len(manifest_items),
            }
        )
    return workers


def run_worker_processes(workers: list[dict], score_threshold: int) -> list[dict]:
    active_workers = [worker for worker in workers if worker["item_count"] > 0]
    processes = []

    for worker in active_workers:
        worker["worker_output_root"].mkdir(parents=True, exist_ok=True)
        log_file = open(worker["worker_log"], "w", encoding="utf-8")
        command = [
            sys.executable,
            str(CLI_PATH),
            "--source-dir",
            str(worker["worker_source"]),
            "--output-dir",
            str(worker["worker_output_root"]),
            "--score-threshold",
            str(score_threshold),
            "--max-files",
            "0",
            "--recursive",
        ]
        process = subprocess.Popen(
            command,
            cwd=str(PROJECT_ROOT),
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        processes.append((worker, process, log_file, command))

    for worker, process, log_file, command in processes:
        exit_code = process.wait()
        log_file.close()
        worker["exit_code"] = exit_code
        worker["command"] = command
        worker["result_dir"] = find_single_result_dir(worker["worker_output_root"])
        if exit_code != 0:
            raise RuntimeError(f"worker {worker['worker_index']} 执行失败，exit_code={exit_code}")

    return active_workers


def merge_back_to_original_results(
    task_specs: dict[str, RetryTaskSpec],
    retry_results: dict[str, dict],
    retry_failures: dict[str, dict],
    task_summaries: list[dict],
    run_id: str,
):
    result_groups: dict[str, list[dict]] = {}
    failure_groups: dict[str, list[dict]] = {}

    for item in retry_results.values():
        result_groups.setdefault(item["result_dir"], []).append(item)
    for item in retry_failures.values():
        failure_groups.setdefault(item["result_dir"], []).append(item)

    summaries_by_result = {entry["result_dir"]: entry for entry in task_summaries}

    for spec in task_specs.values():
        result_dir = spec.result_dir
        result_key = str(result_dir)
        review_result_path = result_dir / "review_result.json"
        review_csv_path = result_dir / "review_result.csv"
        failed_json_path = result_dir / "failed_files.json"
        task_meta_path = result_dir / "task_meta.json"
        global_retry_meta_path = result_dir / "_global_network_retry_meta.json"

        review_data = json_load(review_result_path, {})
        task_meta = json_load(task_meta_path, {})
        failed_items = json_load(failed_json_path, [])
        if not isinstance(review_data, dict):
            review_data = {}
        if not isinstance(task_meta, dict):
            task_meta = {}
        if not isinstance(failed_items, list):
            failed_items = []

        results = review_data.get("results") or []
        results_by_path = {str(item.get("video_path")): item for item in results if item.get("video_path")}
        failed_by_path = {str(item.get("video_path")): item for item in failed_items if item.get("video_path")}

        retryable_before = sum(
            1 for item in failed_items if is_retryable_network_failure(item.get("reason", ""))
        )
        for path in [item["video_path"] for item in result_groups.get(result_key, [])]:
            failed_by_path.pop(path, None)
        for item in result_groups.get(result_key, []):
            cleaned = dict(item)
            cleaned.pop("source_dir", None)
            cleaned.pop("result_dir", None)
            results_by_path[item["video_path"]] = cleaned

        for item in failure_groups.get(result_key, []):
            failed_by_path[item["video_path"]] = {
                "video_path": item["video_path"],
                "reason": item["reason"],
            }

        final_results = sorted(results_by_path.values(), key=lambda item: item["video_path"])
        final_failed_items = sorted(failed_by_path.values(), key=lambda item: item["video_path"])
        stats = compute_stats(final_results, final_failed_items)
        total_videos = int(task_meta.get("total_videos") or review_data.get("total_videos") or 0)
        if total_videos <= 0:
            total_videos = len(final_results) + len(final_failed_items)

        updated_review_data = dict(review_data)
        updated_review_data.update(
            {
                "status": "completed",
                "source_dir": str(spec.source_dir),
                "result_dir": str(result_dir),
                "score_threshold": spec.score_threshold,
                "total_videos": total_videos,
                "processed_videos": total_videos,
                "success_videos": len(final_results),
                "failed_videos": len(final_failed_items),
                "matched_videos": stats["matched_videos"],
                "unmatched_videos": stats["unmatched_videos"],
                "manual_review_videos": stats["manual_review_videos"],
                "average_score": stats["average_score"],
                "generated_at": datetime.now().isoformat(timespec="seconds"),
                "results": final_results,
            }
        )
        task_meta.update(
            {
                "status": "completed",
                "source_dir": str(spec.source_dir),
                "result_dir": str(result_dir),
                "score_threshold": spec.score_threshold,
                "total_videos": total_videos,
                "processed_videos": total_videos,
                "success_videos": len(final_results),
                "failed_videos": len(final_failed_items),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
        )

        existing_global_retry_meta = json_load(global_retry_meta_path, {})
        if not isinstance(existing_global_retry_meta, dict):
            existing_global_retry_meta = {}
        attempt_count = int(existing_global_retry_meta.get("attempt_count") or 0) + 1
        global_retry_meta = {
            "run_id": run_id,
            "attempt_count": attempt_count,
            "title_name": spec.title_name,
            "source_dir": str(spec.source_dir),
            "result_dir": str(result_dir),
            "retryable_failed_count_before_retry": retryable_before,
            "retry_success_count": len(result_groups.get(result_key, [])),
            "retry_failed_count": len(failure_groups.get(result_key, [])),
            "remaining_failed_count_after_retry": len(final_failed_items),
            "remaining_retryable_failed_count_after_retry": sum(
                1 for item in final_failed_items if is_retryable_network_failure(item.get("reason", ""))
            ),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }

        json_dump(review_result_path, updated_review_data)
        json_dump(failed_json_path, final_failed_items)
        json_dump(task_meta_path, task_meta)
        json_dump(global_retry_meta_path, global_retry_meta)
        write_review_csv(review_csv_path, final_results)

        summary_entry = summaries_by_result.get(result_key)
        if summary_entry is not None:
            summary_entry["retry_success_count"] = len(result_groups.get(result_key, []))
            summary_entry["retry_failed_count"] = len(failure_groups.get(result_key, []))
            summary_entry["remaining_failed_count"] = len(final_failed_items)


def run_threshold_phase(
    phase_root: Path,
    score_threshold: int,
    items: list[RetryItem],
    worker_count: int,
) -> tuple[list[dict], dict[str, dict], dict[str, dict]]:
    buckets = greedy_partition(items, min(worker_count, max(1, len(items))))
    workers = prepare_worker_sources(phase_root, buckets)
    active_workers = run_worker_processes(workers, score_threshold)
    retry_results, retry_failures = collect_worker_outputs(active_workers)
    json_dump(
        phase_root / "phase_meta.json",
        {
            "score_threshold": score_threshold,
            "worker_count": len(active_workers),
            "input_videos": len(items),
            "success_videos": len(retry_results),
            "failed_videos": len(retry_failures),
            "workers": [
                {
                    "worker_index": worker["worker_index"],
                    "item_count": worker["item_count"],
                    "exit_code": worker["exit_code"],
                    "result_dir": str(worker["result_dir"]),
                    "log_path": str(worker["worker_log"]),
                }
                for worker in active_workers
            ],
        },
    )
    return active_workers, retry_results, retry_failures


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if not root.exists() or not root.is_dir():
        raise SystemExit(f"目录不存在: {root}")

    task_specs, items_by_threshold, task_summaries = scan_retry_items(root)
    total_retry_items = sum(len(items) for items in items_by_threshold.values())
    if total_retry_items <= 0:
        print("未找到可补跑的网络失败视频。")
        return 0

    run_id = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    run_root = Path(args.run_root).resolve() / f"global_retry_{run_id}"
    run_root.mkdir(parents=True, exist_ok=True)

    json_dump(
        run_root / "run_meta.json",
        {
            "run_id": run_id,
            "root": str(root),
            "worker_count": args.worker_count,
            "task_count": len(task_specs),
            "total_retry_items": total_retry_items,
            "threshold_groups": {str(key): len(value) for key, value in items_by_threshold.items()},
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "tasks": task_summaries,
        },
    )

    print(f"[RUN] {run_id}")
    print(f"[TASKS] {len(task_specs)}")
    print(f"[RETRY VIDEOS] {total_retry_items}")
    for threshold, items in sorted(items_by_threshold.items()):
        print(f"[THRESHOLD {threshold}] {len(items)}")

    all_retry_results: dict[str, dict] = {}
    all_retry_failures: dict[str, dict] = {}
    for threshold, items in sorted(items_by_threshold.items()):
        phase_root = run_root / f"threshold_{threshold}"
        phase_root.mkdir(parents=True, exist_ok=True)
        _, retry_results, retry_failures = run_threshold_phase(
            phase_root=phase_root,
            score_threshold=threshold,
            items=items,
            worker_count=args.worker_count,
        )
        all_retry_results.update(retry_results)
        all_retry_failures.update(retry_failures)

    merge_back_to_original_results(
        task_specs=task_specs,
        retry_results=all_retry_results,
        retry_failures=all_retry_failures,
        task_summaries=task_summaries,
        run_id=run_id,
    )

    final_summary = {
        "run_id": run_id,
        "status": "completed",
        "root": str(root),
        "task_count": len(task_specs),
        "total_retry_items": total_retry_items,
        "retry_success_count": len(all_retry_results),
        "retry_failed_count": len(all_retry_failures),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "tasks": task_summaries,
    }
    json_dump(run_root / "final_summary.json", final_summary)
    print(f"[DONE] success={len(all_retry_results)} failed={len(all_retry_failures)}")
    print(f"[SUMMARY] {run_root / 'final_summary.json'}")
    if args.print_json:
        print(json.dumps(final_summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
