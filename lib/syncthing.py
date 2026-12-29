"""Stdlib-only Syncthing REST API client for GUI setup, devices, folders, and .stignore."""

from __future__ import annotations

import errno
import http.client
import json
import os
import posixpath
import re
import ssl
import stat
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 1_048_576

IMMICH_LIBRARY_FOLDER_ID = "immich-library"
IMMICH_LIBRARY_FOLDER_LABEL = "Immich Library"
IMMICH_LIBRARY_CONTAINER_PATH = "/data/immich-library"
IMMICH_LIBRARY_MARKER_NAME = ".immich"

EXTERNAL_PHOTOS_FOLDER_ID = "external-photos"
EXTERNAL_PHOTOS_FOLDER_LABEL = "Photos"
EXTERNAL_PHOTOS_CONTAINER_PATH = "/data/photos"

DEFAULT_STAGGERED_MAX_AGE_DAYS = 90
VALID_FOLDER_TYPES = ("sendreceive", "sendonly", "receiveonly")

# Exclude local desktop photo-manager databases, caches, and trash from sync while
# keeping .private synced to the NAS (Immich excludes **/.private/** separately).
DEFAULT_PHOTOS_STIGNORE = (
    "// Local photo-manager databases, caches, and trash (managed by Mediabox)\n"
    "digikam4.db*\n"
    "thumbnails-digikam.db*\n"
    "recognition.db*\n"
    "similarity.db*\n"
    ".dtrash\n"
    ".duplicates_quarantine\n"
    ".non_photo_quarantine\n"
    "**/.immich\n"
)

_DEVICE_ID_RE = re.compile(r"^[A-Z2-7]{7}(?:-[A-Z2-7]{7}){7}$")


def validate_base_url(base_url: str) -> str:
    """Validate and return a Syncthing HTTP(S) base URL without trailing whitespace."""
    _parse_base_url(base_url)
    return base_url


def validate_device_id(device_id: str) -> str:
    """Validate and normalize a 56-char hyphenated Syncthing Device ID."""
    if not device_id or any(ord(ch) < 32 or ord(ch) == 127 for ch in device_id):
        raise ValueError("Invalid Syncthing Device ID.")
    cleaned = device_id.strip().upper()
    if not _DEVICE_ID_RE.fullmatch(cleaned):
        raise ValueError(
            "Invalid Syncthing Device ID (expected 8 groups of 7 base32 characters, "
            "e.g. AAAAAAA-BBBBBBB-...-HHHHHHH)."
        )
    return cleaned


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
    ssl_context: ssl.SSLContext | None = None,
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

    conn: http.client.HTTPConnection
    if scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl_context)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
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
    ssl_context: ssl.SSLContext | None = None,
) -> dict[str, Any] | None:
    """Poll GET /rest/config/gui until Syncthing responds with a JSON object or times out."""
    _parse_base_url(base_url)
    _validate_api_key(api_key)
    deadline = time.monotonic() + max(0.0, timeout)

    while True:
        try:
            status, data = _json_request(
                base_url,
                "GET",
                "/rest/config/gui",
                api_key,
                timeout=request_timeout,
                ssl_context=ssl_context,
            )
        except ssl.SSLError as exc:
            # Fail fast on TLS certificate or handshake errors rather than stalling
            # until timeout (ssl.SSLError subclasses OSError).
            raise RuntimeError(f"Syncthing TLS handshake failed: {exc}") from exc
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
    ssl_context: ssl.SSLContext | None = None,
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
        ssl_context=ssl_context,
    )
    if not 200 <= status < 300:
        raise RuntimeError(f"Syncthing GUI credential update failed (HTTP {status}).")


def get_system_status(
    base_url: str,
    api_key: str,
    *,
    request_timeout: float = 10.0,
    ssl_context: ssl.SSLContext | None = None,
) -> dict[str, Any]:
    """Fetch GET /rest/system/status (including myID and tilde) from Syncthing."""
    status, data = _json_request(
        base_url,
        "GET",
        "/rest/system/status",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= status < 300 and isinstance(data, dict)):
        raise RuntimeError(f"Syncthing system status request failed (HTTP {status}).")
    return data


def _normalize_folder_path(path: str, *, tilde_home: str | None = None) -> str:
    """Normalize a Syncthing folder path, expanding leading '~' against tilde_home."""
    cleaned = path.strip()
    if tilde_home:
        home = tilde_home.strip().rstrip("/") or "/"
        if cleaned == "~":
            cleaned = home
        elif cleaned.startswith("~/"):
            cleaned = posixpath.join(home, cleaned[2:])
    return posixpath.normpath(cleaned)


