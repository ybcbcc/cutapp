import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from core.constants import VIDEO_EXTENSIONS  # noqa: E402
from core.fs.file_ops import link_or_copy as core_link_or_copy  # noqa: E402
from cli.shared.report_writer import json_dump, json_load  # noqa: E402
from cli.shared.review_summary import compute_review_stats as compute_stats, is_retryable_network_failure  # noqa: E402
from cli.shared.worker_partition import partition_by_size_bytes as greedy_partition  # noqa: E402

CLI_PATH = PROJECT_ROOT / "ai_video_review_cli.py"
TIMESTAMP_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")


def default_run_root() -> str:
    configured = (
        os.environ.get("CUTPILOT_BALANCED_RUN_ROOT")
        or os.environ.get("CUTPILOT_RUN_ROOT")
    )
    if configured:
        return str(Path(configured).expanduser())
    return str(PROJECT_ROOT / ".runtime" / "balanced-review")


@dataclass
class TitleSpec:
    title_key: str
    title_root: Path
    source_dir: Path


@dataclass
class VideoItem:
    title_key: str
    title_root: Path
    source_dir: Path
    original_path: Path
    relative_path: Path
    size_bytes: int


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="5-way balanced AI video review runner")
    parser.add_argument("--title-root", action="append", required=True, help="作品根目录，可重复传入")
    parser.add_argument("--worker-count", type=int, default=5, help="并发 worker 数")
    parser.add_argument("--score-threshold", type=int, default=90, help="评分阈值")
    parser.add_argument(
        "--run-root",
        default=default_run_root(),
        help=(
            "并行编排临时根目录；默认读取 CUTPILOT_BALANCED_RUN_ROOT/"
            "CUTPILOT_RUN_ROOT，否则使用仓库 .runtime/balanced-review"
        ),
    )
    parser.add_argument("--recursive", action="store_true", default=True, help="递归扫描，默认开启")
    parser.add_argument("--retry-network-once", action="store_true", help="主任务结束后统一补跑一次网络失败")
    parser.add_argument("--print-json", action="store_true", help="结束后打印汇总 JSON")
    return parser



def find_latest_source_dir(title_root: Path) -> Path:
    candidates = []
    for child in title_root.iterdir():
        if not child.is_dir():
            continue
        if not TIMESTAMP_DIR_RE.match(child.name):
            continue
        candidates.append(child)
    if not candidates:
        raise ValueError(f"未找到可用的时间戳目录: {title_root}")
    candidates.sort(key=lambda path: path.name, reverse=True)
    return candidates[0].resolve()


def scan_videos(source_dir: Path) -> list[VideoItem]:
    items: list[VideoItem] = []
    op_fail_dir = source_dir / "op_fail"
    for file_path in source_dir.rglob("*"):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        try:
            if op_fail_dir.exists() and file_path.resolve().is_relative_to(op_fail_dir.resolve()):
                continue
        except Exception:
            pass
        items.append(file_path)
    return items


def normalize_title_roots(raw_roots: list[str]) -> list[TitleSpec]:
    specs: list[TitleSpec] = []
    for index, raw_root in enumerate(raw_roots, start=1):
        title_root = Path(raw_root).resolve()
        if not title_root.exists() or not title_root.is_dir():
            raise ValueError(f"目录不存在: {title_root}")
        source_dir = find_latest_source_dir(title_root)
        specs.append(
            TitleSpec(
                title_key=f"t{index:02d}",
                title_root=title_root,
                source_dir=source_dir,
            )
        )
    return specs


def collect_video_items(specs: list[TitleSpec]) -> list[VideoItem]:
    all_items: list[VideoItem] = []
    for spec in specs:
        for file_path in scan_videos(spec.source_dir):
            relative_path = file_path.relative_to(spec.source_dir)
            size_bytes = 0
            try:
                size_bytes = file_path.stat().st_size
            except Exception:
                pass
            all_items.append(
                VideoItem(
                    title_key=spec.title_key,
                    title_root=spec.title_root,
                    source_dir=spec.source_dir,
                    original_path=file_path.resolve(),
                    relative_path=relative_path,
                    size_bytes=size_bytes,
                )
            )
    return all_items


def link_or_copy(source_file: Path, target_file: Path):
    core_link_or_copy(source_file, target_file)


