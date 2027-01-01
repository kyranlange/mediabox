"""ntfy authentication provisioning and optional HTTP alert delivery."""

from __future__ import annotations

import http.client
import os
import re
import secrets
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from lib import env as env_lib

DEFAULT_NTFY_PORT = 2586
_TOKEN_RE = re.compile(r"\b(tk_[A-Za-z0-9]+)\b")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_http_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    if not cleaned or _has_control_chars(cleaned) or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid ntfy URL: {url!r}")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid ntfy URL: {url!r}")
    # Force port parsing so nonnumeric or out-of-range ports fail fast as ValueError.
    _ = parsed.port
    return cleaned


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Authorization headers and POST bodies are never forwarded."""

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


def _open_ntfy_request(req: urllib.request.Request, *, timeout: float) -> Any:
    """Open an HTTP(S) request to ntfy with redirects disabled."""
    return urllib.request.build_opener(_NoRedirectHandler()).open(req, timeout=timeout)


def _add_ntfy_user(
    ntfy_dir: Path,
    container: str,
    username: str,
    password: str,
    *,
    role: str | None = None,
) -> None:
    """Create an ntfy user via a temporary mode-0600 --env-file, tolerating existing accounts."""
    cmd = ["docker", "exec", "--env-file"]
    fd, tmp_name = tempfile.mkstemp(prefix=".ntfy-pw.", dir=ntfy_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(f"NTFY_PASSWORD={password}\n")
        os.chmod(tmp_path, 0o600)

        exec_args = [*cmd, str(tmp_path), container, "ntfy", "user", "add"]
        if role:
            exec_args.append(f"--role={role}")
        exec_args.append(username)
        user_proc = subprocess.run(exec_args, capture_output=True, text=True, check=False)
    finally:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)

    user_err = (user_proc.stderr or user_proc.stdout or "").strip()
    if user_proc.returncode != 0 and "already exists" not in user_err.lower():
        raise RuntimeError(f"ntfy user add failed: {user_err or f'exit {user_proc.returncode}'}")


def provision_ntfy_auth(
    ntfy_dir: Path = Path("ntfy"),
    *,
    container: str = "ntfy",
) -> tuple[str, str] | None:
    """Provision the ntfy admin account and a write-only publisher token in ntfy/.env.

    Passes passwords through temporary chmod-600 --env-file paths so credentials
    never appear in process argv or container Config.Env. The minted NTFY_TOKEN
    belongs to a dedicated non-admin account scoped write-only (wo) to NTFY_TOPIC.
    Returns (topic, token) when ready, or None when ntfy/.env is absent.
    """
    env_file = ntfy_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")
    if not env_file.is_file():
        return None

    topic = (env_lib.read_env_var(env_file, "NTFY_TOPIC") or "mediabox").strip()
    if not topic or not _SAFE_SEGMENT_RE.fullmatch(topic):
        raise ValueError(f"Invalid NTFY_TOPIC in {env_file}: {topic!r}")

    existing_token = (env_lib.read_env_var(env_file, "NTFY_TOKEN") or "").strip()
    if existing_token:
        if _has_control_chars(existing_token):
            raise ValueError(f"Invalid NTFY_TOKEN in {env_file}.")
        return topic, existing_token

    username = (env_lib.read_env_var(env_file, "NTFY_ADMIN_USER") or "admin").strip()
    password = env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD") or ""
    if not username or not _SAFE_SEGMENT_RE.fullmatch(username):
        raise ValueError(f"Invalid NTFY_ADMIN_USER in {env_file}: {username!r}")
    if not password or _has_control_chars(password):
        raise ValueError(f"NTFY_ADMIN_PASSWORD in {env_file} is missing or contains control chars.")

    # Admin account stays strictly for operator login/subscription; services share a
    # least-privilege write-only publisher token scoped to NTFY_TOPIC.
    _add_ntfy_user(ntfy_dir, container, username, password, role="admin")

    publish_user = "publisher" if username != "publisher" else "mediabox-publisher"
    _add_ntfy_user(ntfy_dir, container, publish_user, secrets.token_hex(24))

    access_proc = subprocess.run(
        ["docker", "exec", container, "ntfy", "access", publish_user, topic, "wo"],
        capture_output=True,
        text=True,
        check=False,
    )
    if access_proc.returncode != 0:
        err = (access_proc.stderr or access_proc.stdout or "").strip()
        raise RuntimeError(f"ntfy access failed: {err or f'exit {access_proc.returncode}'}")

    token_proc = subprocess.run(
        [
            "docker",
            "exec",
            container,
            "ntfy",
            "token",
            "add",
            "--label=mediabox",
            publish_user,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if token_proc.returncode != 0:
        err = (token_proc.stderr or token_proc.stdout or "").strip()
        raise RuntimeError(f"ntfy token add failed: {err or f'exit {token_proc.returncode}'}")

    match = _TOKEN_RE.search(token_proc.stdout or "")
    if not match:
        raise RuntimeError("Could not parse tk_ token from ntfy token add output.")
    token = match.group(1)

    env_lib.set_env_var(env_file, "NTFY_TOKEN", token)
    return topic, token


def send_ntfy_alert(
    title: str,
    message: str,
    *,
    ntfy_dir: Path = Path("ntfy"),
    env_path: Path = Path(".env"),
    priority: str = "high",
    tags: str = "warning",
    timeout: float = 10.0,
) -> bool:
    """Publish a best-effort push alert to local ntfy when configured.

    Returns True on 2xx delivery, False when ntfy is unconfigured, invalid, or
    unreachable (never raises so alert delivery cannot mask caller exit codes).
    """
    env_file = ntfy_dir / ".env"
    if env_file.is_symlink() or not env_file.is_file():
        return False

    topic = (env_lib.read_env_var(env_file, "NTFY_TOPIC") or "").strip()
    token = (env_lib.read_env_var(env_file, "NTFY_TOKEN") or "").strip()
    if not topic or not token:
        return False
    if not _SAFE_SEGMENT_RE.fullmatch(topic) or _has_control_chars(token):
        return False

    raw_url = (env_lib.read_env_var(env_file, "NTFY_URL") or "").strip()
    if not raw_url:
        ip_address = (env_lib.read_env_var(env_path, "IP_ADDRESS") or "").strip()
        if not ip_address or _has_control_chars(ip_address):
            return False
        raw_url = f"http://{ip_address}:{DEFAULT_NTFY_PORT}"

    try:
        base_url = _validate_http_url(raw_url)
    except ValueError:
        return False

    clean_title = " ".join(title.splitlines()).strip()
    clean_priority = priority.strip()
    clean_tags = tags.strip()
    if (
        not clean_title
        or _has_control_chars(clean_title)
        or _has_control_chars(clean_priority)
        or _has_control_chars(clean_tags)
    ):
        return False

    target_url = f"{base_url}/{topic}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Title": clean_title,
        "Priority": clean_priority,
        "Tags": clean_tags,
    }
    # base_url scheme is restricted to http/https by _validate_http_url above.
    req = urllib.request.Request(  # noqa: S310
        target_url,
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with _open_ntfy_request(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            return 200 <= int(status) < 300
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError):
        return False
