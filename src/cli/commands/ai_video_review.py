import argparse
import json
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

load_dotenv(PROJECT_ROOT / ".env")

from features.ai_video_review.services.review_service import AIVideoReviewService  # noqa: E402


RETRY_MARKER_NAME = "_network_retry_once_meta.json"
NETWORK_RETRY_KEYWORDS = (
    "urlopen error",
    "UNEXPECTED_EOF_WHILE_READING",
    "connection reset",
    "connection aborted",
    "connection refused",
    "timed out",
    "timeout",
    "temporary failure",
    "name resolution",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AI 视频唯美评价命令行脚本",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "示例:\n"
            "  python ai_video_review_cli.py --source-dir E:\\Videos\\input\n"
            "  python ai_video_review_cli.py --source-dir E:\\Videos\\input --output-dir E:\\Videos\\input\\op_fail --score-threshold 90\n"
            "  python ai_video_review_cli.py --source-dir E:\\Videos\\input --resume-output-dir E:\\Videos\\input\\op_fail\\2026-06-08_12-00-00\n"
        ),
    )
    parser.add_argument("--source-dir", required=True, help="待评价视频根目录")
    parser.add_argument("--output-dir", default="", help="结果输出根目录；为空时使用系统默认目录")
    parser.add_argument("--resume-output-dir", default="", help="断点续跑目录；填写后继续写入该批次目录")
    parser.add_argument(
        "--recursive",
        dest="recursive",
        action="store_true",
        default=True,
        help="递归扫描子目录，默认开启",
    )
    parser.add_argument(
        "--no-recursive",
        dest="recursive",
        action="store_false",
        help="仅扫描当前目录，不递归子目录",
    )
    parser.add_argument("--score-threshold", type=int, default=80, help="符合阈值，默认 80")
    parser.add_argument("--max-files", type=int, default=0, help="单次最大处理数量，0 表示不限制")
    parser.add_argument("--delay-every-n-videos", type=int, default=0, help="每处理多少个视频后延迟一次，0 表示不启用")
    parser.add_argument("--delay-minutes", type=int, default=0, help="每次延迟分钟数，0 表示不启用")
    parser.add_argument(
        "--retry-network-failures-once",
        action="store_true",
        help="主任务完成后，仅对网络类失败项补跑一遍，不做实时重试",
    )
    parser.add_argument("--print-json", action="store_true", help="任务结束后额外打印完整结果 JSON")
    return parser


def validate_args(args: argparse.Namespace) -> tuple[Path, Path | None, Path | None]:
    source_dir = Path(args.source_dir).resolve()
    output_dir = Path(args.output_dir).resolve() if args.output_dir else None
    resume_output_dir = Path(args.resume_output_dir).resolve() if args.resume_output_dir else None

    if not source_dir.exists() or not source_dir.is_dir():
        raise ValueError("视频源目录不存在")
    if output_dir is not None:
        output_parent = output_dir.parent if output_dir.parent != output_dir else output_dir
        if output_parent and not output_parent.exists():
            raise ValueError("结果输出目录的父目录不存在")
    if resume_output_dir is not None and not resume_output_dir.exists():
        raise ValueError("断点续跑目录不存在")
    if not 0 <= args.score_threshold <= 100:
        raise ValueError("符合阈值必须在 0 到 100 之间")
    if args.max_files < 0:
        raise ValueError("单次最大处理数量必须大于等于 0")
    if args.delay_every_n_videos < 0:
        raise ValueError("每处理多少个视频后延迟一次必须大于等于 0")
    if args.delay_minutes < 0:
        raise ValueError("每次延迟分钟数必须大于等于 0")
    if (args.delay_every_n_videos == 0) != (args.delay_minutes == 0):
        raise ValueError("启用延迟配置时，必须同时提供每处理 N 个视频数和延迟分钟数")

    return source_dir, output_dir, resume_output_dir


