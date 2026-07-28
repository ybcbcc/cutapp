import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from features.video_clustering.services.clustering_service import (  # noqa: E402
    BAD_SAMPLE_DATA_DIR,
    VideoClusteringService,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="视频聚类整理命令行脚本",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog=(
            "示例:\n"
            "  python video_clustering_cli.py --source-dir E:\\Videos\\input --output-dir E:\\Videos\\clustered\n"
            "  python video_clustering_cli.py --source-dir E:\\Videos\\input --output-dir E:\\Videos\\clustered --cluster-count 12 --output-mode move\n"
            "  python video_clustering_cli.py --source-dir E:\\Videos\\input --output-dir E:\\Videos\\clustered --missing-feature discard\n"
        ),
    )
    parser.add_argument("--source-dir", required=True, help="待聚类视频根目录")
    parser.add_argument("--output-dir", required=True, help="聚类结果输出根目录")
    parser.add_argument("--cluster-count", type=int, default=10, help="聚类数量，默认 10")
    parser.add_argument(
        "--output-mode",
        choices=("copy", "move"),
        default="copy",
        help="输出方式：copy 或 move，默认 copy",
    )
    parser.add_argument(
        "--missing-feature",
        choices=("prompt", "keep", "discard"),
        default="prompt",
        help="缺少 517 维特征的视频如何处理：prompt/keep/discard，默认 prompt",
    )
    parser.add_argument(
        "--print-json",
        action="store_true",
        help="任务结束后额外打印完整结果 JSON",
    )
    parser.add_argument(
        "--auto-discard-missing-feature-max-ratio",
        type=float,
        default=None,
        help="若缺少 517 维特征的视频占总视频比例不高于该值，则自动移入废弃目录，例如 0.05",
    )
    parser.add_argument(
        "--auto-discard-missing-feature-max-count-when-over-ratio",
        type=int,
        default=None,
        help="若缺特征占比超过比例阈值，但缺特征视频总数不高于该值，也自动移入废弃目录，例如 100",
    )
    return parser


def validate_args(args: argparse.Namespace) -> tuple[Path, Path]:
    source_dir = Path(args.source_dir).resolve()
    output_dir = Path(args.output_dir).resolve()

    if not source_dir.exists() or not source_dir.is_dir():
        raise ValueError("视频源目录不存在")
    if args.cluster_count < 1:
        raise ValueError("聚类数量必须大于等于 1")

    output_parent = output_dir.parent if output_dir.parent != output_dir else output_dir
    if output_parent and not output_parent.exists():
        raise ValueError("聚类结果输出目录的父目录不存在")

    return source_dir, output_dir


def print_task_snapshot(task: dict):
    print("")
    print(f"任务 ID: {task.get('task_id')}")
    print(f"状态: {task.get('status')}")
    print(f"阶段: {task.get('phase')}")
    print(f"消息: {task.get('message')}")
    print(f"总视频数: {task.get('total_videos')}")
    print(f"匹配到特征数: {task.get('matched_videos')}")
    print(f"失败数: {task.get('failed_videos')}")
    print(f"缺特征视频数: {task.get('missing_feature_videos')}")
    print(f"成功输出数: {task.get('copied_videos')}")
    if task.get("output_dir"):
        print(f"任务输出目录: {task.get('output_dir')}")
    if task.get("summary_json"):
        print(f"summary_json: {task.get('summary_json')}")
    if task.get("summary_csv"):
        print(f"summary_csv: {task.get('summary_csv')}")
    if task.get("failed_json"):
        print(f"failed_json: {task.get('failed_json')}")
    print("")


def print_logs(task: dict, tail: int = 20):
    logs = task.get("logs") or []
    if not logs:
        return
    print("最近日志:")
    for line in logs[-tail:]:
        print(line)
    print("")


def resolve_missing_feature_decision(policy: str) -> bool:
    if policy == "keep":
        return True
    if policy == "discard":
        return False

    while True:
        answer = input("发现缺少 517 维特征的视频，输入 keep 保留，或输入 discard 移入废弃目录: ").strip().lower()
        if answer in {"keep", "k"}:
            return True
        if answer in {"discard", "d"}:
            return False
        print("无效输入，请输入 keep 或 discard。")


