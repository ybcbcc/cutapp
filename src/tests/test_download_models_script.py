from __future__ import annotations

import importlib.util
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "download_models.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("cutapp_download_models", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_download_profiles_expose_core_all_and_full_alias() -> None:
    script = _load_script()

    assert script.selected_models("core") == ("bert", "wav2vec2", "whisper")
    assert script.selected_models("all") == (
        "bert",
        "wav2vec2",
        "whisper",
        "clip",
        "easyocr",
        "demucs",
    )
    assert script.selected_models("full") == script.selected_models("all")


def test_download_profile_invokes_only_selected_lazy_downloaders(monkeypatch) -> None:
    script = _load_script()
    calls: list[str] = []
    monkeypatch.setattr(
        script,
        "MODEL_DOWNLOADERS",
        {
            name: (lambda selected=name: calls.append(selected))
            for name in script.ALL_MODELS
        },
    )

    script.download_profile("core")

    assert calls == ["bert", "wav2vec2", "whisper"]


def test_cli_accepts_deployment_arguments_without_downloading(
    tmp_path: Path,
    monkeypatch,
) -> None:
    script = _load_script()
    captured: list[str] = []
    monkeypatch.setattr(script, "download_profile", captured.append)

    result = script.main(
        ["--cache-dir", str(tmp_path / "models"), "--profile", "full"]
    )

    assert result == 0
    assert captured == ["full"]
    assert (tmp_path / "models").is_dir()


def test_cli_returns_nonzero_on_download_failure(tmp_path: Path, monkeypatch) -> None:
    script = _load_script()

    def fail(_profile: str) -> None:
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(script, "download_profile", fail)

    assert (
        script.main(["--cache-dir", str(tmp_path / "models"), "--profile", "core"])
        == 1
    )
