"""LazyLibrarian config.ini API enablement and HTTP readiness helpers."""

from __future__ import annotations

import errno
import http.client
import json
import os
import secrets
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_LAZYLIBRARIAN_PORT = 5299
MAX_CONFIG_BYTES = 1_048_576
MAX_READY_RESPONSE_BYTES = 65_536

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_AUTH_FAILURE_MARKERS = ("incorrect api key", "missing api key", "api not enabled")


@dataclass(frozen=True)
class LazyLibrarianApiState:
    """Parsed API enablement state from LazyLibrarian's config.ini."""

    api_key: str | None
    needs_enable: bool
    user_disabled: bool


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _is_valid_api_key(value: str) -> bool:
    return bool(value) and not _has_control_chars(value) and not any(ch.isspace() for ch in value)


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


def _unquote(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ('"', "'"):
        return stripped[1:-1].strip()
    return stripped


def _ensure_real_parent_dir(config_path: Path) -> None:
    """Refuse symlinked or non-directory parent paths before accessing config.ini."""
    parent_st = config_path.parent.lstat()
    if stat.S_ISLNK(parent_st.st_mode) or not stat.S_ISDIR(parent_st.st_mode):
        raise RuntimeError(f"{config_path.parent} exists and is not a real directory.")


def _assert_regular_target_before_open(config_path: Path) -> None:
    """Refuse symlinks and non-regular files (such as FIFOs) before os.open."""
    st = config_path.lstat()
    if stat.S_ISLNK(st.st_mode):
        raise RuntimeError(f"Refusing to access symlink {config_path}.")
    if not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"{config_path} is not a regular file.")


def _read_regular_config_bytes(config_path: Path) -> bytes:
    """Read a bounded regular config.ini file as raw bytes without following symlinks or FIFOs."""
    _ensure_real_parent_dir(config_path)
    _assert_regular_target_before_open(config_path)

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(config_path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(f"Refusing to read symlink {config_path}.") from exc
        if exc.errno == errno.ENXIO:
            raise RuntimeError(f"{config_path} is not a regular file.") from exc
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"{config_path} is not a regular file.")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            # Read one byte past the cap to detect oversized files without buffering them.
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)

    if len(raw) > MAX_CONFIG_BYTES:
        raise RuntimeError(f"{config_path} exceeds {MAX_CONFIG_BYTES} bytes.")
    return raw


def _decode_config_bytes(raw: bytes, label: str = "config.ini") -> str:
    """Decode config.ini bytes as UTF-8, stripping any UTF-8 BOM."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"{label} is not valid UTF-8.") from exc


def _write_all_bytes(fd: int, data: bytes) -> None:
    """Write every byte in data to fd using a loop over os.write."""
    view = memoryview(data)
    written = 0
    while written < len(data):
        chunk = os.write(fd, view[written:])
        if chunk <= 0:
            raise OSError(errno.EIO, "Short write while updating config.ini.")
        written += chunk


def _write_existing_regular_config(
    config_path: Path,
    content: str,
    *,
    original_bytes: bytes | None = None,
    preserve_bom: bool = False,
) -> None:
    """Overwrite an existing regular config.ini in place, preserving ownership and rolling back on error."""
    _ensure_real_parent_dir(config_path)
    _assert_regular_target_before_open(config_path)
    # Pre-encode before opening or truncating so encoding errors never wipe config.ini.
    new_bytes = content.encode("utf-8-sig" if preserve_bom else "utf-8")

    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(config_path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(f"Refusing to write symlink {config_path}.") from exc
        if exc.errno == errno.ENXIO:
            raise RuntimeError(f"{config_path} is not a regular file.") from exc
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"{config_path} is not a regular file.")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            _write_all_bytes(fd, new_bytes)
        except OSError as exc:
            if original_bytes is not None:
                # Best-effort in-place restore preserves inode ownership/mode; raise a new
                # OSError with rollback status so callers printing str(exc) see truncation risk.
                try:
                    os.ftruncate(fd, 0)
                    os.lseek(fd, 0, os.SEEK_SET)
                    _write_all_bytes(fd, original_bytes)
                except OSError as rb_exc:
                    raise OSError(
                        exc.errno,
                        f"{exc.strerror or exc}; rollback failed ({rb_exc}); "
                        f"{config_path} may be truncated.",
                    ) from exc
            raise
    finally:
        os.close(fd)


def _is_subsection_header(stripped: str) -> bool:
    """Return True for a ConfigObj [[subsection]] header with optional trailing #/; comment."""
    if not stripped.startswith("[["):
        return False
    close_idx = stripped.find("]]", 2)
    if close_idx == -1:
        return False
    trailing = stripped[close_idx + 2 :].lstrip()
    return not trailing or trailing.startswith(("#", ";"))


