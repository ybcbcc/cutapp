from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
RUNTIME_ROOT = PROJECT_ROOT / ".runtime" / "migrations"
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov"}
HASH_SUFFIX_PATTERN = re.compile(r"^(?P<base>.+)_[0-9A-Za-z]{6,64}(?:_\d+)?$")

ALIAS_MAP = {
    "吹响吧！上低音号": "低音号",
    "境界的彼方1": "境界的彼方",
    "境界的彼方2": "境界的彼方",
    "境界的彼方3": "境界的彼方",
    "[堀与宫村]": "堀与宫村",
    "中二病也要谈恋爱系列S01": "中二病也要谈恋爱系列S01-S02+剧场版合集 4K超清2160P收藏版 内封中文字幕",
    "人": "人景物",
    "景": "人景物",
    "物": "人景物",
}


@dataclass
class MigrationStats:
    moved_videos: int = 0
    copied_jsons: int = 0
    updated_central_jsons: int = 0
    missing_jsons: int = 0
    conflicts: int = 0


def atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    index = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def normalized_stem(stem: str) -> str:
    match = HASH_SUFFIX_PATTERN.match(stem)
    if match:
        return match.group("base")
    return stem


def category_from_video(path: Path) -> str | None:
    base_stem = normalized_stem(path.stem)
    prefix = base_stem.split("-", 1)[0].strip()
    prefix = ALIAS_MAP.get(prefix, prefix)
    if not prefix:
        return None
    if prefix.startswith("2月15日("):
        return None
    return prefix


def build_json_lookup(central_json_root: Path) -> dict[str, list[Path]]:
    lookup: dict[str, list[Path]] = defaultdict(list)
    if not central_json_root.exists():
        return lookup
    for path in central_json_root.glob("*.json"):
        lookup[path.stem].append(path)
        normalized = normalized_stem(path.stem)
        if normalized != path.stem:
            lookup[normalized].append(path)
    return lookup


def find_json_candidate(video_path: Path, lookup: dict[str, list[Path]]) -> Path | None:
    for key in (video_path.stem, normalized_stem(video_path.stem)):
        for candidate in lookup.get(key, []):
            if candidate.exists():
                return candidate
    return None


def sync_video_json(video_path: Path, lookup: dict[str, list[Path]]) -> bool:
    category_root = video_path.parent
    json_root = category_root / "json"
    json_root.mkdir(parents=True, exist_ok=True)
    candidate = find_json_candidate(video_path, lookup)
    if not candidate:
        return False

    data = read_json(candidate)
    if data is None:
        return False

    data["file_path"] = str(video_path.resolve())
    local_json_path = json_root / f"{video_path.stem}.json"
    atomic_write_json(local_json_path, data)
    atomic_write_json(candidate, data)
    return True


def migrate(
    source_root: Path,
    library_root: Path,
    central_json_root: Path,
    summary_path: Path,
) -> dict:
    lookup = build_json_lookup(central_json_root)
    existing_categories = {path.name for path in library_root.iterdir() if path.is_dir()}
    allowed_new_categories = {"人景物"}
    stats_by_category: dict[str, MigrationStats] = defaultdict(MigrationStats)
    skipped_prefixes: Counter[str] = Counter()
    moved_targets: dict[str, list[str]] = defaultdict(list)
    missing_json_samples: list[str] = []

    videos = sorted(
        [
            path
            for path in source_root.rglob("*")
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ],
        key=lambda item: item.name.lower(),
    )

    for video_path in videos:
        category = category_from_video(video_path)
        if not category:
            raw_prefix = normalized_stem(video_path.stem).split("-", 1)[0].strip()
            skipped_prefixes[raw_prefix or "<empty>"] += 1
            continue
        if category not in existing_categories and category not in allowed_new_categories:
            skipped_prefixes[category] += 1
            continue

        target_root = library_root / category
        target_root.mkdir(parents=True, exist_ok=True)
        json_root = target_root / "json"
        json_root.mkdir(parents=True, exist_ok=True)

        target_video_path = unique_path(target_root / video_path.name)
        if target_video_path.name != video_path.name:
            stats_by_category[category].conflicts += 1
        shutil.move(str(video_path), str(target_video_path))
        stats_by_category[category].moved_videos += 1
        moved_targets[category].append(str(target_video_path))

        candidate = find_json_candidate(video_path, lookup)
        if not candidate:
            stats_by_category[category].missing_jsons += 1
            if len(missing_json_samples) < 50:
                missing_json_samples.append(str(video_path))
            continue

        data = read_json(candidate)
        if data is None:
            stats_by_category[category].missing_jsons += 1
            if len(missing_json_samples) < 50:
                missing_json_samples.append(str(video_path))
            continue

        data["file_path"] = str(target_video_path.resolve())
        local_json_path = json_root / f"{target_video_path.stem}.json"
        atomic_write_json(local_json_path, data)
        atomic_write_json(candidate, data)
        stats_by_category[category].copied_jsons += 1
        stats_by_category[category].updated_central_jsons += 1

    summary = {
        "source_root": str(source_root),
        "library_root": str(library_root),
        "central_json_root": str(central_json_root),
        "category_reports": [
            {
                "category": category,
                "moved_videos": stats.moved_videos,
                "copied_jsons": stats.copied_jsons,
                "updated_central_jsons": stats.updated_central_jsons,
                "missing_jsons": stats.missing_jsons,
                "conflicts": stats.conflicts,
            }
            for category, stats in sorted(stats_by_category.items())
        ],
        "skipped_prefixes": dict(skipped_prefixes.most_common()),
        "missing_json_samples": missing_json_samples,
    }
    atomic_write_json(summary_path, summary)
    return summary


