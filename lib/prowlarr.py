"""Prowlarr v1 REST API provisioning for proxies, *arr apps, and opt-in indexers."""

from __future__ import annotations

import http.client
import json
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lib import env as env_lib
from lib import system as sys_lib

SUPPORTED_APPLICATIONS: dict[str, str] = {
    "sonarr": "Sonarr",
    "radarr": "Radarr",
    "lidarr": "Lidarr",
    "lazylibrarian": "LazyLibrarian",
}

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_INDEXER_DEF_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_http_url(label: str, url: str) -> str:
    if _has_control_chars(url):
        raise ValueError(f"Invalid {label}: contains control characters.")
    cleaned = url.strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid {label}: {url!r}")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {label}: {url!r}")
    _ = parsed.port
    return cleaned


def _validate_secret(label: str, value: str, *, allow_empty: bool = False) -> str:
    if _has_control_chars(value):
        raise ValueError(f"Invalid {label}: contains control characters.")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise ValueError(f"Invalid {label}: cannot be empty.")
    return cleaned


def _validate_host(host: str) -> str:
    if _has_control_chars(host):
        raise ValueError("Invalid proxy host: contains control characters.")
    cleaned = host.strip()
    if not _HOST_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid proxy host: {host!r}")
    return cleaned


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"Invalid proxy port: {port!r}")
    return port


def _validate_tag_label(label: str) -> str:
    if _has_control_chars(label):
        raise ValueError("Invalid Prowlarr tag label: contains control characters.")
    cleaned = label.strip().lower()
    if not _TAG_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Prowlarr tag label: {label!r}")
    return cleaned


def _redact_secrets(text: str, secrets: Iterable[str]) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "<redacted>")
    return sys_lib.sanitize_terminal_text(sanitized)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so X-Api-Key and proxy credentials are never forwarded."""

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


def _open_prowlarr_request(req: urllib.request.Request, *, timeout: float) -> Any:
    """Open an HTTP(S) request to Prowlarr with redirects disabled."""
    return urllib.request.build_opener(_NoRedirectHandler()).open(req, timeout=timeout)


class ProwlarrTransportError(RuntimeError):
    """Raised when Prowlarr cannot be reached or times out over the network."""

    def __init__(
        self,
        message: str,
        *,
        added: list[str] | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.added: list[str] = list(added or ())
        self.warnings: list[str] = list(warnings or ())


def _is_int_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise RuntimeError(f"Prowlarr {path} returned a non-list payload.")
    return value


def _prowlarr_json(
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
    secrets: Iterable[str] = (),
) -> Any:
    clean_base = _validate_http_url("Prowlarr URL", base_url)
    clean_key = _validate_secret("Prowlarr API key", api_key)
    all_secrets = (clean_key, *secrets)
    headers = {"X-Api-Key": clean_key}
    body: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    # clean_base scheme is restricted to http/https by _validate_http_url above.
    req = urllib.request.Request(  # noqa: S310
        f"{clean_base}{path}",
        data=body,
        headers=headers,
        method=method,
    )
    try:
        with _open_prowlarr_request(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            if not 200 <= status < 300:
                raise RuntimeError(f"{method} {path} returned HTTP {status}")
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Prowlarr {method} {path} failed: {_redact_secrets(str(exc), all_secrets)}"
        ) from exc
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        raise ProwlarrTransportError(
            f"Prowlarr {method} {path} failed: {_redact_secrets(str(exc), all_secrets)}"
        ) from exc
    except ValueError as exc:
        raise RuntimeError(
            f"Prowlarr {method} {path} failed: {_redact_secrets(str(exc), all_secrets)}"
        ) from exc


def wait_for_prowlarr_ready(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 20.0,
    interval: float = 1.0,
) -> bool:
    """Poll Prowlarr's /api/v1/system/status endpoint until ready, failing fast on 401/403."""
    try:
        clean_base = _validate_http_url("Prowlarr URL", base_url)
        clean_key = _validate_secret("Prowlarr API key", api_key)
    except ValueError:
        return False

    if not (timeout > 0):
        return False

    status_url = f"{clean_base}/api/v1/system/status"
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        req_timeout = min(5.0, remaining)
        # clean_base scheme is restricted to http/https by _validate_http_url above.
        req = urllib.request.Request(  # noqa: S310
            status_url, headers={"X-Api-Key": clean_key}, method="GET"
        )
        try:
            with _open_prowlarr_request(req, timeout=req_timeout) as resp:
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


