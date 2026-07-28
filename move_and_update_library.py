from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Dict, Iterable, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov"}
LOW_TONE_SUFFIX_PATTERN = re.compile(r"^(?P<base>.+?-\d+)_[0-9A-Za-z]{6,64}(?:_\d+)?$")
MOVE_MAX_WORKERS = max(1, min(4, int(os.environ.get("LIBRARY_MOVE_THREADS", "3"))))
ANALYSIS_MAX_WORKERS = max(1, min(8, int(os.environ.get("LIBRARY_ANALYSIS_THREADS", "4"))))
_ANALYZE_VIDEO_VISION = None
_TAG_INDEXER_CLASS = None


@dataclass(frozen=True)
class CategorySpec:
    name: str
    source_root: Path
    target_root: Path

    @property
    def json_dir(self) -> Path:
        return self.target_root / "json"


@dataclass(frozen=True)
class MigrationConfig:
    categories: List[CategorySpec]
    analysis_output_dir: Path
    index_dir: Path
    summary_path: Path


def select_categories(
    names: List[str],
    categories: List[CategorySpec],
) -> List[CategorySpec]:
    if not names:
        return categories

    lookup = {spec.name: spec for spec in categories}
    selected: List[CategorySpec] = []
    missing: List[str] = []
    for name in names:
        spec = lookup.get(name)
        if spec is None:
            missing.append(name)
            continue
        selected.append(spec)
    if missing:
        missing_text = ", ".join(missing)
        raise ValueError(f"未找到这些大类配置: {missing_text}")
    return selected


def resolve_summary_path(
    configured_path: Path,
    selected_categories: List[CategorySpec],
    all_categories: List[CategorySpec],
) -> Path:
    if len(selected_categories) == len(all_categories):
        return configured_path
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return configured_path.with_name(
        f"{configured_path.stem}_partial_{stamp}{configured_path.suffix or '.json'}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按显式配置移动素材、生成分析 JSON 并重建标签索引"
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("CUTPILOT_LIBRARY_MOVE_CONFIG"),
        help=(
            "JSON 配置文件；也可用 CUTPILOT_LIBRARY_MOVE_CONFIG。"
            "相对路径以配置文件所在目录为基准"
        ),
    )
    parser.add_argument(
        "--category",
        action="append",
        default=[],
        help="只处理指定分类，可重复传入；默认处理配置中的全部分类",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="确认执行会移动源视频、改写 JSON 和索引的操作",
    )
    return parser


def resolve_config_path(
    raw_path: object,
    config_dir: Path,
    *,
    field_name: str,
    default: Path | None = None,
) -> Path:
    if raw_path is None or not str(raw_path).strip():
        if default is None:
            raise ValueError(f"配置缺少必填路径: {field_name}")
        return default.resolve()
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = config_dir / path
    return path.resolve()


def paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def load_migration_config(config_path: Path) -> MigrationConfig:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取配置文件 {config_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("配置文件顶层必须是 JSON 对象")

    raw_categories = payload.get("categories")
    if not isinstance(raw_categories, list) or not raw_categories:
        raise ValueError("配置必须包含非空 categories 数组")

    config_dir = config_path.parent
    categories: List[CategorySpec] = []
    seen_names: set[str] = set()
    seen_sources: set[Path] = set()
    for index, item in enumerate(raw_categories, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"categories[{index}] 必须是 JSON 对象")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError(f"categories[{index}] 缺少 name")
        if name in seen_names:
            raise ValueError(f"分类名称重复: {name}")
        source_root = resolve_config_path(
            item.get("source_root"),
            config_dir,
            field_name=f"categories[{index}].source_root",
        )
        target_root = resolve_config_path(
            item.get("target_root"),
            config_dir,
            field_name=f"categories[{index}].target_root",
        )
        if not source_root.is_dir():
            raise ValueError(f"分类源目录不存在: {source_root}")
        if paths_overlap(source_root, target_root):
            raise ValueError(f"分类源目录与目标目录不能相同、互相包含: {name}")
        if source_root in seen_sources:
            raise ValueError(f"分类源目录重复: {source_root}")
        seen_names.add(name)
        seen_sources.add(source_root)
        categories.append(CategorySpec(name, source_root, target_root))

    runtime_root = PROJECT_ROOT / ".runtime" / "library-move"
    return MigrationConfig(
        categories=categories,
        analysis_output_dir=resolve_config_path(
            payload.get("analysis_output_dir"),
            config_dir,
            field_name="analysis_output_dir",
            default=runtime_root / "analysis-json",
        ),
        index_dir=resolve_config_path(
            payload.get("index_dir"),
            config_dir,
            field_name="index_dir",
            default=runtime_root / "indexes",
        ),
        summary_path=resolve_config_path(
            payload.get("summary_path"),
            config_dir,
            field_name="summary_path",
            default=runtime_root / "move-and-update-summary.json",
        ),
    )


def atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def normalize_json_stem(stem: str) -> str:
    match = LOW_TONE_SUFFIX_PATTERN.match(stem)
    if match:
        return match.group("base")
    return stem


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    index = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def build_json_lookup(directory: Path) -> Dict[str, List[Path]]:
    lookup: Dict[str, List[Path]] = {}
    if not directory.exists():
        return lookup
    for path in directory.glob("*.json"):
        lookup.setdefault(path.stem, []).append(path)
        normalized = normalize_json_stem(path.stem)
        if normalized != path.stem:
            lookup.setdefault(normalized, []).append(path)
    return lookup


def get_analyze_video_vision():
    global _ANALYZE_VIDEO_VISION
    if _ANALYZE_VIDEO_VISION is None:
        from api.vedio_analysis.services.analyzer import analyze_video_vision as fn

        _ANALYZE_VIDEO_VISION = fn
    return _ANALYZE_VIDEO_VISION


def get_tag_indexer_class():
    global _TAG_INDEXER_CLASS
    if _TAG_INDEXER_CLASS is None:
        from api.vedio_json_match.services.tag_indexer import TagIndexer as cls

        _TAG_INDEXER_CLASS = cls
    return _TAG_INDEXER_CLASS


def get_ark_config():
    from core.ai import require_strict_ark_config

    return require_strict_ark_config()


def register_lookup_path(central_lookup: Dict[str, List[Path]], key: str, path: Path) -> None:
    values = central_lookup.setdefault(key, [])
    if path not in values:
        values.append(path)


def register_video_json(
    video_path: Path,
    json_path: Path,
    central_lookup: Dict[str, List[Path]],
    lookup_lock: Lock,
) -> None:
    with lookup_lock:
        register_lookup_path(central_lookup, video_path.stem, json_path)
        normalized = normalize_json_stem(video_path.stem)
        if normalized != video_path.stem:
            register_lookup_path(central_lookup, normalized, json_path)


def candidate_json_paths(video_path: Path, central_lookup: Dict[str, List[Path]], category_json_dir: Path) -> List[Path]:
    candidates: List[Path] = []
    exact_local = category_json_dir / f"{video_path.stem}.json"
    if exact_local.exists():
        candidates.append(exact_local)
    keys = [video_path.stem, normalize_json_stem(video_path.stem)]
    seen: set[str] = set()
    for key in keys:
        for item in central_lookup.get(key, []):
            resolved = str(item.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            candidates.append(item)
    return candidates


def is_source_video(path: Path) -> bool:
    if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
        return False
    return "kmrm" not in {part.lower() for part in path.parts}


def iter_source_videos(source_root: Path) -> Iterable[Path]:
    if not source_root.exists():
        return
    for path in source_root.rglob("*"):
        if is_source_video(path):
            yield path


def move_category_videos(spec: CategorySpec) -> dict:
    spec.target_root.mkdir(parents=True, exist_ok=True)
    spec.json_dir.mkdir(parents=True, exist_ok=True)
    moved = 0
    scanned = 0
    skipped = 0
    conflicts = 0
    failures: List[dict] = []
    moved_targets: List[str] = []
    print(f"[移动] {spec.name} 开始扫描: {spec.source_root}")
    for source_path in iter_source_videos(spec.source_root):
        scanned += 1
        target_path = spec.target_root / source_path.name
        if source_path.parent.resolve() == spec.target_root.resolve():
            skipped += 1
            moved_targets.append(str(source_path.resolve()))
            continue
        final_target = unique_path(target_path)
        if final_target != target_path:
            conflicts += 1
        try:
            shutil.move(str(source_path), str(final_target))
            moved += 1
            moved_targets.append(str(final_target.resolve()))
        except Exception as exc:
            failures.append(
                {
                    "source_path": str(source_path),
                    "target_path": str(final_target),
                    "error": str(exc),
                }
            )
        if scanned % 200 == 0:
            print(
                f"[移动] {spec.name} 扫描={scanned} moved={moved} "
                f"skipped={skipped} failed={len(failures)}"
            )
    return {
        "category": spec.name,
        "scanned": scanned,
        "moved": moved,
        "skipped": skipped,
        "conflicts": conflicts,
        "failures": failures,
        "moved_targets": moved_targets,
    }


def write_analysis_outputs(result: dict, video_path: Path, local_json_path: Path, central_json_path: Path) -> None:
    result["file_path"] = str(video_path.resolve())
    atomic_write_json(local_json_path, result)
    atomic_write_json(central_json_path, result)


def is_current_ark_result(data: object) -> bool:
    return (
        isinstance(data, dict)
        and data.get("ai_provider") == "volcengine_ark"
        and data.get("ai_model") == "ark-code-latest"
        and data.get("ai_protocol") == "responses"
        and data.get("ai_endpoint") == "/api/coding/v3/responses"
    )


def reuse_existing_json(
    video_path: Path,
    local_json_path: Path,
    central_json_path: Path,
    central_lookup: Dict[str, List[Path]],
    lookup_lock: Lock,
) -> bool:
    with lookup_lock:
        candidates = candidate_json_paths(video_path, central_lookup, local_json_path.parent)
    for candidate in candidates:
        data = read_json(candidate)
        if not is_current_ark_result(data):
            continue
        write_analysis_outputs(data, video_path, local_json_path, central_json_path)
        register_video_json(video_path, central_json_path, central_lookup, lookup_lock)
        return True
    return False


def cleanup_frames_dir(video_path: Path) -> None:
    frames_dir = video_path.parent / f"{video_path.stem}_frames_vision"
    if frames_dir.exists():
        shutil.rmtree(frames_dir, ignore_errors=True)


def analyze_single_video(
    spec: CategorySpec,
    video_path: Path,
    central_output_dir: Path,
    model_id: str,
    api_key: str,
    base_url: str,
    protocol: str,
    central_lookup: Dict[str, List[Path]],
    lookup_lock: Lock,
) -> dict:
    local_json_path = spec.json_dir / f"{video_path.stem}.json"
    central_json_path = central_output_dir / f"{video_path.stem}.json"
    existing_local = read_json(local_json_path)
    if (
        is_current_ark_result(existing_local)
        and str(existing_local.get("file_path") or "") == str(video_path.resolve())
    ):
        if not central_json_path.exists():
            write_analysis_outputs(existing_local, video_path, local_json_path, central_json_path)
        register_video_json(video_path, central_json_path, central_lookup, lookup_lock)
        return {"status": "skipped", "video_path": str(video_path)}

    try:
        reused = reuse_existing_json(
            video_path,
            local_json_path,
            central_json_path,
            central_lookup,
            lookup_lock,
        )
        if reused:
            return {"status": "reused", "video_path": str(video_path)}
        result = get_analyze_video_vision()(
            str(video_path),
            model_id,
            api_key,
            base_url,
            protocol,
            interval=0.5,
        )
        write_analysis_outputs(result, video_path, local_json_path, central_json_path)
        register_video_json(video_path, central_json_path, central_lookup, lookup_lock)
        return {"status": "analyzed", "video_path": str(video_path)}
    except Exception as exc:
        return {
            "status": "failed",
            "video_path": str(video_path),
            "local_json_path": str(local_json_path),
            "error": str(exc),
            "traceback": traceback.format_exc(limit=5),
        }
    finally:
        cleanup_frames_dir(video_path)


def analyze_category_videos(
    spec: CategorySpec,
    central_lookup: Dict[str, List[Path]],
    central_output_dir: Path,
) -> dict:
    ark_config = get_ark_config()
    central_output_dir.mkdir(parents=True, exist_ok=True)
    lookup_lock = Lock()

    analyzed = 0
    reused = 0
    skipped = 0
    failures: List[dict] = []
    video_files = sorted(
        [
            path
            for path in spec.target_root.iterdir()
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ],
        key=lambda item: item.name.lower(),
    )

    with ThreadPoolExecutor(max_workers=min(ANALYSIS_MAX_WORKERS, max(1, len(video_files)))) as executor:
        future_map = {
            executor.submit(
                analyze_single_video,
                spec,
                video_path,
                central_output_dir,
                ark_config.model_id,
                ark_config.api_key,
                ark_config.base_url,
                ark_config.protocol,
                central_lookup,
                lookup_lock,
            ): video_path
            for video_path in video_files
        }
        for index, future in enumerate(as_completed(future_map), start=1):
            result = future.result()
            status = result.get("status")
            if status == "skipped":
                skipped += 1
            elif status == "reused":
                reused += 1
            elif status == "analyzed":
                analyzed += 1
            else:
                failures.append(result)
            if index % 10 == 0 or index == len(video_files):
                print(
                    f"[{spec.name}] 进度 {index}/{len(video_files)} "
                    f"(复用 {reused}, 新分析 {analyzed}, 跳过 {skipped}, 失败 {len(failures)})"
                )

    return {
        "category": spec.name,
        "total_videos": len(video_files),
        "reused_json": reused,
        "analyzed_videos": analyzed,
        "skipped_existing": skipped,
        "failures": failures,
    }


def rebuild_index(central_output_dir: Path, index_dir: Path) -> dict:
    json_files = list(central_output_dir.glob("*.json")) if central_output_dir.exists() else []
    index_dir.mkdir(parents=True, exist_ok=True)
    indexer = get_tag_indexer_class()(index_dir=str(index_dir))
    if central_output_dir.exists():
        indexer.build_index(str(central_output_dir))
    else:
        indexer.object_tags = []
        indexer.object_vectors = None
        indexer.object_file_map = {}
        indexer.emotion_tags = []
        indexer.emotion_vectors = None
        indexer.emotion_file_map = {}
        indexer.action_tags = []
        indexer.action_vectors = None
        indexer.action_file_map = {}
        indexer.save_index()
    return {
        "json_file_count": len(json_files),
        "object_tags": len(indexer.object_tags or []),
        "emotion_tags": len(indexer.emotion_tags or []),
        "action_tags": len(indexer.action_tags or []),
    }


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.execute:
        parser.error("这是会移动视频并改写 JSON/索引的脚本；确认后请显式添加 --execute")
    if not args.config:
        parser.error("必须通过 --config 或 CUTPILOT_LIBRARY_MOVE_CONFIG 显式提供配置")

    config_path = Path(args.config).expanduser().resolve()
    if not config_path.is_file():
        parser.error(f"配置文件不存在: {config_path}")
    try:
        config = load_migration_config(config_path)
        categories = select_categories(args.category, config.categories)
    except ValueError as exc:
        parser.error(str(exc))

    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")
    summary_path = resolve_summary_path(
        config.summary_path,
        categories,
        config.categories,
    )
    print(f"[启动] 移动线程={MOVE_MAX_WORKERS} 分析线程={ANALYSIS_MAX_WORKERS}")
    print(f"[启动] 配置={config_path}")
    print(f"[启动] 本次大类={', '.join(spec.name for spec in categories)}")
    central_output_dir = config.analysis_output_dir
    central_output_dir.mkdir(parents=True, exist_ok=True)
    central_lookup = build_json_lookup(central_output_dir)

    move_reports = []
    analysis_reports = []
    with ThreadPoolExecutor(max_workers=min(MOVE_MAX_WORKERS, len(categories))) as executor:
        future_map = {executor.submit(move_category_videos, spec): spec for spec in categories}
        for future in as_completed(future_map):
            spec = future_map[future]
            move_report = future.result()
            move_reports.append(move_report)
            print(
                f"[移动] {spec.name}: moved={move_report['moved']} skipped={move_report['skipped']} "
                f"conflicts={move_report['conflicts']} failed={len(move_report['failures'])}"
            )

    for spec in categories:
        print(f"[分析] {spec.name}")
        analysis_report = analyze_category_videos(
            spec,
            central_lookup,
            central_output_dir,
        )
        analysis_reports.append(analysis_report)
        print(
            f"[分析] {spec.name}: total={analysis_report['total_videos']} "
            f"reused={analysis_report['reused_json']} analyzed={analysis_report['analyzed_videos']} "
            f"skipped={analysis_report['skipped_existing']} failed={len(analysis_report['failures'])}"
        )

    index_report = rebuild_index(central_output_dir, config.index_dir)
    summary = {
        "config_path": str(config_path),
        "analysis_output_dir": str(central_output_dir),
        "index_dir": str(config.index_dir),
        "move_reports": move_reports,
        "analysis_reports": analysis_reports,
        "index_report": index_report,
    }
    atomic_write_json(summary_path, summary)
    print(f"[完成] 汇总写入: {summary_path}")
    print(json.dumps(index_report, ensure_ascii=False, indent=2))
    model_failures = sum(len(report.get("failures") or []) for report in analysis_reports)
    move_failures = sum(len(report.get("failures") or []) for report in move_reports)
    return 1 if model_failures or move_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
