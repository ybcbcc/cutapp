from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from api.vedio_json_match.api import routes
from features.embedding_match.services import matching
from api.vedio_json_match.services import semantic_analysis_service as service
from core.ai import (
    ARK_CODING_BASE_URL,
    ARK_MODEL_ID,
    ARK_PROTOCOL_CHAT_COMPLETIONS,
    ARK_PROTOCOL_RESPONSES,
    ArkProviderError,
    ArkResponseFormatError,
)
from core.model_cache import MODEL_CACHE_ENV


def _json(response) -> dict:
    return json.loads(response.body.decode("utf-8"))


def _strict_env() -> dict[str, str]:
    return {
        "ARK_MODEL_ID": ARK_MODEL_ID,
        "ARK_API_KEY": "test-secret",
        "ARK_BASE_URL": ARK_CODING_BASE_URL,
        "ARK_PROTOCOL": ARK_PROTOCOL_RESPONSES,
    }


def _strict_config() -> service.ArkLyricConfig:
    return service.ArkLyricConfig(
        model_id=ARK_MODEL_ID,
        api_key="test-secret",
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
    )


def test_embedding_model_cache_is_outside_source_tree(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))

    assert matching._get_model_dir() == tmp_path / "huggingface" / "hub"


def test_lyric_ai_config_loader_accepts_only_all_four_strict_values() -> None:
    assert service.load_ark_lyrics_config({}) is None
    assert service.load_ark_lyrics_config(
        {"ARK_MODEL_ID": ARK_MODEL_ID, "ARK_API_KEY": "test-secret"}
    ) is None
    assert service.load_ark_lyrics_config(_strict_env()) == _strict_config()

    with pytest.raises(RuntimeError, match="ARK_MODEL_ID.*ARK_API_KEY.*ARK_BASE_URL.*ARK_PROTOCOL"):
        service.require_ark_lyrics_config({})


def test_lyric_ai_config_loader_rejects_legacy_semantic_namespace() -> None:
    legacy_semantic = {
        "ARK_API_KEY": "test-secret",
        "SEMANTIC_ARK_MODEL_ID": ARK_MODEL_ID,
        "SEMANTIC_ARK_BASE_URL": ARK_CODING_BASE_URL,
        "SEMANTIC_ARK_PROTOCOL": ARK_PROTOCOL_RESPONSES,
    }

    assert service.load_ark_lyrics_config(legacy_semantic) is None
    with pytest.raises(RuntimeError, match="ARK_MODEL_ID.*ARK_BASE_URL.*ARK_PROTOCOL"):
        service.require_ark_lyrics_config(legacy_semantic)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("ARK_MODEL_ID", "doubao-lite", "ARK_MODEL_ID"),
        ("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3", "ARK_BASE_URL"),
        ("ARK_PROTOCOL", ARK_PROTOCOL_CHAT_COMPLETIONS, "ARK_PROTOCOL"),
    ],
)
def test_lyric_ai_config_loader_rejects_low_end_or_legacy_ark_values(
    key: str,
    value: str,
    message: str,
) -> None:
    env = _strict_env()
    env[key] = value

    with pytest.raises(ValueError, match=message):
        service.load_ark_lyrics_config(env)


def test_analyze_line_queries_routes_default_analyzer_through_semantic_config(monkeypatch) -> None:
    captured = {}

    def fake_default_analyzer(
        text,
        lyrics_text,
        model_id,
        api_key,
        base_url="",
        protocol="chat_completions",
    ):
        captured.update(
            {
                "text": text,
                "lyrics_text": lyrics_text,
                "model_id": model_id,
                "api_key": api_key,
                "base_url": base_url,
                "protocol": protocol,
            }
        )
        return {"parsed_result": {"type": "object", "keyword": "moon"}}

    monkeypatch.setattr(service, "analyze_line_with_context_debug", fake_default_analyzer)
    queries, _ = service.analyze_line_queries(
        [{"line_num": 1, "text": "moonlight"}],
        env=_strict_env(),
        max_workers=1,
    )

    assert queries == {1: {"type": "object", "keyword": "moon"}}
    assert captured == {
        "text": "moonlight",
        "lyrics_text": "moonlight",
        "model_id": ARK_MODEL_ID,
        "api_key": "test-secret",
        "base_url": ARK_CODING_BASE_URL,
        "protocol": ARK_PROTOCOL_RESPONSES,
    }


