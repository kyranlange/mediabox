"""Stdlib-only Immich HTTP client for readiness checks, admin sign-up, and scoped API keys."""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote, urlsplit

MAX_RESPONSE_BYTES = 65536
HOMEPAGE_API_KEY_NAME = "Mediabox Homepage"
HOMEPAGE_API_KEY_PERMISSIONS: tuple[str, ...] = ("server.statistics",)
IMPORT_API_KEY_NAME = "Mediabox One-Time Import"
EXTERNAL_LIBRARY_CONTAINER_PATH = "/external-photos"
EXTERNAL_LIBRARY_DEFAULT_NAME = "External Photos"
DEFAULT_EXTERNAL_EXCLUSION_PATTERNS: tuple[str, ...] = (
    "**/.private/**",
    "**/.*/**",
    "**/.stfolder/**",
    "**/.stversions/**",
    "**/.dtrash/**",
    "**/@eaDir/**",
    "**/._*",
)
DEFAULT_IMMICH_CLI_VERSION = "latest"
IMMICH_CLI_IMAGE_PREFIX = "ghcr.io/immich-app/immich-cli"
DOCKER_RM_TIMEOUT = 15.0
_STORAGE_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]
StorageLabelResolver = Callable[[str | None, bool], str | None]


def validate_storage_label(label: str) -> str:
    """Validate and return a safe Immich storage label for library/<label>/ paths."""
    cleaned = label.strip()
    if not _STORAGE_LABEL_RE.fullmatch(cleaned):
        raise ValueError(
            "Storage label must start with a letter or digit and contain only "
            "letters, digits, '-' or '_' (max 64 characters)."
        )
    return cleaned


