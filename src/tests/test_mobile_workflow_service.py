from __future__ import annotations

import json
from pathlib import Path

import pytest

from features.mobile_workflow.services.library_browser import MobileLibraryBrowser
from features.mobile_workflow.services.workflow_service import (
    AWAITING_LYRICS_REVIEW_STATUS,
    AWAITING_REVIEW_STATUS,
    AWAITING_SEGMENT_REVIEW_STATUS,
    MobileWorkflowError,
    MobileWorkflowService,
)
from features.song_alignment.services.song_fetcher import DownloadedSong, SongCandidate


class FakeMobileWorkflowService(MobileWorkflowService):
    def __init__(self, output_root: Path, media_root: Path) -> None:
        super().__init__(output_root, MobileLibraryBrowser([media_root]))
        self.media_root = media_root
        self.composed_lines: list[dict] = []
        self.composed_selections: dict[str, list[str]] = {}
        for name in ("a.mp4", "b.mp4"):
            (media_root / name).write_bytes(b"fake-video")
        self.candidate = SongCandidate(
            source="netease",
            song_id="song-1",
            name="测试歌曲",
            artist="测试歌手",
            audio_url="https://example.test/song.mp3",
            lrc_url="https://example.test/song.lrc",
        )
        self.downloaded_candidate = self.candidate
        self.download_attempts = 1

    def _resolve_song(self, request: dict) -> SongCandidate:
        return self.candidate

    def _download_song(self, candidate: SongCandidate, request: dict) -> DownloadedSong:
        mp3_path = self.media_root / "song.mp3"
        lrc_path = self.media_root / "song.lrc"
        mp3_path.write_bytes(b"fake mp3")
        lrc_path.write_text("[00:01.00]测试歌词", encoding="utf-8")
        return DownloadedSong(
            self.downloaded_candidate,
            mp3_path,
            lrc_path,
            mp3_path.stat().st_size,
            lrc_path.stat().st_size,
            attempts=self.download_attempts,
        )

    def _build_timeline(self, downloaded: DownloadedSong, request: dict) -> dict:
        return {
            "lines": [
                {
                    "line_num": 1,
                    "text": "测试歌词一",
                    "start_time": 1.0,
                    "end_time": 2.0,
                    "segment_type": "lyric",
                    "is_instrumental": False,
                },
                {
                    "line_num": 2,
                    "text": "测试歌词二",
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
                "query": "[action] 节奏",
                "items": [{"path": str(self.media_root / "a.mp4"), "score": 0.9}],
            },
            "2": {
                "query": "[emotion] 测试",
                "items": [{"path": str(self.media_root / "b.mp4"), "score": 0.8}],
            },
        }

    def _video_duration(self, path: str) -> float:
        return 8.0

    def _song_duration(self, path: Path) -> float:
        return 8.0

    def _compose_video(self, lines: list[dict], selections: dict[str, list[str]]) -> dict:
        path = self.media_root / "composed.mp4"
        self.composed_lines = [dict(line) for line in lines]
        self.composed_selections = {str(key): list(value) for key, value in selections.items()}
        path.write_bytes(b"video-only")
        return {"path": str(path)}

    def _mux_song_audio(self, video_path: Path, song_path: Path, output_path: Path) -> None:
        output_path.write_bytes(video_path.read_bytes() + b"+song")


def request_data(video_library: Path) -> dict:
    return {
        "query": "测试歌曲",
        "artist": "测试歌手",
        "source": "netease",
        "song_id": "song-1",
        "video_library_dir": str(video_library),
        "selected_libraries": ["."],
        "candidate_limit": 30,
        "min_gap_seconds": 2.0,
        "beats_per_segment": 4,
        "include_outro": True,
    }


def advance_full_song_to_candidate_review(
    service: FakeMobileWorkflowService,
    task_id: str,
) -> None:
    waiting = service.get_task(task_id)
    assert waiting is not None
    assert waiting["status"] == AWAITING_SEGMENT_REVIEW_STATUS
    service.confirm_segment_review(task_id, 0.0, 8.0)
    service.continue_after_segment(task_id)


def test_segment_confirmation_drops_sub_tenth_second_boundary_fragment(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    queued = service.confirm_segment_review(
        task_id,
        1.95,
        5.0,
        request_id="segment-boundary-1",
    )

    timeline = json.loads(Path(queued["timeline_json"]).read_text(encoding="utf-8"))
    assert len(timeline) == 1
    assert timeline[0]["source_line_num"] == 2
    assert timeline[0]["end_time"] - timeline[0]["start_time"] >= 0.1
    MobileWorkflowService._validate_segment_timeline(
        timeline,
        queued["segment_duration_seconds"],
    )


def test_segment_request_id_replay_is_stable_and_conflict_is_rejected(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    first = service.confirm_segment_review(
        task_id,
        0.0,
        8.0,
        request_id="segment-request-1",
    )
    timeline_before = Path(first["timeline_json"]).read_bytes()
    replay = service.confirm_segment_review(
        task_id,
        0.0,
        8.0,
        request_id="segment-request-1",
    )

    assert replay["segment_commit_replayed"] is True
    assert replay["segment_request_id"] == "segment-request-1"
    assert Path(first["timeline_json"]).read_bytes() == timeline_before
    with pytest.raises(MobileWorkflowError, match="同一个片段提交编号"):
        service.confirm_segment_review(
            task_id,
            0.0,
            7.0,
            request_id="segment-request-1",
        )


def test_matching_and_composition_checkpoints_are_queued_for_restart_recovery(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    output_root = tmp_path / "outputs"
    service = FakeMobileWorkflowService(output_root, media_root)
    matching_task_id = service.create_task(request_data(media_root))
    service.run_task(matching_task_id)
    service.confirm_segment_review(
        matching_task_id,
        0.0,
        8.0,
        request_id="segment-restart-1",
    )

    restored_matching = FakeMobileWorkflowService(output_root, media_root)
    matching = restored_matching.get_task(matching_task_id)
    assert matching is not None
    assert matching["status"] == "queued"
    assert matching["recovery_action"] == "matching"
    assert restored_matching.claim_recovery(matching_task_id) == "matching"
    assert restored_matching.claim_recovery(matching_task_id) is None

    composing_task_id = restored_matching.create_task(request_data(media_root))
    restored_matching._task_store.update_task(
        composing_task_id,
        status="running",
        phase="muxing",
        selection_json=str(output_root / composing_task_id / "selections.json"),
    )
    restored_composing = FakeMobileWorkflowService(output_root, media_root)
    composing = restored_composing.get_task(composing_task_id)
    assert composing is not None
    assert composing["status"] == "queued"
    assert composing["recovery_action"] == "composing"
    assert restored_composing.claim_recovery(composing_task_id) == "composing"


def test_review_resume_claim_consumes_pending_recovery_claim(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service._task_store.update_task(
        task_id,
        status="queued",
        phase="composing",
        review_resume_dispatched=False,
        recovery_pending=True,
        recovery_action="composing",
    )

    assert service.claim_review_resume(task_id) is True
    claimed = service.get_task(task_id)
    assert claimed is not None
    assert claimed["review_resume_dispatched"] is True
    assert claimed["recovery_pending"] is False
    assert claimed["recovery_action"] is None
    assert service.claim_recovery(task_id) is None
    assert service.claim_review_resume(task_id) is False


def test_composition_recovery_claim_blocks_later_review_resume_claim(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service._task_store.update_task(
        task_id,
        status="queued",
        phase="composing",
        review_resume_dispatched=False,
        recovery_pending=True,
        recovery_action="composing",
    )

    assert service.claim_recovery(task_id) == "composing"
    claimed = service.get_task(task_id)
    assert claimed is not None
    assert claimed["review_resume_dispatched"] is True
    assert service.claim_review_resume(task_id) is False
    assert service.claim_recovery(task_id) is None


def test_mobile_timeline_uses_raw_lrc_vocal_audio_and_hybrid_diagnostics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from features.mobile_workflow.services import workflow_service as workflow_module

    media_root = tmp_path / "media"
    media_root.mkdir()
    mp3_path = media_root / "song.mp3"
    lrc_path = media_root / "song.lrc"
    mp3_path.write_bytes(b"mp3")
    raw_lrc = b"[00:01.00]love transfer"
    lrc_path.write_bytes(raw_lrc)
    candidate = SongCandidate(
        source="netease",
        song_id="song-1",
        name="test song",
        artist="test artist",
        audio_url="https://example.test/song.mp3",
        lrc_url="https://example.test/song.lrc",
    )
    downloaded = DownloadedSong(
        candidate,
        mp3_path,
        lrc_path,
        mp3_path.stat().st_size,
        lrc_path.stat().st_size,
    )
    service = MobileWorkflowService(tmp_path / "outputs")
    monkeypatch.setattr(service, "_convert_mp3_to_wav_bytes", lambda _path: b"original-wav")
    monkeypatch.setattr(
        service,
        "_prepare_alignment_vocals",
        lambda _path: (b"vocals-wav", {"engine": "demucs", "reused": True, "warning": None}),
    )
    captured = {}

    class FakeHybrid:
        aligned_lines = [(1, "love", 1.0, 2.0), (2, "transfer", 2.0, 3.0)]

        @staticmethod
        def public_summary():
            return {"engine": "ctc_whisper_energy_hybrid", "warnings": []}

    def fake_align_lrc(wav_bytes, lrc_bytes, **kwargs):
        captured["align"] = (wav_bytes, lrc_bytes, kwargs)
        return FakeHybrid()

    monkeypatch.setattr(workflow_module, "align_lrc", fake_align_lrc)

    result = service._build_timeline(downloaded, request_data(media_root))

    assert captured["align"] == (
        b"original-wav",
        raw_lrc,
        {"vocal_wav_bytes": b"vocals-wav"},
    )
    assert [line["text"] for line in result["lines"]] == ["love", "transfer"]
    assert all(line["segment_type"] == "lyric" for line in result["lines"])
    assert all(line["is_instrumental"] is False for line in result["lines"])
    assert result["coverage"]["timeline_mode"] == "lyrics_only"
    assert result["coverage"]["generated_segments"] == 0
    assert result["coverage"]["alignment"]["engine"] == "ctc_whisper_energy_hybrid"
    assert result["coverage"]["alignment"]["vocal_separation"]["engine"] == "demucs"


def test_mobile_workflow_waits_for_review_then_resumes_and_persists_output(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)

    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    task = service.get_task(task_id)
    assert task is not None
    assert task["status"] == AWAITING_SEGMENT_REVIEW_STATUS
    segment_review = service.get_segment_review(task_id)
    assert segment_review["duration_seconds"] == 8.0
    assert segment_review["start_time"] == 0.0
    assert segment_review["end_time"] == 8.0
    assert [line["text"] for line in segment_review["lyrics"]] == [
        "测试歌词一",
        "测试歌词二",
    ]
    service.confirm_segment_review(task_id, 1.0, 6.0)
    service.continue_after_segment(task_id)
    task = service.get_task(task_id)
    assert task is not None
    assert task["status"] == AWAITING_REVIEW_STATUS
    assert task["phase"] == "reviewing"
    assert task["progress_percent"] == 68.0
    assert not (media_root / "composed.mp4").exists()
    timeline = json.loads(Path(task["timeline_json"]).read_text(encoding="utf-8"))
    assert all(line["is_instrumental"] is False for line in timeline)
    alignment_report = json.loads(
        Path(task["alignment_report_json"]).read_text(encoding="utf-8")
    )
    assert alignment_report["status"] == "completed"
    assert alignment_report["task_id"] == task_id
    assert alignment_report["timeline"] == {
        "line_count": 2,
        "instrumental_segment_count": 0,
    }
    assert alignment_report["coverage"] == {"uncovered_seconds": 0.0}

    review = service.get_review(task_id)
    assert review["total_lines"] == 2
    assert "path" not in review["lines"][0]["candidates"][0]
    with pytest.raises(MobileWorkflowError, match="未确认"):
        service.complete_review(task_id)

    for line in review["lines"]:
        candidate_id = line["candidates"][0]["candidate_id"]
        service.lock_candidate(task_id, line["line_num"], candidate_id)
    queued = service.complete_review(task_id)
    assert queued["status"] == "queued"
    service.resume_task(task_id)

    completed = service.get_task(task_id)
    assert completed is not None
    assert completed["status"] == "completed"
    assert Path(completed["final_video_path"]).read_bytes().endswith(b"+song")
    assert [(line["start_time"], line["end_time"]) for line in service.composed_lines] == [
        (0.0, 2.0),
        (2.0, 5.0),
    ]
    assert all(line["is_instrumental"] is False for line in service.composed_lines)
    assert completed["composition_summary"]["composition_duration"] == 5.0
    assert completed["composition_summary"]["generated_instrumental_segments"] == 0
    assert Path(completed["composition_timeline_json"]).is_file()
    manifest = json.loads(Path(completed["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["selected_libraries"] == ["."]
    assert manifest["alignment_report_json"] == completed["alignment_report_json"]
    assert manifest["coverage"] == {"uncovered_seconds": 0.0}
    assert manifest["composition_summary"] == completed["composition_summary"]
    assert manifest["compose_duration"] == 8.0
    assert service.list_recent_outputs()[0]["task_id"] == task_id


def test_segment_review_survives_backend_restart(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    output_root = tmp_path / "outputs"
    service = FakeMobileWorkflowService(output_root, media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    restored = FakeMobileWorkflowService(output_root, media_root)
    task = restored.get_task(task_id)
    assert task is not None
    assert task["status"] == AWAITING_SEGMENT_REVIEW_STATUS
    assert restored.get_segment_review(task_id)["lyrics"][0]["text"] == "测试歌词一"


def test_mux_uses_selected_audio_range_without_modifying_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from features.mobile_workflow.services import workflow_service as workflow_module

    service = MobileWorkflowService(tmp_path / "outputs")
    task_id = service.create_task({})
    task_dir = service.output_root / task_id
    video = task_dir / "video.mp4"
    song = task_dir / "song.mp3"
    output = task_dir / "final.mp4"
    video.write_bytes(b"video")
    song.write_bytes(b"original-song")
    service._task_store.update_task(
        task_id,
        segment_start_seconds=1.5,
        segment_duration_seconds=4.0,
    )
    captured: list[str] = []

    def fake_run(command, **_kwargs):
        captured.extend(command)
        Path(command[-1]).write_bytes(b"muxed")

    monkeypatch.setattr(workflow_module, "get_ffmpeg_exe", lambda: "ffmpeg")
    monkeypatch.setattr(workflow_module.subprocess, "run", fake_run)

    service._mux_song_audio(video, song, output)

    assert output.read_bytes() == b"muxed"
    assert song.read_bytes() == b"original-song"
    assert captured[captured.index("-ss") + 1] == "1.500"
    assert captured[captured.index("-t") + 1] == "4.000"


def test_review_payload_reuses_file_metadata_until_selections_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)
    advance_full_song_to_candidate_review(service, task_id)

    original_resolved_path = service._resolved_path
    resolved_calls = 0

    def counted_resolved_path(value):
        nonlocal resolved_calls
        resolved_calls += 1
        return original_resolved_path(value)

    monkeypatch.setattr(service, "_resolved_path", counted_resolved_path)

    first = service.get_review(task_id)
    first_call_count = resolved_calls
    second = service.get_review(task_id)

    assert first == second
    assert first_call_count > 0
    assert resolved_calls == first_call_count

    candidate = first["lines"][0]["candidates"][0]
    service.lock_candidate(task_id, 1, candidate["candidate_id"])

    assert resolved_calls > first_call_count + 1


def test_mobile_workflow_persists_alignment_failure_report(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)

    def fail_alignment(_downloaded, _request):
        raise MobileWorkflowError(
            "whisper mapped coverage 34.0% is below required 80%"
        )

    service._build_timeline = fail_alignment
    task_id = service.create_task(request_data(media_root))

    service.run_task(task_id)

    failed = service.get_task(task_id)
    assert failed is not None
    assert failed["status"] == "failed"
    report = json.loads(
        Path(failed["alignment_report_json"]).read_text(encoding="utf-8")
    )
    assert report["status"] == "failed"
    assert report["error_type"] == "MobileWorkflowError"
    assert report["error"] == "whisper mapped coverage 34.0% is below required 80%"


def test_mobile_workflow_pauses_for_manual_lyric_boundaries_before_alignment(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    payload = request_data(media_root)
    payload["review_lyric_segments"] = True

    task_id = service.create_task(payload)
    service.run_task(task_id)

    waiting = service.get_task(task_id)
    assert waiting is not None
    assert waiting["status"] == AWAITING_LYRICS_REVIEW_STATUS
    assert waiting["phase"] == "lyrics_review"
    review = service.get_lyrics_review(task_id)
    assert review["lines"][0]["original_text"] == "测试歌词"
    assert "".join(review["lines"][0]["segments"]) == "测试歌词"

    with pytest.raises(MobileWorkflowError, match="字符与原歌词不一致"):
        service.confirm_lyrics_review(
            task_id,
            [{"original_line_num": 1, "segments": ["错误", "歌词"]}],
        )

    queued = service.confirm_lyrics_review(
        task_id,
        [{"original_line_num": 1, "segments": ["测", "试歌词"]}],
    )
    assert queued["status"] == "queued"
    assert queued["request"]["_lyric_segments_by_line"] == {"1": ["测", "试歌词"]}

    service.continue_after_lyrics(task_id)
    reviewing = service.get_task(task_id)
    assert reviewing is not None
    assert reviewing["status"] == AWAITING_SEGMENT_REVIEW_STATUS
    assert reviewing["phase"] == "segment_review"


def test_mobile_workflow_keeps_selected_identity_after_refreshed_download(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    service.downloaded_candidate = SongCandidate(
        source=service.candidate.source,
        song_id=service.candidate.song_id,
        name=service.candidate.name,
        artist=service.candidate.artist,
        audio_url="https://example.test/refreshed.mp3",
        lrc_url="https://example.test/refreshed.lrc",
    )
    service.download_attempts = 2

    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    task = service.get_task(task_id)
    assert task is not None
    assert task["song"]["source"] == service.candidate.source
    assert task["song"]["song_id"] == service.candidate.song_id
    assert any("歌曲版本保持不变" in item for item in task["logs"])
    assert not any("自动换源" in item for item in task["logs"])

def test_composition_uses_reviewed_lyrics_to_cover_intro_long_interlude_and_outro():
    lines = [
        {"line_num": 1, "text": "???", "start_time": 5.0, "end_time": 7.0},
        {"line_num": 2, "text": "???", "start_time": 10.0, "end_time": 12.0},
        {"line_num": 3, "text": "???", "start_time": 30.0, "end_time": 33.0},
    ]
    selections = {"1": ["a.mp4"], "2": ["b.mp4"], "3": ["c.mp4"]}
    durations = {"a.mp4": 4.0, "b.mp4": 4.0, "c.mp4": 5.0}

    composition, expanded, summary = MobileWorkflowService._build_composition_timeline(
        lines,
        selections,
        40.0,
        durations.__getitem__,
    )

    assert [(line["start_time"], line["end_time"]) for line in composition] == [
        (0.0, 10.0),
        (10.0, 30.0),
        (30.0, 40.0),
    ]
    assert sum(line["end_time"] - line["start_time"] for line in composition) == 40.0
    assert [len(expanded[str(index)]) for index in (1, 2, 3)] == [2, 4, 2]
    assert all(line["segment_type"] == "lyric" for line in composition)
    assert all(line["is_instrumental"] is False for line in composition)
    assert all(
        line["composition_source"] == "reviewed_lyric_video_gap_extension"
        for line in composition
    )
    assert summary == {
        "mode": "reviewed_lyrics_cover_song_timeline",
        "song_duration": 40.0,
        "composition_duration": 40.0,
        "source_line_count": 3,
        "composition_line_count": 3,
        "generated_instrumental_segments": 0,
        "auto_repeated_clips": 5,
    }
    assert [line["start_time"] for line in lines] == [5.0, 10.0, 30.0]


def test_composition_duration_guard_allows_frame_error_but_rejects_short_video():
    MobileWorkflowService._validate_composition_duration(19.86, 20.0)
    with pytest.raises(MobileWorkflowError, match="短于原曲"):
        MobileWorkflowService._validate_composition_duration(19.84, 20.0)


def test_review_candidates_filter_duration_deduplicate_and_limit_to_thirty(tmp_path: Path):
    service = MobileWorkflowService(tmp_path / "outputs")
    lines = [{"line_num": 1, "text": "歌词", "start_time": 0, "end_time": 10}]
    items = [{"path": str(tmp_path / "short.mp4"), "score": 1.0}]
    items.extend(
        {"path": str(tmp_path / f"valid-{index}.mp4"), "score": 0.9 - index / 1000}
        for index in range(35)
    )
    items.append(dict(items[1]))
    durations = {str(tmp_path / "short.mp4"): 7.49}
    durations.update({str(tmp_path / f"valid-{index}.mp4"): 8.0 + index for index in range(35)})

    payload = service._build_review_candidates(
        lines,
        {"1": {"items": items}},
        durations.__getitem__,
        limit=30,
    )

    candidates = payload["lines"][0]["candidates"]
    assert len(candidates) == 30
    assert all(item["duration"] >= 7.5 for item in candidates)
    assert len({item["candidate_id"] for item in candidates}) == 30
    assert candidates[0]["speed"] == 0.8
    assert candidates[-1]["mode"] == "crop"


def test_review_candidates_reject_line_without_duration_qualified_video(tmp_path: Path):
    service = MobileWorkflowService(tmp_path / "outputs")
    lines = [{"line_num": 3, "start_time": 0, "end_time": 4}]
    matches = {"3": {"items": [{"path": str(tmp_path / "short.mp4")} ]}}

    with pytest.raises(MobileWorkflowError, match="第 3 段"):
        service._build_review_candidates(lines, matches, lambda _: 2.9)


def test_lock_rejects_candidate_from_another_line(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)
    advance_full_song_to_candidate_review(service, task_id)
    review = service.get_review(task_id)

    wrong_id = review["lines"][1]["candidates"][0]["candidate_id"]
    with pytest.raises(MobileWorkflowError, match="不属于"):
        service.lock_candidate(task_id, 1, wrong_id)


def test_cancel_while_awaiting_review_is_immediate(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    service.run_task(task_id)

    assert service.cancel_task(task_id) is True
    task = service.get_task(task_id)
    assert task is not None
    assert task["status"] == "cancelled"


def test_cancel_requested_before_run_stops_before_download(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    service = FakeMobileWorkflowService(tmp_path / "outputs", media_root)
    task_id = service.create_task(request_data(media_root))
    assert service.cancel_task(task_id) is True

    service.run_task(task_id)

    task = service.get_task(task_id)
    assert task is not None
    assert task["status"] == "cancelled"
    assert not (media_root / "song.mp3").exists()


def test_selected_library_is_required_and_validated(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    (media_root / "clip.mp4").write_bytes(b"video")
    service = MobileWorkflowService(tmp_path / "outputs", MobileLibraryBrowser([media_root]))
    payload = request_data(media_root)
    payload["selected_libraries"] = []

    with pytest.raises(MobileWorkflowError, match="至少选择"):
        service._validate_request(payload)
    payload["selected_libraries"] = ["../outside"]
    with pytest.raises(MobileWorkflowError, match="无效"):
        service._validate_request(payload)


@pytest.mark.parametrize(
    ("requested", "expected_limit", "expected_pool"),
    [
        (None, 30, 90),
        (1, 1, 30),
        (7, 7, 30),
        (20, 20, 60),
        (30, 30, 90),
    ],
)
def test_candidate_limit_is_configurable_with_default_thirty(
    tmp_path: Path,
    requested: int | None,
    expected_limit: int,
    expected_pool: int,
):
    media_root = tmp_path / "media"
    media_root.mkdir()
    (media_root / "clip.mp4").write_bytes(b"video")
    service = MobileWorkflowService(tmp_path / "outputs", MobileLibraryBrowser([media_root]))
    payload = request_data(media_root)
    if requested is None:
        payload.pop("candidate_limit")
    else:
        payload["candidate_limit"] = requested

    normalized = service._validate_request(payload)

    assert normalized["candidate_limit"] == expected_limit
    assert normalized["match_pool_size"] == expected_pool


def test_review_task_state_survives_service_restart(tmp_path: Path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    clip = media_root / "clip.mp4"
    clip.write_bytes(b"video")
    output_root = tmp_path / "outputs"
    browser = MobileLibraryBrowser([media_root])
    service = MobileWorkflowService(output_root, browser)
    task_id = service.create_task(request_data(media_root))
    task_dir = output_root / task_id
    timeline_path = task_dir / "timeline.json"
    candidates_path = task_dir / "candidates.json"
    selections_path = task_dir / "review_selections.json"
    timeline_path.write_text(
        json.dumps([{"line_num": 1, "text": "line"}]),
        encoding="utf-8",
    )
    candidates_path.write_text(
        json.dumps(
            {
                "version": 1,
                "candidate_limit": 30,
                "lines": [
                    {
                        "line_num": 1,
                        "text": "line",
                        "candidates": [
                            {"candidate_id": "clip", "path": str(clip)}
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    selections_path.write_text(json.dumps({"1": "clip"}), encoding="utf-8")
    service._task_store.update_task(
        task_id,
        status=AWAITING_REVIEW_STATUS,
        phase="reviewing",
        timeline_json=str(timeline_path),
        candidates_json=str(candidates_path),
        review_selections_json=str(selections_path),
        reviewed_lines=1,
        total_lines=1,
    )

    restored = MobileWorkflowService(output_root, browser)

    task = restored.get_task()
    assert task is not None
    assert task["task_id"] == task_id
    assert task["status"] == AWAITING_REVIEW_STATUS
    assert task["reviewed_lines"] == 1
    assert (task_dir / "task_state.json").is_file()


def test_latest_orphaned_review_is_recovered_without_rematching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    media_root = tmp_path / "media"
    media_root.mkdir()
    clip = media_root / "clip.mp4"
    clip.write_bytes(b"video")
    song_dir = tmp_path / "song"
    song_dir.mkdir()
    mp3_path = song_dir / "song.mp3"
    lrc_path = song_dir / "song.lrc"
    mp3_path.write_bytes(b"audio")
    lrc_path.write_text("[00:01.00]line", encoding="utf-8")
    monkeypatch.setattr(
        "features.mobile_workflow.services.workflow_service.candidate_output_paths",
        lambda _candidate: (mp3_path, lrc_path),
    )
    output_root = tmp_path / "outputs"
    task_dir = output_root / "012345abcdef"
    task_dir.mkdir(parents=True)
    (task_dir / "timeline.json").write_text(
        json.dumps([{"line_num": 1, "text": "line"}]),
        encoding="utf-8",
    )
    (task_dir / "candidates.json").write_text(
        json.dumps(
            {
                "version": 1,
                "candidate_limit": 30,
                "lines": [
                    {
                        "line_num": 1,
                        "text": "line",
                        "candidates": [
                            {"candidate_id": "clip", "path": str(clip)}
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "review_selections.json").write_text(
        json.dumps({"1": "clip"}),
        encoding="utf-8",
    )
    (task_dir / "alignment_report.json").write_text(
        json.dumps(
            {
                "song": {
                    "source": "netease",
                    "song_id": "song-1",
                    "name": "song",
                    "artist": "artist",
                },
                "coverage": {"timeline_mode": "lyrics_only"},
            }
        ),
        encoding="utf-8",
    )

    service = MobileWorkflowService(
        output_root,
        MobileLibraryBrowser([media_root]),
    )

    task = service.get_task()
    assert task is not None
    assert task["task_id"] == "012345abcdef"
    assert task["status"] == AWAITING_REVIEW_STATUS
    assert task["reviewed_lines"] == 1
    assert task["request"]["video_library_dir"] == str(media_root.resolve())
    assert task["mp3_path"] == str(mp3_path)
    assert (task_dir / "task_state.json").is_file()