def _set_field(payload: dict[str, Any], name: str, value: Any) -> None:
    fields = payload.get("fields")
    if not isinstance(fields, list):
        return
    for field in fields:
        if isinstance(field, dict) and field.get("name") == name:
            field["value"] = value
            return


def _get_fields_map(entry: dict[str, Any]) -> dict[str, Any]:
    fields = entry.get("fields")
    if not isinstance(fields, list):
        return {}
    return {
        str(field["name"]): field.get("value")
        for field in fields
        if isinstance(field, dict) and "name" in field
    }


def read_gluetun_http_proxy_credentials(
    gluetun_dir: Path = Path("gluetun"),
) -> tuple[str, str] | None:
    """Read HTTPPROXY_USER and HTTPPROXY_PASSWORD from a regular gluetun/.env file.

    Returns None when gluetun/.env is absent or either value is blank, and refuses
    symlinks or non-regular files.
    """
    try:
        dir_st = gluetun_dir.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        raise RuntimeError(f"{gluetun_dir} exists and is not a real directory.")

    env_file = gluetun_dir / ".env"
    try:
        file_st = env_file.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(file_st.st_mode) or not stat.S_ISREG(file_st.st_mode):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    # Follow Docker Compose dotenv last-line-wins semantics without discarding blanks.
    user_vals = env_lib.read_env_values(env_file, "HTTPPROXY_USER")
    pass_vals = env_lib.read_env_values(env_file, "HTTPPROXY_PASSWORD")
    user = (user_vals[-1] if user_vals else "").strip()
    password = pass_vals[-1] if pass_vals else ""
    if not user or not password:
        return None
    if _has_control_chars(user) or _has_control_chars(password):
        raise ValueError(f"Gluetun HTTP proxy credentials in {env_file} contain control chars.")
    return user, password


def get_prowlarr_tag_id(
    base_url: str,
    api_key: str,
    label: str,
    *,
    timeout: float = 10.0,
    secrets: Iterable[str] = (),
) -> int | None:
    """Return the integer ID for an existing lowercase Prowlarr tag, or None if absent."""
    clean_label = _validate_tag_label(label)
    existing = _require_list(
        _prowlarr_json(
            base_url, api_key, "GET", "/api/v1/tag", timeout=timeout, secrets=secrets
        ),
        "/api/v1/tag",
    )
    for item in existing:
        if not isinstance(item, dict):
            continue
        raw_label = item.get("label")
        if (
            isinstance(raw_label, str)
            and raw_label.strip().lower() == clean_label
            and _is_int_id(item.get("id"))
        ):
            return item["id"]
    return None


def ensure_prowlarr_tag(
    base_url: str,
    api_key: str,
    label: str,
    *,
    timeout: float = 10.0,
    secrets: Iterable[str] = (),
) -> int:
    """Idempotently fetch or create a lowercase Prowlarr tag and return its integer ID."""
    clean_label = _validate_tag_label(label)
    existing_id = get_prowlarr_tag_id(
        base_url, api_key, clean_label, timeout=timeout, secrets=secrets
    )
    if existing_id is not None:
        return existing_id

    created = _prowlarr_json(
        base_url,
        api_key,
        "POST",
        "/api/v1/tag",
        payload={"label": clean_label},
        timeout=timeout,
        secrets=secrets,
    )
    if not isinstance(created, dict) or not _is_int_id(created.get("id")):
        raise RuntimeError(f"Prowlarr did not return a valid tag ID for '{clean_label}'.")
    return created["id"]


