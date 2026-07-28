from __future__ import annotations

import hmac


PAIRING_HEADER = "x-mobile-token"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
PUBLIC_REMOTE_GET_PATHS = frozenset({"/mobile", "/api/mobile/health", "/favicon.ico"})


def is_public_remote_get(method: str, path: str) -> bool:
    return method.upper() == "GET" and (
        path in PUBLIC_REMOTE_GET_PATHS or path.startswith("/static/mobile/")
    )


def is_mobile_request_authorized(
    *,
    expected_token: str | None,
    client_host: str | None,
    method: str,
    path: str,
    supplied_token: str | None,
    public_mode: bool = False,
) -> bool:
    expected = str(expected_token or "").strip()
    if is_public_remote_get(method, path):
        return True

    # FRP and other reverse tunnels normally connect to this service through
    # 127.0.0.1. In public mode that address represents an untrusted remote
    # user, so a loopback exemption would completely bypass pairing.
    if public_mode:
        if not expected:
            return False
    else:
        # Preserve the existing desktop/LAN behaviour unless public mode was
        # explicitly enabled by the deployment configuration.
        if not expected:
            return True
        if str(client_host or "").lower() in LOOPBACK_HOSTS:
            return True

    supplied = str(supplied_token or "").strip()
    return bool(supplied) and hmac.compare_digest(supplied, expected)


__all__ = [
    "LOOPBACK_HOSTS",
    "PAIRING_HEADER",
    "PUBLIC_REMOTE_GET_PATHS",
    "is_mobile_request_authorized",
    "is_public_remote_get",
]
