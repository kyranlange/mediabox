"""Homepage widget secret env management and 3-way template merging."""

from __future__ import annotations

import os
import subprocess
import tempfile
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
    "HOMEPAGE_VAR_LIDARR_API_KEY",
    "HOMEPAGE_VAR_OMBI_API_KEY",
    "HOMEPAGE_VAR_RADARR_API_KEY",
    "HOMEPAGE_VAR_SONARR_API_KEY",
    "HOMEPAGE_VAR_PORTAINER_API_KEY",
    "HOMEPAGE_VAR_TAUTULLI_API_KEY",
    "HOMEPAGE_VAR_PLEX_TOKEN",
    "HOMEPAGE_VAR_JELLYFIN_API_KEY",
    "HOMEPAGE_VAR_AUDIOBOOKSHELF_API_KEY",
)

_ENV_HEADER = (
    "# Homepage widget secrets (loaded via env_file into the homepage container).\n"
    "# Fill in API keys / passwords and restart homepage: docker compose restart homepage\n"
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


def render_homepage_template(template_text: str, locip: str, thishost: str) -> str:
    """Substitute locip and thishost literally (no regex or shell interpolation)."""
    return template_text.replace("locip", locip).replace("thishost", thishost)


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
      - 'deferred': pre-existing target with no baseline; left untouched, wrote .new.
    """
    rendered = render_homepage_template(template_path.read_text(encoding="utf-8"), locip, thishost)
    new_path = target_path.with_name(f"{target_path.name}.new")
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if not target_path.exists():
        target_path.write_text(rendered, encoding="utf-8")
        base_path.parent.mkdir(parents=True, exist_ok=True)
        base_path.write_text(rendered, encoding="utf-8")
        new_path.unlink(missing_ok=True)
        return "created"

    current = target_path.read_text(encoding="utf-8")
    if current == rendered:
        base_path.parent.mkdir(parents=True, exist_ok=True)
        base_path.write_text(rendered, encoding="utf-8")
        new_path.unlink(missing_ok=True)
        return "unchanged"

    if not base_path.is_file():
        new_path.write_text(rendered, encoding="utf-8")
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
        target_path.write_text(proc.stdout, encoding="utf-8")
        base_path.write_text(rendered, encoding="utf-8")
        new_path.unlink(missing_ok=True)
        return "merged"

    new_path.write_text(rendered, encoding="utf-8")
    return "conflict"
