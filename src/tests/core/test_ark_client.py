from __future__ import annotations

import io
import json
import logging
import urllib.error

import pytest
from core.ai import ark_client as ark_client_module

from core.ai.ark_client import (
    DEFAULT_ARK_BASE_URL,
    ArkClient,
    ark_chat_completion,
    ark_create_response,
    resolve_ark_base_url,
    resolve_ark_responses_url,
)


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


def test_resolve_ark_base_url_prefers_explicit_then_env(monkeypatch) -> None:
    monkeypatch.setenv("ARK_BASE_URL", "https://env.example/chat")

    assert resolve_ark_base_url(" https://explicit.example/chat ") == "https://explicit.example/chat"
    assert resolve_ark_base_url("") == "https://env.example/chat"

    monkeypatch.delenv("ARK_BASE_URL")
    assert resolve_ark_base_url("") == DEFAULT_ARK_BASE_URL


def test_resolve_ark_responses_url_appends_endpoint_once() -> None:
    assert resolve_ark_responses_url("https://ark.example/v3/") == "https://ark.example/v3/responses"
    assert resolve_ark_responses_url("https://ark.example/v3/responses") == "https://ark.example/v3/responses"


def test_ark_client_posts_responses_json_to_responses_endpoint() -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["authorization"] = request.get_header("Authorization")
        return FakeResponse(b'{"output":[]}')

    result = ark_create_response(
        {"model": "ark-code-latest", "input": "hello"},
        api_key="secret",
        base_url="https://ark.example/coding/v3",
        urlopen=fake_urlopen,
    )

    assert result == {"output": []}
    assert captured == {
        "url": "https://ark.example/coding/v3/responses",
        "body": {"model": "ark-code-latest", "input": "hello"},
        "authorization": "Bearer secret",
    }


def test_ark_client_posts_json_with_auth_header() -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["authorization"] = request.get_header("Authorization")
        captured["content_type"] = request.get_header("Content-type")
        return FakeResponse(b'{"choices":[{"message":{"content":"ok"}}]}')

    client = ArkClient("secret", base_url="https://ark.example/chat", timeout=7, urlopen=fake_urlopen)
    result = client.chat_completion({"model": "m", "messages": [{"role": "user", "content": "hi"}]})

    assert result == {"choices": [{"message": {"content": "ok"}}]}
    assert captured == {
        "url": "https://ark.example/chat",
        "timeout": 7,
        "body": {"model": "m", "messages": [{"role": "user", "content": "hi"}]},
        "authorization": "Bearer secret",
        "content_type": "application/json",
    }


def test_ark_client_requires_api_key() -> None:
    with pytest.raises(ValueError, match="ARK_API_KEY"):
        ArkClient("").chat_completion({"model": "m"})


def test_ark_client_formats_http_error() -> None:
    def fake_urlopen(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"rate limit"}'),
        )

    with pytest.raises(RuntimeError, match='HTTP Error 429: .*rate limit'):
        ark_chat_completion({"model": "m"}, api_key="secret", base_url="https://ark.example/chat", urlopen=fake_urlopen)


def test_ark_client_rejects_invalid_json_response() -> None:
    def fake_urlopen(request, timeout):
        return FakeResponse(b"not json")

    with pytest.raises(RuntimeError, match="Invalid Ark response JSON"):
        ark_chat_completion({"model": "m"}, api_key="secret", base_url="https://ark.example/chat", urlopen=fake_urlopen)


def test_ark_client_logs_safe_success_metadata(caplog) -> None:
    api_key = "TOP-SECRET-API-KEY"
    prompt = "TOP-SECRET-PROMPT"
    response_content = "TOP-SECRET-RESPONSE-CONTENT"

    def fake_urlopen(request, timeout):
        return FakeResponse(
            json.dumps(
                {
                    "id": "resp-safe-123",
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 4,
                        "total_tokens": 16,
                        "ignored_details": response_content,
                    },
                    "output": [{"content": response_content}],
                }
            ).encode("utf-8")
        )

    with caplog.at_level(logging.INFO, logger="core.ai.ark_client"):
        ArkClient(
            api_key,
            base_url="https://ark.example/api/v3/responses?token=URL-SECRET",
            urlopen=fake_urlopen,
        ).create_response({"model": "ark-code-latest", "input": prompt})

    logged = caplog.text
    assert "Ark request succeeded" in logged
    assert "model=ark-code-latest" in logged
    assert "endpoint_path=/api/v3/responses" in logged
    assert "response_id=resp-safe-123" in logged
    assert "elapsed_ms=" in logged
    assert 'token_usage={"input_tokens":12,"output_tokens":4,"total_tokens":16}' in logged
    assert api_key not in logged
    assert prompt not in logged
    assert response_content not in logged
    assert "URL-SECRET" not in logged


def test_ark_client_logs_safe_http_failure_metadata(caplog) -> None:
    api_key = "TOP-SECRET-API-KEY"
    prompt = "TOP-SECRET-PROMPT"
    response_content = "TOP-SECRET-ERROR-CONTENT"

    def fake_urlopen(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(response_content.encode("utf-8")),
        )

    with caplog.at_level(logging.WARNING, logger="core.ai.ark_client"):
        with pytest.raises(RuntimeError, match="HTTP Error 429"):
            ArkClient(
                api_key,
                base_url="https://ark.example/api/v3/chat/completions?token=URL-SECRET",
                urlopen=fake_urlopen,
            ).chat_completion({"model": "ark-code-latest", "messages": [prompt]})

    logged = caplog.text
    assert "Ark request failed" in logged
    assert "model=ark-code-latest" in logged
    assert "endpoint_path=/api/v3/chat/completions" in logged
    assert "exception_type=HTTPError" in logged
    assert "http_status=429" in logged
    assert "elapsed_ms=" in logged
    assert api_key not in logged
    assert prompt not in logged
    assert response_content not in logged
    assert "URL-SECRET" not in logged


