from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from core.fs.jsonio import atomic_write_json, read_json
from features.embedding_match.services.semantic_analysis_service import analyze_line_queries
from features.mobile_workflow.api import routes
from features.mobile_workflow.services.library_browser import MobileLibraryBrowser
from features.mobile_workflow.services.workflow_service import (
    MobileWorkflowError,
    MobileWorkflowService,
)
from features.mobile_workflow.services import workflow_service as workflow_module


def _candidate(candidate_id: str, path: Path, score: float = 0.9) -> dict:
    return {
        "candidate_id": candidate_id,
        "path": str(path),
        "name": path.name,
        "score": score,
        "duration": 4.0,
        "required_duration": 3.0,
        "speed": 1.25,
        "mode": "crop",
    }


def _seed_review(
    tmp_path: Path,
    lines: list[dict],
    *,
    media: Path | None = None,
) -> tuple[MobileWorkflowService, str, Path]:
    media_root = media or (tmp_path / "media")
    media_root.mkdir(parents=True, exist_ok=True)
    service = MobileWorkflowService(
        tmp_path / "outputs",
        MobileLibraryBrowser([media_root]),
    )
    task_id = service.create_task(
        {
            "query": "测试",
            "source": "netease",
            "song_id": "1",
            "video_library_dir": str(media_root),
            "selected_libraries": ["."],
        }
    )
    task_dir = service.output_root / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    candidates_path = task_dir / "candidates.json"
    selections_path = task_dir / "review_selections.json"
    timeline_path = task_dir / "timeline.json"
    atomic_write_json(candidates_path, {"version": 1, "lines": lines})
    atomic_write_json(selections_path, {})
    atomic_write_json(
        timeline_path,
        [
            {
                "line_num": int(line["line_num"]),
                "text": line.get("text") or "",
                "start_time": line.get("start_time", 0.0),
                "end_time": line.get("end_time", 3.0),
            }
            for line in lines
        ],
    )
    service._task_store.update_task(
        task_id,
        status="awaiting_review",
        phase="reviewing",
        total_lines=len(lines),
        candidates_json=str(candidates_path),
        review_selections_json=str(selections_path),
        timeline_json=str(timeline_path),
    )
    return service, task_id, media_root


def _line(line_num: int, candidates: list[dict], text: str = "歌词") -> dict:
    return {
        "line_num": line_num,
        "text": text,
        "start_time": float((line_num - 1) * 3),
        "end_time": float(line_num * 3),
        "segment_type": "lyric",
        "query": "[emotion] 测试",
        "candidates": candidates,
    }


def _candidate_by_id(review_line: dict, candidate_id: str) -> dict:
    return next(
        item
        for item in review_line["candidates"]
        if item["candidate_id"] == candidate_id
    )


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("001_景-城市夜景.mp4", True),
        ("take_物-列车.mp4", True),
        ("景-海边_人-女孩.mp4", False),
        ("001_人-人物_物-雨伞.mp4", False),
        ("普通镜头.mp4", False),
    ],
)
def test_instrumental_material_markers_are_detected_in_filename_tokens(
    tmp_path: Path,
    filename: str,
    expected: bool,
) -> None:
    path = tmp_path / "人景物" / filename
    assert MobileWorkflowService._is_preferred_instrumental_material(path) is expected