def _parse_section_header(stripped: str) -> str | None:
    """Parse a top-level [Section] header (allowing trailing #/; comments), ignoring subsections."""
    if not stripped.startswith("[") or stripped.startswith("[["):
        return None
    close_idx = stripped.find("]")
    if close_idx <= 1:
        return None
    trailing = stripped[close_idx + 1 :].lstrip()
    if trailing and not trailing.startswith(("#", ";")):
        return None
    return stripped[1:close_idx].strip().lower()


def _inspect_config_text(text: str) -> tuple[str, bool, bool | None, str]:
    """Return (target_section, section_exists, api_enabled, api_key) from config.ini text."""
    api_section_count = 0
    general_section_count = 0
    section_values: dict[str, dict[str, str]] = {
        "api": {},
        "general": {},
    }
    current_section: str | None = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        header = _parse_section_header(stripped)
        if header is not None:
            if header == "api":
                api_section_count += 1
                current_section = "api"
            elif header == "general":
                general_section_count += 1
                current_section = "general"
            else:
                current_section = None
            continue
        if _is_subsection_header(stripped) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            current_section = None
            continue
        if current_section is None or "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        lower_key = key.strip().lower()
        if lower_key in ("api_enabled", "api_key"):
            section_values[current_section][lower_key] = raw_val

    if api_section_count > 1:
        raise ValueError("Duplicate [API] sections in LazyLibrarian config.ini.")
    if api_section_count == 0 and general_section_count > 1:
        raise ValueError("Duplicate [General] sections in LazyLibrarian config.ini.")

    if api_section_count == 1:
        target_section = "API"
        section_exists = True
        values = section_values["api"]
    elif section_values["general"]:
        target_section = "General"
        section_exists = True
        values = section_values["general"]
    else:
        target_section = "API"
        section_exists = False
        values = {}

    raw_enabled = _unquote(values.get("api_enabled", "")).lower()
    if raw_enabled in _TRUE_VALUES:
        api_enabled: bool | None = True
    elif raw_enabled in _FALSE_VALUES:
        api_enabled = False
    else:
        api_enabled = None

    raw_key = values.get("api_key", "")
    # Reject keys containing control characters or internal whitespace without echoing them.
    api_key = _unquote(raw_key)
    if api_key and not _is_valid_api_key(api_key):
        raise ValueError("Invalid LazyLibrarian api_key in config.ini.")
    if not api_key and raw_key.strip() and _has_control_chars(raw_key):
        raise ValueError("Invalid LazyLibrarian api_key in config.ini.")

    return target_section, section_exists, api_enabled, api_key


def parse_lazylibrarian_api_state(text: str) -> LazyLibrarianApiState:
    """Parse API enablement and key state from LazyLibrarian config.ini contents."""
    cleaned = text.removeprefix("\ufeff")
    _section, _exists, api_enabled, api_key = _inspect_config_text(cleaned)
    if api_enabled is True and api_key:
        return LazyLibrarianApiState(api_key=api_key, needs_enable=False, user_disabled=False)
    if api_enabled is False and api_key:
        return LazyLibrarianApiState(api_key=None, needs_enable=False, user_disabled=True)
    return LazyLibrarianApiState(api_key=None, needs_enable=True, user_disabled=False)


def read_lazylibrarian_api_state(config_path: Path) -> LazyLibrarianApiState:
    """Read and parse API enablement state from a regular LazyLibrarian config.ini."""
    raw = _read_regular_config_bytes(config_path)
    return parse_lazylibrarian_api_state(_decode_config_bytes(raw, str(config_path)))