def has_prowlarr_proxy_for_tag(
    base_url: str,
    api_key: str,
    tag_id: int,
    *,
    timeout: float = 10.0,
) -> bool:
    """Return True when at least one Prowlarr indexer proxy carries tag_id."""
    if not _is_int_id(tag_id):
        raise ValueError(f"Invalid Prowlarr tag ID: {tag_id!r}")
    existing = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/indexerproxy", timeout=timeout),
        "/api/v1/indexerproxy",
    )
    for item in existing:
        if not isinstance(item, dict):
            continue
        tags = item.get("tags")
        if isinstance(tags, list) and any(_is_int_id(t) and t == tag_id for t in tags):
            return True
    return False


def ensure_prowlarr_flaresolverr_proxy(
    base_url: str,
    api_key: str,
    *,
    host: str = "http://flaresolverr:8191/",
    request_timeout: int = 60,
    tag_label: str = "flaresolverr",
    name: str = "FlareSolverr",
    timeout: float = 10.0,
) -> bool:
    """Idempotently register the FlareSolverr indexer proxy in Prowlarr."""
    clean_host = _validate_http_url("FlareSolverr URL", host) + "/"
    if isinstance(request_timeout, bool) or not 1 <= request_timeout <= 180:
        raise ValueError(f"Invalid FlareSolverr requestTimeout: {request_timeout!r}")

    existing = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/indexerproxy", timeout=timeout),
        "/api/v1/indexerproxy",
    )
    if any(
        isinstance(item, dict) and str(item.get("implementation", "")).lower() == "flaresolverr"
        for item in existing
    ):
        return False

    tag_id = ensure_prowlarr_tag(base_url, api_key, tag_label, timeout=timeout)
    schemas = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/indexerproxy/schema", timeout=timeout),
        "/api/v1/indexerproxy/schema",
    )
    template = None
    for item in schemas:
        if (
            isinstance(item, dict)
            and str(item.get("implementation", "")).lower() == "flaresolverr"
        ):
            template = item
            break
    if template is None:
        raise RuntimeError("No FlareSolverr schema available from Prowlarr API.")

    payload: dict[str, Any] = json.loads(json.dumps(template))
    payload["name"] = name.strip() or "FlareSolverr"
    payload["tags"] = [tag_id]
    _set_field(payload, "host", clean_host)
    _set_field(payload, "requestTimeout", request_timeout)
    _set_field(payload, "maxTimeout", request_timeout)

    _prowlarr_json(
        base_url,
        api_key,
        "POST",
        "/api/v1/indexerproxy",
        payload=payload,
        timeout=timeout,
    )
    return True


def ensure_prowlarr_vpn_http_proxy(
    base_url: str,
    api_key: str,
    *,
    proxy_host: str = "gluetun",
    proxy_port: int = 8118,
    username: str = "",
    password: str = "",
    tag_label: str = "vpn",
    name: str = "Mediabox VPN (Gluetun)",
    timeout: float = 10.0,
) -> bool:
    """Idempotently register a tag-scoped Http indexer proxy targeting Gluetun."""
    clean_host = _validate_host(proxy_host)
    clean_port = _validate_port(proxy_port)
    clean_user = _validate_secret("proxy username", username, allow_empty=True)
    if _has_control_chars(password):
        raise ValueError("Invalid proxy password: contains control characters.")

    existing = _require_list(
        _prowlarr_json(
            base_url,
            api_key,
            "GET",
            "/api/v1/indexerproxy",
            timeout=timeout,
            secrets=(password,),
        ),
        "/api/v1/indexerproxy",
    )
    for item in existing:
        if not isinstance(item, dict):
            continue
        if str(item.get("implementation", "")).lower() != "http":
            continue
        fmap = _get_fields_map(item)
        existing_host = str(fmap.get("host") or "").strip().lower()
        existing_port = fmap.get("port")
        try:
            parsed_port = int(existing_port) if existing_port is not None else -1
        except (TypeError, ValueError):
            parsed_port = -1
        if existing_host == clean_host.lower() and parsed_port == clean_port:
            return False

    tag_id = ensure_prowlarr_tag(
        base_url, api_key, tag_label, timeout=timeout, secrets=(password,)
    )
    schemas = _require_list(
        _prowlarr_json(
            base_url,
            api_key,
            "GET",
            "/api/v1/indexerproxy/schema",
            timeout=timeout,
            secrets=(password,),
        ),
        "/api/v1/indexerproxy/schema",
    )
    template = None
    for item in schemas:
        if isinstance(item, dict) and str(item.get("implementation", "")).lower() == "http":
            template = item
            break
    if template is None:
        raise RuntimeError("No Http indexer proxy schema available from Prowlarr API.")

    payload: dict[str, Any] = json.loads(json.dumps(template))
    payload["name"] = name.strip() or "Mediabox VPN (Gluetun)"
    payload["tags"] = [tag_id]
    _set_field(payload, "host", clean_host)
    _set_field(payload, "port", clean_port)
    _set_field(payload, "username", clean_user)
    _set_field(payload, "password", password)

    _prowlarr_json(
        base_url,
        api_key,
        "POST",
        "/api/v1/indexerproxy",
        payload=payload,
        timeout=timeout,
        secrets=(password,),
    )
    return True


