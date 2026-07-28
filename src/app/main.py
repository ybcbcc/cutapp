from __future__ import annotations

import logging
import mimetypes
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .mobile_security import PAIRING_HEADER, is_mobile_request_authorized
from .router_registry import ROUTER_SPECS, register_routers


SRC_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = SRC_DIR / "web" / "static"


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


class EndpointFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.getMessage().find("/bad-sample-detection/status") == -1


def configure_environment() -> None:
    os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    load_dotenv(SRC_DIR.parent / ".env")
    load_dotenv(SRC_DIR / ".env")


def configure_logging() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, EndpointFilter) for item in access_logger.filters):
        access_logger.addFilter(EndpointFilter())

    # Uvicorn configures handlers only for its own logger hierarchy. Attach the
    # safe Ark telemetry logger to the same handlers so successful model calls
    # are observable in the service log without exposing prompts or API keys.
    ark_logger = logging.getLogger("core.ai.ark_client")
    ark_logger.setLevel(logging.INFO)
    uvicorn_error_logger = logging.getLogger("uvicorn.error")
    uvicorn_parent_logger = logging.getLogger("uvicorn")
    uvicorn_handlers = list(
        dict.fromkeys((*uvicorn_error_logger.handlers, *uvicorn_parent_logger.handlers))
    )
    if uvicorn_handlers:
        for handler in uvicorn_handlers:
            if handler not in ark_logger.handlers:
                ark_logger.addHandler(handler)
        ark_logger.propagate = False
    else:
        ark_logger.propagate = True


def mount_static_files(fastapi_app: FastAPI) -> None:
    mimetypes.add_type("application/vnd.android.package-archive", ".apk")
    fastapi_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def configure_mobile_pairing(fastapi_app: FastAPI) -> None:
    @fastapi_app.middleware("http")
    async def require_mobile_pairing(request: Request, call_next):
        auth_enabled = os.getenv("MOBILE_AUTH_ENABLED", "true").strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }
        if not auth_enabled:
            return await call_next(request)

        expected_token = os.getenv("MOBILE_APP_TOKEN")
        public_mode = _env_flag("MOBILE_PUBLIC_MODE")
        supplied_token = request.headers.get(PAIRING_HEADER) or request.query_params.get("token")
        client_host = request.client.host if request.client else None
        if not is_mobile_request_authorized(
            expected_token=expected_token,
            client_host=client_host,
            method=request.method,
            path=request.url.path,
            supplied_token=supplied_token,
            public_mode=public_mode,
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "配对码无效，请在手机端重新配对"},
            )
        return await call_next(request)


def create_app() -> FastAPI:
    configure_environment()
    configure_logging()
    fastapi_app = FastAPI(title="Update Project")
    configure_mobile_pairing(fastapi_app)
    mount_static_files(fastapi_app)
    register_routers(fastapi_app)
    return fastapi_app


app = create_app()


__all__ = [
    "EndpointFilter",
    "ROUTER_SPECS",
    "_env_flag",
    "app",
    "configure_environment",
    "configure_logging",
    "configure_mobile_pairing",
    "create_app",
    "mount_static_files",
    "register_routers",
]
