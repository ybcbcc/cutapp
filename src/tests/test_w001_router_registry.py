from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_router_registry_module():
    module_path = PROJECT_ROOT / "src" / "app" / "router_registry.py"
    spec = importlib.util.spec_from_file_location("test_w001_router_registry_module", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_router_registry_keeps_expected_router_specs():
    router_registry = load_router_registry_module()
    specs = router_registry.iter_router_specs()

    assert specs[0].module == "api.pages"
    assert specs[1].module == "features.mobile_workflow.api.routes"
    assert [spec.legacy_routes_module for spec in specs[2:]] == [
        "api.vedio_analysis.api.routes",
        "api.vedio_json_match.api.routes",
        "api.song_txt_match.api.routes",
        "api.vedio_delete.api.routes",
        "api.vedio_segmentation.api.routes",
        "api.bad_sample_detection.api.routes",
        "api.subtitle_detection.api.routes",
        "api.video_clustering.api.routes",
        "api.cluster_review.api.routes",
        "api.ai_video_review.api.routes",
        "api.mp4_flatten_move.api.routes",
    ]


def test_register_routers_includes_all_specs_in_order(monkeypatch):
    router_registry = load_router_registry_module()

    def fake_import_module(module_name: str):
        return SimpleNamespace(router=f"router:{module_name}")

    def fake_load_legacy_router(adapter):
        return f"router:{adapter.legacy_routes_module}"

    class FakeApp:
        def __init__(self):
            self.included_routers = []

        def include_router(self, router):
            self.included_routers.append(router)

    monkeypatch.setattr(router_registry, "import_module", fake_import_module)
    monkeypatch.setattr(router_registry, "load_legacy_router", fake_load_legacy_router)

    fake_app = FakeApp()
    returned_app = router_registry.register_routers(fake_app)

    assert returned_app is fake_app
    assert fake_app.included_routers == [
        "router:api.pages",
        "router:features.mobile_workflow.api.routes",
        *[f"router:{spec.legacy_routes_module}" for spec in router_registry.iter_router_specs()[2:]],
    ]


def test_app_py_delegates_router_registration_to_registry():
    app_py = (PROJECT_ROOT / "src" / "app.py").read_text(encoding="utf-8")

    assert "from api." not in app_py
    assert "app.include_router(" not in app_py
    assert "from app.main import app" in app_py
