from __future__ import annotations

import functools
import http.client
import ipaddress
import json
import logging
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


ARK_MODEL_ID = "ark-code-latest"
ARK_CODING_BASE_URL = "https://ark.cn-beijing.volces.com/api/coding/v3"
ARK_PROTOCOL_CHAT_COMPLETIONS = "chat_completions"
ARK_PROTOCOL_RESPONSES = "responses"
DEFAULT_ARK_BASE_URL = ARK_CODING_BASE_URL
DEFAULT_ARK_TIMEOUT_SECONDS = 120
ARK_HTTPS_CONNECT_IPS_ENV = "ARK_HTTPS_CONNECT_IPS"
LOGGER = logging.getLogger(__name__)
TOKEN_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
)


UrlOpen = Callable[..., Any]


class ArkProviderError(RuntimeError):
    """The configured Ark provider rejected or could not complete a request."""


class ArkResponseFormatError(ArkProviderError):
    """Ark returned, or was given, a payload that cannot be interpreted safely."""


@dataclass(frozen=True)
class ArkRuntimeConfig:
    model_id: str
    api_key: str = field(repr=False)
    base_url: str
    protocol: str


STRICT_ARK_ENV_KEYS = (
    "ARK_MODEL_ID",
    "ARK_API_KEY",
    "ARK_BASE_URL",
    "ARK_PROTOCOL",
)


def load_strict_ark_config(
    env: Mapping[str, str] | None = None,
) -> ArkRuntimeConfig | None:
    """Load the one supported CutPilot Ark runtime configuration.

    A partially configured environment is treated as unavailable and returns
    ``None``. Once all required fields are present, provider/model drift is a
    configuration error rather than a silent fallback.
    """

    source = os.environ if env is None else env
    values = {
        key: str(source.get(key) or "").strip()
        for key in STRICT_ARK_ENV_KEYS
    }
    if any(not values[key] for key in STRICT_ARK_ENV_KEYS):
        return None

    if values["ARK_MODEL_ID"] != ARK_MODEL_ID:
        raise ValueError(f"ARK_MODEL_ID must be {ARK_MODEL_ID}")

    normalized_base_url = values["ARK_BASE_URL"].rstrip("/")
    if normalized_base_url != ARK_CODING_BASE_URL:
        raise ValueError(f"ARK_BASE_URL must be {ARK_CODING_BASE_URL}")

    if values["ARK_PROTOCOL"].lower() != ARK_PROTOCOL_RESPONSES:
        raise ValueError(f"ARK_PROTOCOL must be {ARK_PROTOCOL_RESPONSES}")

    return ArkRuntimeConfig(
        model_id=ARK_MODEL_ID,
        api_key=values["ARK_API_KEY"],
        base_url=ARK_CODING_BASE_URL,
        protocol=ARK_PROTOCOL_RESPONSES,
    )