def test_instrumental_candidates_prioritize_non_person_scene_and_object_markers(
    tmp_path: Path,
) -> None:
    service = MobileWorkflowService(tmp_path / "outputs")
    material = tmp_path / "素材库" / "人景物"
    other_dir = tmp_path / "素材库" / "其他"
    material.mkdir(parents=True)
    other_dir.mkdir(parents=True)
    person = material / "001_人-女孩奔跑.mp4"
    mixed = material / "景-海边_人-女孩.mp4"
    scene = material / "001_景-城市夜景.mp4"
    object_clip = material / "take_物-列车.mp4"
    ordinary = other_dir / "景-其他目录.mp4"
    for path in (person, mixed, scene, object_clip, ordinary):
        path.write_bytes(b"video")
    items = [
        {"path": str(person), "score": 0.99},
        {"path": str(mixed), "score": 0.95},
        {"path": str(scene), "score": 0.80},
        {"path": str(ordinary), "score": 0.70},
        {"path": str(object_clip), "score": 0.60},
    ]
    instrumental = {
        "line_num": 1,
        "original_line_num": None,
        "text": "[间奏卡点 1]",
        "start_time": 0.0,
        "end_time": 2.0,
        "segment_type": "instrumental",
        "is_instrumental": True,
        "gap_type": "interlude",
        "beat_count": 4,
        "beat_times": [0.5, 1.0, 1.5, 2.0],
        "split_source": "beat",
        "bpm": 120.0,
    }

    payload = service._build_review_candidates(
        [instrumental],
        {"1": {"query": "[action] 节奏", "items": items}},
        lambda _path: 4.0,
    )
    review_line = payload["lines"][0]

    assert [item["name"] for item in review_line["candidates"]] == [
        scene.name,
        object_clip.name,
        person.name,
        mixed.name,
        ordinary.name,
    ]
    assert review_line["is_instrumental"] is True
    assert review_line["gap_type"] == "interlude"
    assert review_line["beat_count"] == 4
    assert review_line["beat_times"] == [0.5, 1.0, 1.5, 2.0]
    assert review_line["split_source"] == "beat"
    assert review_line["bpm"] == 120.0

    lyric_payload = service._build_review_candidates(
        [{**instrumental, "text": "真的歌词", "segment_type": "lyric", "is_instrumental": False}],
        {"1": {"items": items}},
        lambda _path: 4.0,
    )
    assert [item["name"] for item in lyric_payload["lines"][0]["candidates"]] == [
        Path(item["path"]).name
        for item in items
    ]

    blank_payload = service._build_review_candidates(
        [{**instrumental, "text": "", "segment_type": None, "is_instrumental": False}],
        {"1": {"items": items}},
        lambda _path: 4.0,
    )
    assert blank_payload["lines"][0]["candidates"][0]["name"] == scene.name


def test_blank_instrumental_query_is_preserved_without_ai_configuration() -> None:
    queries, raw_data = analyze_line_queries(
        [
            {
                "line_num": 4,
                "text": "",
                "segment_type": "instrumental",
                "is_instrumental": True,
                "gap_type": "interlude",
            }
        ],
        env={},
    )

    assert queries == {
        4: {"type": "action", "keyword": "节奏感 转场 动态画面"}
    }
    assert raw_data["line_debug"][0]["direct_instrumental_query"] is True


def test_match_lines_injects_selected_non_person_material_pool(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from fastapi.responses import JSONResponse
    from features.embedding_match.api import routes as embedding_routes

    library = tmp_path / "素材库"
    material = library / "人景物"
    material.mkdir(parents=True)
    person = material / "001_人-人物镜头.mp4"
    scene = material / "001_景-无人城市.mp4"
    person.write_bytes(b"person")
    scene.write_bytes(b"scene")
    monkeypatch.setattr(
        embedding_routes,
        "api_embedding_match",
        lambda **_kwargs: JSONResponse(
            {
                "matches": {
                    "1": {
                        "query": "[action] 节奏",
                        "items": [
                            {
                                "path": str(person),
                                "name": person.name,
                                "score": 0.99,
                            }
                        ],
                    }
                }
            }
        ),
    )
    service = MobileWorkflowService(tmp_path / "outputs")
    line = {
        "line_num": 1,
        "text": "",
        "start_time": 0.0,
        "end_time": 2.0,
        "segment_type": "instrumental",
        "is_instrumental": True,
    }
    request = {
        "video_library_dir": str(library),
        "selected_libraries": ["人景物"],
        "match_pool_size": 30,
    }

    matches = service._match_lines([line], request)
    assert {Path(item["path"]).name for item in matches["1"]["items"]} == {
        person.name,
        scene.name,
    }
    payload = service._build_review_candidates(
        [line],
        matches,
        lambda _path: 4.0,
    )
    assert payload["lines"][0]["candidates"][0]["name"] == scene.name


def test_lock_exposes_availability_and_allows_reusing_a_candidate_path(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    first_alt = media / "first-alt.mp4"
    second_alt = media / "second-alt.mp4"
    for path in (shared, first_alt, second_alt):
        path.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared", shared), _candidate("first-alt", first_alt)]),
            _line(2, [_candidate("shared", shared), _candidate("second-alt", second_alt)]),
        ],
        media=media,
    )

    lock_result = service.lock_candidate(task_id, 1, "shared")
    assert lock_result["review"]["reviewed_count"] == 1
    first_line, second_line = lock_result["review"]["lines"]
    selected = _candidate_by_id(first_line, "shared")
    reusable = _candidate_by_id(second_line, "shared")
    assert selected["available"] is True
    assert selected["availability"] == "selected_here"
    assert selected["unavailable_reason"] is None
    assert selected["locked_by_line_num"] == 1
    assert selected["is_selected_here"] is True
    assert reusable["available"] is True
    assert reusable["availability"] == "available"
    assert reusable["unavailable_reason"] is None
    assert reusable["locked_by_line_num"] is None
    assert reusable["is_selected_here"] is False

    reused = service.lock_candidate(task_id, 2, "shared")
    assert reused["reviewed_count"] == 2
    assert reused["all_confirmed"] is True
    queued = service.complete_review(task_id)
    assert queued["status"] == "queued"
    selections = read_json(queued["selection_json"], default={})
    assert selections == {
        "1": [str(shared.resolve())],
        "2": [str(shared.resolve())],
    }


