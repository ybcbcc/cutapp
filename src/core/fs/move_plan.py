"""Reusable file move planning and execution helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .file_ops import move_file


FileMovePair = tuple[str | Path, str | Path]


@dataclass(frozen=True)
class MovePlanItem:
    source_path: Path
    requested_target_path: Path
    target_path: Path
    conflict_renamed: bool = False
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MovePlanFailure:
    source_path: Path
    target_path: Path
    reason: str
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MovePlanExecutionResult:
    planned_items: list[MovePlanItem]
    moved_items: list[MovePlanItem]
    failed_items: list[MovePlanFailure]
    dry_run: bool = False

    @property
    def moved_count(self) -> int:
        return len(self.moved_items)

    @property
    def failed_count(self) -> int:
        return len(self.failed_items)


def build_file_move_plan(
    move_pairs: Iterable[FileMovePair],
    *,
    unique: bool = True,
) -> list[MovePlanItem]:
    reserved: set[str] = set()
    plan: list[MovePlanItem] = []

    for source_path, target_path in move_pairs:
        source = Path(source_path)
        requested_target = Path(target_path)
        final_target = requested_target
        conflict_renamed = False

        if unique:
            final_target, conflict_renamed = make_planned_unique_file_path(
                requested_target,
                source_path=source,
                reserved_paths=reserved,
            )

        reserved.add(_path_key(final_target))
        plan.append(
            MovePlanItem(
                source_path=source,
                requested_target_path=requested_target,
                target_path=final_target,
                conflict_renamed=conflict_renamed,
            )
        )

    return plan


def make_planned_unique_file_path(
    target_path: str | Path,
    *,
    source_path: str | Path | None = None,
    reserved_paths: Iterable[str | Path] = (),
) -> tuple[Path, bool]:
    target = Path(target_path)
    source = Path(source_path) if source_path is not None else None
    reserved = {_path_key(path) for path in reserved_paths}

    index = 0
    while True:
        candidate = target if index == 0 else target.with_name(f"{target.stem}_{index}{target.suffix}")
        if _is_available(candidate, source, reserved):
            return candidate, candidate != target
        index += 1


def execute_file_move_plan(
    plan: Iterable[MovePlanItem],
    *,
    dry_run: bool = False,
    stop_on_error: bool = False,
) -> MovePlanExecutionResult:
    planned_items = list(plan)
    if dry_run:
        return MovePlanExecutionResult(
            planned_items=planned_items,
            moved_items=list(planned_items),
            failed_items=[],
            dry_run=True,
        )

    moved_items: list[MovePlanItem] = []
    failed_items: list[MovePlanFailure] = []

    for item in planned_items:
        try:
            move_file(item.source_path, item.target_path)
            moved_items.append(item)
        except Exception as exc:
            failed_items.append(
                MovePlanFailure(
                    source_path=item.source_path,
                    target_path=item.target_path,
                    reason=f"{item.source_path}: {exc}",
                    data=item.data,
                )
            )
            if stop_on_error:
                break

    return MovePlanExecutionResult(
        planned_items=planned_items,
        moved_items=moved_items,
        failed_items=failed_items,
        dry_run=False,
    )


def plan_and_move_files(
    move_pairs: Iterable[FileMovePair],
    *,
    unique: bool = True,
    dry_run: bool = False,
    stop_on_error: bool = False,
) -> MovePlanExecutionResult:
    plan = build_file_move_plan(move_pairs, unique=unique)
    return execute_file_move_plan(plan, dry_run=dry_run, stop_on_error=stop_on_error)


def _is_available(candidate: Path, source: Path | None, reserved: set[str]) -> bool:
    if _path_key(candidate) in reserved:
        return False
    return not candidate.exists() or _is_same_path(candidate, source)


def _is_same_path(path: Path, other: Path | None) -> bool:
    if other is None:
        return False
    try:
        return path.resolve() == other.resolve()
    except Exception:
        return False


def _path_key(path: str | Path) -> str:
    return str(Path(path).resolve(strict=False)).lower()


__all__ = [
    "FileMovePair",
    "MovePlanExecutionResult",
    "MovePlanFailure",
    "MovePlanItem",
    "build_file_move_plan",
    "execute_file_move_plan",
    "make_planned_unique_file_path",
    "plan_and_move_files",
]
