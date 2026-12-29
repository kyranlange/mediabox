"""Stdlib-only Syncthing REST API client for GUI readiness and credential setup."""

from __future__ import annotations

import http.client
import json
import time
from typing import Any
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 65536


def _parse_base_url(base_url: str) -> tuple[str, str, int, str]:
    """Validate and split base_url into (scheme, host, port, base_path)."""
    if not base_url or any(ch.isspace() or ord(ch) < 32 for ch in base_url):
        raise ValueError("Invalid Syncthing base URL.")
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Unsupported Syncthing base URL: {base_url}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"Unsupported Syncthing base URL components: {base_url}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    return parsed.scheme, parsed.hostname, port, base_path


def _validate_api_key(api_key: str) -> str:
    """Validate a Syncthing X-API-Key header value against empty or unsafe characters."""
    cleaned = api_key.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Invalid Syncthing API key.")
    return cleaned


def _json_request(
    base_url: str,
    method: str,
    api_path: str,
    api_key: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 10.0,
) -> tuple[int, Any]:
    """Send a direct HTTP(S) JSON request with X-API-Key, no redirects, and bounded reads."""
    scheme, host, port, base_path = _parse_base_url(base_url)
    clean_key = _validate_api_key(api_key)
    full_path = f"{base_path}{api_path}"
    headers: dict[str, str] = {"Accept": "application/json", "X-API-Key": clean_key}
    body_bytes: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload).encode("utf-8")

    conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.request(method, full_path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("Syncthing API response exceeded maximum allowed size.")
        status = resp.status
    except http.client.HTTPException as exc:
        raise RuntimeError(f"Syncthing HTTP request failed: {exc}") from exc
    finally:
        conn.close()

    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None


def wait_for_gui_config(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 30.0,
    poll_interval: float = 1.0,
    request_timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Poll GET /rest/config/gui until Syncthing responds with a JSON object or times out."""
    _parse_base_url(base_url)
    _validate_api_key(api_key)
    deadline = time.monotonic() + max(0.0, timeout)

    while True:
        try:
            status, data = _json_request(
                base_url, "GET", "/rest/config/gui", api_key, timeout=request_timeout
            )
        except (OSError, http.client.HTTPException, RuntimeError):
            pass
        else:
            if status == 200 and isinstance(data, dict):
                return data
            # Fail fast on permanent client/auth errors (e.g. GUI HTTPS enabled -> 400,
            # or rotated/stale API key -> 401/403) rather than stalling for timeout.
            if status in (400, 401, 403):
                raise RuntimeError(f"Syncthing GUI API returned HTTP {status}.")

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(poll_interval, remaining))


def is_gui_auth_configured(gui_cfg: dict[str, Any]) -> bool:
    """Return True when Syncthing GUI config already has both a username and password."""
    user = gui_cfg.get("user")
    password = gui_cfg.get("password")
    return (
        isinstance(user, str)
        and bool(user.strip())
        and isinstance(password, str)
        and bool(password.strip())
    )


def set_gui_credentials(
    base_url: str,
    api_key: str,
    username: str,
    password: str,
    *,
    request_timeout: float = 10.0,
) -> None:
    """Set Syncthing Web UI user and password via PATCH /rest/config/gui.

    Syncthing hashes plaintext passwords with bcrypt natively and reloads its
    GUI listener automatically without storing plaintext credentials on disk.
    """
    _parse_base_url(base_url)
    _validate_api_key(api_key)
    cleaned_user = username.strip()
    if not cleaned_user or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_user):
        raise ValueError("Syncthing GUI username must be non-empty without control characters.")
    if not password or any(ch in password for ch in ("\n", "\r", "\x00")):
        raise ValueError("Syncthing GUI password must be non-empty without newlines.")

    status, _data = _json_request(
        base_url,
        "PATCH",
        "/rest/config/gui",
        api_key,
        {"user": cleaned_user, "password": password},
        timeout=request_timeout,
    )
    if not 200 <= status < 300:
        raise RuntimeError(f"Syncthing GUI credential update failed (HTTP {status}).")
