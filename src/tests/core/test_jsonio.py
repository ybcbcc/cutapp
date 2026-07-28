from __future__ import annotations

from core.fs.jsonio import atomic_write_json, read_json, write_json


def test_read_json_returns_default_for_missing_file(tmp_path):
    default = {"missing": True}

    assert read_json(tmp_path / "missing.json", default=default) is default


def test_read_json_returns_default_for_invalid_json(tmp_path):
    file_path = tmp_path / "invalid.json"
    file_path.write_text("{invalid", encoding="utf-8")
    default = []

    assert read_json(file_path, default=default) is default


def test_write_json_creates_parent_directories(tmp_path):
    file_path = tmp_path / "nested" / "result.json"
    payload = {"ok": True, "items": [1, 2, 3]}

    returned_path = write_json(file_path, payload)

    assert returned_path == file_path
    assert read_json(file_path) == payload


def test_atomic_write_json_replaces_existing_file(tmp_path):
    file_path = tmp_path / "result.json"
    write_json(file_path, {"version": 1})

    returned_path = atomic_write_json(file_path, {"version": 2})

    assert returned_path == file_path
    assert read_json(file_path) == {"version": 2}
    assert not (tmp_path / "result.json.tmp").exists()

