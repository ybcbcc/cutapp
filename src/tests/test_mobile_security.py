from __future__ import annotations

import importlib.util
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_security_module():
    path = PROJECT_ROOT / "src" / "app" / "mobile_security.py"
    spec = importlib.util.spec_from_file_location("test_mobile_security_module", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pairing_is_optional_for_normal_local_start():
    security = load_security_module()
    assert security.is_mobile_request_authorized(
        expected_token="",
        client_host="192.168.1.21",
        method="POST",
        path="/api/mobile/workflows/start",
        supplied_token=None,
    )


def test_loopback_keeps_existing_desktop_workflow_available():
    security = load_security_module()
    assert security.is_mobile_request_authorized(
        expected_token="123456",
        client_host="127.0.0.1",
        method="POST",
        path="/api/delete",
        supplied_token=None,
    )


def test_public_mode_requires_pairing_token_even_for_loopback_proxy():
    security = load_security_module()
    values = dict(
        expected_token="a-strong-fixed-public-token",
        client_host="127.0.0.1",
        method="POST",
        path="/api/mobile/workflows/start",
        public_mode=True,
    )
    assert not security.is_mobile_request_authorized(**values, supplied_token=None)
    assert not security.is_mobile_request_authorized(**values, supplied_token="wrong")
    assert security.is_mobile_request_authorized(
        **values,
        supplied_token="a-strong-fixed-public-token",
    )


def test_public_mode_fails_closed_when_token_is_missing():
    security = load_security_module()
    assert not security.is_mobile_request_authorized(
        expected_token="",
        client_host="127.0.0.1",
        method="POST",
        path="/api/mobile/workflows/start",
        supplied_token=None,
        public_mode=True,
    )


def test_remote_page_health_and_mobile_assets_are_public():
    security = load_security_module()
    for path in ("/mobile", "/api/mobile/health", "/static/mobile/mobile.js"):
        assert security.is_mobile_request_authorized(
            expected_token="123456",
            client_host="192.168.1.21",
            method="GET",
            path=path,
            supplied_token=None,
        )


def test_remote_api_requires_constant_time_pairing_token_check():
    security = load_security_module()
    values = dict(
        expected_token="123456",
        client_host="192.168.1.21",
        method="POST",
        path="/api/song/search",
    )
    assert not security.is_mobile_request_authorized(**values, supplied_token=None)
    assert not security.is_mobile_request_authorized(**values, supplied_token="654321")
    assert security.is_mobile_request_authorized(**values, supplied_token="123456")


def test_public_paths_do_not_allow_remote_mutation():
    security = load_security_module()
    assert not security.is_mobile_request_authorized(
        expected_token="123456",
        client_host="192.168.1.21",
        method="POST",
        path="/mobile",
        supplied_token=None,
    )