def require_strict_ark_config(
    env: Mapping[str, str] | None = None,
) -> ArkRuntimeConfig:
    config = load_strict_ark_config(env)
    if config is None:
        required = ", ".join(STRICT_ARK_ENV_KEYS)
        raise ValueError(f"Ark runtime configuration is incomplete; required: {required}")
    return config


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, pinned_ip: str, **kwargs) -> None:
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        self.sock = self._create_connection(
            (self._pinned_ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(
            self.sock,
            server_hostname=server_hostname,
        )


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ip: str) -> None:
        super().__init__()
        self._pinned_ip = pinned_ip

    def https_open(self, request):
        connection_factory = functools.partial(
            _PinnedHTTPSConnection,
            pinned_ip=self._pinned_ip,
        )
        return self.do_open(
            connection_factory,
            request,
            context=self._context,
            check_hostname=self._check_hostname,
        )


class ArkClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        timeout: int | float = DEFAULT_ARK_TIMEOUT_SECONDS,
        urlopen: UrlOpen | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.base_url = resolve_ark_base_url(base_url)
        self.timeout = timeout
        self._pinned_ips: tuple[str, ...] = ()
        self._pinned_openers: tuple[Any, ...] = ()
        if urlopen is not None:
            self._urlopen: UrlOpen | None = urlopen
            self._connect_mode = "injected_urlopen"
        else:
            self._pinned_ips = resolve_ark_https_connect_ips()
            if self._pinned_ips:
                self._urlopen = None
                self._connect_mode = "pinned_direct"
                self._pinned_openers = tuple(
                    _build_pinned_opener(ip) for ip in self._pinned_ips
                )
            else:
                self._urlopen = urllib.request.urlopen
                self._connect_mode = "default_urlopen"

    def chat_completion(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post(body, resolve_ark_chat_completions_url(self.base_url))

    def create_response(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post(body, resolve_ark_responses_url(self.base_url))

    def _post(self, body: Mapping[str, Any], url: str) -> dict[str, Any]:
        started_at = time.perf_counter()
        model = _safe_log_value(body.get("model"))
        endpoint_path = _endpoint_path(url)
        try:
            if not self.api_key:
                raise ValueError("ARK_API_KEY is required")
            request = self._build_request(body, url)
            with self._open_request(request) as response:
                text = response.read().decode("utf-8", errors="ignore")
                payload = json.loads(text) if text else {}
        except urllib.error.HTTPError as exc:
            _log_ark_failure(
                model=model,
                endpoint_path=endpoint_path,
                started_at=started_at,
                exception=exc,
                http_status=exc.code,
                connect_mode=self._connect_mode,
                pinned_ip_count=len(self._pinned_ips),
            )
            raise ArkProviderError(_format_http_error(exc)) from exc
        except json.JSONDecodeError as exc:
            _log_ark_failure(
                model=model,
                endpoint_path=endpoint_path,
                started_at=started_at,
                exception=exc,
                connect_mode=self._connect_mode,
                pinned_ip_count=len(self._pinned_ips),
            )
            raise ArkResponseFormatError(f"Invalid Ark response JSON: {exc}") from exc
        except Exception as exc:
            _log_ark_failure(
                model=model,
                endpoint_path=endpoint_path,
                started_at=started_at,
                exception=exc,
                http_status=getattr(exc, "code", None),
                connect_mode=self._connect_mode,
                pinned_ip_count=len(self._pinned_ips),
            )
            if isinstance(exc, (ArkProviderError, ValueError)):
                raise
            raise ArkProviderError(
                f"Ark request failed: {type(exc).__name__}: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            exc = ArkResponseFormatError(
                "Invalid Ark response payload: expected JSON object"
            )
            _log_ark_failure(
                model=model,
                endpoint_path=endpoint_path,
                started_at=started_at,
                exception=exc,
                connect_mode=self._connect_mode,
                pinned_ip_count=len(self._pinned_ips),
            )
            raise exc
        LOGGER.info(
            "Ark request succeeded model=%s endpoint_path=%s response_id=%s "
            "elapsed_ms=%.3f token_usage=%s connect_mode=%s pinned_ip_count=%d",
            model,
            endpoint_path,
            _safe_log_value(payload.get("id")),
            (time.perf_counter() - started_at) * 1000,
            json.dumps(_safe_token_usage(payload), sort_keys=True, separators=(",", ":")),
            self._connect_mode,
            len(self._pinned_ips),
        )
        return payload

    def _open_request(self, request: urllib.request.Request):
        if not self._pinned_openers:
            if self._urlopen is None:
                raise RuntimeError("Ark URL opener is not configured")
            return self._urlopen(request, timeout=self.timeout)

        last_error: BaseException | None = None
        for index, opener in enumerate(self._pinned_openers):
            try:
                return opener.open(request, timeout=self.timeout)
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ssl.SSLError) as exc:
                last_error = exc
                if index + 1 >= len(self._pinned_openers):
                    raise
        if last_error is not None:
            raise last_error
        raise RuntimeError("Ark pinned HTTPS opener is not configured")

    def _build_request(self, body: Mapping[str, Any], url: str) -> urllib.request.Request:
        data = json.dumps(dict(body), ensure_ascii=False).encode("utf-8")
        return urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )


def resolve_ark_https_connect_ips(value: str | None = None) -> tuple[str, ...]:
    configured = (
        os.environ.get(ARK_HTTPS_CONNECT_IPS_ENV, "")
        if value is None
        else str(value)
    )
    resolved: list[str] = []
    seen: set[str] = set()
    for item in configured.split(","):
        raw = item.strip()
        if not raw:
            continue
        try:
            normalized = str(ipaddress.ip_address(raw))
        except ValueError as exc:
            raise ValueError(
                f"{ARK_HTTPS_CONNECT_IPS_ENV} contains an invalid IP address"
            ) from exc
        if normalized not in seen:
            seen.add(normalized)
            resolved.append(normalized)
    return tuple(resolved)


def _build_pinned_opener(pinned_ip: str):
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PinnedHTTPSHandler(pinned_ip),
    )



def resolve_ark_base_url(base_url: str | None = None) -> str:
    configured = str(base_url or "").strip()
    if configured:
        return configured
    return os.environ.get("ARK_BASE_URL", "").strip() or DEFAULT_ARK_BASE_URL


def resolve_ark_chat_completions_url(base_url: str) -> str:
    configured = str(base_url or "").strip().rstrip("/")
    if not configured:
        raise ValueError("Ark Chat Completions API base URL is required")
    if configured.endswith("/chat/completions"):
        return configured
    # The Coding Plan value is an API root, unlike the historical CutPilot
    # setting which was already the complete chat-completions endpoint.
    if configured == ARK_CODING_BASE_URL:
        return f"{configured}/chat/completions"
    return configured