def has_prowlarr_application(
    base_url: str,
    api_key: str,
    implementation: str,
    *,
    timeout: float = 10.0,
) -> bool:
    """Return True when Prowlarr already has an application matching implementation."""
    canonical_impl = SUPPORTED_APPLICATIONS.get(implementation.strip().lower())
    if canonical_impl is None:
        raise ValueError(f"Unsupported Prowlarr application: {implementation!r}")
    existing = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/applications", timeout=timeout),
        "/api/v1/applications",
    )
    return any(
        isinstance(item, dict)
        and str(item.get("implementation", "")).lower() == canonical_impl.lower()
        for item in existing
    )


def ensure_prowlarr_application(
    base_url: str,
    api_key: str,
    implementation: str,
    *,
    app_url: str,
    app_api_key: str,
    prowlarr_url: str = "http://prowlarr:9696",
    sync_level: str = "fullSync",
    name: str = "",
    timeout: float = 10.0,
) -> bool:
    """Idempotently register a Sonarr, Radarr, Lidarr, or LazyLibrarian fullSync app in Prowlarr."""
    canonical_impl = SUPPORTED_APPLICATIONS.get(implementation.strip().lower())
    if canonical_impl is None:
        raise ValueError(f"Unsupported Prowlarr application: {implementation!r}")
    clean_app_url = _validate_http_url(f"{canonical_impl} URL", app_url)
    clean_prowlarr_url = _validate_http_url("Prowlarr internal URL", prowlarr_url)
    clean_app_key = _validate_secret(f"{canonical_impl} API key", app_api_key)

    existing = _require_list(
        _prowlarr_json(
            base_url,
            api_key,
            "GET",
            "/api/v1/applications",
            timeout=timeout,
            secrets=(clean_app_key,),
        ),
        "/api/v1/applications",
    )
    if any(
        isinstance(item, dict)
        and str(item.get("implementation", "")).lower() == canonical_impl.lower()
        for item in existing
    ):
        return False

    schemas = _require_list(
        _prowlarr_json(
            base_url,
            api_key,
            "GET",
            "/api/v1/applications/schema",
            timeout=timeout,
            secrets=(clean_app_key,),
        ),
        "/api/v1/applications/schema",
    )
    template = None
    for item in schemas:
        if (
            isinstance(item, dict)
            and str(item.get("implementation", "")).lower() == canonical_impl.lower()
        ):
            template = item
            break
    if template is None:
        raise RuntimeError(f"No {canonical_impl} schema available from Prowlarr API.")

    payload: dict[str, Any] = json.loads(json.dumps(template))
    payload["name"] = name.strip() or canonical_impl
    payload["syncLevel"] = sync_level
    _set_field(payload, "prowlarrUrl", clean_prowlarr_url)
    _set_field(payload, "baseUrl", clean_app_url)
    _set_field(payload, "apiKey", clean_app_key)

    _prowlarr_json(
        base_url,
        api_key,
        "POST",
        "/api/v1/applications",
        payload=payload,
        timeout=timeout,
        secrets=(clean_app_key,),
    )
    return True


