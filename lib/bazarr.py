"""Bazarr REST API provisioning for Sonarr/Radarr links, English profile, and defaults."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from typing import Any

from lib import system as sys_lib

# Free, reputable subtitle sources requiring no user account; account-based providers
# (such as OpenSubtitles.com and Subdl) stay optional in Bazarr's Web UI.
DEFAULT_BAZARR_PROVIDERS: tuple[str, ...] = (
    "embeddedsubtitles",
    "podnapisi",
    "yifysubtitles",
    "tvsubtitles",
)

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_http_url(url: str) -> str:
    if _has_control_chars(url):
        raise ValueError("Invalid Bazarr URL: contains control characters.")
    cleaned = url.strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid Bazarr URL: {url!r}")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid Bazarr URL: {url!r}")
    _ = parsed.port
    return cleaned


def _validate_api_key(label: str, value: str, *, allow_empty: bool = False) -> str:
    if _has_control_chars(value):
        raise ValueError(f"Invalid {label}: contains control characters.")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise ValueError(f"Invalid {label}: cannot be empty.")
    return cleaned


def _validate_host(label: str, host: str) -> str:
    if _has_control_chars(host):
        raise ValueError(f"Invalid {label}: contains control characters.")
    cleaned = host.strip()
    if not _HOST_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label}: {host!r}")
    return cleaned


def _validate_port(label: str, port: int) -> int:
    if isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"Invalid {label}: {port!r}")
    return port


def _redact_secrets(text: str, secrets: Iterable[str]) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "<redacted>")
    return sys_lib.sanitize_terminal_text(sanitized)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so X-API-KEY and *arr keys are never forwarded."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _open_bazarr_request(req: urllib.request.Request, *, timeout: float) -> Any:
    """Open an HTTP(S) request to Bazarr with redirects disabled."""
    return urllib.request.build_opener(_NoRedirectHandler()).open(req, timeout=timeout)


def wait_for_bazarr_ready(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 20.0,
    interval: float = 1.0,
) -> bool:
    """Poll Bazarr's /api/system/status endpoint until ready, failing fast on 401/403."""
    try:
        clean_base = _validate_http_url(base_url)
        clean_key = _validate_api_key("Bazarr API key", api_key)
    except ValueError:
        return False

    if not (timeout > 0):
        return False

    status_url = f"{clean_base}/api/system/status"
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        req_timeout = min(5.0, remaining)
        # clean_base scheme is restricted to http/https by _validate_http_url above.
        req = urllib.request.Request(  # noqa: S310
            status_url, headers={"X-API-KEY": clean_key}, method="GET"
        )
        try:
            with _open_bazarr_request(req, timeout=req_timeout) as resp:
                status = int(getattr(resp, "status", 0))
                if 200 <= status < 300:
                    return True
                if status in (401, 403):
                    return False
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return False
        except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError):
            pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))