def _get_current_user(
    base_url: str,
    access_token: str,
    *,
    request_timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch GET /api/users/me for the authenticated Immich session."""
    status, data = _json_request(
        base_url,
        "GET",
        "/api/users/me",
        bearer_token=access_token,
        timeout=request_timeout,
    )
    if not 200 <= status < 300 or not isinstance(data, dict):
        raise RuntimeError(f"Immich current-user lookup failed (HTTP {status}).")
    return data


def _update_user_storage_label(
    base_url: str,
    access_token: str,
    user_id: str,
    storage_label: str,
    *,
    request_timeout: float = 10.0,
) -> str:
    """Set storageLabel via PATCH /api/admin/users/{id}, falling back to PUT on 404/405."""
    cleaned = validate_storage_label(storage_label)
    api_path = f"/api/admin/users/{quote(user_id, safe='')}"
    payload = {"storageLabel": cleaned}
    # Immich v4 uses PATCH /api/admin/users/:id; older releases use PUT.
    status, data = _json_request(
        base_url,
        "PATCH",
        api_path,
        payload,
        bearer_token=access_token,
        timeout=request_timeout,
    )
    if status in (404, 405):
        status, data = _json_request(
            base_url,
            "PUT",
            api_path,
            payload,
            bearer_token=access_token,
            timeout=request_timeout,
        )
    if not 200 <= status < 300:
        raise RuntimeError(f"Immich storage label update failed (HTTP {status}).")
    if isinstance(data, dict):
        returned = data.get("storageLabel")
        if isinstance(returned, str) and returned.strip():
            return returned.strip()
    return cleaned


def _resolve_user_storage_label(
    base_url: str,
    access_token: str,
    login_data: dict[str, Any],
    *,
    storage_label: str | None = None,
    resolve_storage_label: StorageLabelResolver | None = None,
    replace_existing: bool = False,
    request_timeout: float = 10.0,
    warning_stream: TextIO,
) -> str | None:
    """Inspect /api/users/me and set storageLabel when unset (or replace_existing) and authorized."""
    me = _get_current_user(base_url, access_token, request_timeout=request_timeout)
    raw_current = me.get("storageLabel")
    current_label = (
        raw_current.strip() if isinstance(raw_current, str) and raw_current.strip() else None
    )
    raw_id = me.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raw_id = login_data.get("userId")
    user_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None
    is_admin = bool(me.get("isAdmin"))

    if current_label is not None:
        if not replace_existing:
            if storage_label is not None and storage_label != current_label:
                warning_stream.write(
                    f"Notice: keeping existing Immich storage label '{current_label}' "
                    f"(ignoring '{storage_label}' to avoid splitting library folders).\n"
                )
            return current_label
        if storage_label is None or storage_label == current_label:
            return current_label

    chosen_label = storage_label
    if chosen_label is None and resolve_storage_label is not None:
        raw_chosen = resolve_storage_label(None, is_admin)
        if raw_chosen and raw_chosen.strip():
            chosen_label = validate_storage_label(raw_chosen)

    if chosen_label is None:
        return None
    if not is_admin or user_id is None:
        warning_stream.write(
            "Warning: only an Immich administrator can set a storage label; "
            "set it under Immich Administration -> Users -> Edit.\n"
        )
        return None

    return _update_user_storage_label(
        base_url,
        access_token,
        user_id,
        chosen_label,
        request_timeout=request_timeout,
    )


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
    storage_label: str | None = None,
    replace_storage_label: bool = False,
    request_timeout: float = 10.0,
    warning_stream: TextIO | None = None,
) -> str:
    """Sign into Immich, optionally set storageLabel, mint a scoped API key, and log out."""
    _parse_base_url(base_url)
    if not email.strip() or not password:
        raise ValueError("Immich login email and password must be non-empty.")
    cleaned_label = (
        validate_storage_label(storage_label)
        if storage_label is not None and storage_label.strip()
        else None
    )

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
        if cleaned_label is not None:
            try:
                _resolve_user_storage_label(
                    base_url,
                    access_token,
                    login_data,
                    storage_label=cleaned_label,
                    replace_existing=replace_storage_label,
                    request_timeout=request_timeout,
                    warning_stream=warn,
                )
            except (OSError, RuntimeError) as exc:
                warn.write(
                    f"Warning: could not set Immich storage label ({exc}); "
                    "set it under Immich Administration -> Users -> Edit.\n"
                )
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


def _default_cli_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, text=True, check=False)


def _paths_overlap(first: Path, second: Path) -> bool:
    """Return True when two resolved paths are equal or one contains the other."""
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def validate_external_photo_dir(
    ext_dir: Path,
    photo_dir: Path | None,
    repo_root: Path | None = None,
) -> Path:
    """Validate an Immich external photo directory is real, existing, and disjoint."""
    raw_str = str(ext_dir)
    if any(ch in raw_str for ch in (":", "\n", "\r")):
        raise ValueError(f"External photo directory cannot contain ':' or newlines: {ext_dir}")
    if not ext_dir.is_absolute():
        raise ValueError(f"External photo directory must be an absolute path: {ext_dir}")
    if ext_dir.is_symlink():
        raise ValueError(
            f"External photo directory '{ext_dir}' is a symlink; enter the real directory path."
        )
    if not ext_dir.is_dir():
        raise ValueError(f"External photo directory does not exist: {ext_dir}")
    resolved_ext = ext_dir.resolve()
    ext_str = str(resolved_ext)
    if any(ch in ext_str for ch in (":", "\n", "\r")):
        raise ValueError(f"External photo directory cannot contain ':' or newlines: {resolved_ext}")
    if photo_dir is not None:
        resolved_photo = photo_dir.resolve()
        if _paths_overlap(resolved_ext, resolved_photo):
            raise ValueError(
                f"External photo directory '{resolved_ext}' overlaps Immich PHOTODIR "
                f"'{resolved_photo}'; keep external libraries separate from managed storage."
            )
    if repo_root is not None:
        resolved_repo = repo_root.resolve()
        if _paths_overlap(resolved_ext, resolved_repo):
            raise ValueError(
                f"Refusing to mount Mediabox repository '{resolved_repo}' (which contains "
                "secret .env files) into immich-server."
            )
    return resolved_ext


def _normalize_container_import_path(path: str) -> str:
    """Normalize an absolute container path for case-sensitive duplicate comparison."""
    cleaned = path.strip()
    if not cleaned.startswith("/") or any(ch in cleaned for ch in ("\n", "\r")):
        raise ValueError(f"External library import path must be an absolute path: {path!r}")
    return cleaned.rstrip("/") or "/"


def _split_top_level_commas(text: str) -> list[str]:
    """Split text on commas outside brace expansions ({a,b}), rejecting unbalanced braces."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
            current.append(ch)
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced braces in IMMICH_EXTERNAL_EXCLUSIONS.")
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if depth != 0:
        raise ValueError("Unbalanced braces in IMMICH_EXTERNAL_EXCLUSIONS.")
    parts.append("".join(current))
    return parts


def parse_external_exclusion_patterns(raw: str | None) -> tuple[str, ...]:
    """Parse comma-separated IMMICH_EXTERNAL_EXCLUSIONS (None -> defaults, '' -> empty)."""
    if raw is None:
        return DEFAULT_EXTERNAL_EXCLUSION_PATTERNS
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(
            "IMMICH_EXTERNAL_EXCLUSIONS cannot contain control characters or newlines."
        )
    cleaned = raw.strip()
    if not cleaned:
        return ()
    patterns: list[str] = []
    seen: set[str] = set()
    for part in _split_top_level_commas(cleaned):
        item = part.strip()
        if item and item not in seen:
            seen.add(item)
            patterns.append(item)
    return tuple(patterns)


def _normalize_exclusion_patterns(exclusion_patterns: Iterable[str] | None) -> list[str]:
    """Validate and normalize exclusion patterns for POST /api/libraries."""
    if exclusion_patterns is None:
        return list(DEFAULT_EXTERNAL_EXCLUSION_PATTERNS)
    patterns: list[str] = []
    seen: set[str] = set()
    for raw in exclusion_patterns:
        if any(ord(ch) < 32 for ch in raw):
            raise ValueError("External library exclusion pattern cannot contain control chars.")
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            patterns.append(item)
    return patterns


def ensure_external_library(
    base_url: str,
    email: str,
    password: str,
    *,
    import_path: str = EXTERNAL_LIBRARY_CONTAINER_PATH,
    name: str = EXTERNAL_LIBRARY_DEFAULT_NAME,
    exclusion_patterns: Iterable[str] | None = None,
    scan: bool = True,
    request_timeout: float = 10.0,
    warning_stream: TextIO | None = None,
) -> tuple[str, bool]:
    """Ensure an Immich external library exists for import_path, trigger initial scan, and log out.

    Returns (library_id, created) where created is False if a library already
    tracks import_path (skipping duplicate creation and rescan).
    """
    _parse_base_url(base_url)
    if not email.strip() or not password:
        raise ValueError("Immich login email and password must be non-empty.")
    normalized_path = _normalize_container_import_path(import_path)
    normalized_exclusions = _normalize_exclusion_patterns(exclusion_patterns)
    lib_name = name.strip() or EXTERNAL_LIBRARY_DEFAULT_NAME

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
        list_status, list_data = _json_request(
            base_url,
            "GET",
            "/api/libraries",
            bearer_token=access_token,
            timeout=request_timeout,
        )
        if not 200 <= list_status < 300 or not isinstance(list_data, list):
            raise RuntimeError(f"Immich external library listing failed (HTTP {list_status}).")

        for item in list_data:
            if not isinstance(item, dict):
                continue
            raw_paths = item.get("importPaths")
            if not isinstance(raw_paths, list):
                continue
            for existing_path in raw_paths:
                if (
                    isinstance(existing_path, str)
                    and existing_path.strip().startswith("/")
                    and (existing_path.strip().rstrip("/") or "/") == normalized_path
                ):
                    existing_id = item.get("id")
                    if isinstance(existing_id, str) and existing_id.strip():
                        return existing_id.strip(), False

        me = _get_current_user(base_url, access_token, request_timeout=request_timeout)
        if not bool(me.get("isAdmin")):
            raise RuntimeError("Immich administrator privileges are required to create a library.")
        raw_id = me.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raw_id = login_data.get("userId")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise RuntimeError("Immich user profile did not include a user ID.")
        owner_id = raw_id.strip()

        create_status, create_data = _json_request(
            base_url,
            "POST",
            "/api/libraries",
            {
                "ownerId": owner_id,
                "name": lib_name,
                "importPaths": [normalized_path],
                "exclusionPatterns": normalized_exclusions,
            },
            bearer_token=access_token,
            timeout=request_timeout,
        )
        if not 200 <= create_status < 300 or not isinstance(create_data, dict):
            raise RuntimeError(f"Immich external library creation failed (HTTP {create_status}).")
        raw_lib_id = create_data.get("id")
        if not isinstance(raw_lib_id, str) or not raw_lib_id.strip():
            raise RuntimeError("Immich external library response did not include a library ID.")
        lib_id = raw_lib_id.strip()

        if scan:
            try:
                scan_status, _scan_data = _json_request(
                    base_url,
                    "POST",
                    f"/api/libraries/{quote(lib_id, safe='')}/scan",
                    bearer_token=access_token,
                    timeout=request_timeout,
                )
                if not 200 <= scan_status < 300:
                    warn.write(
                        f"Warning: Immich external library scan returned HTTP {scan_status}; "
                        "trigger a scan under Immich Administration -> External Libraries.\n"
                    )
            except (OSError, RuntimeError) as exc:
                warn.write(
                    f"Warning: could not trigger Immich external library scan ({exc}); "
                    "trigger a scan under Immich Administration -> External Libraries.\n"
                )
        return lib_id, True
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
                    f"Warning: Immich temporary session logout returned HTTP {logout_status}; "
                    "revoke active sessions under Immich Account Settings.\n"
                )
        except (OSError, RuntimeError) as exc:
            warn.write(
                f"Warning: Immich temporary session logout failed ({exc}); "
                "revoke active sessions under Immich Account Settings.\n"
            )


