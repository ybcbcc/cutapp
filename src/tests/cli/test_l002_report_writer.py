from __future__ import annotations


import balanced_ai_video_review_runner as balanced_runner
import global_network_retry_runner as retry_runner
from cli.shared import report_writer


def test_report_writer_round_trips_nested_json(tmp_path):
    report_path = tmp_path / "nested" / "report.json"
    payload = {"ok": True, "items": [1, 2, 3]}

    assert report_writer.write_report(report_path, payload) == report_path
    assert report_writer.load_report(report_path, {}) == payload


def test_report_writer_legacy_json_helpers_keep_runner_behavior(tmp_path):
    report_path = tmp_path / "legacy" / "report.json"
    payload = {"status": "success"}

    assert report_writer.json_dump(report_path, payload) is None
    assert report_writer.json_load(report_path, {}) == payload
    assert report_writer.json_load(tmp_path / "missing.json", {"missing": True}) == {"missing": True}


def test_report_writer_returns_default_for_invalid_json(tmp_path):
    report_path = tmp_path / "broken.json"
    report_path.write_text("{not json", encoding="utf-8")

    assert report_writer.load_report(report_path, {"fallback": True}) == {"fallback": True}


def test_runners_share_report_writer_json_helpers():
    assert balanced_runner.json_load is report_writer.json_load
    assert balanced_runner.json_dump is report_writer.json_dump
    assert retry_runner.json_load is report_writer.json_load
    assert retry_runner.json_dump is report_writer.json_dump
