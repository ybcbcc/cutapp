from __future__ import annotations

from pathlib import Path

from core import paths


def test_path_roots_are_absolute_paths():
    expected_names = [
        "PROJECT_ROOT",
        "SRC_ROOT",
        "REPOSITORY_ROOT",
        "DATA_ROOT",
        "OUTPUT_ROOT",
        "UPLOAD_ROOT",
    ]

    for name in expected_names:
        value = getattr(paths, name)
        assert isinstance(value, Path)
        assert value.is_absolute()


def test_project_root_keeps_current_src_root_semantics():
    assert paths.SRC_ROOT.name == "src"
    assert paths.PROJECT_ROOT == paths.SRC_ROOT
    assert paths.REPOSITORY_ROOT / "src" == paths.SRC_ROOT
    assert (paths.SRC_ROOT / "app.py").is_file()


def test_default_data_and_output_locations_stay_under_src():
    assert paths.DATA_ROOT == paths.SRC_ROOT / "data"
    assert paths.OUTPUT_ROOT == paths.SRC_ROOT / "outputs"
    assert paths.UPLOAD_ROOT == paths.SRC_ROOT / "uploads"
    assert paths.TEMPLATES_ROOT == paths.SRC_ROOT / "templates"
    assert paths.DOCS_ROOT == paths.SRC_ROOT / "docs"