def test_pinned_transport_disables_proxy_and_parses_multiple_ips(
    monkeypatch,
) -> None:
    built_handlers = []

    class StubOpener:
        pass

    def fake_build_opener(*handlers):
        built_handlers.append(handlers)
        return StubOpener()

    monkeypatch.setenv(
        "ARK_HTTPS_CONNECT_IPS",
        "192.0.2.10, 192.0.2.11,192.0.2.10",
    )
    monkeypatch.setattr(
        ark_client_module.urllib.request,
        "build_opener",
        fake_build_opener,
    )

    client = ArkClient("secret")

    assert client._pinned_ips == ("192.0.2.10", "192.0.2.11")
    assert len(built_handlers) == 2
    for handlers in built_handlers:
        proxy_handler = next(
            handler
            for handler in handlers
            if isinstance(handler, urllib.request.ProxyHandler)
        )
        assert proxy_handler.proxies == {}


def test_pinned_https_connection_keeps_original_host_and_sni() -> None:
    captured = {}

    class RawSocket:
        pass

    class FakeContext:
        def wrap_socket(self, sock, *, server_hostname):
            captured["sni"] = server_hostname
            return sock

    connection = ark_client_module._PinnedHTTPSConnection(
        "ark.cn-beijing.volces.com",
        pinned_ip="192.0.2.10",
    )
    connection._create_connection = lambda address, timeout, source: (
        captured.update(address=address) or RawSocket()
    )
    connection._context = FakeContext()
    connection.connect()

    header_connection = ark_client_module._PinnedHTTPSConnection(
        "ark.cn-beijing.volces.com",
        pinned_ip="192.0.2.10",
    )
    headers = {}
    header_connection.putheader = lambda name, *values: headers.update(
        {name: values}
    )
    header_connection.putrequest("POST", "/api/v3/responses")

    assert captured["address"] == ("192.0.2.10", 443)
    assert captured["sni"] == "ark.cn-beijing.volces.com"
    assert connection.host == "ark.cn-beijing.volces.com"
    assert headers["Host"] == (b"ark.cn-beijing.volces.com",)


def test_pinned_transport_retries_url_error_on_next_ip(
    monkeypatch,
    caplog,
) -> None:
    monkeypatch.setenv("ARK_HTTPS_CONNECT_IPS", "192.0.2.10,192.0.2.11")
    calls = []

    class FailingOpener:
        def open(self, request, timeout):
            calls.append("first")
            raise urllib.error.URLError("TLS handshake failed")

    class SuccessfulOpener:
        def open(self, request, timeout):
            calls.append("second")
            return FakeResponse(
                b'{"id":"resp-pinned","usage":{"total_tokens":7}}'
            )

    client = ArkClient("secret", base_url="https://ark.cn-beijing.volces.com/api/v3/chat/completions")
    client._pinned_openers = (FailingOpener(), SuccessfulOpener())

    with caplog.at_level(logging.INFO, logger="core.ai.ark_client"):
        result = client.chat_completion({"model": "model-id", "messages": []})

    assert result["id"] == "resp-pinned"
    assert calls == ["first", "second"]
    assert "connect_mode=pinned_direct" in caplog.text
    assert "pinned_ip_count=2" in caplog.text


def test_pinned_transport_does_not_retry_http_error(monkeypatch) -> None:
    monkeypatch.setenv("ARK_HTTPS_CONNECT_IPS", "192.0.2.10,192.0.2.11")
    calls = []

    class HttpErrorOpener:
        def open(self, request, timeout):
            calls.append("first")
            raise urllib.error.HTTPError(
                request.full_url,
                429,
                "Too Many Requests",
                hdrs=None,
                fp=io.BytesIO(b'{"error":"rate limit"}'),
            )

    class UnexpectedOpener:
        def open(self, request, timeout):
            calls.append("second")
            raise AssertionError("HTTPError must not try another pinned IP")

    client = ArkClient("secret")
    client._pinned_openers = (HttpErrorOpener(), UnexpectedOpener())

    with pytest.raises(RuntimeError, match="HTTP Error 429"):
        client.chat_completion({"model": "model-id", "messages": []})

    assert calls == ["first"]


def test_no_pinned_config_keeps_default_urlopen_and_injection_has_priority(
    monkeypatch,
) -> None:
    monkeypatch.delenv("ARK_HTTPS_CONNECT_IPS", raising=False)
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        return FakeResponse(b'{"id":"default-response"}')

    monkeypatch.setattr(
        ark_client_module.urllib.request,
        "urlopen",
        fake_urlopen,
    )
    default_client = ArkClient("secret", base_url="https://ark.example/chat")
    assert default_client.chat_completion({"model": "m"})["id"] == "default-response"
    assert default_client._connect_mode == "default_urlopen"
    assert default_client._pinned_ips == ()

    monkeypatch.setenv("ARK_HTTPS_CONNECT_IPS", "192.0.2.10")
    monkeypatch.setattr(
        ark_client_module,
        "_build_pinned_opener",
        lambda _ip: (_ for _ in ()).throw(AssertionError("must not build pinned opener")),
    )
    injected_client = ArkClient(
        "secret",
        base_url="https://ark.example/chat",
        urlopen=fake_urlopen,
    )
    assert injected_client.chat_completion({"model": "m"})["id"] == "default-response"
    assert injected_client._connect_mode == "injected_urlopen"
    assert injected_client._pinned_ips == ()
    assert len(calls) == 2
