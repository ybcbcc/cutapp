from __future__ import annotations

import importlib
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = PROJECT_ROOT / "src" / "templates"
API_CLIENT = PROJECT_ROOT / "src" / "web" / "static" / "api_client.js"

RUNTIME_DEPENDENCIES = {
    "cv2",
    "dotenv",
    "easyocr",
    "fastapi",
    "ffmpeg",
    "imageio_ffmpeg",
    "librosa",
    "numpy",
    "pandas",
    "PIL",
    "pydantic",
    "pypinyin",
    "sklearn",
    "soundfile",
    "threadpoolctl",
    "torch",
    "torchaudio",
    "torchvision",
    "tqdm",
    "transformers",
    "transnetv2_pytorch",
    "yaml",
}


def import_app_main_or_skip():
    try:
        return importlib.import_module("app.main")
    except ModuleNotFoundError as exc:
        if exc.name in RUNTIME_DEPENDENCIES:
            pytest.skip(f"runtime dependency is not installed: {exc.name}")
        raise


def test_api_client_static_asset_exposes_shared_request_helpers():
    text = API_CLIENT.read_text(encoding="utf-8")

    assert "window.AppApi" in text
    assert "async function request" in text
    assert "window.fetch(input, init)" in text
    assert "getJson" in text
    assert "postJson" in text


def test_templates_use_shared_api_client_instead_of_direct_fetch():
    for path in TEMPLATES_DIR.glob("*.html"):
        text = path.read_text(encoding="utf-8")

        assert "fetch(" not in text, path.name
        if "window.AppApi.request(" in text:
            assert text.count('/static/api_client.js') == 1, path.name
        else:
            assert "/static/api_client.js" not in text, path.name


def test_app_mounts_static_api_client_asset():
    app_main = import_app_main_or_skip()

    static_routes = [
        route for route in app_main.app.routes if getattr(route, "path", None) == "/static"
    ]

    assert app_main.STATIC_DIR == PROJECT_ROOT / "src" / "web" / "static"
    assert (app_main.STATIC_DIR / "api_client.js").is_file()
    assert len(static_routes) == 1
    assert static_routes[0].name == "static"
