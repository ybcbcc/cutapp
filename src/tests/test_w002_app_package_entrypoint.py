from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_app_package_exposes_legacy_app_object():
    app_package = importlib.import_module("app")
    app_main = importlib.import_module("app.main")

    assert Path(app_package.__file__).name == "__init__.py"
    assert app_package.app is app_main.app
    assert app_package.app.title == "Update Project"


def test_new_app_main_entrypoint_exposes_fastapi_app():
    app_main = importlib.import_module("app.main")

    assert app_main.app.title == "Update Project"
    assert callable(app_main.create_app)
    assert app_main.create_app().title == "Update Project"


def test_legacy_app_py_wrapper_exports_package_app():
    app_main = importlib.import_module("app.main")
    module_path = PROJECT_ROOT / "src" / "app.py"
    spec = importlib.util.spec_from_file_location("test_w002_legacy_app_py_wrapper", module_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    assert module.app is app_main.app
    assert module.create_app is app_main.create_app


def test_configure_environment_loads_project_root_env_explicitly(monkeypatch):
    app_main = importlib.import_module("app.main")
    loaded_paths = []
    monkeypatch.setattr(app_main, "load_dotenv", lambda path: loaded_paths.append(Path(path)))

    app_main.configure_environment()

    assert loaded_paths == [PROJECT_ROOT / ".env", PROJECT_ROOT / "src" / ".env"]



def test_configure_logging_uses_uvicorn_parent_handler(monkeypatch):
    app_main = importlib.import_module("app.main")
    uvicorn_error_logger = logging.getLogger("uvicorn.error")
    uvicorn_parent_logger = logging.getLogger("uvicorn")
    ark_logger = logging.getLogger("core.ai.ark_client")
    handler = logging.NullHandler()

    monkeypatch.setattr(uvicorn_error_logger, "handlers", [])
    monkeypatch.setattr(uvicorn_parent_logger, "handlers", [handler])
    monkeypatch.setattr(ark_logger, "handlers", [])
    monkeypatch.setattr(ark_logger, "propagate", True)
    monkeypatch.setattr(ark_logger, "level", logging.NOTSET)

    app_main.configure_logging()

    assert ark_logger.handlers == [handler]
    assert ark_logger.level == logging.INFO
    assert ark_logger.propagate is False

def test_app_main_owns_runtime_initialization_and_router_registration():
    app_py = (PROJECT_ROOT / "src" / "app.py").read_text(encoding="utf-8")
    app_main_py = (PROJECT_ROOT / "src" / "app" / "main.py").read_text(encoding="utf-8")

    assert "FastAPI(title=\"Update Project\")" not in app_py
    assert "register_routers(app)" not in app_py
    assert "from app.main import app, create_app" in app_py
    assert "FastAPI(title=\"Update Project\")" in app_main_py
    assert "register_routers(fastapi_app)" in app_main_py