def test_review_marks_missing_and_completion_accepts_duplicate_paths(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    shared.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared", shared)]),
            _line(2, [_candidate("shared", shared)]),
        ],
        media=media,
    )
    task = service.get_task(task_id)
    assert task is not None
    atomic_write_json(task["review_selections_json"], {"1": "shared", "2": "shared"})

    review = service.get_review(task_id)
    assert review["reviewed_count"] == 2
    assert review["all_confirmed"] is True
    assert all(
        _candidate_by_id(line, "shared")["availability"] == "selected_here"
        for line in review["lines"]
    )
    queued = service.complete_review(task_id)
    selections = read_json(queued["selection_json"], default={})
    assert selections == {
        "1": [str(shared.resolve())],
        "2": [str(shared.resolve())],
    }

    shared.unlink()
    review = service.get_review(task_id)
    missing = _candidate_by_id(review["lines"][0], "shared")
    assert missing["available"] is False
    assert missing["availability"] == "missing"
    assert missing["unavailable_reason"] == "missing_file"
    assert review["reviewed_count"] == 0


def test_confirmed_delete_is_scoped_rejects_locked_and_cleans_all_occurrences(
    tmp_path: Path,
    monkeypatch,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    first_alt = media / "first-alt.mp4"
    shared.write_bytes(b"shared")
    first_alt.write_bytes(b"alt")
    analysis_dir = media / "json"
    analysis_dir.mkdir()
    analysis_json = analysis_dir / "shared.json"
    analysis_json.write_text(
        json.dumps({"file_path": str(shared.resolve())}),
        encoding="utf-8",
    )
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared", shared), _candidate("first-alt", first_alt)]),
            _line(2, [_candidate("shared", shared)]),
        ],
        media=media,
    )
    monkeypatch.setattr(service, "_invalidate_embedding_indexes", lambda: None)

    with pytest.raises(MobileWorkflowError, match="明确确认"):
        service.delete_candidate(task_id, 2, "shared", confirmed=False)
    service.lock_candidate(task_id, 1, "shared")
    with pytest.raises(MobileWorkflowError, match="已被第 1 段锁定"):
        service.delete_candidate(task_id, 2, "shared", confirmed=True)

    service.lock_candidate(task_id, 1, "first-alt")
    result = service.delete_candidate(task_id, 2, "shared", confirmed=True)
    assert result["removed_occurrences"] == 2
    assert result["deleted_analysis_json_count"] == 1
    assert result["reviewed_count"] == 1
    assert not shared.exists()
    assert not analysis_json.exists()
    assert all(
        item["candidate_id"] != "shared"
        for line in result["review"]["lines"]
        for item in line["candidates"]
    )

    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    outside_service, outside_task_id, _ = _seed_review(
        tmp_path / "outside-case",
        [_line(1, [_candidate("outside", outside)])],
    )
    with pytest.raises(MobileWorkflowError, match="移出素材库"):
        outside_service.delete_candidate(
            outside_task_id,
            1,
            "outside",
            confirmed=True,
        )
    assert outside.exists()