def test_analyze_line_queries_preserves_success_and_fallback_shape() -> None:
    calls = []

    def fake_line_analyzer(text: str, lyrics_text: str, model_id: str, api_key: str) -> dict:
        calls.append(("line", text, lyrics_text, model_id, api_key))
        if text == "sunset":
            return {"parsed_result": {"type": "emotion", "keyword": "warm"}}
        return {"parsed_result": {"type": "unknown", "keyword": ""}}

    def fake_fallback(text: str, model_id: str, api_key: str) -> dict:
        calls.append(("fallback", text, model_id, api_key))
        return {"keyword": "sky"}

    queries, raw_data = service.analyze_line_queries(
        [
            {"line_num": 1, "text": "sunset"},
            {"line_num": 2, "text": "cloud"},
            {"line_num": 3, "text": "   "},
        ],
        config=_strict_config(),
        analyze_line=fake_line_analyzer,
        fallback_analyze=fake_fallback,
        max_workers=1,
    )

    assert queries == {
        1: {"type": "emotion", "keyword": "warm"},
        2: {"type": "object", "keyword": "sky"},
    }
    assert raw_data["lyrics_text"] == "sunset\ncloud"
    assert raw_data["line_debug"][0]["used_fallback"] is False
    assert raw_data["line_debug"][1]["used_fallback"] is True
    assert raw_data["line_debug"][1]["fallback_debug"] == {"keyword": "sky"}
    assert raw_data["line_debug"][1]["final_query"] == {"type": "object", "keyword": "sky"}
    assert calls[0] == (
        "line",
        "sunset",
        "sunset\ncloud",
        ARK_MODEL_ID,
        "test-secret",
    )


def test_analyze_line_queries_propagates_main_provider_failure() -> None:
    def fail_main(*args, **kwargs):
        raise ArkProviderError("main request unavailable")

    with pytest.raises(ArkProviderError, match="main request unavailable"):
        service.analyze_line_queries(
            [{"line_num": 1, "text": "sunset"}],
            config=_strict_config(),
            analyze_line=fail_main,
            max_workers=1,
        )


def test_analyze_line_queries_raises_when_same_model_repair_is_empty() -> None:
    def invalid_main(*args, **kwargs):
        return {"parsed_result": {"type": "unknown", "keyword": ""}}

    def empty_same_model_repair(*args, **kwargs):
        return {"keyword": ""}

    with pytest.raises(ArkResponseFormatError, match="1"):
        service.analyze_line_queries(
            [{"line_num": 1, "text": "cloud"}],
            config=_strict_config(),
            analyze_line=invalid_main,
            fallback_analyze=empty_same_model_repair,
            max_workers=1,
        )


def test_embedding_check_ai_route_preserves_success_and_error_shape(monkeypatch) -> None:
    monkeypatch.setattr(
        routes,
        "analyze_line_queries",
        lambda lines: ({1: {"type": "emotion", "keyword": "sunset"}}, {"lyrics_text": "sample", "line_debug": []}),
    )

    success = routes.api_embedding_check_ai()
    success_body = _json(success)

    assert success.status_code == 200
    assert success_body["ok"] is True
    assert success_body["queries"] == {"1": {"type": "emotion", "keyword": "sunset"}}
    assert success_body["raw_data"] == {"lyrics_text": "sample", "line_debug": []}

    def fail_analysis(lines):
        raise RuntimeError("missing config")

    monkeypatch.setattr(routes, "analyze_line_queries", fail_analysis)
    failure = routes.api_embedding_check_ai()

    assert failure.status_code == 400
    assert _json(failure) == {"ok": False, "error": "missing config"}


