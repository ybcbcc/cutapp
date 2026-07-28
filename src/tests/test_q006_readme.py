from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
README = PROJECT_ROOT / "src" / "README.md"


def test_readme_documents_current_app_startup_entrypoints():
    text = README.read_text(encoding="utf-8")

    assert "python -m pip install -r src\\requirements.txt" in text
    assert "python -m uvicorn app:app --reload --app-dir src" in text
    assert "python -m uvicorn app.main:app --reload" in text
    assert "http://127.0.0.1:8000/docs" in text


def test_readme_documents_current_project_layers_and_modules():
    text = README.read_text(encoding="utf-8")

    for path in [
        "src/app/main.py",
        "src/app/router_registry.py",
        "src/web/pages.py",
        "src/web/static/api_client.js",
        "src/features/<feature>/api",
        "src/core/",
        "src/cli/shared/",
    ]:
        assert path in text

    for feature in [
        "features.video_analysis",
        "features.embedding_match",
        "features.song_alignment",
        "features.material_delete",
        "features.video_segmentation",
        "features.bad_sample_detection",
        "features.subtitle_detection",
        "features.video_clustering",
        "features.cluster_review",
        "features.ai_video_review",
        "features.mp4_flatten_move",
    ]:
        assert feature in text


def test_readme_documents_page_aliases_and_test_commands():
    text = README.read_text(encoding="utf-8")

    for route in [
        "/video_analysis",
        "/video_json_match",
        "/video_delete",
        "/video_segmentation",
    ]:
        assert route in text

    assert "python -m pytest" in text
    assert "python -m pytest src\\tests" in text