def test_mobile_delete_api_requires_confirmation_and_returns_refreshed_review(
    tmp_path: Path,
    monkeypatch,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    clip = media / "clip.mp4"
    clip.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("clip", clip)])],
        media=media,
    )
    monkeypatch.setattr(service, "_invalidate_embedding_indexes", lambda: None)
    monkeypatch.setattr(routes, "workflow_service", service)
    client = TestClient(app)
    url = f"/api/mobile/workflows/{task_id}/review/delete"

    unconfirmed = client.post(
        url,
        json={"line_num": 1, "candidate_id": "clip", "confirmed": False},
    )
    assert unconfirmed.status_code == 400
    assert clip.exists()

    deleted = client.post(
        url,
        json={"line_num": 1, "candidate_id": "clip", "confirmed": True},
    )
    assert deleted.status_code == 200
    body = deleted.json()
    assert body["ok"] is True
    assert body["deleted_candidate_id"] == "clip"
    assert body["review"]["lines"][0]["candidates"] == []
    assert not clip.exists()


def test_delete_keeps_video_when_candidate_metadata_commit_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from features.mobile_workflow.services import workflow_service as workflow_module

    media = tmp_path / "media"
    media.mkdir()
    clip = media / "clip.mp4"
    clip.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("clip", clip)])],
        media=media,
    )

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(workflow_module, "atomic_write_json", fail_write)

    with pytest.raises(MobileWorkflowError, match="无法提交候选清单"):
        service.delete_candidate(task_id, 1, "clip", confirmed=True)

    assert clip.exists()
    assert service.get_review(task_id)["lines"][0]["candidates"][0]["candidate_id"] == "clip"


def test_select_first_remaining_is_atomic_and_uses_each_first_valid_candidate(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from features.mobile_workflow.services import workflow_service as workflow_module

    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    second = media / "second.mp4"
    third = media / "third.mp4"
    missing = media / "missing.mp4"
    for path in (shared, second, third):
        path.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared", shared)]),
            _line(
                2,
                [
                    _candidate("missing", missing),
                    _candidate("shared", shared),
                    _candidate("second", second),
                ],
            ),
            _line(3, [_candidate("second", second), _candidate("third", third)]),
        ],
        media=media,
    )
    service.lock_candidate(task_id, 1, "shared")
    task = service.get_task(task_id)
    assert task is not None

    real_atomic_write_json = workflow_module.atomic_write_json
    writes: list[Path] = []

    def record_write(path, payload):
        writes.append(Path(path))
        return real_atomic_write_json(path, payload)

    monkeypatch.setattr(workflow_module, "atomic_write_json", record_write)
    result = service.select_first_remaining_candidates(task_id)

    assert result["selected_count"] == 2
    assert result["selected_line_nums"] == [2, 3]
    assert result["reviewed_count"] == 3
    assert result["all_confirmed"] is True
    assert read_json(task["review_selections_json"], default={}) == {
        "1": "shared",
        "2": "shared",
        "3": "second",
    }
    selection_writes = [
        path for path in writes if path == Path(task["review_selections_json"])
    ]
    assert selection_writes == [Path(task["review_selections_json"])]
    updated_task = service.get_task(task_id)
    assert updated_task is not None
    assert updated_task["reviewed_lines"] == 3
    assert "3/3" in updated_task["message"]


def test_select_first_remaining_rolls_back_entire_plan_when_a_line_has_no_candidate(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from features.mobile_workflow.services import workflow_service as workflow_module

    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    available_later = media / "available-later.mp4"
    missing = media / "missing.mp4"
    shared.write_bytes(b"video")
    available_later.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared", shared)]),
            _line(2, [_candidate("missing", missing)]),
            _line(3, [_candidate("available-later", available_later)]),
        ],
        media=media,
    )
    service.lock_candidate(task_id, 1, "shared")
    task = service.get_task(task_id)
    assert task is not None
    before = read_json(task["review_selections_json"], default={})
    writes = 0
    real_atomic_write_json = workflow_module.atomic_write_json

    def record_write(path, payload):
        nonlocal writes
        writes += 1
        return real_atomic_write_json(path, payload)

    monkeypatch.setattr(workflow_module, "atomic_write_json", record_write)
    with pytest.raises(
        MobileWorkflowError,
        match="\u6ca1\u6709\u6587\u4ef6\u6709\u6548",
    ):
        service.select_first_remaining_candidates(task_id)

    assert writes == 0
    assert read_json(task["review_selections_json"], default={}) == before == {"1": "shared"}
    unchanged_task = service.get_task(task_id)
    assert unchanged_task is not None
    assert unchanged_task["reviewed_lines"] == 1


