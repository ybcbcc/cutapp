from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from features.mobile_workflow.api import routes
from features.mobile_workflow.services.library_browser import MobileLibraryBrowser
from features.mobile_workflow.services.workflow_service import MobileWorkflowService
from features.song_alignment.services.song_fetcher import DownloadedSong, SongCandidate


class FullFlowApiService(MobileWorkflowService):
    def __init__(self, output_root: Path, media_root: Path) -> None:
        super().__init__(output_root, MobileLibraryBrowser([media_root]))
        self.media_root = media_root
        self.phase_history: list[str] = []
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            (media_root / name).write_bytes(f"video-{name}".encode())
        self.candidate = SongCandidate(
            source="netease",
            song_id="208902",
            name="红色高跟鞋",
            artist="蔡健雅",
            audio_url="https://example.test/song.mp3",
            lrc_url="https://example.test/song.lrc",
        )

    def _set_phase(self, task_id: str, phase: str, message: str, progress: float) -> None:
        self.phase_history.append(phase)
        super()._set_phase(task_id, phase, message, progress)

    def _resolve_song(self, request: dict) -> SongCandidate:
        return self.candidate

    def _download_song(self, candidate: SongCandidate, request: dict) -> DownloadedSong:
        mp3_path = self.media_root / "song.mp3"
        lrc_path = self.media_root / "song.lrc"
        mp3_path.write_bytes(b"fake-mp3")
        lrc_path.write_text("[00:02.00]怎么会迷上你\n[00:05.00]我在问自己", encoding="utf-8")
        return DownloadedSong(
            candidate,
            mp3_path,
            lrc_path,
            mp3_path.stat().st_size,
            lrc_path.stat().st_size,
        )

    def _build_timeline(self, downloaded: DownloadedSong, request: dict) -> dict:
        return {
            "lines": [
                {
                    "line_num": 1,
                    "text": "怎么会迷上你",
                    "start_time": 1.0,
                    "end_time": 2.0,
                    "segment_type": "lyric",
                    "is_instrumental": False,
                },
                {
                    "line_num": 2,
                    "text": "我在问自己",
                    "start_time": 3.0,
                    "end_time": 5.0,
                    "segment_type": "lyric",
                    "is_instrumental": False,
                },
            ],
            "coverage": {"uncovered_seconds": 0.0},
        }

    def _match_lines(self, lines: list[dict], request: dict) -> dict:
        return {
            "1": {
                "query": "[emotion] 唯美氛围 空镜 开场",
                "items": [
                    {"path": str(self.media_root / "a.mp4"), "score": 0.99},
                    {"path": str(self.media_root / "b.mp4"), "score": 0.91},
                ],
            },
            "2": {
                "query": "[emotion] 心动",
                "items": [
                    {"path": str(self.media_root / "b.mp4"), "score": 0.98},
                    {"path": str(self.media_root / "c.mp4"), "score": 0.90},
                ],
            },
        }

    def _video_duration(self, path: str) -> float:
        return 8.0

    def _song_duration(self, path: Path) -> float:
        return 8.0

    def _compose_video(self, lines: list[dict], selections: dict[str, list[str]]) -> dict:
        path = self.output_root / "composed.mp4"
        path.write_bytes(b"video-only")
        return {"path": str(path)}

    def _mux_song_audio(self, video_path: Path, song_path: Path, output_path: Path) -> None:
        output_path.write_bytes(video_path.read_bytes() + b"+song")

    @staticmethod
    def _transcode_mobile_preview(
        *,
        source_path: Path,
        output_path: Path,
        **_: object,
    ) -> None:
        output_path.write_bytes(b"mobile-preview:" + source_path.read_bytes())


