from __future__ import annotations

import json

import pytest

from api.vedio_analysis.api import routes as video_routes
from api.vedio_analysis.services import analyzer
from api.vedio_analysis.services import video_analysis_service as service
from core.ai import (
    ARK_CODING_BASE_URL,
    ARK_MODEL_ID,
    ARK_PROTOCOL_CHAT_COMPLETIONS,
    ARK_PROTOCOL_RESPONSES,
    ArkProviderError,
)


def _json(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


def _strict_env() -> dict[str, str]:
    return {
        "ARK_MODEL_ID": ARK_MODEL_ID,
        "ARK_API_KEY": "test-secret",
        "ARK_BASE_URL": ARK_CODING_BASE_URL,
        "ARK_PROTOCOL": ARK_PROTOCOL_RESPONSES,
    }


def _strict_config() -> service.ArkVisionConfig:
    return service.ArkVisionConfig(
        model_id=ARK_MODEL_ID,
        api_key="test-secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
    )


def _install_strict_env(monkeypatch) -> None:
    for key, value in _strict_env().items():
        monkeypatch.setenv(key, value)


def test_video_analysis_service_normalizes_interval_and_requires_all_strict_fields() -> None:
    assert service.normalize_vision_interval(None) == 0.5
    assert service.normalize_vision_interval(1.0) == 0.5
    assert service.normalize_vision_interval(2.5) == 2.5

    assert service.load_ark_vision_config({}) is None
    assert service.load_ark_vision_config(
        {"ARK_MODEL_ID": ARK_MODEL_ID, "ARK_API_KEY": "test-secret"}
    ) is None
    assert service.load_ark_vision_config(_strict_env()) == _strict_config()


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("ARK_MODEL_ID", "doubao-lite", "ARK_MODEL_ID"),
        ("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3", "ARK_BASE_URL"),
        ("ARK_PROTOCOL", ARK_PROTOCOL_CHAT_COMPLETIONS, "ARK_PROTOCOL"),
    ],
)
def test_video_analysis_config_rejects_low_end_or_legacy_ark_values(
    key: str,
    value: str,
    message: str,
) -> None:
    env = _strict_env()
    env[key] = value

    with pytest.raises(ValueError, match=message):
        service.load_ark_vision_config(env)


def test_analyze_video_file_writes_saved_path_and_passes_all_strict_config(tmp_path) -> None:
    video_path = tmp_path / "clip.mp4"
    output_dir = tmp_path / "outputs" / "video"
    video_path.write_text("video", encoding="utf-8")
    calls = {}

    def fake_analyze(
        path: str,
        model_id: str,
        api_key: str,
        base_url: str,
        protocol: str,
        interval: float,
    ) -> dict:
        calls.update(
            {
                "path": path,
                "model_id": model_id,
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
                "interval": interval,
            }
        )
        return {"summary": "ok", "file_path": path}

    result = service.analyze_video_file(
        video_path,
        interval=1.0,
        config=_strict_config(),
        output_dir=output_dir,
        analyze=fake_analyze,
    )

    expected_json = output_dir / "clip.json"
    assert calls == {
        "path": str(video_path),
        "model_id": ARK_MODEL_ID,
        "api_key": "test-secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
        "interval": 0.5,
    }
    assert result["saved_path"] == str(expected_json)
    assert json.loads(expected_json.read_text(encoding="utf-8")) == {
        "summary": "ok",
        "file_path": str(video_path),
    }


def test_analyze_video_file_fails_fast_on_provider_error(tmp_path) -> None:
    video_path = tmp_path / "clip.mp4"
    output_dir = tmp_path / "outputs" / "video"
    video_path.write_text("video", encoding="utf-8")

    def fail_provider(*args, **kwargs):
        raise ArkProviderError("remote model unavailable")

    with pytest.raises(ArkProviderError, match="remote model unavailable"):
        service.analyze_video_file(
            video_path,
            config=_strict_config(),
            output_dir=output_dir,
            analyze=fail_provider,
        )

    assert not (output_dir / "clip.json").exists()


def test_visual_analyzer_does_not_convert_provider_failure_into_local_result(
    tmp_path,
    monkeypatch,
) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"video")
    frame_path = tmp_path / "frame.jpg"
    frame_path.write_bytes(b"image")
    monkeypatch.setattr(analyzer, "extract_frames", lambda *args, **kwargs: [(str(frame_path), 0.0)])
    monkeypatch.setattr(analyzer, "get_video_duration", lambda _: 1.0)

    def fail_provider(*args, **kwargs):
        raise ArkProviderError("vision request failed")

    monkeypatch.setattr(analyzer, "call_doubao_vision", fail_provider)

    with pytest.raises(ArkProviderError, match="vision request failed"):
        analyzer.analyze_video_vision(
            str(video_path),
            ARK_MODEL_ID,
            "test-secret",
            ARK_CODING_BASE_URL,
            ARK_PROTOCOL_RESPONSES,
        )


