"""Stdlib-only Immich HTTP client for readiness checks, admin sign-up, and scoped API keys."""

from __future__ import annotations

import http.client
import json
import sys
import time
from typing import Any, TextIO
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 65536
HOMEPAGE_API_KEY_NAME = "Mediabox Homepage"
HOMEPAGE_API_KEY_PERMISSIONS: tuple[str, ...] = ("server.statistics",)


def _parse_base_url(base_url: str) -> tuple[str, str, int, str]:
    """Validate and split base_url into (scheme, host, port, base_path)."""
    if not base_url or any(ch.isspace() or ord(ch) < 32 for ch in base_url):
        raise ValueError("Invalid Immich base URL.")
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported Immich base URL: {base_url}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"Unsupported Immich base URL components: {base_url}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    return parsed.scheme, parsed.hostname, port, base_path


def _json_request(
    base_url: str,
    method: str,
    api_path: str,
    payload: dict[str, Any] | None = None,
    *,
    bearer_token: str | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any]:
    """Send a direct HTTP(S) JSON request with no redirects and bounded response reads."""
    scheme, host, port, base_path = _parse_base_url(base_url)
    full_path = f"{base_path}{api_path}"
    headers: dict[str, str] = {"Accept": "application/json"}
    body_bytes: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")
    if bearer_token is not None:
        headers["Authorization"] = f"Bearer {bearer_token}"

    conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.request(method, full_path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("Immich API response exceeded maximum allowed size.")
        status = resp.status
    except http.client.HTTPException as exc:
        raise RuntimeError(f"Immich HTTP request failed: {exc}") from exc
    finally:
        conn.close()

    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None


def wait_for_immich_ready(
    base_url: str,
    *,
    timeout: float = 30.0,
    poll_interval: float = 2.0,
    request_timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Poll GET /api/server/config until Immich responds with a JSON object or times out."""
    _parse_base_url(base_url)
    deadline = time.monotonic() + max(0.0, timeout)

    while True:
        try:
            status, data = _json_request(
                base_url, "GET", "/api/server/config", timeout=request_timeout
            )
            if status == 200 and isinstance(data, dict):
                return data
        except (OSError, http.client.HTTPException, RuntimeError):
            pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(poll_interval, remaining))


def sign_up_admin(
    base_url: str,
    email: str,
    password: str,
    name: str,
    *,
    request_timeout: float = 10.0,
) -> None:
    """Register the initial Immich administrator via POST /api/auth/admin-sign-up."""
    _parse_base_url(base_url)
    if not email.strip() or not password or not name.strip():
        raise ValueError("Immich admin email, name, and password must be non-empty.")

    status, _data = _json_request(
        base_url,
        "POST",
        "/api/auth/admin-sign-up",
        {"email": email.strip(), "password": password, "name": name.strip()},
        timeout=request_timeout,
    )
    if not 200 <= status < 300:
        raise RuntimeError(f"Immich admin sign-up failed (HTTP {status}).")


def login_and_create_homepage_api_key(
    base_url: str,
    email: str,
    password: str,
    *,
    key_name: str = HOMEPAGE_API_KEY_NAME,
    request_timeout: float = 10.0,
    warning_stream: TextIO | None = None,
) -> str:
    """Sign into Immich, mint a server.statistics-only API key, and revoke the session."""
    _parse_base_url(base_url)
    if not email.strip() or not password:
        raise ValueError("Immich login email and password must be non-empty.")

    login_status, login_data = _json_request(
        base_url,
        "POST",
        "/api/auth/login",
        {"email": email.strip(), "password": password},
        timeout=request_timeout,
    )
    if not 200 <= login_status < 300 or not isinstance(login_data, dict):
        raise RuntimeError(f"Immich login failed (HTTP {login_status}).")

    access_token = login_data.get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        raise RuntimeError("Immich login response did not include an access token.")

    warn = sys.stderr if warning_stream is None else warning_stream
    try:
        key_status, key_data = _json_request(
            base_url,
            "POST",
            "/api/api-keys",
            {"name": key_name, "permissions": list(HOMEPAGE_API_KEY_PERMISSIONS)},
            bearer_token=access_token,
            timeout=request_timeout,
        )
        if not 200 <= key_status < 300 or not isinstance(key_data, dict):
            raise RuntimeError(f"Immich API key creation failed (HTTP {key_status}).")

        secret = key_data.get("secret")
        if not isinstance(secret, str) or not secret.strip() or "\n" in secret or "\r" in secret:
            raise RuntimeError("Immich returned an invalid API key secret.")
        return secret.strip()
    finally:
        # Always attempt to revoke the temporary session token and warn on failure.
        try:
            logout_status, _logout_data = _json_request(
                base_url,
                "POST",
                "/api/auth/logout",
                bearer_token=access_token,
                timeout=request_timeout,
            )
            if not 200 <= logout_status < 300:
                warn.write(
                    f"Warning: Immich temporary admin session logout returned HTTP {logout_status}; "
                    "revoke active sessions under Immich Account Settings.\n"
                )
        except (OSError, RuntimeError) as exc:
            warn.write(
                f"Warning: Immich temporary admin session logout failed ({exc}); "
                "revoke active sessions under Immich Account Settings.\n"
            )