def prepare_worker_sources(run_root: Path, buckets: list[list[VideoItem]]) -> list[dict]:
    workers: list[dict] = []
    for worker_index, bucket in enumerate(buckets, start=1):
        worker_root = run_root / f"w{worker_index:02d}"
        worker_source = worker_root / "src"
        worker_output = worker_root / "out"
        worker_log = worker_root / "worker.log"
        worker_manifest_path = worker_root / "manifest.json"
        worker_root.mkdir(parents=True, exist_ok=True)

        manifest_items = []
        for item in bucket:
            linked_file = worker_source / item.title_key / item.relative_path
            link_or_copy(item.original_path, linked_file)
            manifest_items.append(
                {
                    "title_key": item.title_key,
                    "title_root": str(item.title_root),
                    "source_dir": str(item.source_dir),
                    "original_path": str(item.original_path),
                    "linked_path": str(linked_file.resolve()),
                    "relative_path": str(item.relative_path),
                    "size_bytes": item.size_bytes,
                }
            )

        manifest = {
            "worker_index": worker_index,
            "item_count": len(manifest_items),
            "items": manifest_items,
        }
        json_dump(worker_manifest_path, manifest)
        workers.append(
            {
                "worker_index": worker_index,
                "worker_root": worker_root,
                "worker_source": worker_source,
                "worker_output_root": worker_output,
                "worker_log": worker_log,
                "manifest_path": worker_manifest_path,
                "item_count": len(manifest_items),
            }
        )
    return workers


def find_single_result_dir(output_root: Path) -> Path:
    candidates = [path for path in output_root.iterdir() if path.is_dir() and TIMESTAMP_DIR_RE.match(path.name)]
    if not candidates:
        raise ValueError(f"未找到结果目录: {output_root}")
    candidates.sort(key=lambda path: path.name, reverse=True)
    return candidates[0].resolve()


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
    return active_workers


def load_worker_mapping(worker: dict) -> dict[str, dict]:
    manifest = json_load(worker["manifest_path"], {})
    mapping = {}
    for item in manifest.get("items", []):
        mapping[str(Path(item["linked_path"]).resolve())] = item
    return mapping


def replace_reason_paths(reason: str, mapping: dict[str, dict]) -> str:
    output = str(reason or "")
    for linked_path, item in mapping.items():
        output = output.replace(linked_path, item["original_path"])
    return output