def enable_lazylibrarian_api_in_config(
    config_path: Path,
    *,
    generated_key: str | None = None,
) -> tuple[str | None, bool]:
    """Enable LazyLibrarian's API in config.ini without overwriting user-disabled setups.

    Returns (api_key, changed). Preserves existing comments, formatting, line endings,
    and unrelated sections, and refuses symlinks, non-regular files, duplicate [API]
    sections, and oversized files.
    """
    original_bytes = _read_regular_config_bytes(config_path)
    has_bom = original_bytes.startswith(b"\xef\xbb\xbf")
    original = _decode_config_bytes(original_bytes, str(config_path))
    target_section, section_exists, api_enabled, existing_key = _inspect_config_text(original)
    if api_enabled is True and existing_key:
        return existing_key, False
    if api_enabled is False and existing_key:
        return None, False

    key = existing_key or (generated_key if generated_key is not None else secrets.token_hex(16))
    if not _is_valid_api_key(key):
        raise ValueError("Invalid LazyLibrarian api_key value.")

    desired = {
        "api_enabled": "True",
        "api_key": key,
    }
    if "\r\n" in original:
        default_eol = "\r\n"
    elif "\r" in original:
        default_eol = "\r"
    else:
        default_eol = "\n"

    if not section_exists:
        prefix = ""
        if original:
            prefix = default_eol if original.endswith(("\n", "\r")) else default_eol + default_eol
        updated = (
            f"{original}{prefix}[API]{default_eol}"
            f"api_enabled = True{default_eol}"
            f"api_key = {key}{default_eol}"
        )
        _write_existing_regular_config(
            config_path, updated, original_bytes=original_bytes, preserve_bom=has_bom
        )
        return key, True

    # Edit only the target section line-by-line so comments, blank lines, line endings,
    # and unrelated sections remain intact.
    target_lower = target_section.lower()
    lines = original.splitlines(keepends=True)
    out: list[str] = []
    in_target = False
    seen_keys: set[str] = set()

    def _flush_missing() -> None:
        for opt_key, opt_val in desired.items():
            if opt_key not in seen_keys:
                out.append(f"{opt_key} = {opt_val}{default_eol}")

    for line in lines:
        stripped = line.strip()
        header = _parse_section_header(stripped)
        if (
            header is not None
            or _is_subsection_header(stripped)
            or (stripped.startswith("[") and stripped.endswith("]"))
        ):
            if in_target:
                _flush_missing()
            in_target = header == target_lower
            out.append(line)
            continue

        if in_target and "=" in stripped and not stripped.startswith(("#", ";")):
            left = stripped.split("=", 1)[0].strip()
            lower_left = left.lower()
            if lower_left in desired:
                seen_keys.add(lower_left)
                if line.endswith("\r\n"):
                    eol = "\r\n"
                elif line.endswith("\n"):
                    eol = "\n"
                elif line.endswith("\r"):
                    eol = "\r"
                else:
                    eol = ""
                out.append(f"{left} = {desired[lower_left]}{eol}")
                continue

        out.append(line)

    if in_target:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += default_eol
        _flush_missing()

    updated = "".join(out)
    _write_existing_regular_config(
        config_path, updated, original_bytes=original_bytes, preserve_bom=has_bom
    )
    return key, True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so LazyLibrarian's apikey query parameter is never forwarded."""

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


def _open_lazylibrarian_request(req: urllib.request.Request, *, timeout: float) -> Any:
    """Open an HTTP(S) request to LazyLibrarian with redirects disabled."""
    return urllib.request.build_opener(_NoRedirectHandler()).open(req, timeout=timeout)


def wait_for_lazylibrarian_ready(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 20.0,
    interval: float = 1.0,
) -> bool:
    """Poll LazyLibrarian's getVersion API until ready, failing fast on auth or disabled errors."""
    if not (timeout > 0):
        return False
    try:
        clean_base = _validate_http_url("LazyLibrarian URL", base_url)
    except ValueError:
        return False
    clean_key = api_key.strip()
    if not _is_valid_api_key(clean_key):
        return False

    query = urllib.parse.urlencode({"apikey": clean_key, "cmd": "getVersion"})
    status_url = f"{clean_base}/api?{query}"
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        req_timeout = min(5.0, remaining)
        # clean_base scheme is restricted to http/https by _validate_http_url above.
        req = urllib.request.Request(status_url, method="GET")  # noqa: S310
        try:
            with _open_lazylibrarian_request(req, timeout=req_timeout) as resp:
                status = int(getattr(resp, "status", 0))
                if status in (401, 403):
                    return False
                if 200 <= status < 300:
                    raw_bytes = resp.read(MAX_READY_RESPONSE_BYTES + 1)
                    raw = raw_bytes.decode("utf-8", errors="replace")
                    lower_raw = raw.lower()
                    if any(marker in lower_raw for marker in _AUTH_FAILURE_MARKERS):
                        return False
                    if len(raw_bytes) <= MAX_READY_RESPONSE_BYTES:
                        try:
                            parsed = json.loads(raw)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict):
                            return True
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return False
        except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError):
            pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))