def resolve_missing_feature_decision_with_threshold(
    task: dict,
    policy: str,
    max_ratio: float | None,
    max_count_when_over_ratio: int | None,
) -> bool:
    if max_ratio is None and max_count_when_over_ratio is None:
        return resolve_missing_feature_decision(policy)

    total_videos = int(task.get("total_videos") or 0)
    missing_feature_videos = int(task.get("missing_feature_videos") or 0)
    missing_ratio = (missing_feature_videos / total_videos) if total_videos > 0 else 0.0

    print(
        "缺特征视频占比: "
        f"{missing_feature_videos}/{total_videos} = {missing_ratio:.2%}，"
        + (
            f"比例自动丢弃阈值: {max_ratio:.2%}"
            if max_ratio is not None
            else "比例自动丢弃阈值: 未设置"
        )
        + (
            f"，超比例时数量自动丢弃阈值: {max_count_when_over_ratio}"
            if max_count_when_over_ratio is not None
            else ""
        )
    )
    if max_ratio is not None and missing_ratio <= max_ratio:
        print("缺特征视频占比未超过阈值，将自动移入废弃目录。")
        return False

    if (
        max_ratio is not None
        and max_count_when_over_ratio is not None
        and missing_ratio > max_ratio
        and missing_feature_videos <= max_count_when_over_ratio
    ):
        print("缺特征视频占比虽然超过阈值，但缺特征总数未超过数量阈值，将自动移入废弃目录。")
        return False

    print("缺特征视频占比超过阈值，将按既定策略处理。")
    return resolve_missing_feature_decision(policy)


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        source_dir, output_dir = validate_args(args)
        if args.auto_discard_missing_feature_max_ratio is not None:
            if not 0 <= args.auto_discard_missing_feature_max_ratio <= 1:
                raise ValueError("自动丢弃缺特征视频比例阈值必须在 0 到 1 之间")
        if args.auto_discard_missing_feature_max_count_when_over_ratio is not None:
            if args.auto_discard_missing_feature_max_count_when_over_ratio < 0:
                raise ValueError("超比例时自动丢弃缺特征视频数量阈值必须大于等于 0")
    except Exception as exc:
        print(f"参数校验失败: {exc}", file=sys.stderr)
        return 2

    service = VideoClusteringService(data_dir=BAD_SAMPLE_DATA_DIR)
    task_id = service.create_task(
        {
            "source_dir": str(source_dir),
            "output_dir": str(output_dir),
            "cluster_count": args.cluster_count,
            "output_mode": args.output_mode,
        }
    )

    print(f"已启动视频聚类整理任务: {task_id}")
    print(
        f"参数: source_dir={source_dir} output_dir={output_dir} "
        f"cluster_count={args.cluster_count} output_mode={args.output_mode}"
    )

    try:
        service.run_task(task_id)
        task = service.get_task(task_id) or {}

        if task.get("status") == "awaiting_missing_feature_decision":
            keep_missing_feature_videos = resolve_missing_feature_decision_with_threshold(
                task,
                args.missing_feature,
                args.auto_discard_missing_feature_max_ratio,
                args.auto_discard_missing_feature_max_count_when_over_ratio,
            )
            print(
                "正在处理缺特征视频决策: "
                + ("保留缺特征视频" if keep_missing_feature_videos else "移入废弃目录")
            )
            service.apply_missing_feature_decision(task_id, keep_missing_feature_videos)
            task = service.get_task(task_id) or {}

        print_task_snapshot(task)
        print_logs(task)

        if args.print_json:
            print(json.dumps(task, ensure_ascii=False, indent=2))

        if task.get("status") == "completed":
            return 0
        if task.get("status") == "failed":
            return 1

        print(f"任务结束于未预期状态: {task.get('status')}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断执行", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"执行失败: {exc}", file=sys.stderr)
        task = service.get_task(task_id)
        if task:
            print_logs(task)
            if args.print_json:
                print(json.dumps(task, ensure_ascii=False, indent=2))
        return 1


__all__ = [
    "BAD_SAMPLE_DATA_DIR",
    "PROJECT_ROOT",
    "SRC_DIR",
    "VideoClusteringService",
    "build_parser",
    "main",
    "print_logs",
    "print_task_snapshot",
    "resolve_missing_feature_decision",
    "resolve_missing_feature_decision_with_threshold",
    "validate_args",
]

if __name__ == "__main__":
    raise SystemExit(main())