def test_visual_analyzer_rejects_empty_frames_before_remote_call(
    tmp_path,
    monkeypatch,
) -> None:
    video_path = tmp_path / "empty.mp4"
    video_path.write_bytes(b"video")
    remote_called = False
    monkeypatch.setattr(analyzer, "extract_frames", lambda *args, **kwargs: [])

    def fail_remote(*args, **kwargs):
        nonlocal remote_called
        remote_called = True
        raise AssertionError("remote model must not receive a request without images")

    monkeypatch.setattr(analyzer, "call_doubao_vision", fail_remote)

    with pytest.raises(RuntimeError, match="未能从视频中提取有效画面"):
        analyzer.analyze_video_vision(
            str(video_path),
            ARK_MODEL_ID,
            "test-secret",
            ARK_CODING_BASE_URL,
            ARK_PROTOCOL_RESPONSES,
        )

    assert remote_called is False


def test_analyze_video_batch_fails_fast_when_strict_config_is_missing(
    tmp_path,
    monkeypatch,
) -> None:
    (tmp_path / "a.mp4").write_text("a", encoding="utf-8")
    for key in _strict_env():
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(service.VideoAnalysisServiceError, match="ARK_MODEL_ID.*ARK_PROTOCOL"):
        service.analyze_video_batch(tmp_path)


def test_video_analyze_path_route_preserves_success_shape(tmp_path, monkeypatch) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_text("video", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    _install_strict_env(monkeypatch)

    def fake_analyze(path, model_id, api_key, base_url, protocol, interval):
        return {
            "summary": "ok",
            "file_path": path,
            "model_id": model_id,
            "api_key": api_key,
            "base_url": base_url,
            "protocol": protocol,
            "interval": interval,
        }

    monkeypatch.setattr(service, "analyze_video_vision", fake_analyze)

    response = video_routes.api_video_analyze_path(str(video_path), interval=1.0)
    body = _json(response)

    assert response.status_code == 200
    assert body["summary"] == "ok"
    assert body["file_path"] == str(video_path)
    assert body["model_id"] == ARK_MODEL_ID
    assert body["api_key"] == "test-secret"
    assert body["base_url"] == ARK_CODING_BASE_URL
    assert body["protocol"] == ARK_PROTOCOL_RESPONSES
    assert body["interval"] == 0.5
    assert body["saved_path"] == str(tmp_path / "outputs" / "video" / "clip.json")


def test_video_analyze_path_route_reports_provider_failure_directly(tmp_path, monkeypatch) -> None:
    video_path = tmp_path / "clip.mp4"
    video_path.write_text("video", encoding="utf-8")
    _install_strict_env(monkeypatch)

    def fail_provider(*args, **kwargs):
        raise ArkProviderError("volcengine unavailable")

    monkeypatch.setattr(service, "analyze_video_vision", fail_provider)

    response = video_routes.api_video_analyze_path(str(video_path))

    assert response.status_code == 500
    assert _json(response) == {"error": "volcengine unavailable"}


def test_video_analyze_path_route_preserves_validation_error_statuses(tmp_path, monkeypatch) -> None:
    unsupported = tmp_path / "clip.txt"
    unsupported.write_text("text", encoding="utf-8")
    _install_strict_env(monkeypatch)

    missing_response = video_routes.api_video_analyze_path(str(tmp_path / "missing.mp4"))
    unsupported_response = video_routes.api_video_analyze_path(str(unsupported))

    for key in _strict_env():
        monkeypatch.delenv(key, raising=False)
    video_path = tmp_path / "clip.mp4"
    video_path.write_text("video", encoding="utf-8")
    missing_config_response = video_routes.api_video_analyze_path(str(video_path))

    assert missing_response.status_code == 404
    assert unsupported_response.status_code == 400
    assert missing_config_response.status_code == 400
    assert _json(missing_response) == {"error": service.MISSING_FILE_ERROR}
    assert _json(unsupported_response) == {"error": service.UNSUPPORTED_VIDEO_ERROR}
    assert "ARK_MODEL_ID" in _json(missing_config_response)["error"]
    assert "ARK_PROTOCOL" in _json(missing_config_response)["error"]
