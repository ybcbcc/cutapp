import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from balanced_ai_video_review_runner import (
    CLI_PATH,
    PROJECT_ROOT,
    TitleSpec,
    VideoItem,
    build_retry_items,
    collect_worker_outputs,
    find_single_result_dir,
    greedy_partition,
    json_dump,
    json_load,
    link_or_copy,
    run_phase,
    write_final_outputs,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rebalance an existing worker and finalize the whole run")
    parser.add_argument("--run-root", required=True, help="原并行运行目录，例如 .runtime\\2026-06-12_09-41-21")
    parser.add_argument("--rebalance-worker", default="w01", help="需要重分配的原 worker，默认 w01")
    parser.add_argument("--worker-count", type=int, default=4, help="用于重分配的并发 worker 数")
    parser.add_argument("--score-threshold", type=int, default=80, help="评分阈值")
    parser.add_argument("--poll-seconds", type=int, default=5, help="等待剩余主任务完成时的轮询秒数")
    return parser


def atomic_json_dump(file_path: Path, payload):
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_name(file_path.name + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, file_path)


def build_specs(run_meta: dict) -> list[TitleSpec]:
    specs: list[TitleSpec] = []
    for index, (title_root, source_dir) in enumerate(zip(run_meta.get("title_roots", []), run_meta.get("source_dirs", [])), start=1):
        specs.append(
            TitleSpec(
                title_key=f"t{index:02d}",
                title_root=Path(title_root).resolve(),
                source_dir=Path(source_dir).resolve(),
            )
        )
    return specs


def list_existing_workers(main_root: Path) -> list[dict]:
    workers: list[dict] = []
    for worker_root in sorted(main_root.glob("w??")):
        output_root = worker_root / "out"
        result_dir = find_single_result_dir(output_root)
        workers.append(
            {
                "worker_index": int(worker_root.name[1:]),
                "worker_root": worker_root,
                "worker_source": worker_root / "src",
                "worker_output_root": output_root,
                "worker_log": worker_root / "worker.log",
                "manifest_path": worker_root / "manifest.json",
                "result_dir": result_dir,
            }
        )
    return workers


def read_task_meta(worker: dict) -> dict:
    return json_load(worker["result_dir"] / "task_meta.json", {})


def wait_for_other_workers(workers: list[dict], rebalance_worker_name: str, poll_seconds: int):
    remaining = [worker for worker in workers if worker["worker_root"].name != rebalance_worker_name]
    while True:
        running = []
        for worker in remaining:
            task_meta = read_task_meta(worker)
            status = task_meta.get("status")
            processed = task_meta.get("processed_videos")
            total = task_meta.get("total_videos")
            print(f"[WAIT] {worker['worker_root'].name} status={status} progress={processed}/{total}")
            if status == "running":
                running.append(worker["worker_root"].name)
        if not running:
            return
        time.sleep(max(poll_seconds, 1))


def load_processed_linked_paths(result_dir: Path) -> set[str]:
    processed = set()
    review_data = json_load(result_dir / "review_result.json", {})
    failed_items = json_load(result_dir / "failed_files.json", [])
    for item in review_data.get("results", []):
        video_path = item.get("video_path")
        if video_path:
            processed.add(str(Path(video_path).resolve()))
    for item in failed_items:
        video_path = item.get("video_path")
        if video_path:
            processed.add(str(Path(video_path).resolve()))
    return processed


def build_remaining_items(worker: dict) -> list[VideoItem]:
    manifest = json_load(worker["manifest_path"], {})
    processed_linked = load_processed_linked_paths(worker["result_dir"])
    remaining: list[VideoItem] = []
    for item in manifest.get("items", []):
        linked_path = str(Path(item["linked_path"]).resolve())
        if linked_path in processed_linked:
            continue
        remaining.append(
            VideoItem(
                title_key=item["title_key"],
                title_root=Path(item["title_root"]).resolve(),
                source_dir=Path(item["source_dir"]).resolve(),
                original_path=Path(item["original_path"]).resolve(),
                relative_path=Path(item["relative_path"]),
                size_bytes=int(item.get("size_bytes") or 0),
            )
        )
    return remaining


def prepare_rebalance_workers(rebalance_root: Path, buckets: list[list[VideoItem]]) -> list[dict]:
    workers: list[dict] = []
    for worker_index, bucket in enumerate(buckets, start=1):
        worker_root = rebalance_root / f"w{worker_index:02d}"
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

        json_dump(
            worker_manifest_path,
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
                "worker_output_root": worker_output,
                "worker_log": worker_log,
                "manifest_path": worker_manifest_path,
                "item_count": len(manifest_items),
            }
        )
    return workers


def run_rebalance_workers(workers: list[dict], score_threshold: int) -> list[dict]:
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
        processes.append((worker, process, log_file))

    for worker, process, log_file in processes:
        exit_code = process.wait()
        log_file.close()
        worker["exit_code"] = exit_code
        worker["result_dir"] = find_single_result_dir(worker["worker_output_root"])
        print(f"[REBALANCE] {worker['worker_root'].name} exit={exit_code} result_dir={worker['result_dir']}")
    return active_workers


