from __future__ import annotations

from core.fs.move_plan import build_file_move_plan, execute_file_move_plan, plan_and_move_files


def test_build_file_move_plan_renames_existing_target_conflict(tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "target.mp4"
    target.write_text("target", encoding="utf-8")

    plan = build_file_move_plan([(source, target)])

    assert len(plan) == 1
    assert plan[0].requested_target_path == target
    assert plan[0].target_path == tmp_path / "target_1.mp4"
    assert plan[0].conflict_renamed is True


def test_build_file_move_plan_renames_duplicate_targets_in_same_plan(tmp_path) -> None:
    source_a = tmp_path / "a.mp4"
    source_b = tmp_path / "b.mp4"
    source_a.write_text("a", encoding="utf-8")
    source_b.write_text("b", encoding="utf-8")
    target = tmp_path / "target.mp4"

    plan = build_file_move_plan([(source_a, target), (source_b, target)])

    assert [item.target_path for item in plan] == [target, tmp_path / "target_1.mp4"]
    assert [item.conflict_renamed for item in plan] == [False, True]


def test_build_file_move_plan_keeps_same_source_target_path(tmp_path) -> None:
    source = tmp_path / "same.mp4"
    source.write_text("same", encoding="utf-8")

    plan = build_file_move_plan([(source, source)])

    assert plan[0].target_path == source
    assert plan[0].conflict_renamed is False


def test_execute_file_move_plan_dry_run_does_not_move_files(tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "target.mp4"
    plan = build_file_move_plan([(source, target)])

    result = execute_file_move_plan(plan, dry_run=True)

    assert result.dry_run is True
    assert result.moved_count == 1
    assert result.failed_count == 0
    assert source.exists()
    assert not target.exists()


def test_execute_file_move_plan_moves_files_and_creates_parent_dirs(tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "nested" / "target.mp4"
    plan = build_file_move_plan([(source, target)])

    result = execute_file_move_plan(plan)

    assert result.dry_run is False
    assert result.moved_count == 1
    assert result.failed_count == 0
    assert not source.exists()
    assert target.read_text(encoding="utf-8") == "source"


def test_execute_file_move_plan_collects_failures_and_continues(tmp_path) -> None:
    missing_source = tmp_path / "missing.mp4"
    existing_source = tmp_path / "source.mp4"
    existing_source.write_text("source", encoding="utf-8")
    missing_target = tmp_path / "missing-target.mp4"
    existing_target = tmp_path / "existing-target.mp4"
    plan = build_file_move_plan(
        [
            (missing_source, missing_target),
            (existing_source, existing_target),
        ]
    )

    result = execute_file_move_plan(plan)

    assert result.moved_count == 1
    assert result.failed_count == 1
    assert result.failed_items[0].source_path == missing_source
    assert result.failed_items[0].target_path == missing_target
    assert "missing.mp4" in result.failed_items[0].reason
    assert existing_target.exists()


def test_plan_and_move_files_combines_planning_and_execution(tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "target.mp4"

    result = plan_and_move_files([(source, target)])

    assert result.moved_count == 1
    assert result.failed_count == 0
    assert target.exists()
