from __future__ import annotations

import json

from api.ai_video_review.services import review_service as review_module
from api.ai_video_review.services.review_service import AIVideoReviewService
from api.vedio_analysis.services import doubao_summary


def test_doubao_parse_summary_keeps_legacy_behavior() -> None:
    assert doubao_summary.parse_summary({"choices": [{"message": {"content": " summary "}}]}) == "summary"
    assert doubao_summary.parse_summary({"output_text": " fallback "}) == "fallback"
    assert doubao_summary.parse_summary({}) is None


def test_doubao_line_analysis_debug_parses_fenced_json(monkeypatch) -> None:
    def fake_do_request(url, api_key, body, protocol="chat_completions"):
        return {
            "choices": [
                {
                    "message": {
                        "content": '```json\n{"type": "object", "keyword": "sky"}\n```'
                    }
                }
            ]
        }

    monkeypatch.setattr(doubao_summary, "_do_request", fake_do_request)

    result = doubao_summary.analyze_line_with_context_debug(
        "line",
        "context",
        model_id="model",
        api_key="secret",
        base_url="https://ark.example/chat",
    )

    assert result["parsed_result"] == {"type": "object", "keyword": "sky"}
    assert result["error"] == ""


def test_ai_video_review_single_video_parses_fenced_json(tmp_path, monkeypatch) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_text("video", encoding="utf-8")
    frame_path = tmp_path / "frame.jpg"
    frame_path.write_text("frame", encoding="utf-8")
    service = AIVideoReviewService()

    monkeypatch.setattr(review_module, "extract_frames", lambda *args, **kwargs: [(str(frame_path), 0.0)])
    monkeypatch.setattr(review_module, "get_video_duration", lambda path: 12.345)
    monkeypatch.setattr(
        service,
        "_call_review_ai",
        lambda image_paths, model_id, api_key, base_url, protocol: {
            "choices": [
                {
                    "message": {
                        "content": "```json\n"
                        + json.dumps(
                            {
                                "review_label": "matched",
                                "score": 91,
                                "reason_summary": "nice",
                                "reasons": ["good"],
                                "risk_flags": [],
                                "style_tags": ["soft"],
                            }
                        )
                        + "\n```"
                    }
                }
            ]
        },
    )

    result = service._review_single_video(
        video_path=video_path,
        source_dir=tmp_path,
        frames_root=tmp_path / "frames",
        model_id="model",
        api_key="secret",
        base_url="https://ark.example/coding/v3",
        protocol="responses",
        score_threshold=80,
    )

    assert result["review_label"] == "matched"
    assert result["score"] == 91
    assert result["duration"] == 12.345
    assert result["reason_summary"] == "nice"
    assert result["reasons"] == ["good"]
    assert result["style_tags"] == ["soft"]