def parse_prowlarr_indexers_env(raw: str | None) -> tuple[str, ...]:
    """Parse comma-separated Prowlarr indexer definition names from PROWLARR_INDEXERS."""
    if raw is None:
        return ()
    if _has_control_chars(raw):
        raise ValueError("PROWLARR_INDEXERS cannot contain control characters.")
    if not raw.strip():
        return ()

    result: list[str] = []
    for part in raw.split(","):
        item = part.strip().lower()
        if not item:
            continue
        if not _INDEXER_DEF_RE.fullmatch(item):
            raise ValueError(f"Invalid Prowlarr indexer definition name: {part.strip()!r}")
        if item not in result:
            result.append(item)
    return tuple(result)


def ensure_prowlarr_indexers(
    base_url: str,
    api_key: str,
    definitions: Iterable[str],
    *,
    tag_ids: Iterable[int] = (),
    app_profile_id: int = 1,
    timeout: float = 15.0,
) -> tuple[list[str], list[str]]:
    """Idempotently add user-specified Prowlarr indexer definitions from schema.

    Returns (added_definitions, warnings). Existing indexers matching definitionName
    or name are skipped without modifying them.
    """
    requested: list[str] = []
    for raw_def in definitions:
        if _has_control_chars(raw_def):
            raise ValueError("Invalid Prowlarr indexer definition name: contains control chars.")
        cleaned = raw_def.strip().lower()
        if not cleaned:
            continue
        if not _INDEXER_DEF_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid Prowlarr indexer definition name: {raw_def!r}")
        if cleaned not in requested:
            requested.append(cleaned)
    if not requested:
        return [], []

    clean_tags: list[int] = []
    for tid in tag_ids:
        if not _is_int_id(tid):
            raise ValueError(f"Invalid Prowlarr tag ID: {tid!r}")
        clean_tags.append(tid)

    existing = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/indexer", timeout=timeout),
        "/api/v1/indexer",
    )
    present_names: set[str] = set()
    for item in existing:
        if not isinstance(item, dict):
            continue
        def_name = str(item.get("definitionName") or "").strip().lower()
        name = str(item.get("name") or "").strip().lower()
        if def_name:
            present_names.add(def_name)
        if name:
            present_names.add(name)

    missing = [item for item in requested if item not in present_names]
    if not missing:
        return [], []

    schemas = _require_list(
        _prowlarr_json(base_url, api_key, "GET", "/api/v1/indexer/schema", timeout=timeout),
        "/api/v1/indexer/schema",
    )
    by_def: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for item in schemas:
        if not isinstance(item, dict):
            continue
        def_name = str(item.get("definitionName") or "").strip().lower()
        name = str(item.get("name") or "").strip().lower()
        if def_name and def_name not in by_def:
            by_def[def_name] = item
        if name and name not in by_name:
            by_name[name] = item

    added: list[str] = []
    warnings: list[str] = []
    for def_key in missing:
        template = by_def.get(def_key) or by_name.get(def_key)
        if template is None:
            warnings.append(f"Prowlarr indexer definition '{def_key}' was not found in schema.")
            continue
        payload: dict[str, Any] = json.loads(json.dumps(template))
        payload["enable"] = True
        payload["appProfileId"] = app_profile_id
        payload["tags"] = list(clean_tags)
        try:
            _prowlarr_json(
                base_url,
                api_key,
                "POST",
                "/api/v1/indexer?forceSave=true",
                payload=payload,
                timeout=timeout,
            )
            added.append(def_key)
        except ProwlarrTransportError as exc:
            raise ProwlarrTransportError(
                str(exc), added=added, warnings=warnings
            ) from exc
        except RuntimeError as exc:
            warnings.append(f"Could not add Prowlarr indexer '{def_key}': {exc}")

    return added, warnings