def combine_maps(base_results: dict[str, dict], base_failures: dict[str, dict], overlay_results: dict[str, dict], overlay_failures: dict[str, dict]):
    results = dict(base_results)
    failures = dict(base_failures)
    for video_path, item in overlay_results.items():
        results[video_path] = item
        failures.pop(video_path, None)
    for video_path, item in overlay_failures.items():
        if video_path not in results:
            failures[video_path] = item
    return results, failures


def update_rebalance_meta(result_dir: Path, total_videos: int, results: dict[str, dict], failures: dict[str, dict], remaining_count: int):
    task_meta_path = result_dir / "task_meta.json"
    review_result_path = result_dir / "review_result.json"
    failed_path = result_dir / "failed_files.json"

    review_data = json_load(review_result_path, {})
    review_data["results"] = sorted(results.values(), key=lambda item: item["video_path"])
    review_data["generated_at"] = datetime.now().isoformat(timespec="seconds")
    atomic_json_dump(review_result_path, review_data)
    atomic_json_dump(
        failed_path,
        sorted(
            [{"video_path": item["video_path"], "reason": item["reason"]} for item in failures.values()],
            key=lambda item: item["video_path"],
        ),
    )

    task_meta = json_load(task_meta_path, {})
    task_meta["status"] = "running"
    task_meta["processed_videos"] = len(results) + len(failures)
    task_meta["success_videos"] = len(results)
    task_meta["failed_videos"] = len(failures)
    task_meta["total_videos"] = total_videos
    task_meta["resumed_from_checkpoint"] = True
    task_meta["skipped_existing_videos"] = total_videos - remaining_count
    task_meta["updated_at"] = datetime.now().isoformat(timespec="seconds")
    atomic_json_dump(task_meta_path, task_meta)


def main() -> int:
    args = build_parser().parse_args()
    run_root = Path(args.run_root).resolve()
    main_root = run_root / "main"
    rebalance_worker_name = args.rebalance_worker.lower()

    run_meta = json_load(run_root / "run_meta.json", {})
    specs = build_specs(run_meta)
    if not specs:
        raise SystemExit("run_meta.json 中没有可用的 source_dirs/title_roots")

    existing_workers = list_existing_workers(main_root)
    existing_by_name = {worker["worker_root"].name.lower(): worker for worker in existing_workers}
    if rebalance_worker_name not in existing_by_name:
        raise SystemExit(f"未找到 worker: {rebalance_worker_name}")

    wait_for_other_workers(existing_workers, rebalance_worker_name, args.poll_seconds)

    rebalance_target = existing_by_name[rebalance_worker_name]
    remaining_items = build_remaining_items(rebalance_target)
    print(f"[REMAINING] {rebalance_worker_name} -> {len(remaining_items)} videos")

    original_results, original_failures = collect_worker_outputs(existing_workers)
    if remaining_items:
        rebalance_root = run_root / f"rebalance_{rebalance_worker_name}"
        buckets = greedy_partition(remaining_items, args.worker_count)
        rebalance_workers = prepare_rebalance_workers(rebalance_root, buckets)
        active_rebalance_workers = run_rebalance_workers(rebalance_workers, args.score_threshold)
        rebalance_results, rebalance_failures = collect_worker_outputs(active_rebalance_workers)
        main_results, main_failures = combine_maps(original_results, original_failures, rebalance_results, rebalance_failures)
        update_rebalance_meta(
            rebalance_target["result_dir"],
            total_videos=int(read_task_meta(rebalance_target).get("total_videos") or len(main_results) + len(main_failures)),
            results={k: v for k, v in main_results.items() if v.get("source_dir")},
            failures=main_failures,
            remaining_count=len(remaining_items),
        )
    else:
        rebalance_results = {}
        rebalance_failures = {}
        main_results = original_results
        main_failures = original_failures

    retry_results = {}
    retry_failures = {}
    final_results = dict(main_results)
    final_failures = dict(main_failures)
    retry_attempted = False
    retry_items = build_retry_items(main_failures, specs)
    if retry_items:
        retry_attempted = True
        print(f"[RETRY] {len(retry_items)} network failures")
        _, retry_results, retry_failures = run_phase(
            run_root=run_root,
            phase_name="retry_once_rebalanced",
            items=retry_items,
            worker_count=args.worker_count,
            score_threshold=args.score_threshold,
        )
        final_results, final_failures = combine_maps(final_results, final_failures, retry_results, retry_failures)

    summary_rows = write_final_outputs(
        specs=specs,
        run_id=str(run_meta["run_id"]),
        score_threshold=args.score_threshold,
        final_results=final_results,
        final_failures=final_failures,
        main_failures=main_failures,
        retry_attempted=retry_attempted,
        retry_result_map=retry_results,
        retry_failure_map=retry_failures,
    )
    final_meta = {
        "run_id": run_meta["run_id"],
        "status": "completed",
        "title_count": len(specs),
        "total_input_videos": int(run_meta.get("total_input_videos") or 0),
        "final_success_videos": len(final_results),
        "final_failed_videos": len(final_failures),
        "retry_attempted": retry_attempted,
        "rebalance_worker": rebalance_worker_name,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "titles": summary_rows,
    }
    json_dump(run_root / "final_summary.json", final_meta)
    json_dump(run_root / "final_summary_rebalanced.json", final_meta)
    print(json.dumps(final_meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