def test_embedding_match_line_manual_query_bypasses_ai(monkeypatch) -> None:
    captured = {}

    def fail_ai(lines):
        raise AssertionError("manual query should not call AI")

    def fake_match(lines, queries, video_map, exclude, top_k):
        captured.update(
            {
                "lines": lines,
                "queries": queries,
                "video_map": video_map,
                "exclude": exclude,
                "top_k": top_k,
            }
        )
        return {3: {"items": [{"path": "a.mp4"}], "query": "[action] run"}}

    monkeypatch.setattr(routes, "analyze_line_queries", fail_ai)
    monkeypatch.setattr(routes, "_collect_video_items", lambda dir_path, selected_sources: [SimpleNamespace(path="a.mp4")])
    monkeypatch.setattr(routes, "_match_by_queries", fake_match)

    response = routes.api_embedding_match_line(
        dir="videos",
        k=2,
        text="target",
        exclude_json=json.dumps(["b.mp4"]),
        sources_json=json.dumps(["."]),
        lines_json=json.dumps([{"line_num": 3, "text": "target"}]),
        query="[action] run",
    )
    body = _json(response)

    assert response.status_code == 200
    assert body == {
        "items": [{"path": "a.mp4"}],
        "query": "[action] run",
        "raw_data": {"note": "Manual query used", "query": "[action] run"},
    }
    assert captured["queries"] == {3: {"type": "action", "keyword": "run"}}
    assert captured["exclude"] == {"b.mp4"}
    assert captured["top_k"] == 2


def test_embedding_match_line_ai_mode_uses_semantic_service(monkeypatch) -> None:
    captured = {}

    def fake_analyze(lines):
        captured["analyze_lines"] = lines
        return {2: {"type": "emotion", "keyword": "sea"}}, {"lyrics_text": "context", "line_debug": [{"ok": True}]}

    def fake_match(lines, queries, video_map, exclude, top_k):
        captured.update({"match_lines": lines, "queries": queries, "top_k": top_k})
        return {2: {"items": [{"path": "sea.mp4"}], "query": "[emotion] sea"}}

    monkeypatch.setattr(routes, "analyze_line_queries", fake_analyze)
    monkeypatch.setattr(routes, "_collect_video_items", lambda dir_path, selected_sources: [SimpleNamespace(path="sea.mp4")])
    monkeypatch.setattr(routes, "_match_by_queries", fake_match)

    response = routes.api_embedding_match_line(
        dir="videos",
        k=4,
        text="blue sea",
        lines_json=json.dumps([{"line_num": 2, "text": "blue sea"}]),
        exclude_json="[]",
        sources_json="[]",
        query=None,
    )
    body = _json(response)

    assert response.status_code == 200
    assert body["items"] == [{"path": "sea.mp4"}]
    assert body["query"] == "[emotion] sea"
    assert body["raw_data"] == {"lyrics_text": "context", "line_debug": [{"ok": True}]}
    assert captured["queries"] == {2: {"type": "emotion", "keyword": "sea"}}
    assert captured["top_k"] == 4


def test_scoped_analysis_files_only_include_selected_videos(tmp_path):
    root_video = tmp_path / "root.mp4"
    root_video.write_bytes(b"video")
    root_json = tmp_path / "json" / "root.json"
    root_json.parent.mkdir()
    root_json.write_text("{}", encoding="utf-8")

    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "nested.mp4").write_bytes(b"video")
    nested_json = nested / "json" / "nested.json"
    nested_json.parent.mkdir()
    nested_json.write_text("{}", encoding="utf-8")

    items = routes._collect_video_items(str(tmp_path), ["."])

    assert [item.path for item in items] == [str(root_video)]
    assert routes._analysis_files_for_videos(items) == [root_json.resolve()]


