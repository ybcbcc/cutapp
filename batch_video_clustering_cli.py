import argparse
import math
import subprocess
import sys
from pathlib import Path


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".webm", ".m4v"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="批量执行视频聚类整理 CLI")
    parser.add_argument("--source-root", required=True, help="包含多个待处理子目录的根目录")
    parser.add_argument("--output-root", required=True, help="聚类输出根目录")
    parser.add_argument(
        "--exclude-dir",
        action="append",
        default=[],
        help="需要排除的一级子目录名称，可重复传入",
    )
    parser.add_argument(
        "--videos-per-100-clusters",
        type=int,
        default=6000,
        help="每多少个视频折算为 100 个聚类，默认 6000",
    )
    parser.add_argument(
        "--output-mode",
        choices=("copy", "move"),
        default="move",
        help="输出方式，默认 move",
    )
    parser.add_argument(
        "--missing-feature-policy",
        choices=("prompt", "keep", "discard"),
        default="keep",
        help="缺特征视频在超过自动丢弃阈值后的处理策略，默认 keep",
    )
    parser.add_argument(
        "--auto-discard-missing-feature-max-ratio",
        type=float,
        default=0.05,
        help="缺特征视频占总视频比例不高于该值时自动移入废弃目录，默认 0.05",
    )
    parser.add_argument(
        "--auto-discard-missing-feature-max-count-when-over-ratio",
        type=int,
        default=100,
        help="缺特征占比超过比例阈值时，若缺特征总数不高于该值也自动移入废弃目录，默认 100",
    )
    return parser


def count_videos(directory: Path) -> int:
    return sum(1 for file_path in directory.rglob("*") if file_path.is_file() and file_path.suffix.lower() in VIDEO_EXTENSIONS)


def calc_cluster_count(video_count: int, videos_per_100_clusters: int) -> int:
    return max(1, math.ceil(video_count * 100 / videos_per_100_clusters))


def iter_target_dirs(source_root: Path, excluded_names: set[str]):
    for path in sorted(source_root.iterdir(), key=lambda item: item.name):
        if not path.is_dir():
            continue
        if path.name in excluded_names:
            continue
        yield path


def main() -> int:
    args = build_parser().parse_args()

    source_root = Path(args.source_root).resolve()
    output_root = Path(args.output_root).resolve()
    if not source_root.exists() or not source_root.is_dir():
        raise SystemExit(f"源目录不存在: {source_root}")
    if not output_root.exists() or not output_root.is_dir():
        raise SystemExit(f"输出根目录不存在: {output_root}")
    if args.videos_per_100_clusters <= 0:
        raise SystemExit("--videos-per-100-clusters 必须大于 0")

    cli_path = Path(__file__).resolve().parent / "video_clustering_cli.py"
    excluded_names = set(args.exclude_dir)

    targets = []
    for directory in iter_target_dirs(source_root, excluded_names):
        video_count = count_videos(directory)
        if video_count <= 0:
            print(f"[SKIP] {directory.name}: 未发现视频文件")
            continue
        cluster_count = calc_cluster_count(video_count, args.videos_per_100_clusters)
        targets.append((directory, video_count, cluster_count))

    if not targets:
        print("没有可执行的目标目录")
        return 0

    print("批处理计划:")
    for directory, video_count, cluster_count in targets:
        print(f"- {directory.name}: videos={video_count}, cluster_count={cluster_count}")
    print("")

    for index, (directory, video_count, cluster_count) in enumerate(targets, start=1):
        target_output_root = output_root / directory.name
        cmd = [
            sys.executable,
            str(cli_path),
            "--source-dir",
            str(directory),
            "--output-dir",
            str(target_output_root),
            "--cluster-count",
            str(cluster_count),
            "--output-mode",
            args.output_mode,
            "--missing-feature",
            args.missing_feature_policy,
            "--auto-discard-missing-feature-max-ratio",
            str(args.auto_discard_missing_feature_max_ratio),
            "--auto-discard-missing-feature-max-count-when-over-ratio",
            str(args.auto_discard_missing_feature_max_count_when_over_ratio),
        ]

        print(f"[{index}/{len(targets)}] 开始: {directory.name}")
        print("命令:", subprocess.list2cmdline(cmd))
        print("")
        completed = subprocess.run(cmd)
        if completed.returncode != 0:
            print(f"[FAILED] {directory.name}: 退出码 {completed.returncode}")
            return completed.returncode
        print(f"[DONE] {directory.name}: videos={video_count}, cluster_count={cluster_count}")
        print("")

    print("全部批处理任务完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
