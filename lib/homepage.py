"""Homepage widget secret env management and 3-way template merging."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path

from lib import env as env_lib
from lib.system import write_secret_file

HOMEPAGE_TEMPLATE_FILES: tuple[str, ...] = (
    "services.yaml",
    "settings.yaml",
    "docker.yaml",
    "bookmarks.yaml",
)

HOMEPAGE_VAR_KEYS: tuple[str, ...] = (
    "HOMEPAGE_VAR_DELUGE_PASSWORD",
    "HOMEPAGE_VAR_SABNZBD_API_KEY",
    "HOMEPAGE_VAR_BAZARR_API_KEY",
    "HOMEPAGE_VAR_LIDARR_API_KEY",
    "HOMEPAGE_VAR_PROWLARR_API_KEY",
    "HOMEPAGE_VAR_RADARR_API_KEY",
    "HOMEPAGE_VAR_SEERR_API_KEY",
    "HOMEPAGE_VAR_SONARR_API_KEY",
    "HOMEPAGE_VAR_WUD_API_KEY",
    "HOMEPAGE_VAR_PORTAINER_API_KEY",
    "HOMEPAGE_VAR_SPEEDTEST_API_KEY",
    "HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY",
    "HOMEPAGE_VAR_TAUTULLI_API_KEY",
    "HOMEPAGE_VAR_PLEX_URL",
    "HOMEPAGE_VAR_PLEX_TOKEN",
    "HOMEPAGE_VAR_JELLYFIN_API_KEY",
    "HOMEPAGE_VAR_AUDIOBOOKSHELF_API_KEY",
    "HOMEPAGE_VAR_IMMICH_API_KEY",
    "HOMEPAGE_VAR_SYNCTHING_API_KEY",
    "HOMEPAGE_VAR_BESZEL_USERNAME",
    "HOMEPAGE_VAR_BESZEL_PASSWORD",
    "HOMEPAGE_VAR_UPTIME_KUMA_SLUG",
)

_PLEX_DIRECT_URL_RE = re.compile(r"^https://\d+-\d+-\d+-\d+\.[0-9a-f]{16,64}\.plex\.direct:\d+$")

_ENV_HEADER = (
    "# Homepage widget secrets (loaded via env_file into the homepage container).\n"
    "# Fill in API keys / passwords and recreate homepage: "
    "docker compose up -d --force-recreate homepage\n"
    "# Note: HOMEPAGE_VAR_DELUGE_PASSWORD is the Deluge Web UI password.\n"
)


def ensure_homepage_env(homepage_dir: Path = Path("homepage")) -> bool:
    """Create or top up chmod-600 homepage/.env without rotating existing keys.

    Returns True when a new starter homepage/.env was created, False when an
    existing file was preserved.
    """
    env_file = homepage_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")

    homepage_dir.mkdir(parents=True, exist_ok=True)

    if not env_file.is_file():
        lines = [_ENV_HEADER.rstrip("\n"), *(f"{key}=" for key in HOMEPAGE_VAR_KEYS)]
        write_secret_file(env_file, "\n".join(lines) + "\n", mode=0o600)
        return True

    existing_lines = env_file.read_text(encoding="utf-8").splitlines()
    present_keys = {
        line.split("=", 1)[0].strip()
        for line in existing_lines
        if "=" in line and not line.lstrip().startswith("#")
    }
    missing = [f"{key}=" for key in HOMEPAGE_VAR_KEYS if key not in present_keys]
    if missing:
        env_lib.write_env_lines(env_file, [*existing_lines, *missing])

    os.chmod(env_file, 0o600)
    return False


def _is_managed_plex_url(current: str, locip: str) -> bool:
    return (
        current == ""
        or current == f"http://{locip}:32400"
        or _PLEX_DIRECT_URL_RE.fullmatch(current) is not None
    )


def set_homepage_plex_url(homepage_dir: Path, plex_url: str, locip: str) -> bool:
    """Update HOMEPAGE_VAR_PLEX_URL when empty or auto-managed, preserving custom URLs."""
    env_file = homepage_dir / ".env"
    if not env_file.is_file():
        ensure_homepage_env(homepage_dir)

    current = (env_lib.read_env_var(env_file, "HOMEPAGE_VAR_PLEX_URL") or "").strip()
    if current == plex_url or not _is_managed_plex_url(current, locip):
        return False

    env_lib.set_env_var(env_file, "HOMEPAGE_VAR_PLEX_URL", plex_url)
    return True


def _has_non_empty_env_var(env_file: Path, key: str) -> bool:
    """Return True if any KEY=... line in env_file is non-empty (protects hand-edited duplicates)."""
    return any(val.strip() for val in env_lib.read_env_values(env_file, key))


def find_empty_homepage_vars(homepage_dir: Path, var_names: Iterable[str]) -> set[str]:
    """Return the subset of var_names that are missing or blank in homepage/.env."""
    env_file = homepage_dir / ".env"
    names = list(var_names)
    if not env_file.is_file():
        return set(names)
    return {name for name in names if not _has_non_empty_env_var(env_file, name)}


def fill_homepage_env_keys(homepage_dir: Path, values: dict[str, str]) -> list[str]:
    """Fill only empty/missing HOMEPAGE_VAR_* entries in chmod-600 homepage/.env.

    Never overwrites an existing non-empty key (including when duplicate lines
    exist in a hand-edited file). Returns the list of variable names that were
    newly populated.
    """
    if not values:
        return []
    env_file = homepage_dir / ".env"
    if not env_file.is_file():
        ensure_homepage_env(homepage_dir)

    lines = env_file.read_text(encoding="utf-8").splitlines()
    updated: list[str] = []

    for var_name, raw_value in values.items():
        val = raw_value.strip()
        if not val:
            continue
        if _has_non_empty_env_var(env_file, var_name):
            continue
        formatted = env_lib.format_env_line(var_name, val)
        prefix = f"{var_name}="
        replaced = False
        new_lines: list[str] = []
        for line in lines:
            if line.startswith(prefix):
                if not replaced:
                    new_lines.append(formatted)
                    replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(formatted)
        lines = new_lines
        updated.append(var_name)

    # Single atomic rewrite keeps homepage/.env at mode 0600 and collapses any
    # blank duplicate entries for newly populated keys.
    if updated:
        env_lib.write_env_lines(env_file, lines)
    return updated


def render_homepage_template(template_text: str, locip: str, thishost: str) -> str:
    """Substitute locip and thishost literally (no regex or shell interpolation)."""
    return template_text.replace("locip", locip).replace("thishost", thishost)


def _ensure_regular_or_missing(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"{path} exists and is not a regular file.")


def _write_regular_file(path: Path, content: str) -> None:
    """Write UTF-8 text to path without following symlinks (preserving process umask)."""
    _ensure_regular_or_missing(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        # Mode 0o666 respects process umask so Homepage (mediabox) can read rendered YAML.
        fd = os.open(path, flags, 0o666)
    except OSError as exc:
        raise RuntimeError(f"Refusing to write non-regular file {path}: {exc}") from exc
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def sync_homepage_file(
    template_path: Path,
    target_path: Path,
    base_path: Path,
    locip: str,
    thishost: str,
) -> str:
    """Sync a rendered prep/*.yaml file into homepage/*.yaml using 3-way merge.

    Returns one of:
      - 'created': fresh install; wrote target_path and saved base_path.
      - 'unchanged': target already matches or upstream template did not change.
      - 'merged': clean git merge-file 3-way merge applied; updated base_path.
      - 'conflict': merge conflict; left target_path untouched, wrote .new file.
      - 'deferred': pre-existing target with no baseline; left untouched, wrote
        .new, and seeded base_path so subsequent upstream updates 3-way merge.
    """
    new_path = target_path.with_name(f"{target_path.name}.new")
    for path in (target_path, base_path, new_path):
        _ensure_regular_or_missing(path)

    rendered = render_homepage_template(template_path.read_text(encoding="utf-8"), locip, thishost)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if not target_path.exists():
        _write_regular_file(target_path, rendered)
        _write_regular_file(base_path, rendered)
        new_path.unlink(missing_ok=True)
        return "created"

    current = target_path.read_text(encoding="utf-8")
    if current == rendered:
        _write_regular_file(base_path, rendered)
        new_path.unlink(missing_ok=True)
        return "unchanged"

    if not base_path.is_file():
        # Seed homepage/.base/ on first upgrade so future upstream updates activate 3-way merge.
        _write_regular_file(base_path, rendered)
        _write_regular_file(new_path, rendered)
        return "deferred"

    base_text = base_path.read_text(encoding="utf-8")
    if rendered == base_text:
        new_path.unlink(missing_ok=True)
        return "unchanged"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        cur_tmp = tmp_dir / "current"
        base_tmp = tmp_dir / "base"
        new_tmp = tmp_dir / "rendered"
        cur_tmp.write_text(current, encoding="utf-8")
        base_tmp.write_text(base_text, encoding="utf-8")
        new_tmp.write_text(rendered, encoding="utf-8")

        proc = subprocess.run(
            ["git", "merge-file", "-p", str(cur_tmp), str(base_tmp), str(new_tmp)],
            capture_output=True,
            text=True,
            check=False,
        )

    if proc.returncode == 0:
        _write_regular_file(target_path, proc.stdout)
        _write_regular_file(base_path, rendered)
        new_path.unlink(missing_ok=True)
        return "merged"

    # git merge-file returns 1..127 for conflict count; <0 or >127 indicates an error.
    # Leave live target and .base/ untouched on conflict so the next run can retry.
    if 1 <= proc.returncode <= 127:
        _write_regular_file(new_path, rendered)
        return "conflict"

    detail = proc.stderr.strip() or f"exit status {proc.returncode}"
    raise RuntimeError(f"git merge-file failed for {target_path}: {detail}")
