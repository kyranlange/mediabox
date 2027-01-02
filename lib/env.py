"""Compose .env parsing, safe serialization, preservation, and WUD secret setup."""

from __future__ import annotations

import base64
import os
import secrets
import tempfile
from collections.abc import Iterable
from pathlib import Path

from lib.system import write_secret_file

MANAGED_ENV_KEYS: tuple[str, ...] = (
    "COMPOSE_FILE",
    "HOSTNAME",
    "IP_ADDRESS",
    "PUID",
    "PGID",
    "DOCKERGRP",
    "RENDERGRP",
    "VIDEOGRP",
    "DLDIR",
    "TVDIR",
    "MISCDIR",
    "MOVIEDIR",
    "MUSICDIR",
    "BOOKDIR",
    "PODCASTDIR",
    "PHOTODIR",
    "IMMICH_EXTERNAL_PHOTODIR",
    "MEDIAROOT",
    "BACKREST_REPOS_DIR",
    "PIAUNAME",
    "PIAPASS",
    "CIDR_ADDRESS",
    "TZ",
    "PMSTOKEN",
    "VPN_REGION",
    "CPDAEMONUN",
    "CPDAEMONPASS",
    "APP_KEY",
)

# Dropped automatically on upgrade by collect_extra_env_lines instead of being
# preserved as user-defined custom variables.
DEPRECATED_ENV_KEYS: tuple[str, ...] = ("VPN_REMOTE", "LOCALUSER", "PWD", "PMSTAG")

_CHARS_REQUIRING_QUOTES = set("#$'\"\\`")


def _unescape_double_quoted(raw: str) -> str:
    """Decode \\\\, \\\", and \\$ escape sequences inside a double-quoted value."""
    out: list[str] = []
    idx = 0
    length = len(raw)
    while idx < length:
        ch = raw[idx]
        if ch == "\\" and idx + 1 < length and raw[idx + 1] in ("\\", '"', "$"):
            out.append(raw[idx + 1])
            idx += 2
        else:
            out.append(ch)
            idx += 1
    return "".join(out)


