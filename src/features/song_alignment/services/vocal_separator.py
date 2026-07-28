from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from core.model_cache import demucs_cache_dir


DEFAULT_DEMUCS_MODEL = "htdemucs"
VOCAL_SEPARATION_ENABLED_ENV = "VOCAL_SEPARATION_ENABLED"
DEMUCS_MODEL_ENV = "DEMUCS_MODEL"
DEMUCS_MODEL_REPOSITORY_ENV = "DEMUCS_MODEL_REPOSITORY"
DEMUCS_DEVICE_ENV = "DEMUCS_DEVICE"
TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD_ENV = "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"


class VocalSeparationError(RuntimeError):
    pass


@dataclass(frozen=True)
class VocalSeparationResult:
    path: Path
    reused: bool
    engine: str = "demucs"


CommandRunner = Callable[..., subprocess.CompletedProcess]
_SEPARATION_LOCK = threading.Lock()


def _enabled(env: dict[str, str] | os._Environ[str]) -> bool:
    value = str(env.get(VOCAL_SEPARATION_ENABLED_ENV, "1") or "1").strip().casefold()
    return value not in {"0", "false", "no", "off"}


def _demucs_available() -> bool:
    return importlib.util.find_spec("demucs") is not None


def _configured_repository(env: dict[str, str] | os._Environ[str]) -> Path | None:
    configured = str(env.get(DEMUCS_MODEL_REPOSITORY_ENV) or "").strip()
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_dir() else None
    return None


def _find_generated_vocals(root: Path, audio_stem: str) -> Path | None:
    candidates = [path for path in root.rglob("vocals.wav") if path.is_file()]
    exact = [path for path in candidates if path.parent.name.casefold() == audio_stem.casefold()]
    if not exact:
        return None
    return max(exact, key=lambda path: path.stat().st_mtime_ns)


def _cache_path(
    root: Path,
    source: Path,
    env: dict[str, str] | os._Environ[str],
) -> Path:
    source_identity = os.path.normcase(str(source.resolve())).encode("utf-8")
    source_key = hashlib.sha256(source_identity).hexdigest()[:16]
    repository = _configured_repository(env)
    configuration = "|".join(
        (
            str(env.get(DEMUCS_MODEL_ENV) or DEFAULT_DEMUCS_MODEL).strip(),
            os.path.normcase(str(repository.resolve())) if repository else "",
            str(env.get(DEMUCS_DEVICE_ENV) or "").strip().casefold(),
        )
    ).encode("utf-8")
    configuration_key = hashlib.sha256(configuration).hexdigest()[:10]
    return root / f"{source.stem}.{source_key}.{configuration_key}.vocals.wav"


def _build_command(
    audio_path: Path,
    output_dir: Path,
    *,
    env: dict[str, str] | os._Environ[str],
    python_executable: str,
) -> list[str]:
    model = str(env.get(DEMUCS_MODEL_ENV) or DEFAULT_DEMUCS_MODEL).strip()
    command = [
        python_executable,
        "-m",
        "demucs",
        "--two-stems",
        "vocals",
        "--name",
        model,
        "--out",
        str(output_dir),
    ]
    repository = _configured_repository(env)
    if repository is not None:
        command.extend(["--repo", str(repository)])
    device = str(env.get(DEMUCS_DEVICE_ENV) or "").strip()
    if device:
        command.extend(["--device", device])
    command.append(str(audio_path))
    return command


def separate_vocals(
    audio_path: str | Path,
    *,
    cache_dir: str | Path | None = None,
    env: dict[str, str] | os._Environ[str] | None = None,
    runner: CommandRunner = subprocess.run,
    python_executable: str | None = None,
) -> VocalSeparationResult:
    """Return a cached vocals-only WAV, using Demucs when regeneration is needed."""

    source = Path(audio_path).expanduser().resolve()
    if not source.is_file():
        raise VocalSeparationError("歌曲音频不存在，无法提取人声")
    environment = os.environ if env is None else env
    if not _enabled(environment):
        raise VocalSeparationError("人声提取已通过环境变量关闭")
    if not _demucs_available():
        raise VocalSeparationError("当前 Python 未安装 Demucs，已回退原始混音")

    root = Path(cache_dir) if cache_dir else source.parent / ".alignment"
    root = root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    cached = _cache_path(root, source, environment)
    if cached.is_file() and cached.stat().st_size > 32 * 1024 and cached.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        return VocalSeparationResult(cached, reused=True)

    with _SEPARATION_LOCK:
        if cached.is_file() and cached.stat().st_size > 32 * 1024 and cached.stat().st_mtime_ns >= source.stat().st_mtime_ns:
            return VocalSeparationResult(cached, reused=True)
        work_root = root / "demucs_work"
        work_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="run-", dir=work_root) as run_dir:
            run_root = Path(run_dir)
            command = _build_command(
                source,
                run_root,
                env=environment,
                python_executable=python_executable or sys.executable,
            )
            process_env = os.environ.copy()
            process_env.update({str(key): str(value) for key, value in environment.items()})
            process_env["TORCH_HOME"] = str(demucs_cache_dir(process_env))
            # PyTorch 2.6 changed torch.load's default to weights_only=True.
            # Demucs checkpoints contain trusted Demucs model classes and still
            # require the legacy loader, so scope the compatibility override to
            # this child process instead of weakening loading application-wide.
            process_env[TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD_ENV] = "1"
            completed = runner(
                command,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=process_env,
            )
            if int(getattr(completed, "returncode", 1)) != 0:
                details = str(getattr(completed, "stderr", "") or "").strip()[-800:]
                raise VocalSeparationError(f"Demucs 人声提取失败: {details or '未知错误'}")
            generated = _find_generated_vocals(run_root, source.stem)
            if generated is None or generated.stat().st_size <= 32 * 1024:
                raise VocalSeparationError("Demucs 没有生成有效的人声轨")
            temporary = cached.with_name(f".{cached.name}.{uuid.uuid4().hex}.tmp")
            try:
                shutil.copy2(generated, temporary)
                os.replace(temporary, cached)
            finally:
                temporary.unlink(missing_ok=True)
        return VocalSeparationResult(cached, reused=False)


__all__: Sequence[str] = (
    "DEMUCS_DEVICE_ENV",
    "DEMUCS_MODEL_ENV",
    "DEMUCS_MODEL_REPOSITORY_ENV",
    "DEFAULT_DEMUCS_MODEL",
    "VOCAL_SEPARATION_ENABLED_ENV",
    "VocalSeparationError",
    "VocalSeparationResult",
    "separate_vocals",
)