def resolve_ark_responses_url(base_url: str) -> str:
    configured = str(base_url or "").strip().rstrip("/")
    if not configured:
        raise ValueError("Ark Responses API base URL is required")
    if configured.endswith("/responses"):
        return configured
    return f"{configured}/responses"


def chat_body_to_responses(body: Mapping[str, Any]) -> dict[str, Any]:
    """Convert an OpenAI-style Chat Completions body to Responses input.

    Conversion is intentionally strict: unsupported chat content is rejected
    locally instead of being dropped and producing a misleading model result.
    """

    if not isinstance(body, Mapping):
        raise ArkResponseFormatError("Ark request body must be a mapping")

    response_body = {
        key: value
        for key, value in body.items()
        if key not in {"messages", "max_tokens", "max_completion_tokens"}
    }
    if "max_output_tokens" not in response_body:
        max_tokens = body.get("max_completion_tokens", body.get("max_tokens"))
        if max_tokens is not None:
            response_body["max_output_tokens"] = max_tokens

    if "messages" not in body:
        return response_body
    if "input" in body:
        raise ArkResponseFormatError(
            "Ark request body cannot contain both messages and input"
        )

    messages = body.get("messages")
    if not isinstance(messages, (list, tuple)):
        raise ArkResponseFormatError("Ark chat messages must be a list")

    instructions: list[str] = []
    input_messages: list[dict[str, Any]] = []
    single_plain_text: str | None = None
    for message in messages:
        if not isinstance(message, Mapping):
            raise ArkResponseFormatError("Every Ark chat message must be a mapping")
        role = str(message.get("role") or "").strip().lower()
        content = message.get("content")
        if role in {"system", "developer"}:
            instructions.append(_instruction_content_to_text(content))
            continue
        if role not in {"user", "assistant"}:
            raise ArkResponseFormatError(f"Unsupported Ark chat message role: {role or 'empty'}")

        converted_content = _chat_content_to_responses(content)
        input_messages.append({"role": role, "content": converted_content})
        if (
            len(input_messages) == 1
            and role == "user"
            and isinstance(content, str)
            and content.strip()
        ):
            single_plain_text = content
        else:
            single_plain_text = None

    if not input_messages:
        raise ArkResponseFormatError("Ark Responses input requires a user or assistant message")

    existing_instructions = response_body.get("instructions")
    if existing_instructions is not None:
        if not isinstance(existing_instructions, str):
            raise ArkResponseFormatError("Ark instructions must be text")
        if existing_instructions.strip():
            instructions.insert(0, existing_instructions)
    if instructions:
        response_body["instructions"] = "\n\n".join(instructions)

    if len(input_messages) == 1 and single_plain_text is not None:
        response_body["input"] = single_plain_text
    else:
        response_body["input"] = input_messages
    return response_body


def _instruction_content_to_text(content: Any) -> str:
    if isinstance(content, str) and content.strip():
        return content
    converted = _chat_content_to_responses(content)
    text_parts: list[str] = []
    for part in converted:
        if part.get("type") != "input_text":
            raise ArkResponseFormatError("Ark instructions cannot contain images")
        text_parts.append(str(part["text"]))
    return "\n".join(text_parts)