def test_select_first_remaining_supports_more_lines_than_unique_video_paths(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    shared.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(index, [_candidate("shared", shared)]) for index in range(1, 99)],
        media=media,
    )

    result = service.select_first_remaining_candidates(task_id)

    assert result["selected_count"] == 98
    assert result["reviewed_count"] == result["total_lines"] == 98
    assert result["all_confirmed"] is True
    queued = service.complete_review(task_id)
    selections = read_json(queued["selection_json"], default={})
    assert len(selections) == 98
    assert {tuple(paths) for paths in selections.values()} == {(str(shared.resolve()),)}

def test_select_first_remaining_api_returns_typed_review_response(
    tmp_path: Path,
    monkeypatch,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    first = media / "first.mp4"
    second = media / "second.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("first", first)]),
            _line(2, [_candidate("first", first), _candidate("second", second)]),
        ],
        media=media,
    )
    monkeypatch.setattr(routes, "workflow_service", service)
    response = TestClient(app).post(
        f"/api/mobile/workflows/{task_id}/review/select-first-remaining"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["selected_count"] == 2
    assert body["selected_line_nums"] == [1, 2]
    assert body["reviewed_count"] == body["total_lines"] == 2
    assert body["all_confirmed"] is True
    assert body["review"]["all_confirmed"] is True


def test_complete_review_accepts_one_batch_and_deletes_each_source_path_once(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    first = media / "first.mp4"
    second = media / "second.mp4"
    trash = media / "trash.mp4"
    for path in (first, second, trash):
        path.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(
                1,
                [
                    _candidate("first", first),
                    _candidate("trash-a", trash),
                ],
            ),
            _line(
                2,
                [
                    _candidate("second", second),
                    _candidate("trash-b", trash),
                ],
            ),
        ],
        media=media,
    )
    task = service.get_task(task_id)
    assert task is not None
    analysis_dir = media / "json"
    analysis_dir.mkdir()
    analysis_json = analysis_dir / "trash.json"
    atomic_write_json(analysis_json, {"file_path": str(trash.resolve())})
    preview_dir = (
        service.output_root
        / task_id
        / "mobile_review_previews_v3"
    )
    preview_dir.mkdir()
    for candidate_id in ("trash-a", "trash-b"):
        cache_name = sha256(candidate_id.encode("utf-8")).hexdigest()[:24]
        (preview_dir / f"{cache_name}.mp4").write_bytes(b"preview")
        atomic_write_json(preview_dir / f"{cache_name}.json", {"candidate_id": candidate_id})

    queued = service.complete_review(
        task_id,
        [
            {"line_num": 1, "candidate_id": "first"},
            {"line_num": 2, "candidate_id": "second"},
        ],
        deletions=[
            {"line_num": 1, "candidate_id": "trash-a"},
            {"line_num": 2, "candidate_id": "trash-b"},
        ],
        confirmed_deletions=True,
        commit_id="offline-review-commit-1",
    )

    assert queued["status"] == "queued"
    assert queued["review_commit_id"] == "offline-review-commit-1"
    assert queued["deleted_candidate_count"] == 1
    assert not trash.exists()
    assert not analysis_json.exists()
    assert read_json(task["review_selections_json"], default={}) == {
        "1": "first",
        "2": "second",
    }
    assert read_json(queued["selection_json"], default={}) == {
        "1": [str(first.resolve())],
        "2": [str(second.resolve())],
    }
    updated_candidates = read_json(task["candidates_json"], default={})
    assert all(
        candidate["candidate_id"] not in {"trash-a", "trash-b"}
        for line in updated_candidates["lines"]
        for candidate in line["candidates"]
    )
    assert not list(preview_dir.iterdir())

    retried = service.complete_review(
        task_id,
        [
            {"line_num": 1, "candidate_id": "first"},
            {"line_num": 2, "candidate_id": "second"},
        ],
        deletions=[
            {"line_num": 1, "candidate_id": "trash-a"},
            {"line_num": 2, "candidate_id": "trash-b"},
        ],
        confirmed_deletions=True,
        commit_id="offline-review-commit-1",
    )
    assert retried["status"] == "queued"
    assert retried["review_commit_id"] == "offline-review-commit-1"

    with pytest.raises(MobileWorkflowError, match="不在候选审核阶段"):
        service.complete_review(
            task_id,
            [
                {"line_num": 1, "candidate_id": "first"},
                {"line_num": 2, "candidate_id": "second"},
            ],
            commit_id="different-commit",
        )