def print_task_snapshot(task: dict):
    print("")
    print(f"任务 ID: {task.get('task_id')}")
    print(f"状态: {task.get('status')}")
    print(f"阶段: {task.get('phase')}")
    print(f"消息: {task.get('message')}")
    print(f"总视频数: {task.get('total_videos')}")
    print(f"已处理数: {task.get('processed_videos')}")
    print(f"成功评价数: {task.get('completed_videos')}")
    print(f"符合数: {task.get('matched_videos')}")
    print(f"不符合数: {task.get('unmatched_videos')}")
    print(f"待复核数: {task.get('manual_review_videos')}")
    print(f"失败数: {task.get('failed_videos')}")
    print(f"平均分: {task.get('average_score')}")
    if task.get("output_dir"):
        print(f"任务输出目录: {task.get('output_dir')}")
    if task.get("review_result_json"):
        print(f"review_result_json: {task.get('review_result_json')}")
    if task.get("review_result_csv"):
        print(f"review_result_csv: {task.get('review_result_csv')}")
    if task.get("failed_json"):
        print(f"failed_json: {task.get('failed_json')}")
    if task.get("task_meta_json"):
        print(f"task_meta_json: {task.get('task_meta_json')}")
    print("")


def print_logs(task: dict, tail: int = 20):
    logs = task.get("logs") or []
    if not logs:
        return
    print("最近日志:")
    for line in logs[-tail:]:
        print(line)
    print("")


