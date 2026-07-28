from __future__ import annotations

import sys
import types
from pathlib import Path

from core.media import ffmpeg as media_ffmpeg
from utils import ffmpeg as legacy_ffmpeg


class _CompletedProcess:
    def __init__(self, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = 0


def test_get_ffmpeg_exe_uses_imageio_ffmpeg(monkeypatch) -> None:
    fake_module = types.SimpleNamespace(get_ffmpeg_exe=lambda: "fake-ffmpeg")
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", fake_module)

    assert media_ffmpeg.get_ffmpeg_exe() == "fake-ffmpeg"


def test_legacy_utils_ffmpeg_reexports_core_media_functions() -> None:
    assert legacy_ffmpeg.get_ffmpeg_exe is media_ffmpeg.get_ffmpeg_exe
    assert legacy_ffmpeg.get_ffprobe_exe is media_ffmpeg.get_ffprobe_exe
    assert legacy_ffmpeg.extract_frames is media_ffmpeg.extract_frames
    assert legacy_ffmpeg.get_video_duration is media_ffmpeg.get_video_duration


def test_get_ffprobe_exe_prefers_sibling_executable(tmp_path, monkeypatch) -> None:
    ffmpeg_path = tmp_path / "ffmpeg.exe"
    ffprobe_path = tmp_path / "ffprobe.exe"
    ffmpeg_path.write_text("", encoding="utf-8")
    ffprobe_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(media_ffmpeg, "get_ffmpeg_exe", lambda: str(ffmpeg_path))

    assert media_ffmpeg.get_ffprobe_exe() == str(ffprobe_path)


def test_get_video_duration_reads_ffprobe_stdout(monkeypatch) -> None:
    monkeypatch.setattr(media_ffmpeg, "get_ffprobe_exe", lambda: "ffprobe")

    def fake_run(cmd, capture_output=False, text=False, check=False, stdout=None, stderr=None):
        assert cmd[0] == "ffprobe"
        return _CompletedProcess(stdout=b"12.5\n")

    monkeypatch.setattr(media_ffmpeg.subprocess, "run", fake_run)

    assert media_ffmpeg.get_video_duration("video.mp4") == 12.5


def test_get_video_duration_falls_back_to_ffmpeg_stderr(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(media_ffmpeg, "get_ffprobe_exe", lambda: "ffprobe")
    monkeypatch.setattr(media_ffmpeg, "get_ffmpeg_exe", lambda: "ffmpeg")

    def fake_run(cmd, capture_output=False, text=False, check=False, stdout=None, stderr=None):
        calls.append(cmd[0])
        if cmd[0] == "ffprobe":
            raise RuntimeError("ffprobe unavailable")
        return _CompletedProcess(stderr=b"Duration: 00:01:02.50, start: 0.000000")

    monkeypatch.setattr(media_ffmpeg.subprocess, "run", fake_run)

    assert media_ffmpeg.get_video_duration("video.mp4") == 62.5
    assert calls == ["ffprobe", "ffmpeg"]


def test_extract_frames_uses_ffmpeg_and_returns_timestamps(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(media_ffmpeg, "get_ffmpeg_exe", lambda: "ffmpeg")

    def fake_run(cmd, check=False, capture_output=False):
        pattern = Path(cmd[-1])
        (pattern.parent / "frame_00001.jpg").write_text("1", encoding="utf-8")
        (pattern.parent / "frame_00002.jpg").write_text("2", encoding="utf-8")
        return _CompletedProcess()

    monkeypatch.setattr(media_ffmpeg.subprocess, "run", fake_run)

    frames = media_ffmpeg.extract_frames("video.mp4", str(tmp_path), interval_sec=1.5, width=320)

    assert frames == [
        (str(tmp_path / "frame_00001.jpg"), 0.0),
        (str(tmp_path / "frame_00002.jpg"), 1.5),
    ]