def _decode_env_value(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return _unescape_double_quoted(raw[1:-1])
    return raw


def read_env_var(env_path: Path, key: str) -> str | None:
    """Read an exact KEY=... entry from a Compose .env file, or None if absent."""
    values = read_env_values(env_path, key)
    return values[0] if values else None


def read_env_values(env_path: Path, key: str) -> list[str]:
    """Read all exact KEY=... entries from a Compose .env file in order."""
    if not env_path.is_file():
        return []
    prefix = f"{key}="
    return [
        _decode_env_value(line[len(prefix) :])
        for line in env_path.read_text(encoding="utf-8").splitlines()
        if line.startswith(prefix)
    ]


def format_env_line(key: str, value: str) -> str:
    """Format KEY=VALUE safely for Docker Compose dotenv parsing.

    Simple values stay unquoted for readability and backwards compatibility.
    Values with $, #, quotes, backslashes, backticks, or leading/trailing
    whitespace are single-quoted (literal in Compose dotenv), or double-quoted
    with \\, \", and $ escaped when the value itself contains a single quote.
    """
    if "\n" in value or "\r" in value:
        raise ValueError(f"Environment value for {key} cannot contain newlines.")
    if value == "":
        return f"{key}="

    needs_quotes = (
        value[0].isspace()
        or value[-1].isspace()
        or any(ch in _CHARS_REQUIRING_QUOTES for ch in value)
    )
    if not needs_quotes:
        return f"{key}={value}"

    # Avoid single quotes when backslashes are present; Compose dotenv handles
    # trailing/escaped backslashes more reliably in double-quoted strings.
    if "'" not in value and "\\" not in value:
        return f"{key}='{value}'"

    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'{key}="{escaped}"'


def write_env_lines(env_path: Path, lines: list[str]) -> None:
    """Replace env_path atomically with mode 0600."""
    # mkstemp creates the temp file with mode 0600 so secrets are never briefly world-readable.
    fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=env_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1  # Ownership transferred to handle; prevents double-close in except.
            if lines:
                handle.write("\n".join(lines) + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, env_path)
    except Exception:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise


def set_env_var(env_path: Path, key: str, value: str) -> None:
    """Replace KEY=... in place or append it atomically without duplicating."""
    formatted = format_env_line(key, value)
    prefix = f"{key}="
    existing_lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    new_lines: list[str] = []
    found = False
    for line in existing_lines:
        if line.startswith(prefix):
            if not found:
                new_lines.append(formatted)
                found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(formatted)
    write_env_lines(env_path, new_lines)


def remove_env_var(env_path: Path, key: str) -> None:
    """Remove all KEY=... lines from env_path atomically."""
    if not env_path.is_file():
        return
    prefix = f"{key}="
    existing_lines = env_path.read_text(encoding="utf-8").splitlines()
    new_lines = [line for line in existing_lines if not line.startswith(prefix)]
    write_env_lines(env_path, new_lines)


def generate_app_key() -> str:
    """Return a Laravel-format APP_KEY (base64-encoded 32 random bytes) for Speedtest-Tracker."""
    return "base64:" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def collect_extra_env_lines(
    env_path: Path,
    managed_keys: Iterable[str] = MANAGED_ENV_KEYS,
    deprecated_keys: Iterable[str] = DEPRECATED_ENV_KEYS,
) -> list[str]:
    """Return verbatim KEY=VALUE lines not managed or deprecated by Mediabox.

    Preserves manual or service-specific entries such as FlareSolverr's
    LOG_LEVEL, LOG_HTML, and CAPTCHA_SOLVER across upgrades.
    """
    if not env_path.is_file():
        return []
    excluded = set(managed_keys) | set(deprecated_keys)
    extras: list[str] = []
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key and key not in excluded:
            extras.append(line)
    return extras


def ensure_wud_env(wud_dir: Path = Path("wud")) -> None:
    """Create wud/store and a chmod-600 wud/.env if missing, preserving existing creds."""
    env_file = wud_dir / ".env"
    store_dir = wud_dir / "store"

    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    store_dir.mkdir(parents=True, exist_ok=True)

    if env_file.is_file():
        os.chmod(env_file, 0o600)
        return

    admin_password = secrets.token_hex(32)
    session_secret = secrets.token_hex(32)
    content = (
        "WUD_AUTH_ADMIN_USER=admin\n"
        f"WUD_AUTH_ADMIN_PASSWORD={admin_password}\n"
        f"WUD_AUTH_SESSION_SECRET={session_secret}\n"
    )
    write_secret_file(env_file, content, mode=0o600)


def ensure_immich_env(immich_dir: Path = Path("immich")) -> None:
    """Create Immich runtime dirs and a chmod-600 immich/.env if missing, preserving DB creds."""
    env_file = immich_dir / ".env"

    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    for sub in ("cache", "model-cache", "postgres"):
        (immich_dir / sub).mkdir(parents=True, exist_ok=True)

    if env_file.is_file():
        os.chmod(env_file, 0o600)
        return

    # Hex-only password satisfies Immich's alphanumeric-only DB_PASSWORD constraint.
    db_password = secrets.token_hex(32)
    content = (
        "DB_USERNAME=postgres\n"
        "DB_DATABASE_NAME=immich\n"
        f"DB_PASSWORD={db_password}\n"
        "POSTGRES_USER=postgres\n"
        "POSTGRES_DB=immich\n"
        f"POSTGRES_PASSWORD={db_password}\n"
    )
    write_secret_file(env_file, content, mode=0o600)


def ensure_beszel_env(beszel_dir: Path = Path("beszel")) -> None:
    """Create Beszel runtime dirs and a chmod-600 beszel/.env if missing, preserving KEY."""
    env_file = beszel_dir / ".env"

    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    for sub in ("agent", "data", "socket"):
        (beszel_dir / sub).mkdir(parents=True, exist_ok=True)

    if env_file.is_file():
        os.chmod(env_file, 0o600)
        return

    content = "# Beszel agent key (populated automatically from the Hub SSH key).\nKEY=\n"
    write_secret_file(env_file, content, mode=0o600)


def sync_beszel_agent_key(
    beszel_dir: Path = Path("beszel"), *, public_key: str | None = None
) -> bool:
    """Populate blank KEY= from a supplied key or id_ed25519.pub without overwriting.

    Returns True when KEY was written, False when already set or the key is unavailable.
    """
    env_file = beszel_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    current_key = (read_env_var(env_file, "KEY") or "").strip() if env_file.is_file() else ""
    if current_key:
        return False

    if public_key is not None:
        lines = public_key.splitlines()
        if len(lines) != 1:
            raise ValueError("Derived Beszel public key must be a single line.")
        pubkey = lines[0].strip()
        if (
            len(pubkey.split()) < 2
            or not pubkey.startswith("ssh-ed25519 ")
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in pubkey)
        ):
            raise ValueError("Derived Beszel public key is not a valid Ed25519 key.")
    else:
        pub_file = beszel_dir / "data" / "id_ed25519.pub"
        if pub_file.is_symlink():
            raise RuntimeError(f"{pub_file} is a symlink; refusing to read Beszel public key.")
        if not pub_file.is_file():
            return False

        lines = [line.strip() for line in pub_file.read_text(encoding="utf-8").splitlines() if line]
        if len(lines) != 1 or not lines[0].startswith("ssh-"):
            raise ValueError(f"{pub_file} does not contain a valid single-line SSH public key.")
        pubkey = lines[0]
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in pubkey):
            raise ValueError(f"{pub_file} contains invalid control characters.")

    if not env_file.is_file():
        ensure_beszel_env(beszel_dir)
    set_env_var(env_file, "KEY", pubkey)
    return True