def backfill_category_json(
    category: str,
    library_root: Path,
    central_json_root: Path,
    summary_path: Path,
) -> dict:
    lookup = build_json_lookup(central_json_root)
    category_root = library_root / category
    video_files = sorted(
        [
            path
            for path in category_root.iterdir()
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ],
        key=lambda item: item.name.lower(),
    )

    synced = 0
    missing = 0
    missing_samples: list[str] = []
    for video_path in video_files:
        if sync_video_json(video_path, lookup):
            synced += 1
        else:
            missing += 1
            if len(missing_samples) < 50:
                missing_samples.append(str(video_path))

    result = {
        "category": category,
        "video_count": len(video_files),
        "synced_jsons": synced,
        "missing_jsons": missing,
        "missing_samples": missing_samples,
    }
    atomic_write_json(summary_path, result)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将混合批次视频移动到素材库并同步分析 JSON"
    )
    parser.add_argument(
        "--source-root",
        default=os.environ.get("CUTPILOT_MIGRATION_SOURCE_ROOT"),
        help="待迁移视频目录；也可用 CUTPILOT_MIGRATION_SOURCE_ROOT",
    )
    parser.add_argument(
        "--library-root",
        default=os.environ.get("CUTPILOT_LIBRARY_ROOT"),
        help="目标素材库目录；也可用 CUTPILOT_LIBRARY_ROOT",
    )
    parser.add_argument(
        "--central-json-root",
        default=os.environ.get("CUTPILOT_ANALYSIS_JSON_ROOT"),
        help="中央分析 JSON 目录；也可用 CUTPILOT_ANALYSIS_JSON_ROOT",
    )
    parser.add_argument(
        "--summary-path",
        default=os.environ.get("CUTPILOT_MIGRATION_SUMMARY"),
        help="汇总 JSON；默认写入仓库 .runtime/migrations",
    )
    parser.add_argument(
        "--backfill-category",
        metavar="NAME",
        help="只为指定素材库分类补齐 JSON，不移动视频",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="确认执行会移动视频或改写 JSON 的操作",
    )
    return parser


def require_directory(
    parser: argparse.ArgumentParser,
    raw_path: str | None,
    option_name: str,
) -> Path:
    if not raw_path:
        parser.error(f"必须通过 {option_name} 或对应环境变量显式提供目录")
    path = Path(raw_path).expanduser().resolve()
    if not path.is_dir():
        parser.error(f"{option_name} 不是现有目录: {path}")
    return path


def paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def default_summary_path(operation: str) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    safe_operation = re.sub(r"[^0-9A-Za-z._-]+", "_", operation).strip("_")
    return RUNTIME_ROOT / f"{safe_operation or 'migration'}_{stamp}.json"


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.execute:
        parser.error("这是会移动文件或改写 JSON 的脚本；确认后请显式添加 --execute")

    library_root = require_directory(parser, args.library_root, "--library-root")
    central_json_root = require_directory(
        parser,
        args.central_json_root,
        "--central-json-root",
    )
    operation = (
        f"backfill_{args.backfill_category}"
        if args.backfill_category
        else "migrate_mixed_batch"
    )
    summary_path = (
        Path(args.summary_path).expanduser().resolve()
        if args.summary_path
        else default_summary_path(operation)
    )

    if args.backfill_category:
        category_root = library_root / args.backfill_category
        if not category_root.is_dir():
            parser.error(f"素材库分类不存在: {category_root}")
        result = backfill_category_json(
            args.backfill_category,
            library_root,
            central_json_root,
            summary_path,
        )
    else:
        source_root = require_directory(parser, args.source_root, "--source-root")
        if paths_overlap(source_root, library_root):
            parser.error("源目录与素材库目录不能相同、互相包含")
        result = migrate(
            source_root,
            library_root,
            central_json_root,
            summary_path,
        )

    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"汇总写入: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
