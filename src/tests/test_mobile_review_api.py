import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from core.fs.jsonio import atomic_write_json
from features.mobile_workflow.api import routes
from features.mobile_workflow.services.library_browser import MobileLibraryBrowser
from features.mobile_workflow.services.workflow_service import MobileWorkflowService


def _seed_review_task(tmp_path: Path, monkeypatch) -> tuple[TestClient, str, list[dict]]:
    monkeypatch.setenv("MOBILE_AUTH_ENABLED", "false")
    media = tmp_path / "media"
    media.mkdir()
    clips = []
    for index in range(2):
        path = media / f"clip-{index}.mp4"
        path.write_bytes(f"video-{index}".encode())
        clips.append(
            {
                "candidate_id": f"candidate-{index}",
                "path": str(path),
                "name": path.name,
                "score": 0.9 - index / 10,
                "duration": 4.0,
                "required_duration": 3.0,
                "speed": 1.25,
                "mode": "crop",
            }
        )
    browser = MobileLibraryBrowser([media])
    service = MobileWorkflowService(tmp_path / "outputs", browser)
    task_id = service.create_task(
        {
            "query": "测试",
            "source": "netease",
            "song_id": "1",
            "video_library_dir": str(media),
            "selected_libraries": ["."],
        }
    )
    task_dir = service.output_root / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    candidates_path = task_dir / "candidates.json"
    review_path = task_dir / "review_selections.json"
    timeline_path = task_dir / "timeline.json"
    lines = [
        {"line_num": 1, "text": "第一句", "start_time": 0.0, "end_time": 3.0},
        {"line_num": 2, "text": "第二句", "start_time": 3.0, "end_time": 6.0},
    ]
    atomic_write_json(
        candidates_path,
        {
            "lines": [
                {**line, "query": "[emotion] 测试", "candidates": [dict(clips[index])]} for index, line in enumerate(lines)
            ]
        },
    )
    atomic_write_json(review_path, {})
    atomic_write_json(timeline_path, lines)
    service._task_store.update_task(
        task_id,
        status="awaiting_review",
        phase="reviewing",
        total_lines=2,
        candidates_json=str(candidates_path),
        review_selections_json=str(review_path),
        timeline_json=str(timeline_path),
    )
    monkeypatch.setattr(
        service,
        "_transcode_mobile_preview",
        lambda *, source_path, output_path, **_: output_path.write_bytes(
            b"preview:" + source_path.read_bytes()
        ),
    )
    monkeypatch.setattr(service, "resume_task", lambda _: None)
    monkeypatch.setattr(routes, "workflow_service", service)
    monkeypatch.setattr(routes, "library_browser", browser)
    return TestClient(app), task_id, clips