def test_mobile_api_runs_full_workflow_and_selects_first_candidate(
    tmp_path: Path,
    monkeypatch,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FullFlowApiService(tmp_path / "outputs", media_root)
    monkeypatch.setattr(routes, "workflow_service", service)
    monkeypatch.setattr(routes, "library_browser", service.library_browser)
    monkeypatch.setattr(routes, "MOBILE_OUTPUT_ROOT", service.output_root)
    client = TestClient(app)

    start = client.post(
        "/api/mobile/workflows/start",
        json={
            "query": "红色高跟鞋",
            "artist": "蔡健雅",
            "source": "netease",
            "song_id": "208902",
            "video_library_dir": str(media_root),
            "selected_libraries": ["."],
            "candidate_limit": 30,
            "min_gap_seconds": 2.0,
            "beats_per_segment": 4,
            "include_outro": True,
        },
    )
    assert start.status_code == 202
    task_id = start.json()["task_id"]

    lyric_waiting = client.get(f"/api/mobile/workflows/{task_id}").json()
    assert lyric_waiting["status"] == "awaiting_lyrics_review"
    assert lyric_waiting["phase"] == "lyrics_review"
    lyric_review = client.get(f"/api/mobile/workflows/{task_id}/lyrics-review")
    assert lyric_review.status_code == 200
    lyric_lines = lyric_review.json()["lines"]
    assert [line["original_text"] for line in lyric_lines] == ["怎么会迷上你", "我在问自己"]

    invalid = client.post(
        f"/api/mobile/workflows/{task_id}/lyrics-review/complete",
        json={"lines": [{"original_line_num": 1, "segments": ["错误"]}]},
    )
    assert invalid.status_code == 409

    lyric_complete = client.post(
        f"/api/mobile/workflows/{task_id}/lyrics-review/complete",
        json={
            "lines": [
                {
                    "original_line_num": line["original_line_num"],
                    "segments": line["segments"],
                }
                for line in lyric_lines
            ]
        },
    )
    assert lyric_complete.status_code == 202

    segment_waiting = client.get(f"/api/mobile/workflows/{task_id}").json()
    assert segment_waiting["status"] == "awaiting_segment_review"
    assert segment_waiting["phase"] == "segment_review"
    segment_review = client.get(
        f"/api/mobile/workflows/{task_id}/segment-review"
    )
    assert segment_review.status_code == 200
    segment = segment_review.json()
    assert segment["duration_seconds"] == 8.0
    assert segment["start_time"] == 0.0
    assert segment["end_time"] == 8.0
    assert segment["min_duration_seconds"] == 3.0
    assert len(segment["lyrics"]) == 2
    assert segment["audio_url"].endswith(f"/{task_id}/source-audio")
    assert client.get(segment["audio_url"]).content == b"fake-mp3"
    audio_head = client.head(segment["audio_url"])
    assert audio_head.status_code == 200
    assert int(audio_head.headers["content-length"]) == len(b"fake-mp3")
    audio_range = client.get(
        f"{segment['audio_url']}?token=ignored-by-route",
        headers={"Range": "bytes=0-3"},
    )
    assert audio_range.status_code == 206
    assert audio_range.content == b"fake"

    invalid_segment = client.post(
        f"/api/mobile/workflows/{task_id}/segment-review/complete",
        json={"start_time": 2.0, "end_time": 3.0},
    )
    assert invalid_segment.status_code == 409
    segment_complete = client.post(
        f"/api/mobile/workflows/{task_id}/segment-review/complete",
        json={
            "start_time": 0.0,
            "end_time": 8.0,
            "request_id": "api-segment-request-1",
        },
    )
    assert segment_complete.status_code == 202
    assert segment_complete.json()["segment"] == {
        "start_time": 0.0,
        "end_time": 8.0,
        "duration_seconds": 8.0,
    }
    matching_runs = service.phase_history.count("matching")
    segment_replay = client.post(
        f"/api/mobile/workflows/{task_id}/segment-review/complete",
        json={
            "start_time": 0.0,
            "end_time": 8.0,
            "request_id": "api-segment-request-1",
        },
    )
    assert segment_replay.status_code == 202
    assert segment_replay.json()["task"]["segment_commit_replayed"] is True
    assert service.phase_history.count("matching") == matching_runs

    reviewing = client.get(f"/api/mobile/workflows/{task_id}").json()
    assert reviewing["status"] == "awaiting_review"
    assert reviewing["phase"] == "reviewing"
    assert reviewing["progress_percent"] == 68.0
    for key in (
        "lyric_segments_json",
        "timeline_json",
        "alignment_report_json",
        "candidates_json",
        "review_selections_json",
    ):
        assert Path(reviewing[key]).is_file()

    review = client.get(f"/api/mobile/workflows/{task_id}/review").json()
    assert review["total_lines"] == 2
    assert all(line["segment_type"] == "lyric" for line in review["lines"])
    assert all(line["is_instrumental"] is False for line in review["lines"])
    assert all(len(line["candidates"]) == 2 for line in review["lines"])
    assert all("path" not in candidate for line in review["lines"] for candidate in line["candidates"])

    for index, line in enumerate(review["lines"], start=1):
        first = line["candidates"][0]
        preview = client.get(first["video_url"])
        assert preview.status_code == 200
        lock = client.post(
            f"/api/mobile/workflows/{task_id}/review/lock",
            json={"line_num": line["line_num"], "candidate_id": first["candidate_id"]},
        )
        assert lock.status_code == 200
        assert lock.json()["reviewed_count"] == index

    complete = client.post(f"/api/mobile/workflows/{task_id}/review/complete")
    assert complete.status_code == 202
    completed = client.get(f"/api/mobile/workflows/{task_id}").json()
    assert completed["status"] == "completed"
    assert completed["phase"] == "completed"
    assert completed["progress_percent"] == 100.0
    for key in ("selection_json", "compose_path", "final_video_path", "manifest_path"):
        assert Path(completed[key]).is_file()

    candidates_payload = json.loads(Path(completed["candidates_json"]).read_text(encoding="utf-8"))
    selections = json.loads(Path(completed["selection_json"]).read_text(encoding="utf-8"))
    for line in candidates_payload["lines"]:
        assert selections[str(line["line_num"])] == [line["candidates"][0]["path"]]

    manifest = json.loads(Path(completed["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["task_id"] == task_id
    assert manifest["song"]["name"] == "红色高跟鞋"
    assert manifest["selected_libraries"] == ["."]
    assert manifest["final_video_path"] == completed["final_video_path"]
    assert manifest["alignment_report_json"] == completed["alignment_report_json"]
    assert manifest["coverage"] == completed["coverage"]
    assert manifest["composition_summary"] == completed["composition_summary"]
    assert service.phase_history == [
        "validating",
        "downloading",
        "aligning",
        "matching",
        "selecting",
        "composing",
        "muxing",
    ]

    final_video = client.get(f"/api/mobile/workflows/{task_id}/video")
    assert final_video.status_code == 200
    assert final_video.headers["content-type"].startswith("video/mp4")
    assert final_video.content.endswith(b"+song")
    assert client.get("/api/mobile/workflows/latest").json()["task"]["task_id"] == task_id
    assert client.get("/api/mobile/outputs").json()["items"][0]["task_id"] == task_id


def test_latest_workflow_restores_completed_manifest_after_restart(
    tmp_path: Path,
    monkeypatch,
) -> None:
    output_root = tmp_path / "outputs"
    task_id = "abcdef123456"
    task_root = output_root / task_id
    task_root.mkdir(parents=True)
    final_video = task_root / "final.mp4"
    final_video.write_bytes(b"video")
    manifest = {
        "task_id": task_id,
        "status": "completed",
        "song": {"name": "song", "artist": "artist"},
        "final_video_path": str(final_video),
        "finished_at": "2026-07-12T17:47:42",
    }
    (task_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(routes, "workflow_service", MobileWorkflowService(output_root))

    latest = TestClient(app).get("/api/mobile/workflows/latest").json()["task"]

    assert latest["task_id"] == task_id
    assert latest["final_video_url"] == f"/api/mobile/workflows/{task_id}/video"
    assert latest["phase"] == "completed"
    assert latest["progress_percent"] == 100.0
    assert "成片已生成" in latest["message"]