def _chat_content_to_responses(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        if not content.strip():
            raise ArkResponseFormatError("Ark chat message content cannot be empty")
        return [{"type": "input_text", "text": content}]

    if isinstance(content, Mapping):
        content_parts = [content]
    elif isinstance(content, (list, tuple)):
        content_parts = list(content)
    else:
        raise ArkResponseFormatError("Ark chat message content must be text or a list")

    converted: list[dict[str, Any]] = []
    for part in content_parts:
        if not isinstance(part, Mapping):
            raise ArkResponseFormatError("Every Ark chat content part must be a mapping")
        part_type = str(part.get("type") or "").strip().lower()
        if part_type in {"text", "input_text"}:
            text = part.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ArkResponseFormatError("Ark text content must contain non-empty text")
            converted.append({"type": "input_text", "text": text})
            continue
        if part_type in {"image_url", "input_image"}:
            image_value = part.get("image_url")
            if isinstance(image_value, Mapping):
                image_url = image_value.get("url")
                detail = image_value.get("detail")
            else:
                image_url = image_value
                detail = part.get("detail")
            if not isinstance(image_url, str) or not image_url.strip():
                raise ArkResponseFormatError("Ark image content must contain an image URL")
            image_part: dict[str, Any] = {
                "type": "input_image",
                "image_url": image_url,
            }
            if isinstance(detail, str) and detail.strip():
                image_part["detail"] = detail
            converted.append(image_part)
            continue
        raise ArkResponseFormatError(
            f"Unsupported Ark chat content type: {part_type or 'empty'}"
        )

    if not converted:
        raise ArkResponseFormatError("Ark chat message content cannot be empty")
    return converted


def ark_request(
    body: Mapping[str, Any],
    *,
    api_key: str,
    base_url: str,
    protocol: str,
    timeout: int | float = DEFAULT_ARK_TIMEOUT_SECONDS,
    urlopen: UrlOpen | None = None,
) -> dict[str, Any]:
    """Send a strict CutPilot request through Ark Coding Plan Responses API."""

    normalized_base_url = str(base_url or "").strip().rstrip("/")
    if normalized_base_url != ARK_CODING_BASE_URL:
        raise ValueError(f"ARK_BASE_URL must be {ARK_CODING_BASE_URL}")
    normalized_protocol = str(protocol or "").strip().lower()
    if normalized_protocol != ARK_PROTOCOL_RESPONSES:
        raise ValueError(f"ARK_PROTOCOL must be {ARK_PROTOCOL_RESPONSES}")
    if not str(api_key or "").strip():
        raise ValueError("ARK_API_KEY is required")
    if str(body.get("model") or "").strip() != ARK_MODEL_ID:
        raise ValueError(f"Ark request model must be {ARK_MODEL_ID}")

    request_body = (
        chat_body_to_responses(body)
        if "messages" in body
        else dict(body)
    )
    return ark_create_response(
        request_body,
        api_key=api_key,
        base_url=ARK_CODING_BASE_URL,
        timeout=timeout,
        urlopen=urlopen,
    )


def ark_chat_completion(
    body: Mapping[str, Any],
    *,
    api_key: str,
    base_url: str | None = None,
    timeout: int | float = DEFAULT_ARK_TIMEOUT_SECONDS,
    urlopen: UrlOpen | None = None,
) -> dict[str, Any]:
    return ArkClient(api_key, base_url=base_url, timeout=timeout, urlopen=urlopen).chat_completion(body)


def ark_create_response(
    body: Mapping[str, Any],
    *,
    api_key: str,
    base_url: str,
    timeout: int | float = DEFAULT_ARK_TIMEOUT_SECONDS,
    urlopen: UrlOpen | None = None,
) -> dict[str, Any]:
    return ArkClient(api_key, base_url=base_url, timeout=timeout, urlopen=urlopen).create_response(body)


def _format_http_error(error: urllib.error.HTTPError) -> str:
    try:
        err_text = error.read().decode("utf-8", errors="ignore")
    except Exception:
        err_text = ""
    snippet = err_text[:2000] if err_text else ""
    return f"HTTP Error {error.code}: {snippet or error.reason}"


def _endpoint_path(url: str) -> str:
    try:
        return urllib.parse.urlsplit(str(url)).path or "/"
    except ValueError:
        return "/"


def _safe_log_value(value: Any, *, max_length: int = 160) -> str:
    normalized = " ".join(str(value or "").split())
    return normalized[:max_length] or "none"


def _safe_token_usage(payload: Mapping[str, Any]) -> dict[str, int | float]:
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return {}
    safe_usage: dict[str, int | float] = {}
    for key in TOKEN_USAGE_KEYS:
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            safe_usage[key] = value
    return safe_usage


def _log_ark_failure(
    *,
    model: str,
    endpoint_path: str,
    started_at: float,
    exception: BaseException,
    http_status: Any = None,
    connect_mode: str,
    pinned_ip_count: int,
) -> None:
    LOGGER.warning(
        "Ark request failed model=%s endpoint_path=%s exception_type=%s "
        "http_status=%s elapsed_ms=%.3f connect_mode=%s pinned_ip_count=%d",
        model,
        endpoint_path,
        type(exception).__name__,
        http_status if isinstance(http_status, int) else "none",
        (time.perf_counter() - started_at) * 1000,
        connect_mode,
        pinned_ip_count,
    )


__all__ = [
    "ARK_CODING_BASE_URL",
    "ARK_HTTPS_CONNECT_IPS_ENV",
    "ARK_MODEL_ID",
    "ARK_PROTOCOL_CHAT_COMPLETIONS",
    "ARK_PROTOCOL_RESPONSES",
    "DEFAULT_ARK_BASE_URL",
    "DEFAULT_ARK_TIMEOUT_SECONDS",
    "ArkClient",
    "ArkProviderError",
    "ArkResponseFormatError",
    "ArkRuntimeConfig",
    "ark_chat_completion",
    "ark_create_response",
    "ark_request",
    "chat_body_to_responses",
    "load_strict_ark_config",
    "require_strict_ark_config",
    "resolve_ark_base_url",
    "resolve_ark_chat_completions_url",
    "resolve_ark_https_connect_ips",
    "resolve_ark_responses_url",
]