def ensure_device(
    base_url: str,
    api_key: str,
    device_id: str,
    name: str,
    *,
    addresses: list[str] | None = None,
    request_timeout: float = 10.0,
    ssl_context: ssl.SSLContext | None = None,
) -> bool:
    """Idempotently add a remote Syncthing device using Syncthing's device defaults.

    Returns True when a new device was created, or False when device_id already exists.
    """
    normalized_id = validate_device_id(device_id)
    cleaned_name = name.strip()
    if not cleaned_name or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_name):
        raise ValueError("Syncthing device name must be non-empty without control characters.")

    cleaned_addresses: list[str] | None = None
    if addresses is not None:
        cleaned_addresses = []
        for addr in addresses:
            item = addr.strip()
            if not item or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in item):
                raise ValueError(f"Invalid Syncthing device address: {addr!r}")
            cleaned_addresses.append(item)
        if not cleaned_addresses:
            raise ValueError("Syncthing device addresses cannot be empty.")

    status, existing = _json_request(
        base_url,
        "GET",
        "/rest/config/devices",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= status < 300 and isinstance(existing, list)):
        raise RuntimeError(f"Failed to list Syncthing devices (HTTP {status}).")

    for dev in existing:
        if isinstance(dev, dict) and str(dev.get("deviceID", "")).strip().upper() == normalized_id:
            return False

    def_status, default_dev = _json_request(
        base_url,
        "GET",
        "/rest/config/defaults/device",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= def_status < 300 and isinstance(default_dev, dict)):
        raise RuntimeError(f"Failed to read Syncthing device defaults (HTTP {def_status}).")

    payload = dict(default_dev)
    payload["deviceID"] = normalized_id
    payload["name"] = cleaned_name
    if cleaned_addresses is not None:
        payload["addresses"] = cleaned_addresses

    post_status, _resp = _json_request(
        base_url,
        "POST",
        "/rest/config/devices",
        api_key,
        payload,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not 200 <= post_status < 300:
        raise RuntimeError(f"Failed to add Syncthing device (HTTP {post_status}).")
    return True


def find_folder_by_path(
    base_url: str,
    api_key: str,
    path: str,
    *,
    tilde_home: str | None = None,
    request_timeout: float = 10.0,
    ssl_context: ssl.SSLContext | None = None,
) -> dict[str, Any] | None:
    """Return the first configured Syncthing folder matching normalized path, or None."""
    cleaned_path = path.strip()
    if not cleaned_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_path):
        raise ValueError("Syncthing folder path must be non-empty without control characters.")

    status, existing = _json_request(
        base_url,
        "GET",
        "/rest/config/folders",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= status < 300 and isinstance(existing, list)):
        raise RuntimeError(f"Failed to list Syncthing folders (HTTP {status}).")

    target_norm = _normalize_folder_path(cleaned_path, tilde_home=tilde_home)
    for folder in existing:
        if not isinstance(folder, dict):
            continue
        raw_existing_path = str(folder.get("path", "")).strip()
        if (
            raw_existing_path
            and _normalize_folder_path(raw_existing_path, tilde_home=tilde_home) == target_norm
        ):
            return folder
    return None