def test_review_api_hides_paths_streams_candidates_and_gates_compose(tmp_path: Path, monkeypatch):
    client, task_id, clips = _seed_review_task(tmp_path, monkeypatch)

    review_response = client.get(f"/api/mobile/workflows/{task_id}/review")
    assert review_response.status_code == 200
    review = review_response.json()
    assert review["total_lines"] == 2
    assert review["candidate_limit"] == 30
    assert "path" not in review["lines"][0]["candidates"][0]
    assert review["lines"][0]["candidates"][0]["video_url"].endswith(
        "candidate-0/video?preview=v3"
    )
    assert review["lines"][0]["candidates"][0]["video_bytes"] == 0
    assert review["lines"][0]["candidates"][0]["source_video_bytes"] == len(b"video-0")
    assert review["lines"][0]["candidates"][0]["preview_version"] == 3

    candidate_video_url = review["lines"][0]["candidates"][0]["video_url"]
    expected_preview = b"preview:video-0"
    video_response = client.get(candidate_video_url)
    assert video_response.status_code == 200
    assert video_response.content == expected_preview
    assert video_response.headers["cache-control"] == "private, max-age=86400"
    assert video_response.headers["x-cutpilot-preview-version"] == "3"
    assert "content-disposition" not in video_response.headers
    assert video_response.headers["accept-ranges"] == "bytes"
    assert int(video_response.headers["content-length"]) == len(expected_preview)
    assert video_response.headers["etag"]
    assert video_response.headers["last-modified"]

    head_response = client.head(candidate_video_url)
    assert head_response.status_code == 200
    assert head_response.content == b""
    assert head_response.headers["accept-ranges"] == "bytes"
    assert int(head_response.headers["content-length"]) == len(expected_preview)
    assert head_response.headers["etag"] == video_response.headers["etag"]
    assert head_response.headers["last-modified"] == video_response.headers["last-modified"]

    range_response = client.get(candidate_video_url, headers={"Range": "bytes=1-3"})
    assert range_response.status_code == 206
    assert range_response.content == expected_preview[1:4]
    assert range_response.headers["content-range"] == (
        f"bytes 1-3/{len(expected_preview)}"
    )
    assert int(range_response.headers["content-length"]) == 3

    matching_if_range = client.get(
        candidate_video_url,
        headers={
            "Range": "bytes=1-3",
            "If-Range": video_response.headers["etag"],
        },
    )
    assert matching_if_range.status_code == 206
    assert matching_if_range.content == expected_preview[1:4]

    matching_date_if_range = client.get(
        candidate_video_url,
        headers={
            "Range": "bytes=1-3",
            "If-Range": video_response.headers["last-modified"],
        },
    )
    assert matching_date_if_range.status_code == 206
    assert matching_date_if_range.content == expected_preview[1:4]

    changed_source_response = client.get(
        candidate_video_url,
        headers={
            "Range": "bytes=1-3",
            "If-Range": '"different-version"',
        },
    )
    assert changed_source_response.status_code == 200
    assert changed_source_response.content == expected_preview

    range_past_eof = client.get(
        candidate_video_url,
        headers={"Range": f"bytes={len(expected_preview)}-"},
    )
    assert range_past_eof.status_code == 416
    assert range_past_eof.headers["content-range"] in {
        f"*/{len(expected_preview)}",
        f"bytes */{len(expected_preview)}",
    }

    first_lock = client.post(
        f"/api/mobile/workflows/{task_id}/review/lock",
        json={"line_num": 1, "candidate_id": "candidate-0"},
    )
    assert first_lock.status_code == 200
    assert first_lock.json()["reviewed_count"] == 1
    incomplete = client.post(f"/api/mobile/workflows/{task_id}/review/complete")
    assert incomplete.status_code == 409
    assert "未确认" in incomplete.json()["detail"]

    second_lock = client.post(
        f"/api/mobile/workflows/{task_id}/review/lock",
        json={"line_num": 2, "candidate_id": "candidate-1"},
    )
    assert second_lock.json()["all_confirmed"] is True
    complete = client.post(f"/api/mobile/workflows/{task_id}/review/complete")
    assert complete.status_code == 202
    assert complete.json()["task"]["status"] == "queued"
    selections = json.loads(Path(complete.json()["task"]["selection_json"]).read_text(encoding="utf-8"))
    assert selections["1"] == [clips[0]["path"]]
    assert selections["2"] == [clips[1]["path"]]


def test_library_browser_api_uses_mapped_root(tmp_path: Path, monkeypatch):
    client, _, _ = _seed_review_task(tmp_path, monkeypatch)
    media = tmp_path / "media"
    child = media / "selected-library"
    child.mkdir()
    (child / "nested.mp4").write_bytes(b"video")

    browse = client.get("/api/mobile/library/browse", params={"path": str(media)})
    assert browse.status_code == 200
    assert browse.json()["children"][0]["name"] == "selected-library"
    sources = client.get("/api/mobile/library/sources", params={"path": str(media)})
    assert sources.status_code == 200
    assert {item["id"] for item in sources.json()["sources"]} == {".", "selected-library"}
    default = client.get("/api/mobile/library/default")
    assert default.status_code == 200
    assert default.json()["path"] == str(media.resolve())
    assert set(default.json()["available_libraries"]) == {".", "selected-library"}
    assert default.json()["selected_libraries"] == []
    assert default.json()["root_locked"] is True
    outside = client.get("/api/mobile/library/browse", params={"path": str(tmp_path)})
    assert outside.status_code == 400
