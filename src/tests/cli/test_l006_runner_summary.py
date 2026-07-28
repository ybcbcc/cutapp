from __future__ import annotations

import balanced_ai_video_review_runner as balanced_runner
import global_network_retry_runner as retry_runner
from cli.shared.review_summary import compute_review_stats, is_retryable_network_failure


def test_runner_network_failure_helpers_use_shared_summary_impl():
    assert balanced_runner.is_retryable_network_failure is is_retryable_network_failure
    assert retry_runner.is_retryable_network_failure is is_retryable_network_failure
    assert is_retryable_network_failure("connection reset by peer")
    assert is_retryable_network_failure("request timed out")
    assert not is_retryable_network_failure("validation failed")


def test_runner_compute_stats_aliases_use_shared_summary_impl():
    assert balanced_runner.compute_stats is compute_review_stats
    assert retry_runner.compute_stats is compute_review_stats


def test_compute_review_stats_preserves_runner_summary_fields():
    results = [
        {"review_label": "matched", "score": 95},
        {"review_label": "unmatched", "score": "80"},
        {"review_label": "manual_review", "score": None},
    ]
    failed_items = [{"video_path": "failed.mp4"}]

    assert compute_review_stats(results, failed_items) == {
        "matched_videos": 1,
        "unmatched_videos": 1,
        "manual_review_videos": 1,
        "average_score": 58.33,
        "failed_videos": 1,
    }


def test_compute_review_stats_handles_empty_results():
    assert compute_review_stats([], [{"video_path": "failed.mp4"}]) == {
        "matched_videos": 0,
        "unmatched_videos": 0,
        "manual_review_videos": 0,
        "average_score": 0.0,
        "failed_videos": 1,
    }