def ensure_folder(
    base_url: str,
    api_key: str,
    *,
    folder_id: str,
    label: str,
    path: str,
    folder_type: str,
    marker_name: str | None = None,
    staggered_max_age_days: int | None = None,
    device_ids: list[str] | None = None,
    tilde_home: str | None = None,
    request_timeout: float = 10.0,
    ssl_context: ssl.SSLContext | None = None,
) -> bool:
    """Idempotently add a Syncthing folder using Syncthing's folder defaults.

    Skips creation (returns False) if a folder with the same ID or normalized path
    already exists. Explicitly sets blank encryptionPassword on linked devices so
    unencrypted LAN/Tailscale sync cannot mismatch.
    """
    cleaned_id = folder_id.strip()
    if not cleaned_id or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_id):
        raise ValueError("Syncthing folder ID must be non-empty without whitespace.")
    cleaned_label = label.strip()
    if not cleaned_label or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_label):
        raise ValueError("Syncthing folder label must be non-empty without control characters.")
    cleaned_path = path.strip()
    if not cleaned_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_path):
        raise ValueError("Syncthing folder path must be non-empty without control characters.")
    if folder_type not in VALID_FOLDER_TYPES:
        raise ValueError(f"Unsupported Syncthing folder type: {folder_type!r}")

    cleaned_marker: str | None = None
    if marker_name is not None:
        cleaned_marker = marker_name.strip()
        if not cleaned_marker or any(
            ch in ("/", "\\") or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned_marker
        ):
            raise ValueError(f"Invalid Syncthing marker name: {marker_name!r}")

    if staggered_max_age_days is not None and (
        isinstance(staggered_max_age_days, bool) or staggered_max_age_days < 0
    ):
        raise ValueError("staggered_max_age_days must be a non-negative integer.")

    normalized_devices: list[str] | None = None
    if device_ids is not None:
        normalized_devices = [validate_device_id(dev_id) for dev_id in device_ids]

    status, existing = _json_request(
        base_url,
        "GET",
        "/rest/config/folders",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= status < 300 and isinstance(existing, list)):
        raise RuntimeError(f"Failed to list Syncthing folders (HTTP {status}).")

    target_norm_path = _normalize_folder_path(cleaned_path, tilde_home=tilde_home)
    for folder in existing:
        if not isinstance(folder, dict):
            continue
        if str(folder.get("id", "")).strip() == cleaned_id:
            return False
        raw_existing_path = str(folder.get("path", "")).strip()
        if (
            raw_existing_path
            and _normalize_folder_path(raw_existing_path, tilde_home=tilde_home) == target_norm_path
        ):
            return False

    def_status, default_folder = _json_request(
        base_url,
        "GET",
        "/rest/config/defaults/folder",
        api_key,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not (200 <= def_status < 300 and isinstance(default_folder, dict)):
        raise RuntimeError(f"Failed to read Syncthing folder defaults (HTTP {def_status}).")

    payload = dict(default_folder)
    payload["id"] = cleaned_id
    payload["label"] = cleaned_label
    payload["path"] = cleaned_path
    payload["type"] = folder_type
    if cleaned_marker is not None:
        payload["markerName"] = cleaned_marker
    if staggered_max_age_days is not None:
        payload["versioning"] = {
            "type": "staggered",
            "params": {"maxAge": str(staggered_max_age_days * 86400)},
            "cleanupIntervalS": 3600,
            "fsPath": "",
            "fsType": "basic",
        }
    if normalized_devices is not None:
        payload["devices"] = [
            {"deviceID": dev_id, "introducedBy": "", "encryptionPassword": ""}
            for dev_id in normalized_devices
        ]

    post_status, _resp = _json_request(
        base_url,
        "POST",
        "/rest/config/folders",
        api_key,
        payload,
        timeout=request_timeout,
        ssl_context=ssl_context,
    )
    if not 200 <= post_status < 300:
        raise RuntimeError(f"Failed to add Syncthing folder '{cleaned_id}' (HTTP {post_status}).")
    return True


def ensure_stignore(
    folder_path: Path,
    content: str = DEFAULT_PHOTOS_STIGNORE,
    *,
    gid: int | None = None,
    world_readable_fallback: bool = False,
) -> bool:
    """Create .stignore in folder_path when absent without overwriting user edits.

    Opens folder_path via O_DIRECTORY | O_NOFOLLOW and operates through dir_fd to
    prevent symlink traversal or non-regular file collisions. Returns True if
    created, or False if a regular .stignore already exists.
    """
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(folder_path, dir_flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(
                f"Refusing to write .stignore inside symlink directory: {folder_path}"
            ) from exc
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            raise RuntimeError(f"Syncthing folder directory does not exist: {folder_path}") from exc
        raise

    stignore = folder_path / ".stignore"
    try:
        file_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(".stignore", file_flags, 0o664, dir_fd=dir_fd)
        except FileExistsError:
            st = os.lstat(".stignore", dir_fd=dir_fd)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(f"Refusing to use symlink .stignore: {stignore}") from None
            if not stat.S_ISREG(st.st_mode):
                raise RuntimeError(f"Refusing non-regular .stignore: {stignore}") from None
            return False
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RuntimeError(f"Refusing to use symlink .stignore: {stignore}") from exc
            raise

        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            # Ensure the Syncthing container account can read .stignore even under
            # a restrictive operator umask (e.g. 0077) or missing group membership.
            if gid is not None:
                try:
                    os.fchown(handle.fileno(), -1, gid)
                    os.fchmod(handle.fileno(), 0o664)
                except OSError:
                    if world_readable_fallback:
                        os.fchmod(handle.fileno(), 0o644)
            elif world_readable_fallback:
                os.fchmod(handle.fileno(), 0o644)
        return True
    finally:
        os.close(dir_fd)