def ensure_bazarr_defaults(
    base_url: str,
    api_key: str,
    *,
    sonarr_api_key: str = "",
    radarr_api_key: str = "",
    sonarr_host: str = "sonarr",
    sonarr_port: int = 8989,
    radarr_host: str = "radarr",
    radarr_port: int = 7878,
    providers: Iterable[str] = DEFAULT_BAZARR_PROVIDERS,
    timeout: float = 10.0,
) -> list[str]:
    """Idempotently wire Sonarr/Radarr, an English profile, and free providers in Bazarr.

    Preserves existing connections (including user-disabled instances that already
    hold an API key), existing language profiles, and non-empty provider lists.
    Creates a single 'English' profile accepting standard/HI English plus forced
    English for foreign-dialogue scenes, and triggers initial Sonarr/Radarr sync
    tasks only for connections newly enabled by this call.
    """
    clean_base = _validate_http_url(base_url)
    clean_key = _validate_api_key("Bazarr API key", api_key)
    clean_sonarr_key = _validate_api_key("Sonarr API key", sonarr_api_key, allow_empty=True)
    clean_radarr_key = _validate_api_key("Radarr API key", radarr_api_key, allow_empty=True)
    clean_sonarr_host = _validate_host("Sonarr host", sonarr_host)
    clean_radarr_host = _validate_host("Radarr host", radarr_host)
    clean_sonarr_port = _validate_port("Sonarr port", sonarr_port)
    clean_radarr_port = _validate_port("Radarr port", radarr_port)

    clean_providers: list[str] = []
    for raw_provider in providers:
        if _has_control_chars(raw_provider):
            raise ValueError("Invalid Bazarr provider: contains control characters.")
        provider = raw_provider.strip().lower()
        if provider and provider not in clean_providers:
            clean_providers.append(provider)

    secrets = (clean_key, clean_sonarr_key, clean_radarr_key)

    def _request(
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> Any:
        headers = {"X-API-KEY": clean_key}
        if content_type:
            headers["Content-Type"] = content_type
        # clean_base scheme is restricted to http/https by _validate_http_url above.
        req = urllib.request.Request(  # noqa: S310
            f"{clean_base}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with _open_bazarr_request(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                if not 200 <= status < 300:
                    raise RuntimeError(f"{method} {path} returned HTTP {status}")
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else None
        except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError) as exc:
            raise RuntimeError(
                f"Bazarr {method} {path} failed: {_redact_secrets(str(exc), secrets)}"
            ) from exc

    settings = _request("GET", "/api/system/settings")
    if not isinstance(settings, dict):
        raise RuntimeError("Bazarr /api/system/settings returned unexpected payload.")
    general = settings.get("general")
    sonarr_cfg = settings.get("sonarr")
    radarr_cfg = settings.get("radarr")
    if not (
        isinstance(general, dict)
        and isinstance(sonarr_cfg, dict)
        and isinstance(radarr_cfg, dict)
    ):
        raise RuntimeError(
            "Bazarr /api/system/settings is missing expected general, sonarr, or radarr sections."
        )

    existing_profiles = _request("GET", "/api/system/languages/profiles")
    if not isinstance(existing_profiles, list):
        raise RuntimeError("Bazarr /api/system/languages/profiles returned a non-list payload.")

    form_pairs: list[tuple[str, str]] = []
    configured: list[str] = []

    if (
        clean_sonarr_key
        and not general.get("use_sonarr")
        and not str(sonarr_cfg.get("apikey") or "").strip()
    ):
        form_pairs.extend(
            [
                ("settings-general-use_sonarr", "True"),
                ("settings-sonarr-ip", clean_sonarr_host),
                ("settings-sonarr-port", str(clean_sonarr_port)),
                ("settings-sonarr-base_url", ""),
                ("settings-sonarr-ssl", "False"),
                ("settings-sonarr-apikey", clean_sonarr_key),
            ]
        )
        configured.append("Sonarr")

    if (
        clean_radarr_key
        and not general.get("use_radarr")
        and not str(radarr_cfg.get("apikey") or "").strip()
    ):
        form_pairs.extend(
            [
                ("settings-general-use_radarr", "True"),
                ("settings-radarr-ip", clean_radarr_host),
                ("settings-radarr-port", str(clean_radarr_port)),
                ("settings-radarr-base_url", ""),
                ("settings-radarr-ssl", "False"),
                ("settings-radarr-apikey", clean_radarr_key),
            ]
        )
        configured.append("Radarr")

    if not existing_profiles:
        languages = _request("GET", "/api/system/languages?history=false")
        if not isinstance(languages, list):
            raise RuntimeError("Bazarr /api/system/languages returned a non-list payload.")
        enabled_codes: list[str] = []
        for entry in languages:
            if isinstance(entry, dict) and entry.get("enabled"):
                code = str(entry.get("code2") or "").strip()
                if code and code not in enabled_codes:
                    enabled_codes.append(code)
        if "en" not in enabled_codes:
            enabled_codes.append("en")
        for code in enabled_codes:
            form_pairs.append(("languages-enabled", code))

        english_profile = {
            "profileId": 1,
            "name": "English",
            "cutoff": None,
            "items": [
                {
                    "id": 1,
                    "language": "en",
                    "audio_exclude": "False",
                    "audio_only_include": "False",
                    "hi": "False",
                    "forced": "False",
                },
                {
                    "id": 2,
                    "language": "en",
                    "audio_exclude": "False",
                    "audio_only_include": "False",
                    "hi": "False",
                    "forced": "True",
                },
            ],
            "mustContain": [],
            "mustNotContain": [],
            "originalFormat": False,
            "tag": None,
        }
        form_pairs.extend(
            [
                ("languages-profiles", json.dumps([english_profile])),
                ("settings-general-serie_default_enabled", "True"),
                ("settings-general-serie_default_profile", "1"),
                ("settings-general-movie_default_enabled", "True"),
                ("settings-general-movie_default_profile", "1"),
            ]
        )
        configured.append("English subtitle profile")

    existing_providers = general.get("enabled_providers")
    if clean_providers and isinstance(existing_providers, list) and not existing_providers:
        for provider in clean_providers:
            form_pairs.append(("settings-general-enabled_providers", provider))
        configured.append("default subtitle providers")

    if form_pairs:
        encoded = urllib.parse.urlencode(form_pairs).encode("utf-8")
        _request(
            "POST",
            "/api/system/settings",
            body=encoded,
            content_type="application/x-www-form-urlencoded",
        )

    for label, task_id in (("Sonarr", "update_series"), ("Radarr", "update_movies")):
        if label in configured:
            _request(
                "POST",
                "/api/system/tasks",
                body=json.dumps({"taskid": task_id}).encode("utf-8"),
                content_type="application/json",
            )

    return configured
