from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from core.model_cache import MODEL_CACHE_ENV
from features.song_alignment.services import vocal_separator
from features.song_alignment.services.vocal_separator import (
    VocalSeparationError,
    separate_vocals,
)


@pytest.fixture(autouse=True)
def _isolated_model_cache(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path / "models"))


def test_vocal_separator_generates_atomic_cache_and_reuses_it(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "song.mp3"
    source.write_bytes(b"audio")
    calls = []
    monkeypatch.setattr(vocal_separator, "_demucs_available", lambda: True)
    runner_kwargs = []

    def fake_runner(command, **kwargs):
        calls.append(command)
        runner_kwargs.append(kwargs)
        output_root = Path(command[command.index("--out") + 1])
        generated = output_root / "htdemucs" / source.stem / "vocals.wav"
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_bytes(b"v" * (33 * 1024))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    first = separate_vocals(
        source,
        cache_dir=tmp_path / "cache",
        env={"DEMUCS_MODEL": "htdemucs"},
        runner=fake_runner,
        python_executable="python-test",
    )
    second = separate_vocals(
        source,
        cache_dir=tmp_path / "cache",
        env={"DEMUCS_MODEL": "htdemucs"},
        runner=fake_runner,
        python_executable="python-test",
    )

    assert first.path.is_file()
    assert first.reused is False
    assert second.path == first.path
    assert second.reused is True
    assert len(calls) == 1
    assert calls[0][:3] == ["python-test", "-m", "demucs"]
    assert runner_kwargs[0]["env"]["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] == "1"
    assert runner_kwargs[0]["env"]["TORCH_HOME"] == str(tmp_path / "models" / "demucs")


def test_vocal_separator_can_be_disabled_without_importing_demucs(tmp_path: Path) -> None:
    source = tmp_path / "song.mp3"
    source.write_bytes(b"audio")

    with pytest.raises(VocalSeparationError, match="关闭"):
        separate_vocals(
            source,
            env={"VOCAL_SEPARATION_ENABLED": "0"},
            runner=lambda *_args, **_kwargs: pytest.fail("runner must not execute"),
        )


def test_vocal_separator_never_reuses_another_songs_cache_or_demucs_output(
    tmp_path: Path,
    monkeypatch,
) -> None:
    first_source = tmp_path / "first" / "song.mp3"
    second_source = tmp_path / "second" / "song.mp3"
    first_source.parent.mkdir()
    second_source.parent.mkdir()
    first_source.write_bytes(b"first audio")
    second_source.write_bytes(b"second audio")
    cache_dir = tmp_path / "shared-cache"
    calls: list[list[str]] = []
    monkeypatch.setattr(vocal_separator, "_demucs_available", lambda: True)

    def fake_runner(command, **_kwargs):
        calls.append(command)
        output_root = Path(command[command.index("--out") + 1])
        if len(calls) == 1:
            generated = output_root / "htdemucs" / first_source.stem / "vocals.wav"
            generated.parent.mkdir(parents=True, exist_ok=True)
            generated.write_bytes(b"1" * (33 * 1024))
        else:
            stale = output_root / "htdemucs" / "another-song" / "vocals.wav"
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_bytes(b"x" * (33 * 1024))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    first = separate_vocals(
        first_source,
        cache_dir=cache_dir,
        env={"DEMUCS_MODEL": "htdemucs"},
        runner=fake_runner,
    )

    with pytest.raises(VocalSeparationError, match="没有生成有效"):
        separate_vocals(
            second_source,
            cache_dir=cache_dir,
            env={"DEMUCS_MODEL": "htdemucs"},
            runner=fake_runner,
        )

    assert len(calls) == 2
    assert first.path.read_bytes().startswith(b"1")
    assert first.path.name != f"{second_source.stem}.vocals.wav"


def test_vocal_separator_cache_changes_with_demucs_configuration(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "song.mp3"
    source.write_bytes(b"audio")
    calls: list[list[str]] = []
    monkeypatch.setattr(vocal_separator, "_demucs_available", lambda: True)

    def fake_runner(command, **_kwargs):
        calls.append(command)
        output_root = Path(command[command.index("--out") + 1])
        model = command[command.index("--name") + 1]
        generated = output_root / model / source.stem / "vocals.wav"
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_bytes(b"v" * (33 * 1024))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    first = separate_vocals(
        source,
        cache_dir=tmp_path / "cache",
        env={"DEMUCS_MODEL": "htdemucs", "DEMUCS_DEVICE": "cpu"},
        runner=fake_runner,
    )
    second = separate_vocals(
        source,
        cache_dir=tmp_path / "cache",
        env={"DEMUCS_MODEL": "htdemucs_ft", "DEMUCS_DEVICE": "cpu"},
        runner=fake_runner,
    )

    assert len(calls) == 2
    assert first.path != second.path
    assert second.reused is False