def test_scoped_index_cache_invalidates_for_json_and_model_changes(tmp_path, monkeypatch):
    built = []

    class FakeIndexer:
        def __init__(self, index_dir):
            self.index_dir = index_dir

        def build_index(self, paths):
            self.paths = list(paths)
            built.append(self)

    model = {"name": "model-a"}
    analysis_json = tmp_path / "sample.json"
    analysis_json.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(routes, "TagIndexer", FakeIndexer)
    monkeypatch.setattr(routes, "OUTPUT_ROOT", tmp_path / "outputs")
    monkeypatch.setattr(routes, "embed_model_info", lambda: dict(model))
    routes._clear_scoped_tag_indexers()

    first = routes.get_tag_indexer([analysis_json])
    cached = routes.get_tag_indexer([analysis_json])
    analysis_json.write_text('{"objects": ["sky"]}', encoding="utf-8")
    refreshed = routes.get_tag_indexer([analysis_json])
    model["name"] = "model-b"
    different_model = routes.get_tag_indexer([analysis_json])

    assert cached is first
    assert refreshed is not first
    assert different_model is not refreshed
    assert refreshed.index_dir != different_model.index_dir
    assert len(built) == 3
    routes._clear_scoped_tag_indexers()


def test_scoped_index_cache_is_lru_bounded(tmp_path, monkeypatch):
    class FakeIndexer:
        def __init__(self, index_dir):
            self.index_dir = index_dir

        def build_index(self, paths):
            self.paths = list(paths)

    monkeypatch.setattr(routes, "TagIndexer", FakeIndexer)
    monkeypatch.setattr(routes, "OUTPUT_ROOT", tmp_path / "outputs")
    monkeypatch.setattr(routes, "embed_model_info", lambda: {"name": "model"})
    routes._clear_scoped_tag_indexers()
    analysis_files = []
    for index in range(routes._MAX_SCOPED_TAG_INDEXERS + 1):
        path = tmp_path / f"{index}.json"
        path.write_text("{}", encoding="utf-8")
        analysis_files.append(path)

    first = routes.get_tag_indexer([analysis_files[0]])
    for path in analysis_files[1:]:
        routes.get_tag_indexer([path])

    assert len(routes._SCOPED_TAG_INDEXERS) == routes._MAX_SCOPED_TAG_INDEXERS
    assert routes.get_tag_indexer([analysis_files[0]]) is not first
    routes._clear_scoped_tag_indexers()


def test_scoped_index_disk_cache_is_bounded(tmp_path, monkeypatch):
    class FakeIndexer:
        def __init__(self, index_dir):
            self.index_dir = index_dir

        def build_index(self, paths):
            self.paths = list(paths)

    monkeypatch.setattr(routes, "TagIndexer", FakeIndexer)
    monkeypatch.setattr(routes, "OUTPUT_ROOT", tmp_path / "outputs")
    monkeypatch.setattr(routes, "embed_model_info", lambda: {"name": "model"})
    routes._clear_scoped_tag_indexers()
    cache_root = tmp_path / "outputs" / "embedding_indexes"
    sentinel = cache_root / "backup"
    sentinel.mkdir(parents=True)
    (sentinel / "keep.txt").write_text("keep", encoding="utf-8")
    for index in range(routes._MAX_SCOPED_INDEX_DIRS + 3):
        path = tmp_path / f"disk-{index}.json"
        path.write_text("{}", encoding="utf-8")
        routes.get_tag_indexer([path])

    managed_dirs = [
        path
        for path in cache_root.iterdir()
        if path.is_dir() and len(path.name) == 16
    ]
    assert len(managed_dirs) == routes._MAX_SCOPED_INDEX_DIRS
    assert (sentinel / "keep.txt").read_text(encoding="utf-8") == "keep"
    routes._clear_scoped_tag_indexers()


def test_embedder_singleton_initialization_is_thread_safe(monkeypatch):
    created = []

    def fake_embedder(name, device):
        import time

        time.sleep(0.03)
        value = SimpleNamespace(name=name, device=device)
        created.append(value)
        return value

    monkeypatch.setattr(matching, "_EMBEDDER", None)
    monkeypatch.setattr(matching, "ZhEmbedder", fake_embedder)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: matching.get_embedder(), range(4)))

    assert len(created) == 1
