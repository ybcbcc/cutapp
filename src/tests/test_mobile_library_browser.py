from pathlib import Path

import pytest

from features.mobile_workflow.services import library_browser as library_module
from features.mobile_workflow.services.library_browser import (
    DEFAULT_MATERIAL_LIBRARY,
    MobileLibraryBrowser,
    MobileLibraryError,
    configured_library_roots,
)


def test_browse_maps_root_children_and_parent_without_leaving_root(tmp_path: Path):
    root = tmp_path / "library"
    nested = root / "travel" / "day-one"
    nested.mkdir(parents=True)
    (root / "root.mp4").write_bytes(b"video")
    (nested / "clip.mov").write_bytes(b"video")
    browser = MobileLibraryBrowser([root])

    root_payload = browser.browse()
    assert root_payload["path"] == str(root.resolve())
    assert root_payload["parent_path"] is None
    assert root_payload["direct_video_count"] == 1
    assert root_payload["children"][0]["name"] == "travel"

    child_payload = browser.browse(root / "travel")
    assert child_payload["parent_path"] == str(root.resolve())
    assert child_payload["children"][0]["name"] == "day-one"


def test_sources_include_root_and_only_video_sub_libraries(tmp_path: Path):
    root = tmp_path / "library"
    (root / "people" / "nested").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "root.avi").write_bytes(b"video")
    (root / "people" / "nested" / "person.mp4").write_bytes(b"video")
    browser = MobileLibraryBrowser([root])

    payload = browser.list_sources(root)

    assert [(item["id"], item["video_count"]) for item in payload["sources"]] == [
        (".", 1),
        ("people", 1),
    ]
    path, selected = browser.validate_sources(root, ["people", ".", "people"])
    assert path == root.resolve()
    assert selected == ["people", "."]

    (root / "_metadata" / "nested").mkdir(parents=True)
    (root / "_metadata" / "nested" / "ignored.mp4").write_bytes(b"video")
    assert "_metadata" not in {
        item["id"] for item in browser.list_sources(root)["sources"]
    }


def test_browse_rejects_directory_outside_mapped_root(tmp_path: Path):
    root = tmp_path / "library"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    browser = MobileLibraryBrowser([root])

    with pytest.raises(MobileLibraryError, match="未映射"):
        browser.browse(outside)


def test_default_selection_lists_sources_but_selects_none_without_full_counts(tmp_path: Path):
    root = tmp_path / "1素材库"
    (root / "人物" / "nested").mkdir(parents=True)
    (root / "风景").mkdir()
    (root / "_content_metadata").mkdir()
    (root / "人物" / "nested" / "person.mp4").write_bytes(b"video")
    (root / "风景" / "scene.mov").write_bytes(b"video")
    (root / "_content_metadata" / "ignored.mp4").write_bytes(b"video")
    browser = MobileLibraryBrowser([root])

    payload = browser.default_selection()

    assert payload["path"] == str(root.resolve())
    assert payload["available_libraries"] == ["人物", "风景"]
    assert payload["selected_libraries"] == []
    assert payload["total_sources"] == 2
    assert payload["selection_required"] is True
    assert payload["root_locked"] is True

    with pytest.raises(MobileLibraryError, match="根目录已锁定"):
        browser.validate_sources(root / "人物", ["."])


def test_configured_roots_prefer_explicit_configuration_and_never_expose_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed = tmp_path / "1素材库"
    configured = tmp_path / "configured"
    extra = tmp_path / "extra"
    fixed.mkdir()
    configured.mkdir()
    extra.mkdir()
    monkeypatch.setattr(library_module, "DEFAULT_MATERIAL_LIBRARY", fixed)
    monkeypatch.setenv("LIBRARY_ROOT", str(configured))
    monkeypatch.setenv("MOBILE_LIBRARY_ROOTS", str(extra))
    monkeypatch.chdir(tmp_path)

    roots = configured_library_roots()

    assert roots == [configured.resolve(), extra.resolve()]
    assert tmp_path.resolve() not in roots
    assert DEFAULT_MATERIAL_LIBRARY == library_module.REPOSITORY_ROOT / "media"


def test_missing_configured_root_is_retained_until_request_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    missing = tmp_path / "created-after-deploy"
    monkeypatch.setenv("LIBRARY_ROOT", str(missing))
    monkeypatch.delenv("MOBILE_LIBRARY_ROOTS", raising=False)

    browser = MobileLibraryBrowser()

    assert browser.roots == [missing.resolve()]
    with pytest.raises(MobileLibraryError, match="目录不存在"):
        browser.browse()