def ensure_ntfy_env(ntfy_dir: Path = Path("ntfy")) -> None:
    """Create ntfy runtime dirs and a chmod-600 ntfy/.env if missing, preserving creds."""
    env_file = ntfy_dir / ".env"

    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    for sub in ("cache", "data"):
        (ntfy_dir / sub).mkdir(parents=True, exist_ok=True)

    if env_file.is_file():
        os.chmod(env_file, 0o600)
        return

    admin_password = secrets.token_hex(24)
    content = (
        "# ntfy admin credentials and publish token (chmod 600, gitignored).\n"
        "# Used by mediabox.py (WUD trigger sync) and change_vpn.py (--if-unhealthy alerts).\n"
        "NTFY_ADMIN_USER=admin\n"
        f"NTFY_ADMIN_PASSWORD={admin_password}\n"
        "NTFY_TOPIC=mediabox\n"
        "NTFY_TOKEN=\n"
    )
    write_secret_file(env_file, content, mode=0o600)


def sync_wud_ntfy_trigger(
    wud_dir: Path,
    topic: str,
    token: str,
    *,
    ntfy_url: str = "http://ntfy:8080",
) -> bool:
    """Wire optional WUD_TRIGGER_NTFY_LOCAL_* entries into chmod-600 wud/.env once.

    Skips without modifying wud/.env when any WUD_TRIGGER_NTFY_LOCAL_TOPIC,
    WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN, or WUD_TRIGGER_NTFY_LOCAL_AUTO entry is
    already present so manual settings or explicit opt-outs are preserved.
    """
    env_file = wud_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    clean_topic = topic.strip()
    clean_token = token.strip()
    clean_url = ntfy_url.strip().rstrip("/")
    for label, val in (("topic", clean_topic), ("token", clean_token), ("url", clean_url)):
        if not val or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
            raise ValueError(f"Invalid ntfy {label} for WUD trigger.")
    if not clean_url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid ntfy URL scheme for WUD trigger: {ntfy_url!r}")

    if not env_file.is_file():
        ensure_wud_env(wud_dir)

    existing_lines = env_file.read_text(encoding="utf-8").splitlines()
    present_keys = {
        line.split("=", 1)[0].strip()
        for line in existing_lines
        if "=" in line and not line.lstrip().startswith("#")
    }
    sentinel_keys = {
        "WUD_TRIGGER_NTFY_LOCAL_TOPIC",
        "WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN",
        "WUD_TRIGGER_NTFY_LOCAL_AUTO",
    }
    if present_keys & sentinel_keys:
        return False

    additions = [
        format_env_line("WUD_TRIGGER_NTFY_LOCAL_URL", clean_url),
        format_env_line("WUD_TRIGGER_NTFY_LOCAL_TOPIC", clean_topic),
        format_env_line("WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN", clean_token),
        "WUD_TRIGGER_NTFY_LOCAL_AUTO=true",
        "WUD_TRIGGER_NTFY_LOCAL_MODE=batch",
        "WUD_TRIGGER_NTFY_LOCAL_ONCE=true",
    ]
    write_env_lines(env_file, [*existing_lines, *additions])
    return True


def ensure_recyclarr_env(recyclarr_dir: Path = Path("recyclarr")) -> bool:
    """Create or top up chmod-600 recyclarr/.env with RECYCLARR_API_KEY without rotating it.

    Recyclarr v9's persistent server refuses to boot without a 32+ character
    RECYCLARR_API_KEY. Returns True when a new file was created, False when an
    existing file was preserved (rotating only missing, blank, <32-character, or
    whitespace/control-character keys).
    """
    env_file = recyclarr_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    (recyclarr_dir / "config").mkdir(parents=True, exist_ok=True)

    if not env_file.is_file():
        api_key = secrets.token_hex(32)
        content = (
            "# Recyclarr v9 internal server API key (chmod 600, gitignored).\n"
            f"RECYCLARR_API_KEY={api_key}\n"
        )
        write_secret_file(env_file, content, mode=0o600)
        return True

    existing_key = (read_env_var(env_file, "RECYCLARR_API_KEY") or "").strip()
    if len(existing_key) < 32 or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in existing_key
    ):
        set_env_var(env_file, "RECYCLARR_API_KEY", secrets.token_hex(32))
    os.chmod(env_file, 0o600)
    return False