def validate_import_source(
    source_dir: Path,
    photo_dir: Path | None,
    repo_root: Path | None = None,
    external_photo_dir: Path | None = None,
) -> Path:
    """Validate source_dir is an existing directory disjoint from PHOTODIR, external, and REPO_ROOT."""
    if not source_dir.is_dir():
        raise ValueError(f"Import source directory does not exist: {source_dir}")
    resolved_src = source_dir.resolve()
    src_str = str(resolved_src)
    if any(ch in src_str for ch in (":", "\n", "\r")):
        raise ValueError(f"Import source path cannot contain ':' or newlines: {resolved_src}")
    if photo_dir is not None:
        resolved_photo = photo_dir.resolve()
        if _paths_overlap(resolved_src, resolved_photo):
            raise ValueError(
                f"Import source '{resolved_src}' overlaps Immich PHOTODIR '{resolved_photo}'; "
                "use a separate PHOTODIR before importing."
            )
    if external_photo_dir is not None:
        resolved_ext = external_photo_dir.resolve()
        if _paths_overlap(resolved_src, resolved_ext):
            raise ValueError(
                f"Import source '{resolved_src}' overlaps Immich external photo library "
                f"'{resolved_ext}'; importing it would duplicate assets already indexed in place."
            )
    if repo_root is not None:
        resolved_repo = repo_root.resolve()
        if _paths_overlap(resolved_src, resolved_repo):
            raise ValueError(
                f"Refusing to mount Mediabox repository '{resolved_repo}' (which contains "
                "secret .env files) into immich-cli."
            )
    return resolved_src


