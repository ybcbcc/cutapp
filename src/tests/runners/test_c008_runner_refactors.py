from __future__ import annotations

import balanced_ai_video_review_runner as balanced_runner
import global_network_retry_runner as retry_runner


def test_runner_retry_keyword_wrappers_use_shared_constants():
    assert balanced_runner.is_retryable_network_failure("connection reset by peer")
    assert retry_runner.is_retryable_network_failure("request timed out")
    assert not balanced_runner.is_retryable_network_failure("validation failed")
    assert not retry_runner.is_retryable_network_failure("bad input")


def test_runner_json_wrappers_use_shared_jsonio(tmp_path):
    file_path = tmp_path / "nested" / "payload.json"
    payload = {"ok": True}

    balanced_runner.json_dump(file_path, payload)

    assert retry_runner.json_load(file_path, {}) == payload
    assert balanced_runner.json_load(tmp_path / "missing.json", {"missing": True}) == {"missing": True}


def test_runner_link_or_copy_wrappers_create_targets(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("content", encoding="utf-8")
    balanced_target = tmp_path / "balanced" / "target.txt"
    retry_target = tmp_path / "retry" / "target.txt"

    balanced_runner.link_or_copy(source, balanced_target)
    retry_runner.link_or_copy(source, retry_target)

    assert balanced_target.read_text(encoding="utf-8") == "content"
    assert retry_target.read_text(encoding="utf-8") == "content"


def test_balanced_runner_scan_videos_uses_shared_video_extensions(tmp_path):
    (tmp_path / "clip.mp4").write_text("mp4", encoding="utf-8")
    (tmp_path / "clip.webm").write_text("webm", encoding="utf-8")
    (tmp_path / "clip.txt").write_text("text", encoding="utf-8")
    op_fail = tmp_path / "op_fail"
    op_fail.mkdir()
    (op_fail / "failed.mp4").write_text("failed", encoding="utf-8")

    found = balanced_runner.scan_videos(tmp_path)

    assert [path.name for path in found] == ["clip.mp4", "clip.webm"]