def collect_worker_outputs(workers: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    result_map: dict[str, dict] = {}
    failure_map: dict[str, dict] = {}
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
            merged["relative_path"] = os.path.relpath(original_path, source_dir)
            merged["file_name"] = Path(original_path).name
            merged["title_key"] = mapped_item["title_key"]
            merged["source_dir"] = source_dir
            result_map[original_path] = merged
            failure_map.pop(original_path, None)
        for item in failed_items:
            linked_path = str(Path(item["video_path"]).resolve())
            mapped_item = mapping.get(linked_path)
            if not mapped_item:
                continue
            original_path = str(Path(mapped_item["original_path"]).resolve())
            merged = {
                "video_path": original_path,
                "reason": replace_reason_paths(item.get("reason", ""), mapping),
                "title_key": mapped_item["title_key"],
                "source_dir": str(Path(mapped_item["source_dir"]).resolve()),
            }
            if original_path not in result_map:
                failure_map[original_path] = merged
    return result_map, failure_map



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


def write_final_outputs(
    specs: list[TitleSpec],
    run_id: str,
    score_threshold: int,
    final_results: dict[str, dict],
    final_failures: dict[str, dict],
    main_failures: dict[str, dict],
    retry_attempted: bool,
    retry_result_map: dict[str, dict],
    retry_failure_map: dict[str, dict],
):
    summary_rows = []
    spec_by_source = {str(spec.source_dir.resolve()): spec for spec in specs}
    for spec in specs:
        source_key = str(spec.source_dir.resolve())
        output_dir = spec.source_dir / "op_fail" / run_id
        output_dir.mkdir(parents=True, exist_ok=True)

        results = []
        failed_items = []
        for item in final_results.values():
            if item.get("source_dir") != source_key:
                continue
            cleaned = dict(item)
            cleaned.pop("title_key", None)
            cleaned.pop("source_dir", None)
            cleaned["relative_path"] = os.path.relpath(cleaned["video_path"], source_key)
            results.append(cleaned)
        for item in final_failures.values():
            if item.get("source_dir") != source_key:
                continue
            failed_items.append(
                {
                    "video_path": item["video_path"],
                    "reason": item["reason"],
                }
            )

        results.sort(key=lambda item: item["video_path"])
        failed_items.sort(key=lambda item: item["video_path"])
        total_videos = len(results) + len(failed_items)
        stats = compute_stats(results, failed_items)

        review_result_json = output_dir / "review_result.json"
        review_result_csv = output_dir / "review_result.csv"
        failed_json = output_dir / "failed_files.json"
        task_meta_json = output_dir / "task_meta.json"
        retry_marker_json = output_dir / "_network_retry_once_meta.json"
        balanced_meta_json = output_dir / "_balanced_run_meta.json"

        summary = {
            "task_id": f"balanced-{run_id}-{spec.title_key}",
            "status": "completed",
            "source_dir": source_key,
            "result_dir": str(output_dir),
            "score_threshold": score_threshold,
            "total_videos": total_videos,
            "processed_videos": total_videos,
            "success_videos": len(results),
            "failed_videos": len(failed_items),
            "matched_videos": stats["matched_videos"],
            "unmatched_videos": stats["unmatched_videos"],
            "manual_review_videos": stats["manual_review_videos"],
            "average_score": stats["average_score"],
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "results": results,
        }
        task_meta = {
            "task_id": f"balanced-{run_id}-{spec.title_key}",
            "status": "completed",
            "source_dir": source_key,
            "result_dir": str(output_dir),
            "score_threshold": score_threshold,
            "recursive": True,
            "max_files": 0,
            "delay_every_n_videos": 0,
            "delay_minutes": 0,
            "total_videos": total_videos,
            "processed_videos": total_videos,
            "success_videos": len(results),
            "failed_videos": len(failed_items),
            "resumed_from_checkpoint": False,
            "skipped_existing_videos": 0,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }

        main_retryable_count = sum(
            1
            for item in main_failures.values()
            if item.get("source_dir") == source_key and is_retryable_network_failure(item.get("reason", ""))
        )
        main_non_network_count = sum(
            1
            for item in main_failures.values()
            if item.get("source_dir") == source_key and not is_retryable_network_failure(item.get("reason", ""))
        )
        retry_marker = {
            "attempted": retry_attempted,
            "status": "completed" if retry_attempted else "skipped",
            "retryable_failed_count": main_retryable_count,
            "remaining_non_network_failed_count": main_non_network_count,
            "remaining_failed_count_after_retry": len(failed_items),
            "remaining_retryable_failed_count_after_retry": sum(
                1 for item in failed_items if is_retryable_network_failure(item.get("reason", ""))
            ),
            "retry_succeeded_count": sum(
                1 for item in retry_result_map.values() if item.get("source_dir") == source_key
            ),
            "retry_failed_count": sum(
                1 for item in retry_failure_map.values() if item.get("source_dir") == source_key
            ),
        }
        balanced_meta = {
            "run_id": run_id,
            "title_root": str(spec.title_root),
            "source_dir": source_key,
            "result_dir": str(output_dir),
            "main_retryable_failed_count": main_retryable_count,
            "main_non_network_failed_count": main_non_network_count,
            "final_success_videos": len(results),
            "final_failed_videos": len(failed_items),
        }

        json_dump(review_result_json, summary)
        json_dump(failed_json, failed_items)
        json_dump(task_meta_json, task_meta)
        json_dump(retry_marker_json, retry_marker)
        json_dump(balanced_meta_json, balanced_meta)
        write_review_csv(review_result_csv, results)

        summary_rows.append(
            {
                "title_name": spec.title_root.name,
                "title": spec.title_root.name,
                "source_dir": source_key,
                "result_dir": str(output_dir),
                "total_videos": total_videos,
                "success_videos": len(results),
                "failed_videos": len(failed_items),
            }
        )
    return summary_rows


def build_retry_items(main_failures: dict[str, dict], specs: list[TitleSpec]) -> list[VideoItem]:
    spec_by_source = {str(spec.source_dir.resolve()): spec for spec in specs}
    retry_items = []
    for item in main_failures.values():
        if not is_retryable_network_failure(item.get("reason", "")):
            continue
        source_key = str(Path(item["source_dir"]).resolve())
        spec = spec_by_source[source_key]
        original_path = Path(item["video_path"]).resolve()
        relative_path = original_path.relative_to(spec.source_dir)
        size_bytes = 0
        try:
            size_bytes = original_path.stat().st_size
        except Exception:
            pass
        retry_items.append(
            VideoItem(
                title_key=spec.title_key,
                title_root=spec.title_root,
                source_dir=spec.source_dir,
                original_path=original_path,
                relative_path=relative_path,
                size_bytes=size_bytes,
            )
        )
    return retry_items


def run_phase(run_root: Path, phase_name: str, items: list[VideoItem], worker_count: int, score_threshold: int):
    phase_root = run_root / phase_name
    phase_root.mkdir(parents=True, exist_ok=True)
    buckets = greedy_partition(items, worker_count)
    workers = prepare_worker_sources(phase_root, buckets)
    active_workers = run_worker_processes(workers, score_threshold)
    result_map, failure_map = collect_worker_outputs(active_workers)
    phase_meta = {
        "phase": phase_name,
        "worker_count": worker_count,
        "input_videos": len(items),
        "completed_videos": len(result_map),
        "failed_videos": len(failure_map),
        "workers": [
            {
                "worker_index": worker["worker_index"],
                "item_count": worker["item_count"],
                "exit_code": worker.get("exit_code"),
                "result_dir": str(worker.get("result_dir", "")),
                "log_path": str(worker["worker_log"]),
            }
            for worker in active_workers
        ],
    }
    json_dump(phase_root / "phase_meta.json", phase_meta)
    return active_workers, result_map, failure_map


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    specs = normalize_title_roots(args.title_root)
    all_items = collect_video_items(specs)
    if not all_items:
        raise SystemExit("未找到可处理视频")

    run_id = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    run_root = Path(args.run_root).resolve() / run_id
    run_root.mkdir(parents=True, exist_ok=True)

    initial_meta = {
        "run_id": run_id,
        "score_threshold": args.score_threshold,
        "worker_count": args.worker_count,
        "title_roots": [str(spec.title_root) for spec in specs],
        "source_dirs": [str(spec.source_dir) for spec in specs],
        "total_input_videos": len(all_items),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    json_dump(run_root / "run_meta.json", initial_meta)

    print(f"[RUN] {run_id}")
    for spec in specs:
        count = sum(1 for item in all_items if item.title_key == spec.title_key)
        print(f"[SOURCE] {spec.title_root.name} -> {spec.source_dir} ({count})")
    print(f"[TOTAL] {len(all_items)} videos")

    _, main_results, main_failures = run_phase(
        run_root=run_root,
        phase_name="main",
        items=all_items,
        worker_count=args.worker_count,
        score_threshold=args.score_threshold,
    )

    final_results = dict(main_results)
    final_failures = dict(main_failures)
    retry_results = {}
    retry_failures = {}
    retry_attempted = False

    if args.retry_network_once:
        retry_items = build_retry_items(main_failures, specs)
        if retry_items:
            retry_attempted = True
            print(f"[RETRY] {len(retry_items)} network failures")
            _, retry_results, retry_failures = run_phase(
                run_root=run_root,
                phase_name="retry_once",
                items=retry_items,
                worker_count=args.worker_count,
                score_threshold=args.score_threshold,
            )
            for video_path, item in retry_results.items():
                final_results[video_path] = item
                final_failures.pop(video_path, None)
            for video_path, item in retry_failures.items():
                final_failures[video_path] = item

    summary_rows = write_final_outputs(
        specs=specs,
        run_id=run_id,
        score_threshold=args.score_threshold,
        final_results=final_results,
        final_failures=final_failures,
        main_failures=main_failures,
        retry_attempted=retry_attempted,
        retry_result_map=retry_results,
        retry_failure_map=retry_failures,
    )

    final_meta = {
        "run_id": run_id,
        "status": "completed",
        "title_count": len(specs),
        "total_input_videos": len(all_items),
        "final_success_videos": len(final_results),
        "final_failed_videos": len(final_failures),
        "retry_attempted": retry_attempted,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "titles": summary_rows,
    }
    json_dump(run_root / "final_summary.json", final_meta)

    for row in summary_rows:
        print(
            f"[DONE] {row['title_name']} "
            f"total={row['total_videos']} success={row['success_videos']} failed={row['failed_videos']}"
        )
        print(f"[OUTPUT] {row['result_dir']}")

    if args.print_json:
        print(json.dumps(final_meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
