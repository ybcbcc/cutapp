from __future__ import annotations

from typing import Any

from core.constants import NETWORK_RETRY_KEYWORDS


def is_retryable_network_failure(reason: str) -> bool:
    reason_lower = str(reason or "").lower()
    return any(keyword.lower() in reason_lower for keyword in NETWORK_RETRY_KEYWORDS)


def compute_review_stats(results: list[dict[str, Any]], failed_items: list[dict[str, Any]]) -> dict[str, float]:
    matched_videos = sum(1 for item in results if item.get("review_label") == "matched")
    unmatched_videos = sum(1 for item in results if item.get("review_label") == "unmatched")
    manual_review_videos = sum(1 for item in results if item.get("review_label") == "manual_review")
    average_score = round(sum(float(item.get("score") or 0) for item in results) / len(results), 2) if results else 0.0
    return {
        "matched_videos": matched_videos,
        "unmatched_videos": unmatched_videos,
        "manual_review_videos": manual_review_videos,
        "average_score": average_score,
        "failed_videos": len(failed_items),
    }


__all__ = ["compute_review_stats", "is_retryable_network_failure"]