def test_complete_review_batch_validates_everything_before_deleting(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    keep = media / "keep.mp4"
    trash = media / "trash.mp4"
    keep.write_bytes(b"keep")
    trash.write_bytes(b"trash")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("keep", keep), _candidate("trash", trash)]),
            _line(2, [_candidate("keep", keep)]),
        ],
        media=media,
    )
    task = service.get_task(task_id)
    assert task is not None
    before_candidates = read_json(task["candidates_json"], default={})

    with pytest.raises(MobileWorkflowError, match="\u5f85\u5220\u9664"):
        service.complete_review(
            task_id,
            [
                {"line_num": 1, "candidate_id": "trash"},
                {"line_num": 2, "candidate_id": "keep"},
            ],
            deletions=[{"line_num": 1, "candidate_id": "trash"}],
            confirmed_deletions=True,
        )

    assert trash.read_bytes() == b"trash"
    assert read_json(task["candidates_json"], default={}) == before_candidates
    assert read_json(task["review_selections_json"], default={}) == {}
    assert service.get_task(task_id)["status"] == "awaiting_review"


def test_complete_review_batch_keeps_duplicate_source_reuse_compatible(
    tmp_path: Path,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    shared = media / "shared.mp4"
    shared.write_bytes(b"video")
    service, task_id, _ = _seed_review(
        tmp_path,
        [
            _line(1, [_candidate("shared-1", shared)]),
            _line(2, [_candidate("shared-2", shared)]),
        ],
        media=media,
    )

    queued = service.complete_review(
        task_id,
        [
            {"line_num": 1, "candidate_id": "shared-1"},
            {"line_num": 2, "candidate_id": "shared-2"},
        ],
    )

    assert queued["status"] == "queued"
    assert read_json(queued["selection_json"], default={}) == {
        "1": [str(shared.resolve())],
        "2": [str(shared.resolve())],
    }


def test_complete_review_api_accepts_selections_and_deletions_in_one_request(
    tmp_path: Path,
    monkeypatch,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    keep = media / "keep.mp4"
    trash = media / "trash.mp4"
    keep.write_bytes(b"keep")
    trash.write_bytes(b"trash")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("keep", keep), _candidate("trash", trash)])],
        media=media,
    )
    monkeypatch.setattr(routes, "workflow_service", service)
    resumed: list[str] = []
    monkeypatch.setattr(service, "resume_task", lambda value: resumed.append(value))

    client = TestClient(app)
    request_payload = {
        "selections": [{"line_num": 1, "candidate_id": "keep"}],
        "deletions": [{"line_num": 1, "candidate_id": "trash"}],
        "confirmed_deletions": True,
        "commit_id": "phone-offline-commit-1",
    }
    response = client.post(
        f"/api/mobile/workflows/{task_id}/review/complete",
        json=request_payload,
    )

    assert response.status_code == 202
    assert response.json()["task"]["status"] == "queued"
    assert response.json()["task"]["deleted_candidate_count"] == 1
    assert not trash.exists()
    assert resumed == [task_id]

    replay = client.post(
        f"/api/mobile/workflows/{task_id}/review/complete",
        json=request_payload,
    )
    assert replay.status_code == 202
    assert replay.json()["task"]["review_commit_replayed"] is True
    assert resumed == [task_id]


def test_review_commit_detects_task_snapshot_failure_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    keep = media / "keep.mp4"
    trash = media / "trash.mp4"
    keep.write_bytes(b"keep")
    trash.write_bytes(b"trash")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("keep", keep), _candidate("trash", trash)])],
        media=media,
    )
    task = service.get_task(task_id)
    assert task is not None
    original_persist = service._task_store._persist
    failed = False

    def fail_one_strict_persist(value: str, *, strict: bool = False) -> bool:
        nonlocal failed
        if strict and not failed:
            failed = True
            raise OSError("simulated task_state loss")
        return original_persist(value, strict=strict)

    monkeypatch.setattr(service._task_store, "_persist", fail_one_strict_persist)

    with pytest.raises(MobileWorkflowError, match="task_state loss"):
        service.complete_review(
            task_id,
            [{"line_num": 1, "candidate_id": "keep"}],
            deletions=[{"line_num": 1, "candidate_id": "trash"}],
            confirmed_deletions=True,
            commit_id="persist-failure",
        )

    assert trash.read_bytes() == b"trash"
    assert read_json(task["review_selections_json"], default={}) == {}
    assert service.get_task(task_id)["status"] == "awaiting_review"
    assert not (service.output_root / task_id / "review_commit_journal.json").exists()