def read_json_file(file_path: Path, default: Any):
    if not file_path.exists():
        return default
    try:
        return json.loads(file_path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json_file(file_path: Path, payload: Any):
    file_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def is_retryable_network_failure(reason: str) -> bool:
    reason_lower = str(reason or "").lower()
    return any(keyword.lower() in reason_lower for keyword in NETWORK_RETRY_KEYWORDS)


def get_result_dir(task: dict) -> Path | None:
    output_dir = task.get("output_dir") or task.get("result_dir")
    if not output_dir:
        return None
    return Path(str(output_dir)).resolve()


def create_task_payload(
    source_dir: Path,
    args: argparse.Namespace,
    output_dir: Path | None,
    resume_output_dir: Path | None,
) -> dict:
    return {
        "source_dir": str(source_dir),
        "recursive": args.recursive,
        "output_dir": str(output_dir) if output_dir else "",
        "resume_output_dir": str(resume_output_dir) if resume_output_dir else "",
        "score_threshold": args.score_threshold,
        "max_files": args.max_files,
        "delay_every_n_videos": args.delay_every_n_videos,
        "delay_minutes": args.delay_minutes,
    }


def run_review_pass(
    service: AIVideoReviewService,
    source_dir: Path,
    args: argparse.Namespace,
    output_dir: Path | None,
    resume_output_dir: Path | None,
    pass_name: str,
) -> tuple[int, dict]:
    task_id = service.create_task(create_task_payload(source_dir, args, output_dir, resume_output_dir))
    print(f"已启动 AI 视频唯美评价{pass_name}: {task_id}")
    print(
        f"参数: source_dir={source_dir} recursive={args.recursive} "
        f"output_dir={output_dir or '(default)'} resume_output_dir={resume_output_dir or '(none)'} "
        f"score_threshold={args.score_threshold} max_files={args.max_files} "
        f"delay_every_n_videos={args.delay_every_n_videos} delay_minutes={args.delay_minutes}"
    )

    service.run_task(task_id)
    task = service.get_task(task_id) or {}
    print_task_snapshot(task)
    print_logs(task)

    if args.print_json:
        print(json.dumps(task, ensure_ascii=False, indent=2))

    if task.get("status") == "completed":
        return 0, task
    if task.get("status") == "failed":
        return 1, task

    print(f"{pass_name}结束于未预期状态: {task.get('status')}", file=sys.stderr)
    return 1, task


def prepare_network_retry(output_dir: Path) -> dict:
    marker_path = output_dir / RETRY_MARKER_NAME
    existing_marker = read_json_file(marker_path, None)
    if isinstance(existing_marker, dict) and existing_marker.get("attempted"):
        return {"already_attempted": True, "marker_path": marker_path}

    failed_json = output_dir / "failed_files.json"
    failed_items = read_json_file(failed_json, [])
    if not isinstance(failed_items, list):
        failed_items = []

    retryable_items = []
    permanent_items = []
    for item in failed_items:
        if is_retryable_network_failure(str(item.get("reason") or "")):
            retryable_items.append(item)
        else:
            permanent_items.append(item)

    if not retryable_items:
        return {
            "already_attempted": False,
            "retry_count": 0,
            "marker_path": marker_path,
            "failed_json": failed_json,
        }

    marker_payload = {
        "attempted": True,
        "status": "prepared",
        "retryable_failed_count": len(retryable_items),
        "remaining_non_network_failed_count": len(permanent_items),
        "retryable_video_paths": [item.get("video_path") for item in retryable_items if item.get("video_path")],
    }
    write_json_file(marker_path, marker_payload)
    write_json_file(failed_json, permanent_items)

    return {
        "already_attempted": False,
        "retry_count": len(retryable_items),
        "marker_path": marker_path,
        "failed_json": failed_json,
        "retryable_items": retryable_items,
        "permanent_items": permanent_items,
    }


def finalize_network_retry(output_dir: Path, retry_task: dict, retry_info: dict):
    marker_path = Path(str(retry_info["marker_path"]))
    final_failed_items = read_json_file(output_dir / "failed_files.json", [])
    if not isinstance(final_failed_items, list):
        final_failed_items = []

    remaining_retryable_failures = [
        item for item in final_failed_items if is_retryable_network_failure(str(item.get("reason") or ""))
    ]
    marker_payload = read_json_file(marker_path, {})
    if not isinstance(marker_payload, dict):
        marker_payload = {}
    marker_payload.update(
        {
            "attempted": True,
            "status": "completed" if retry_task.get("status") == "completed" else "failed",
            "retry_task_id": retry_task.get("task_id"),
            "retry_task_status": retry_task.get("status"),
            "retry_task_output_dir": str(output_dir),
            "remaining_failed_count_after_retry": len(final_failed_items),
            "remaining_retryable_failed_count_after_retry": len(remaining_retryable_failures),
        }
    )
    write_json_file(marker_path, marker_payload)


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        source_dir, output_dir, resume_output_dir = validate_args(args)
    except Exception as exc:
        print(f"参数校验失败: {exc}", file=sys.stderr)
        return 2

    try:
        service = AIVideoReviewService()
        exit_code, task = run_review_pass(
            service=service,
            source_dir=source_dir,
            args=args,
            output_dir=output_dir,
            resume_output_dir=resume_output_dir,
            pass_name="主任务",
        )
        if exit_code != 0:
            return exit_code

        if not args.retry_network_failures_once:
            return 0

        result_dir = get_result_dir(task)
        if result_dir is None:
            print("未获取到任务输出目录，跳过网络失败补跑", file=sys.stderr)
            return 1

        retry_info = prepare_network_retry(result_dir)
        if retry_info.get("already_attempted"):
            print("检测到该结果目录已执行过网络失败补跑，按要求不再重复补跑。")
            return 0
        if int(retry_info.get("retry_count") or 0) <= 0:
            print("未发现可补跑的网络失败项，跳过补跑。")
            return 0

        print(f"检测到 {retry_info['retry_count']} 个网络失败项，开始基于原结果目录补跑一遍。")
        retry_exit_code, retry_task = run_review_pass(
            service=service,
            source_dir=source_dir,
            args=args,
            output_dir=output_dir,
            resume_output_dir=result_dir,
            pass_name="网络失败补跑",
        )
        finalize_network_retry(result_dir, retry_task, retry_info)
        return retry_exit_code
    except KeyboardInterrupt:
        print("\n已中断执行", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"执行失败: {exc}", file=sys.stderr)
        task = None
        if "service" in locals():
            latest_tasks = list((service.tasks or {}).values())
            if latest_tasks:
                task = latest_tasks[-1]
        if task:
            print_logs(task)
            if args.print_json:
                print(json.dumps(task, ensure_ascii=False, indent=2))
        return 1


__all__ = [
    "AIVideoReviewService",
    "NETWORK_RETRY_KEYWORDS",
    "PROJECT_ROOT",
    "RETRY_MARKER_NAME",
    "SRC_DIR",
    "build_parser",
    "create_task_payload",
    "finalize_network_retry",
    "get_result_dir",
    "is_retryable_network_failure",
    "main",
    "prepare_network_retry",
    "print_logs",
    "print_task_snapshot",
    "read_json_file",
    "run_review_pass",
    "validate_args",
    "write_json_file",
]

if __name__ == "__main__":
    raise SystemExit(main())