def import_directory_via_cli(
    base_url: str,
    email: str,
    password: str,
    source_dir: Path,
    *,
    uid: int,
    gid: int,
    photo_dir: Path | None = None,
    external_photo_dir: Path | None = None,
    repo_root: Path | None = None,
    cli_version: str = DEFAULT_IMMICH_CLI_VERSION,
    storage_label: str | None = None,
    resolve_storage_label: StorageLabelResolver | None = None,
    request_timeout: float = 10.0,
    runner: CommandRunner | None = None,
    warning_stream: TextIO | None = None,
) -> str | None:
    """Import an existing photo directory into Immich via containerised immich-cli.

    Optionally inspects /api/users/me and sets the user's storageLabel before
    uploading (never overwriting an existing label). Mounts source_dir read-only
    inside a named ephemeral non-root immich-cli container, passes a temporary
    API key via a read-only chmod-600 auth.yml mount (never on argv or in
    Docker Config.Env), traps SIGTERM/SIGHUP so finally executes on disconnect
    while shielding signals during cleanup, and removes the temp config,
    interrupted container, temporary API key, and login session in finally.
    Returns the active storage label (if known).
    """
    _parse_base_url(base_url)
    if not email.strip() or not password:
        raise ValueError("Immich login email and password must be non-empty.")

    tag = cli_version.strip() or DEFAULT_IMMICH_CLI_VERSION
    if any(ch.isspace() or ord(ch) < 32 for ch in tag):
        raise ValueError(f"Invalid Immich CLI version tag: {cli_version!r}")

    cleaned_label = (
        validate_storage_label(storage_label)
        if storage_label is not None and storage_label.strip()
        else None
    )
    resolved_src = validate_import_source(
        source_dir,
        photo_dir,
        repo_root=repo_root,
        external_photo_dir=external_photo_dir,
    )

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
    run = _default_cli_runner if runner is None else runner
    key_id: str | None = None
    tmp_cfg_dir: Path | None = None
    container_name = f"mediabox-immich-cli-{secrets.token_hex(6)}"
    container_started = False
    container_finished = False
    active_label: str | None = None

    # Trap SIGTERM/SIGHUP on the main thread using SystemExit (a BaseException, not
    # OSError) so SSH disconnects run finally cleanup and propagate non-zero exit.
    is_main_thread = threading.current_thread() is threading.main_thread()
    prev_handlers: dict[int, Any] = {}
    if is_main_thread:

        def _handle_term(signum: int, _frame: Any) -> None:
            raise SystemExit(128 + signum)

        for sig_name in ("SIGTERM", "SIGHUP"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_term)

    try:
        if cleaned_label is not None or resolve_storage_label is not None:
            active_label = _resolve_user_storage_label(
                base_url,
                access_token,
                login_data,
                storage_label=cleaned_label,
                resolve_storage_label=resolve_storage_label,
                request_timeout=request_timeout,
                warning_stream=warn,
            )

        # immich-cli requires full user-scoped permissions for asset hashing + upload;
        # the temporary key is deleted in finally immediately after upload finishes.
        key_status, key_data = _json_request(
            base_url,
            "POST",
            "/api/api-keys",
            {"name": IMPORT_API_KEY_NAME, "permissions": ["all"]},
            bearer_token=access_token,
            timeout=request_timeout,
        )
        if not 200 <= key_status < 300 or not isinstance(key_data, dict):
            raise RuntimeError(f"Immich upload API key creation failed (HTTP {key_status}).")

        # Record key_id before validating secret so a malformed secret still revokes the key.
        api_key_obj = key_data.get("apiKey")
        if isinstance(api_key_obj, dict) and isinstance(api_key_obj.get("id"), str):
            candidate_id = api_key_obj["id"].strip()
            if candidate_id:
                key_id = candidate_id

        secret = key_data.get("secret")
        if (
            key_id is None
            or not isinstance(secret, str)
            or not secret.strip()
            or "\n" in secret
            or "\r" in secret
        ):
            raise RuntimeError("Immich returned an invalid upload API key response.")

        # Mount a 0700 temp dir containing 0600 auth.yml via IMMICH_CONFIG_DIR instead of
        # --env-file so IMMICH_API_KEY never enters Docker Config.Env (readable via dockerproxy).
        tmp_cfg_dir = Path(tempfile.mkdtemp(prefix="mediabox-immich-cfg."))
        os.chmod(tmp_cfg_dir, 0o700)
        auth_path = tmp_cfg_dir / "auth.yml"
        fd = os.open(auth_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                instance_url = f"{base_url.rstrip('/')}/api"
                handle.write(f"instanceUrl: {json.dumps(instance_url)}\n")
                handle.write(f"apiKey: {json.dumps(secret.strip())}\n")
            os.chmod(auth_path, 0o600)
        except Exception:
            if fd != -1:
                os.close(fd)
            raise

        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--user",
            f"{uid}:{gid}",
            "--security-opt",
            "no-new-privileges:true",
            "-e",
            "HOME=/tmp",
            "-e",
            "IMMICH_CONFIG_DIR=/tmp/immich-cfg",
            "-v",
            f"{tmp_cfg_dir}:/tmp/immich-cfg:ro",
            "-v",
            f"{resolved_src}:/import:ro",
            f"{IMMICH_CLI_IMAGE_PREFIX}:{tag}",
            "upload",
            "--recursive",
            "/import",
        ]
        container_started = True
        proc = run(cmd)
        container_finished = True
        if proc.returncode != 0:
            raise RuntimeError(f"Immich CLI upload exited with status {proc.returncode}.")
        return active_label
    finally:
        # Shield termination signals until cleanup finishes so a second Ctrl-C or
        # SIGTERM cannot leak the temp auth file, temporary API key, or login session.
        if is_main_thread:
            for sig_name in ("SIGINT", "SIGTERM", "SIGHUP"):
                sig = getattr(signal, sig_name, None)
                if sig is not None:
                    if sig not in prev_handlers:
                        prev_handlers[sig] = signal.getsignal(sig)
                    with contextlib.suppress(ValueError, OSError):
                        signal.signal(sig, signal.SIG_IGN)
        try:
            if tmp_cfg_dir is not None:
                with contextlib.suppress(OSError):
                    (tmp_cfg_dir / "auth.yml").unlink(missing_ok=True)
                shutil.rmtree(tmp_cfg_dir, ignore_errors=True)
            if container_started and not container_finished:
                rm_cmd = ["docker", "rm", "-f", container_name]
                with contextlib.suppress(
                    OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt
                ):
                    if runner is None:
                        subprocess.run(rm_cmd, text=True, check=False, timeout=DOCKER_RM_TIMEOUT)
                    else:
                        run(rm_cmd)
            if key_id is not None:
                try:
                    del_status, _del_data = _json_request(
                        base_url,
                        "DELETE",
                        f"/api/api-keys/{quote(key_id, safe='')}",
                        bearer_token=access_token,
                        timeout=request_timeout,
                    )
                    if not 200 <= del_status < 300:
                        warn.write(
                            f"Warning: could not delete temporary Immich import API key "
                            f"(HTTP {del_status}); revoke '{IMPORT_API_KEY_NAME}' under "
                            "Immich Account Settings -> API Keys.\n"
                        )
                except (OSError, RuntimeError) as exc:
                    warn.write(
                        f"Warning: could not delete temporary Immich import API key ({exc}); "
                        f"revoke '{IMPORT_API_KEY_NAME}' under Immich Account Settings -> API Keys.\n"
                    )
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
                        f"Warning: Immich temporary session logout returned HTTP {logout_status}; "
                        "revoke active sessions under Immich Account Settings.\n"
                    )
            except (OSError, RuntimeError) as exc:
                warn.write(
                    f"Warning: Immich temporary session logout failed ({exc}); "
                    "revoke active sessions under Immich Account Settings.\n"
                )
        finally:
            for sig, handler in prev_handlers.items():
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, handler)