@pytest.mark.parametrize(
    "crash_phase",
    [
        "staging",
        "candidates_written",
        "review_selections_written",
        "selection_written",
    ],
)
def test_unaccepted_review_journal_rolls_back_every_restart_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    crash_phase: str,
) -> None:
    class SimulatedCrash(BaseException):
        pass

    media = tmp_path / "media"
    media.mkdir()
    keep = media / "keep.mp4"
    trash = media / "trash.mp4"
    keep.write_bytes(b"keep")
    trash.write_bytes(b"trash")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("keep", keep), _candidate("trash", trash)])],
        media=media,
    )
    task = service.get_task(task_id)
    assert task is not None
    original_candidates = read_json(task["candidates_json"], default={})
    original_write = workflow_module.atomic_write_json
    crashed = False

    def crash_at_phase(path, payload, **kwargs):
        nonlocal crashed
        if (
            not crashed
            and Path(path).name == "review_commit_journal.json"
            and isinstance(payload, dict)
            and payload.get("phase") == crash_phase
        ):
            crashed = True
            raise SimulatedCrash(crash_phase)
        return original_write(path, payload, **kwargs)

    monkeypatch.setattr(workflow_module, "atomic_write_json", crash_at_phase)
    with pytest.raises(SimulatedCrash):
        service.complete_review(
            task_id,
            [{"line_num": 1, "candidate_id": "keep"}],
            deletions=[{"line_num": 1, "candidate_id": "trash"}],
            confirmed_deletions=True,
            commit_id=f"crash-{crash_phase}",
        )
    monkeypatch.setattr(workflow_module, "atomic_write_json", original_write)

    restored = MobileWorkflowService(
        service.output_root,
        MobileLibraryBrowser([media]),
    )

    assert trash.read_bytes() == b"trash"
    assert read_json(task["candidates_json"], default={}) == original_candidates
    assert read_json(task["review_selections_json"], default={}) == {}
    assert restored.get_task(task_id)["status"] == "awaiting_review"
    assert not (service.output_root / task_id / "review_commit_journal.json").exists()


def test_accepted_review_commit_finishes_after_crash_and_replays_from_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SimulatedCrash(BaseException):
        pass

    media = tmp_path / "media"
    media.mkdir()
    keep = media / "keep.mp4"
    trash = media / "trash.mp4"
    keep.write_bytes(b"keep")
    trash.write_bytes(b"trash")
    service, task_id, _ = _seed_review(
        tmp_path,
        [_line(1, [_candidate("keep", keep), _candidate("trash", trash)])],
        media=media,
    )
    monkeypatch.setattr(
        service,
        "_finalize_staged_review_deletions",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(SimulatedCrash()),
    )
    submission = [{"line_num": 1, "candidate_id": "keep"}]
    deletions = [{"line_num": 1, "candidate_id": "trash"}]
    with pytest.raises(SimulatedCrash):
        service.complete_review(
            task_id,
            submission,
            deletions=deletions,
            confirmed_deletions=True,
            commit_id="accepted-before-response",
        )

    restored = MobileWorkflowService(
        service.output_root,
        MobileLibraryBrowser([media]),
    )
    recovered = restored.get_task(task_id)
    assert recovered is not None
    assert recovered["status"] == "queued"
    assert recovered["recovery_action"] == "composing"
    assert not trash.exists()
    journal = read_json(
        service.output_root / task_id / "review_commit_journal.json",
        default={},
    )
    assert journal["accepted"] is True
    assert journal["phase"] == "finalized"

    restored._task_store.update_task(
        task_id,
        status="failed",
        phase="failed",
        message="simulated composer failure",
    )
    replay = restored.complete_review(
        task_id,
        submission,
        deletions=deletions,
        confirmed_deletions=True,
        commit_id="accepted-before-response",
    )
    assert replay["review_commit_replayed"] is True
    assert replay["status"] == "queued"
    assert replay["recovery_action"] == "composing"
    assert not trash.exists()

    restored._task_store.update_task(
        task_id,
        status="cancelled",
        phase="cancelled",
        recovery_pending=False,
        recovery_action=None,
    )
    restarted_after_cancel = MobileWorkflowService(
        service.output_root,
        MobileLibraryBrowser([media]),
    )
    cancelled = restarted_after_cancel.get_task(task_id)
    assert cancelled is not None
    assert cancelled["status"] == "cancelled"
    assert cancelled.get("recovery_pending") is False
