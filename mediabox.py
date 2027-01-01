#!/usr/bin/env python3
"""Mediabox initial setup and non-destructive upgrade runner."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from lib import discovery, migrate
from lib import doctor as doctor_lib
from lib import env as env_lib
from lib import homepage as homepage_lib
from lib import immich as immich_lib
from lib import notify as notify_lib
from lib import plex as plex_lib
from lib import recyclarr as recyclarr_lib
from lib import speedtest as speedtest_lib
from lib import syncthing as syncthing_lib
from lib import system as sys_lib
from lib import vpn as vpn_lib

REPO_ROOT = Path(__file__).resolve().parent
LOCAL_USERNAME = "mediabox"
API_DISCOVERY_WAIT_TIMEOUT = 20.0
BESZEL_KEY_WAIT_TIMEOUT = 20.0
IMMICH_READY_WAIT_TIMEOUT = 120.0
NTFY_READY_WAIT_TIMEOUT = 20.0
SYNCTHING_READY_WAIT_TIMEOUT = 30.0

ENV_HEADER = """\
###  ------------------------------------------------
###  M E D I A B O X   C O N F I G   S E T T I N G S
###  ------------------------------------------------
###  The values configured here are applied during
###  $ docker compose up
###  -----------------------------------------------
###  DOCKER COMPOSE ENVIRONMENT VARIABLES BEGIN HERE
###  -----------------------------------------------
###"""

# Pre-create bind-mounted directories as the operator so Docker does not create them as root:root.
SERVICE_DIRS: tuple[str, ...] = (
    "audiobookshelf/metadata",
    "backrest/cache",
    "backrest/config",
    "backrest/data",
    "bazarr",
    "beszel/agent",
    "beszel/data",
    "beszel/socket",
    "cleanuparr",
    "delugevpn/config",
    "dozzle",
    "flaresolverr",
    "glances",
    "gluetun",
    "historical/env_files",
    "homepage",
    "immich/cache",
    "immich/model-cache",
    "immich/postgres",
    "jackett",
    "jellyfin",
    "kometa-quickstart",
    "lazylibrarian",
    "lidarr",
    "metube",
    "ntfy/cache",
    "ntfy/data",
    "sabnzbdvpn/config",
    "plex/Library/Application Support/Plex Media Server/Logs",
    "portainer",
    "prowlarr",
    "radarr",
    "recyclarr/config",
    "seerr/config",
    "sonarr",
    "speedtest",
    "speedtest-vpn",
    "syncthing/config",
    "tautulli",
    "uptime-kuma",
    "wud/store",
)


def _prompt_text(prompt: str, default: str = "") -> str:
    value = input(prompt).strip()
    return value if value else default


def _infer_browse_start_dir(
    current_value: str = "",
    existing_dirs: dict[str, str] | None = None,
    fallback: Path | None = None,
) -> Path:
    """Pick a sensible starting folder for interactive directory browsing."""
    if current_value.strip():
        candidate = Path(current_value.strip()).expanduser()
        if candidate.is_dir():
            return candidate
        if candidate.parent.is_dir():
            return candidate.parent

    if existing_dirs:
        parents: list[str] = []
        for val in existing_dirs.values():
            cleaned = val.strip()
            if not cleaned:
                continue
            p = Path(cleaned).expanduser()
            parent = p.parent if p.parent != p else p
            if parent.is_dir():
                parents.append(str(parent.resolve()))
        if parents:
            with contextlib.suppress(ValueError):
                common = Path(os.path.commonpath(parents))
                if common.is_dir():
                    return common

    if fallback is not None and fallback.is_dir():
        return fallback
    return Path("/")


def _prompt_media_dir_path(
    prompt: str,
    *,
    default: str = "",
    browse_start: Path | None = None,
    allow_new: bool = True,
) -> str:
    """Prompt for a directory path with Tab completion, '?' browsing, and unwritable-parent guard."""
    while True:
        with sys_lib.directory_tab_completion():
            value = _prompt_text(prompt, default=default)
        if not value:
            return ""
        if value == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=allow_new)
            if chosen is None:
                continue
            value = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(value)}")

        if any(ch in value for ch in (":", "\n", "\r")):
            print(
                "Warning: directory path cannot contain ':', newlines, or carriage returns.",
                file=sys.stderr,
            )
            continue

        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(value)}' is a relative path; "
                "enter an absolute path (starting with '/' or '~/') so Docker mounts a host "
                "directory.",
                file=sys.stderr,
            )
            continue
        normalized = str(candidate)
        if candidate.is_symlink():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' is a symlink; "
                "enter the real target directory path instead.",
                file=sys.stderr,
            )
            continue
        if candidate.is_dir():
            return normalized
        if candidate.exists():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' exists and is not "
                "a directory.",
                file=sys.stderr,
            )
            if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                continue
            return normalized
        unwritable = _find_unwritable_paths((candidate,))
        if unwritable:
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' does not exist and "
                f"cannot be created under '{unwritable[0]}' "
                "(permission denied — check for a typo).",
                file=sys.stderr,
            )
            if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                continue
        return normalized


def _prompt_external_photo_dir_path(
    *,
    default: str = "",
    photo_dir: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional existing Immich external photo directory (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional Immich/Syncthing EXTERNAL photo library "
            "(mounted read-write in place; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional Immich/Syncthing EXTERNAL photo library "
            "(mounted read-write in place; Enter to skip, full path - /path/to/existing-photos): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else REPO_ROOT / "content/photos"
    )
    while True:
        with sys_lib.directory_tab_completion():
            raw = _prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=False)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = immich_lib.validate_external_photo_dir(
                candidate, effective_photo_dir, repo_root=REPO_ROOT
            )
            return str(validated)
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )


def _prompt_media_root_path(
    *,
    default: str = "",
    photo_dir: str = "",
    external_photo_dir: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional unified /data media root for hardlinks (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional unified /data media root for hardlinks & atomic moves "
            "(mounts at /data; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional unified /data media root for hardlinks & atomic moves "
            "(mounts at /data; Enter to skip, full path - /path/to/data): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else REPO_ROOT / "content/photos"
    )
    effective_ext_photo_dir = (
        Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    )
    while True:
        with sys_lib.directory_tab_completion():
            raw = _prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=True)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = migrate.validate_media_root(
                candidate,
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=effective_ext_photo_dir,
            )
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )
            continue

        if not validated.exists():
            unwritable = _find_unwritable_paths((validated,))
            if unwritable:
                print(
                    f"Warning: '{sys_lib.sanitize_terminal_text(str(validated))}' does not exist "
                    f"and cannot be created under '{unwritable[0]}' "
                    "(permission denied — check for a typo).",
                    file=sys.stderr,
                )
                if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                    continue
        return str(validated)


def _prompt_backrest_repos_dir_path(
    *,
    default: str = "",
    photo_dir: str = "",
    external_photo_dir: str = "",
    media_root: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional Backrest Restic repositories dir (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional Backrest Restic repositories directory "
            "(mounts at /repos; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional Backrest Restic repositories directory "
            "(mounts at /repos; Enter to skip, full path - /path/to/restic-repos): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else REPO_ROOT / "content/photos"
    )
    effective_ext_photo_dir = (
        Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    )
    effective_media_root = Path(media_root).expanduser() if media_root.strip() else None
    while True:
        with sys_lib.directory_tab_completion():
            raw = _prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=True)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = migrate.validate_backrest_repos_dir(
                candidate,
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=effective_ext_photo_dir,
                media_root=effective_media_root,
            )
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )
            continue

        if not validated.exists():
            unwritable = _find_unwritable_paths((validated,))
            if unwritable:
                print(
                    f"Warning: '{sys_lib.sanitize_terminal_text(str(validated))}' does not exist "
                    f"and cannot be created under '{unwritable[0]}' "
                    "(permission denied — check for a typo).",
                    file=sys.stderr,
                )
                if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                    continue
        return str(validated)


def _prompt_media_directories(existing: dict[str, str] | None = None) -> dict[str, str]:
    current = existing or {}
    has_existing = any(current.values())
    if has_existing:
        print(
            "\nEnter updated full paths for any media directories you want to change.\n"
            "Press Enter to keep the current path in [brackets] (or use ./content if unset).\n"
            "Tip: press Tab to autocomplete paths, or enter '?' to browse folders.\n"
        )
    else:
        print(
            "\nIf you already have media directories you want to use, enter their full paths next.\n"
            "Press Enter to let Mediabox create default directories under ./content.\n"
            "Tip: press Tab to autocomplete paths, or enter '?' to browse folders.\n"
        )

    specs = (
        ("DLDIR", "Where do you store your DOWNLOADS?", "/path/to/downloads"),
        ("TVDIR", "Where do you store your TV media?", "/path/to/tv"),
        ("MISCDIR", "Where do you store your MISC media?", "/path/to/misc"),
        ("MOVIEDIR", "Where do you store your MOVIE media?", "/path/to/movies"),
        ("MUSICDIR", "Where do you store your MUSIC media?", "/path/to/music"),
        ("BOOKDIR", "Where do you store your BOOK media?", "/path/to/books"),
        ("PODCASTDIR", "Where do you store your PODCAST media?", "/path/to/podcasts"),
        (
            "PHOTODIR",
            "Where should Immich (photo manager) store its managed photo data "
            "(library, uploads, thumbnails; separate from existing photo archives)?",
            "/path/to/immich-data",
        ),
    )
    resolved: dict[str, str] = {}
    for key, question, example in specs:
        prev = current.get(key, "").strip()
        prompt = f"{question} [{prev}]: " if prev else f"{question} (full path - {example}): "
        browse_start = _infer_browse_start_dir(prev, existing_dirs={**current, **resolved})
        resolved[key] = _prompt_media_dir_path(prompt, default=prev, browse_start=browse_start)

    prev_ext = current.get("IMMICH_EXTERNAL_PHOTODIR", "").strip()
    ext_browse_start = _infer_browse_start_dir(prev_ext, existing_dirs={**current, **resolved})
    resolved["IMMICH_EXTERNAL_PHOTODIR"] = _prompt_external_photo_dir_path(
        default=prev_ext,
        photo_dir=resolved["PHOTODIR"],
        browse_start=ext_browse_start,
    )

    prev_media_root = current.get("MEDIAROOT", "").strip()
    media_root_browse_start = _infer_browse_start_dir(
        prev_media_root, existing_dirs={**current, **resolved}
    )
    resolved["MEDIAROOT"] = _prompt_media_root_path(
        default=prev_media_root,
        photo_dir=resolved["PHOTODIR"],
        external_photo_dir=resolved["IMMICH_EXTERNAL_PHOTODIR"],
        browse_start=media_root_browse_start,
    )

    prev_backrest_repos = current.get("BACKREST_REPOS_DIR", "").strip()
    backrest_browse_start = _infer_browse_start_dir(
        prev_backrest_repos, existing_dirs={**current, **resolved}
    )
    resolved["BACKREST_REPOS_DIR"] = _prompt_backrest_repos_dir_path(
        default=prev_backrest_repos,
        photo_dir=resolved["PHOTODIR"],
        external_photo_dir=resolved["IMMICH_EXTERNAL_PHOTODIR"],
        media_root=resolved["MEDIAROOT"],
        browse_start=backrest_browse_start,
    )
    return resolved


def _safe_mkdir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"Warning: could not create directory '{path}' ({exc}); "
            "ensure it exists and is writable by the 'mediabox' account.",
            file=sys.stderr,
        )


def _resolve_media_directories(
    dirs: dict[str, str], *, skip_backrest_mkdir: bool = False
) -> dict[str, str]:
    resolved = dict(dirs)
    if not resolved["DLDIR"]:
        resolved["DLDIR"] = str(REPO_ROOT / "content")
    # Match docker-compose.yml's ${DLDIR}/complete and ${DLDIR}/complete/books mounts so
    # Docker does not auto-create them as root:root; existing DLDIR/completed is left intact.
    _safe_mkdir(Path(resolved["DLDIR"], "complete"))
    _safe_mkdir(Path(resolved["DLDIR"], "complete", "books"))
    _safe_mkdir(Path(resolved["DLDIR"], "incomplete"))

    defaults = {
        "TVDIR": "content/tv",
        "MISCDIR": "content/misc",
        "MOVIEDIR": "content/movies",
        "MUSICDIR": "content/music",
        "BOOKDIR": "content/books",
        "PODCASTDIR": "content/podcasts",
        "PHOTODIR": "content/photos",
    }
    for key, rel_path in defaults.items():
        if not resolved[key]:
            target = REPO_ROOT / rel_path
            _safe_mkdir(target)
            resolved[key] = str(target)

    # Match docker-compose.yml's `${BOOKDIR}/Audio Books:/audiobooks`,
    # `${PHOTODIR}:/data`, `${PHOTODIR}/backups:/userdata/immich-backups:ro`, and
    # `${PHOTODIR}/library:/data/immich-library:ro` mounts so Docker does not
    # auto-create them as root:root.
    _safe_mkdir(Path(resolved["BOOKDIR"], "Audio Books"))
    _safe_mkdir(Path(resolved["PHOTODIR"], "backups"))
    _safe_mkdir(Path(resolved["PHOTODIR"], "library"))

    media_root = resolved.get("MEDIAROOT", "").strip()
    if media_root:
        root_path = Path(media_root)
        for sub in migrate.UNIFIED_MEDIA_SUBDIRS:
            _safe_mkdir(root_path / sub)

    backrest_repos_dir = resolved.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos_dir and not skip_backrest_mkdir:
        _safe_mkdir(Path(backrest_repos_dir))
    return resolved


def _has_vaapi_render_node(dri_path: Path) -> bool:
    """Return True when dri_path contains at least one DRM render node (/dev/dri/renderD*)."""
    try:
        return dri_path.is_dir() and any(
            entry.name.startswith("renderD") for entry in dri_path.iterdir()
        )
    except OSError:
        return False


def _resolve_compose_file(
    render_grp: int | None,
    video_grp: int | None,
    *,
    existing_compose_file: str = "",
    external_photo_dir: str = "",
    media_root: str = "",
    backrest_repos_dir: str = "",
    dri_path: Path = Path("/dev/dri"),
    override_path: Path = Path("docker-compose.override.yml"),
) -> str | None:
    """Resolve COMPOSE_FILE for optional VAAPI, Immich, unified media, and Backrest overlays.

    Enables docker-compose.vaapi.yml when a /dev/dri/renderD* node and host
    render/video groups exist, docker-compose.immich-external.yml when
    external_photo_dir is set, docker-compose.unified-media.yml when media_root
    is set, and docker-compose.backrest-repos.yml when backrest_repos_dir is set.
    Preserves existing custom COMPOSE_FILE entries (including explicit VAAPI
    opt-outs), keeps docker-compose.override.yml last when present, and returns
    None (omitting COMPOSE_FILE from .env) when no managed overlay or custom
    entry remains.
    """
    vaapi_ready = (
        render_grp is not None and video_grp is not None and _has_vaapi_render_node(dri_path)
    )
    has_external = bool(external_photo_dir.strip())
    has_unified_media = bool(media_root.strip())
    has_backrest_repos = bool(backrest_repos_dir.strip())
    existing_entries = [part.strip() for part in existing_compose_file.split(":") if part.strip()]

    def _toggle_overlay(entries: list[str], filename: str, enabled: bool) -> list[str]:
        if enabled:
            if filename not in entries:
                if override_path.name in entries:
                    idx = entries.index(override_path.name)
                    entries.insert(idx, filename)
                else:
                    entries.append(filename)
            return entries
        return [entry for entry in entries if entry != filename]

    if existing_entries:
        entries = list(existing_entries)
        if not vaapi_ready:
            entries = [entry for entry in entries if entry != "docker-compose.vaapi.yml"]
        entries = _toggle_overlay(entries, "docker-compose.immich-external.yml", has_external)
        entries = _toggle_overlay(entries, "docker-compose.unified-media.yml", has_unified_media)
        entries = _toggle_overlay(entries, "docker-compose.backrest-repos.yml", has_backrest_repos)

        with contextlib.suppress(OSError):
            if override_path.is_file():
                entries = [entry for entry in entries if entry != override_path.name]
                entries.append(override_path.name)

        if (
            not vaapi_ready
            and not has_external
            and not has_unified_media
            and not has_backrest_repos
            and (
                not entries
                or entries
                in (
                    ["docker-compose.yml"],
                    ["docker-compose.yml", override_path.name],
                )
            )
        ):
            return None
        return ":".join(entries) if entries else None

    if not vaapi_ready and not has_external and not has_unified_media and not has_backrest_repos:
        return None

    entries = ["docker-compose.yml"]
    if vaapi_ready:
        entries.append("docker-compose.vaapi.yml")
    if has_external:
        entries.append("docker-compose.immich-external.yml")
    if has_unified_media:
        entries.append("docker-compose.unified-media.yml")
    if has_backrest_repos:
        entries.append("docker-compose.backrest-repos.yml")
    with contextlib.suppress(OSError):
        if override_path.is_file():
            entries.append(override_path.name)
    return ":".join(entries)


def _write_mediabox_env(
    env_path: Path,
    managed_values: list[tuple[str, str]],
    extra_lines: list[str],
) -> None:
    """Write .env atomically, preserving any non-managed manual variables."""
    lines = ENV_HEADER.splitlines()
    for key, value in managed_values:
        lines.append(env_lib.format_env_line(key, value))
    if extra_lines:
        lines.append("")
        lines.append("### Preserved custom environment variables")
        lines.extend(extra_lines)

    # WUD runs as root inside its container, so mode 0600 stays readable via ./.env:ro.
    env_lib.write_env_lines(env_path, lines)


def _archive_legacy_backups() -> None:
    """Move timestamped .env backups from legacy repo-root/historical locations into env_files/."""
    dest = Path("historical/env_files")
    dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("20*.env", "historical/20*.env"):
        for candidate in Path(".").glob(pattern):
            if candidate.is_file():
                archived = dest / candidate.name
                shutil.move(str(candidate), str(archived))
                os.chmod(archived, 0o600)


def _docker_quiet(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )


def _find_unwritable_paths(paths: tuple[Path, ...]) -> list[Path]:
    """Return existing directories (or nearest existing parents) lacking user rwx access."""
    unwritable: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        candidate = path
        while not candidate.exists() and candidate != candidate.parent:
            candidate = candidate.parent
        if candidate in seen:
            continue
        seen.add(candidate)
        if not candidate.is_dir() or not os.access(candidate, os.W_OK | os.X_OK):
            unwritable.append(candidate)
    return unwritable


def _prepare_immich_permissions(
    puid: int, pgid: int, photo_dir: str, *, media_root: str = ""
) -> None:
    """Apply group-writable mediabox permissions on user-mapped non-root container mounts."""
    st_config = Path("syncthing/config")
    backrest_config = Path("backrest/config")
    backrest_data = Path("backrest/data")
    beszel_data = Path("beszel/data")
    cleanuparr_dir = Path("cleanuparr")
    ntfy_data = Path("ntfy/data")
    recyclarr_config = Path("recyclarr/config")
    seerr_config = Path("seerr/config")
    uptime_kuma_dir = Path("uptime-kuma")
    photo_backups = Path(photo_dir, "backups")
    with contextlib.suppress(OSError):
        photo_backups.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = [
        Path("audiobookshelf"),
        Path("audiobookshelf/metadata"),
        Path("backrest/cache"),
        backrest_config,
        backrest_data,
        Path("beszel/agent"),
        beszel_data,
        Path("beszel/socket"),
        cleanuparr_dir,
        Path("dozzle"),
        Path(photo_dir),
        photo_backups,
        Path(photo_dir, "library"),
        Path("immich/cache"),
        Path("immich/model-cache"),
        Path("ntfy/cache"),
        ntfy_data,
        recyclarr_config,
        seerr_config,
        Path("syncthing"),
        st_config,
        uptime_kuma_dir,
    ]
    if media_root.strip():
        root_path = Path(media_root)
        paths.extend(
            [
                root_path,
                root_path / "usenet",
                root_path / "media",
                *(root_path / sub for sub in migrate.UNIFIED_MEDIA_SUBDIRS),
            ]
        )
    for path in paths:
        migrate.ensure_dir_group_writable(path, puid, pgid)
    # Strip world permissions (2770) on directories holding private keys, auth DBs,
    # cached alert/repo data, or the local Beszel Unix socket when running non-root.
    for private_dir in (
        st_config,
        Path("backrest/cache"),
        backrest_config,
        backrest_data,
        beszel_data,
        Path("beszel/socket"),
        cleanuparr_dir,
        Path("ntfy/cache"),
        ntfy_data,
        recyclarr_config,
        seerr_config,
        uptime_kuma_dir,
    ):
        with contextlib.suppress(OSError):
            if private_dir.is_dir() and not private_dir.is_symlink():
                mode = stat.S_IMODE(private_dir.stat().st_mode)
                if mode & 0o007:
                    os.chmod(private_dir, mode & ~0o007)


def _check_unchanged_immich_photodir_mounted(
    old_photo_dir: str,
    new_photo_dir: str,
    *,
    postgres_dir: Path = Path("immich/postgres"),
) -> bool:
    """Guard unchanged PHOTODIR against creating library/ inside an unmounted mountpoint.

    Runs before `docker compose stop` on upgrades when Immich's database is
    initialized and PHOTODIR did not change. Treats PermissionError on a
    mediabox-owned 0700 PHOTODIR as mounted/initialized. Prompts before
    proceeding when PHOTODIR is readable and completely empty.
    """
    if not old_photo_dir.strip() or not new_photo_dir.strip():
        return True
    if not _is_immich_db_initialized(postgres_dir):
        return True
    old_raw = Path(old_photo_dir).expanduser()
    new_raw = Path(new_photo_dir).expanduser()
    if old_raw.is_symlink() or new_raw.is_symlink():
        return True
    try:
        if old_raw.resolve() != new_raw.resolve():
            return True
    except OSError:
        return True
    if not new_raw.is_dir():
        return True
    try:
        with os.scandir(new_raw) as entries:
            if any(True for _ in entries):
                return True
    except PermissionError:
        return True
    except OSError:
        return True

    print(
        f"Warning: PHOTODIR '{new_raw}' is completely empty even though Immich's database "
        "is initialized — an external drive may be unmounted.",
        file=sys.stderr,
    )
    return sys_lib.prompt_yes_no(
        "Continue anyway (only answer yes if recovering from an interrupted first boot)?",
        default=False,
    )


def _check_unchanged_backrest_repos_mounted(old_repos_dir: str, new_repos_dir: str) -> bool:
    """Guard unchanged BACKREST_REPOS_DIR against unmounted NAS shares on upgrades."""
    if not old_repos_dir.strip() or not new_repos_dir.strip():
        return True
    old_raw = Path(old_repos_dir).expanduser()
    new_raw = Path(new_repos_dir).expanduser()
    if old_raw.is_symlink() or new_raw.is_symlink():
        return True
    try:
        if old_raw.resolve() != new_raw.resolve():
            return True
    except OSError:
        return True

    if not new_raw.is_dir():
        print(
            f"Warning: BACKREST_REPOS_DIR '{new_raw}' does not exist — "
            "an external or NAS share may be unmounted.",
            file=sys.stderr,
        )
        return sys_lib.prompt_yes_no("Continue anyway?", default=False)

    try:
        with os.scandir(new_raw) as entries:
            if any(True for _ in entries):
                return True
    except (PermissionError, OSError):
        return True

    print(
        f"Warning: BACKREST_REPOS_DIR '{new_raw}' is completely empty — "
        "an external or NAS share may be unmounted.",
        file=sys.stderr,
    )
    return sys_lib.prompt_yes_no("Continue anyway?", default=False)


def _is_immich_db_initialized(postgres_dir: Path) -> bool:
    """Return True when immich-postgres has initialized postgres_dir.

    Upstream postgres initdb sets PGDATA to mode 0700 owned by container UID 999,
    so non-root operators receive PermissionError when stat'ing PG_VERSION inside
    an initialized directory; treat that PermissionError as initialized rather
    than swallowing it via Path.is_file().
    """
    try:
        dir_stat = postgres_dir.stat()
    except OSError:
        return False
    if not stat.S_ISDIR(dir_stat.st_mode):
        return False
    try:
        return stat.S_ISREG((postgres_dir / "PG_VERSION").stat().st_mode)
    except PermissionError:
        return True
    except OSError:
        return False


def _handle_immich_photodir_change(
    old_photo_dir: str,
    new_photo_dir: str,
    *,
    postgres_dir: Path = Path("immich/postgres"),
    puid: int,
    pgid: int,
) -> bool:
    """Migrate Immich's 6 system folders (or initialize markers) when PHOTODIR changes.

    Only runs when PHOTODIR explicitly changed on an already-initialized Immich
    database so Immich's anti-unmount safeguard remains intact if PHOTODIR is
    unchanged and a drive fails to mount. Returns True on success or no-op, and
    False when migration failed so main() aborts before overwriting .env or
    starting immich-server against unmigrated storage.
    """
    if not old_photo_dir.strip() or not new_photo_dir.strip():
        return True
    if not _is_immich_db_initialized(postgres_dir):
        return True

    old_raw = Path(old_photo_dir).expanduser()
    new_raw = Path(new_photo_dir).expanduser()
    if old_raw.is_symlink() or new_raw.is_symlink():
        print(
            "Error: refusing to migrate Immich storage across a symlinked PHOTODIR "
            f"('{old_raw}' -> '{new_raw}'). Specify real directory paths.",
            file=sys.stderr,
        )
        return False

    if old_raw.resolve() == new_raw.resolve():
        return True

    try:
        if migrate.has_immich_storage_markers(new_raw):
            return True
        moved = migrate.migrate_immich_storage_folders(old_raw, new_raw, puid=puid, pgid=pgid)
    except (PermissionError, RuntimeError, OSError) as exc:
        q_old = shlex.quote(str(old_raw))
        q_new = shlex.quote(str(new_raw))
        print(
            f"Error: could not migrate Immich storage from {q_old} to {q_new} ({exc}).\n"
            "Move Immich's folders manually (leaving .env unchanged until complete), then "
            "re-run ./mediabox.sh:\n"
            f"  sudo mkdir -p {q_new}\n"
            f"  sudo mv {q_old}/{{backups,encoded-video,library,profile,thumbs,upload}} {q_new}/\n"
            f"  sudo chown -R {puid}:{pgid} {q_new}",
            file=sys.stderr,
        )
        return False

    if moved:
        print(f"Moved Immich storage folders from '{old_raw}' to '{new_raw}': {', '.join(moved)}.")
    else:
        print(f"Initialized Immich storage folder markers in '{new_raw}'.")
    return True


def _prompt_storage_label(prompt_text: str) -> str | None:
    """Prompt for an optional Immich storage label, validating safe folder characters."""
    while True:
        raw = _prompt_text(prompt_text)
        if not raw:
            return None
        try:
            return immich_lib.validate_storage_label(raw)
        except ValueError as exc:
            print(
                f"Invalid storage label '{raw}' ({exc}); try again or press Enter to skip.",
                file=sys.stderr,
            )


def _prompt_immich_import_source(
    photo_dir: str,
    *,
    caller_cwd: Path,
    external_photo_dir: str = "",
) -> Path | None:
    """Optionally collect and validate an existing photo directory before stopping containers."""
    if not sys_lib.prompt_yes_no(
        "Would you like to import photos from an existing directory into Immich (photo manager) "
        "after startup (read-only copy; originals stay untouched)?",
        default=False,
    ):
        return None

    photo_dir_path = Path(photo_dir).expanduser() if photo_dir else REPO_ROOT / "content/photos"
    ext_dir_path = Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    browse_start = photo_dir_path.parent if photo_dir_path.parent.is_dir() else caller_cwd
    while True:
        with sys_lib.directory_tab_completion(base_dir=caller_cwd):
            raw = _prompt_text(
                "  Existing photo directory to import "
                "(full path, Tab to complete, '?' to browse, Enter to skip): "
            )
        if not raw:
            return None
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=False)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = (caller_cwd / candidate).resolve()
        try:
            return immich_lib.validate_import_source(
                candidate,
                photo_dir_path,
                repo_root=REPO_ROOT,
                external_photo_dir=ext_dir_path,
            )
        except ValueError as exc:
            print(f"Invalid import source ({exc}). Please try another path.", file=sys.stderr)


def _warn_if_nondefault_syncthing_folder_id(
    base_url: str,
    api_key: str,
    *,
    container_path: str,
    default_id: str,
    cli_flag: str,
) -> None:
    """Surface pre-existing non-default NAS folder IDs so laptop setup can match them."""
    try:
        existing = syncthing_lib.find_folder_by_path(base_url, api_key, container_path)
    except (RuntimeError, ValueError, OSError):
        return
    if not existing:
        return
    existing_id = str(existing.get("id", "")).strip()
    if existing_id and existing_id != default_id:
        print(
            f"Note: existing Syncthing folder at {container_path} uses ID '{existing_id}' "
            f"(not '{default_id}'). Pass '{cli_flag} {existing_id}' to ./setup_syncthing_client.py."
        )


def _provision_syncthing_folders(
    base_url: str,
    api_key: str,
    *,
    pgid: int | None = None,
    photo_dir: str = "",
    external_photo_dir: str = "",
) -> None:
    """Idempotently provision Mediabox's NAS Syncthing folders and seed .stignore."""
    created_folders: list[str] = []
    if photo_dir.strip():
        marker_path = Path(photo_dir).expanduser() / "library" / ".immich"
        try:
            marker_ready = marker_path.is_file()
        except OSError:
            marker_ready = True
        if not marker_ready:
            print(
                f"Note: {marker_path} does not exist yet; Syncthing's 'Immich Library' folder "
                "will finish initializing once Immich starts and Syncthing rescans.",
                file=sys.stderr,
            )

    try:
        if syncthing_lib.ensure_folder(
            base_url,
            api_key,
            folder_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
            label=syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL,
            path=syncthing_lib.IMMICH_LIBRARY_CONTAINER_PATH,
            folder_type="sendonly",
            marker_name=syncthing_lib.IMMICH_LIBRARY_MARKER_NAME,
        ):
            created_folders.append(syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL)
        else:
            _warn_if_nondefault_syncthing_folder_id(
                base_url,
                api_key,
                container_path=syncthing_lib.IMMICH_LIBRARY_CONTAINER_PATH,
                default_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
                cli_flag="--immich-folder-id",
            )
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            "Warning: could not provision Syncthing folder "
            f"'{syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL}' ({exc}).",
            file=sys.stderr,
        )

    ext_dir = external_photo_dir.strip()
    if ext_dir:
        stignore_ok = False
        try:
            if syncthing_lib.ensure_stignore(
                Path(ext_dir).expanduser(),
                gid=pgid,
                world_readable_fallback=True,
            ):
                print(f"Created default Syncthing ignore rules at {ext_dir}/.stignore.")
            stignore_ok = True
        except (RuntimeError, OSError) as exc:
            print(
                f"Warning: could not seed {ext_dir}/.stignore ({exc}); skipping Syncthing "
                f"folder '{syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL}' until .stignore is "
                "fixed and writable, then re-run ./mediabox.sh.",
                file=sys.stderr,
            )

        if stignore_ok:
            try:
                if syncthing_lib.ensure_folder(
                    base_url,
                    api_key,
                    folder_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                    label=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL,
                    path=syncthing_lib.EXTERNAL_PHOTOS_CONTAINER_PATH,
                    folder_type="sendreceive",
                    staggered_max_age_days=syncthing_lib.DEFAULT_STAGGERED_MAX_AGE_DAYS,
                ):
                    created_folders.append(syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL)
                else:
                    _warn_if_nondefault_syncthing_folder_id(
                        base_url,
                        api_key,
                        container_path=syncthing_lib.EXTERNAL_PHOTOS_CONTAINER_PATH,
                        default_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                        cli_flag="--photos-folder-id",
                    )
            except (RuntimeError, ValueError, OSError) as exc:
                print(
                    "Warning: could not provision Syncthing folder "
                    f"'{syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL}' ({exc}).",
                    file=sys.stderr,
                )

    if created_folders:
        print(f"Configured Syncthing folder(s): {', '.join(created_folders)}.")
        try:
            status = syncthing_lib.get_system_status(base_url, api_key)
        except (RuntimeError, ValueError, OSError):
            status = {}
        my_id = str(status.get("myID", "")).strip()
        if my_id:
            print(
                f"Syncthing NAS Device ID: {my_id} "
                "(pair a Linux laptop with ./setup_syncthing_client.py)."
            )


def _provision_syncthing_gui_auth(
    locip: str,
    api_key: str,
    *,
    pgid: int | None = None,
    photo_dir: str = "",
    external_photo_dir: str = "",
) -> None:
    """Provision NAS Syncthing folders, then optionally set Web UI login when unconfigured."""
    if SYNCTHING_READY_WAIT_TIMEOUT <= 0 or not api_key.strip():
        return
    base_url = f"http://{locip}:8384"
    try:
        gui_cfg = syncthing_lib.wait_for_gui_config(
            base_url, api_key, timeout=SYNCTHING_READY_WAIT_TIMEOUT
        )
        if gui_cfg is None:
            print(
                "Warning: Syncthing did not respond in time (check 'docker compose logs "
                f"syncthing'); set a Web UI login under Settings -> GUI at {base_url}.",
                file=sys.stderr,
            )
            return
        # Provision folders before PATCH /rest/config/gui, which briefly reloads
        # Syncthing's HTTP listener, and so folders exist even if GUI auth is skipped.
        _provision_syncthing_folders(
            base_url,
            api_key,
            pgid=pgid,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
        )
        if syncthing_lib.is_gui_auth_configured(gui_cfg):
            return
        if not sys_lib.prompt_yes_no(
            "Syncthing has no Web UI login yet. Set a Syncthing Web UI username and password now?",
            default=True,
        ):
            return
        username = _prompt_text("  Syncthing Web UI username [admin]: ", default="admin")
        if not username:
            return
        password = ""
        while True:
            password = getpass.getpass(
                "  Syncthing Web UI password (Will not be echoed; press Enter to skip): "
            )
            print()
            if not password:
                return
            confirm = getpass.getpass("  Confirm Syncthing Web UI password (Will not be echoed): ")
            print()
            if password != confirm:
                print("Passwords did not match; please try again.", file=sys.stderr)
                continue
            break
        syncthing_lib.set_gui_credentials(base_url, api_key, username, password)
        print(f"Configured Syncthing Web UI login for '{username}'.")
    except (KeyboardInterrupt, EOFError):
        print(
            "\nSkipping Syncthing Web UI login setup; configure it later under Settings -> GUI.",
            file=sys.stderr,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not set Syncthing Web UI login ({exc}). "
            "If GUI HTTPS is enabled or the API key was rotated, update "
            f"HOMEPAGE_VAR_SYNCTHING_API_KEY in homepage/.env or configure Settings -> GUI at "
            f"{base_url}.",
            file=sys.stderr,
        )


def _provision_immich_homepage_key(
    locip: str,
    *,
    creds_out: dict[str, str] | None = None,
    status_out: dict[str, bool] | None = None,
) -> str | None:
    """Optionally create the first Immich admin, set storageLabel, and mint a Homepage API key."""
    base_url = f"http://{locip}:2283"
    try:
        print("Checking Immich readiness for optional Homepage API key setup...")
        cfg = immich_lib.wait_for_immich_ready(base_url, timeout=IMMICH_READY_WAIT_TIMEOUT)
        if cfg is None:
            if status_out is not None:
                status_out["timed_out"] = True
            print(
                "Warning: Immich did not respond in time (check 'docker compose logs "
                f"immich-server'); create HOMEPAGE_VAR_IMMICH_API_KEY later at {base_url}.",
                file=sys.stderr,
            )
            return None

        is_initialized = bool(cfg.get("isInitialized"))
        if not is_initialized:
            if not sys_lib.prompt_yes_no(
                "Immich has no administrator account yet. Create one and generate a "
                "Homepage API key now?",
                default=True,
            ):
                return None
            email = _prompt_text("  Immich admin email (press Enter to skip): ")
            if not email:
                return None
            name = _prompt_text("  Immich admin display name [Admin]: ", default="Admin")
            password = ""
            while True:
                password = getpass.getpass(
                    "  Immich admin password (Will not be echoed; press Enter to skip): "
                )
                print()
                if not password:
                    return None
                confirm = getpass.getpass("  Confirm Immich admin password (Will not be echoed): ")
                print()
                if password != confirm:
                    print("Passwords did not match; please try again.", file=sys.stderr)
                    continue
                break
            storage_label = _prompt_storage_label(
                "  Immich storage label for library/<label>/YYYY/MM "
                "(optional, e.g. your name; Enter to keep Immich's default 'admin'): "
            )
            try:
                immich_lib.sign_up_admin(base_url, email, password, name)
                api_key = immich_lib.login_and_create_homepage_api_key(
                    base_url,
                    email,
                    password,
                    storage_label=storage_label,
                    replace_storage_label=True,
                )
                if creds_out is not None:
                    creds_out["email"] = email
                    creds_out["password"] = password
                return api_key
            except (RuntimeError, ValueError, OSError) as exc:
                print(
                    f"Warning: could not provision Immich admin/API key ({exc}).",
                    file=sys.stderr,
                )
                return None

        if not sys_lib.prompt_yes_no(
            "Immich is already initialized. Sign in as an admin to generate a "
            "Homepage API key (server.statistics) now?",
            default=False,
        ):
            return None
        email = _prompt_text("  Immich admin email (press Enter to skip): ")
        if not email:
            return None
        password = getpass.getpass("  Immich admin password (Will not be echoed): ")
        print()
        if not password:
            return None
        try:
            api_key = immich_lib.login_and_create_homepage_api_key(base_url, email, password)
            if creds_out is not None:
                creds_out["email"] = email
                creds_out["password"] = password
            return api_key
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"Warning: could not generate Immich Homepage API key ({exc}).", file=sys.stderr)
            return None
    except (KeyboardInterrupt, EOFError):
        print(
            "\nSkipping Immich setup; you can configure it later in the Immich web UI.",
            file=sys.stderr,
        )
        return None


def _normalize_optional_path(raw: str) -> str:
    """Normalize an optional host directory path for transition comparisons."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    try:
        return str(Path(cleaned).expanduser().resolve())
    except OSError:
        return cleaned


def _provision_immich_external_library(
    locip: str,
    *,
    external_photo_dir: str,
    previous_external_photo_dir: str,
    exclusion_patterns: tuple[str, ...] | None = None,
    immich_creds: dict[str, str],
    immich_status: dict[str, bool],
) -> None:
    """Register/scan /external-photos on initial setup or warn on repoint/disable transitions."""
    container_path = immich_lib.EXTERNAL_LIBRARY_CONTAINER_PATH
    current_ext = _normalize_optional_path(external_photo_dir)
    previous_ext = _normalize_optional_path(previous_external_photo_dir)

    if not current_ext and not previous_ext:
        return
    if not current_ext:
        print(
            f"Notice: IMMICH_EXTERNAL_PHOTODIR was disabled; {container_path} (Immich) and "
            "/data/photos (Syncthing) are no longer mounted. Remove the unused external library "
            "under Immich Administration -> External Libraries and pause/remove any /data/photos "
            "folder in Syncthing."
        )
        return
    if previous_ext and previous_ext != current_ext:
        print(
            f"Notice: IMMICH_EXTERNAL_PHOTODIR changed from '{previous_ext}' to '{current_ext}' "
            f"({container_path} in Immich and /data/photos in Syncthing now mount the new host "
            "folder; existing Immich assets from the previous path will be marked offline on the "
            "next scan). Review Immich Administration -> External Libraries and Syncthing before "
            "scanning or syncing."
        )
        return

    base_url = f"http://{locip}:2283"
    email = immich_creds.get("email", "")
    password = immich_creds.get("password", "")
    prompted_creds = False

    try:
        if not (email and password):
            if previous_ext:
                print(
                    f"Immich external photo library mounted at {container_path} "
                    "(manage under Immich Administration -> External Libraries)."
                )
                return
            if IMMICH_READY_WAIT_TIMEOUT <= 0:
                return
            if immich_status.get("timed_out"):
                print(
                    "Skipping Immich external library registration because Immich did not respond "
                    f"in time; add '{container_path}' under Immich Administration -> "
                    "External Libraries.",
                    file=sys.stderr,
                )
                return
            print("Checking Immich readiness for external photo library setup...")
            try:
                cfg = immich_lib.wait_for_immich_ready(base_url, timeout=IMMICH_READY_WAIT_TIMEOUT)
            except ValueError as exc:
                print(
                    f"Warning: invalid Immich URL ({exc}); skipping external library registration.",
                    file=sys.stderr,
                )
                return
            if cfg is None:
                immich_status["timed_out"] = True
                print(
                    "Warning: Immich did not respond in time "
                    "(check 'docker compose logs immich-server'); add "
                    f"'{container_path}' under Immich Administration -> External Libraries "
                    "once up.",
                    file=sys.stderr,
                )
                return
            if not cfg.get("isInitialized"):
                print(
                    f"Warning: Immich has no administrator account yet; create one at {base_url} "
                    f"then add '{container_path}' under Administration -> External Libraries.",
                    file=sys.stderr,
                )
                return
            if not sys_lib.prompt_yes_no(
                f"Sign in as an Immich admin to register and scan the external photo library "
                f"({container_path}) now?",
                default=True,
            ):
                return
            email = _prompt_text("  Immich admin email (press Enter to skip): ")
            if not email:
                return
            password = getpass.getpass("  Immich admin password (Will not be echoed): ")
            print()
            if not password:
                return
            prompted_creds = True

        try:
            _lib_id, created = immich_lib.ensure_external_library(
                base_url,
                email,
                password,
                exclusion_patterns=exclusion_patterns,
            )
            if prompted_creds:
                # Cache credentials only after authentication succeeds so rejected passwords
                # are never reused by a queued post-launch photo import.
                immich_creds["email"] = email
                immich_creds["password"] = password
            if created:
                print(
                    f"Registered Immich external photo library ({container_path}) "
                    "and triggered an initial scan."
                )
            else:
                print(f"Immich external photo library ({container_path}) is already registered.")
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not register Immich external photo library ({exc}); "
                f"add '{container_path}' under Immich Administration -> External Libraries.",
                file=sys.stderr,
            )
    except (KeyboardInterrupt, EOFError):
        print("\nSkipping Immich external library registration.", file=sys.stderr)


def _prompt_immich_photo_import(
    locip: str,
    *,
    photo_dir: str,
    external_photo_dir: str = "",
    cli_version: str = immich_lib.DEFAULT_IMMICH_CLI_VERSION,
    creds: dict[str, str] | None = None,
    source_path: str | None = None,
    caller_cwd: Path | None = None,
    fatal_on_error: bool | None = None,
) -> int:
    """Optionally import an existing photo directory into Immich via immich-cli."""
    base_url = f"http://{locip}:2283"
    base_cwd = Path.cwd() if caller_cwd is None else caller_cwd
    fail_rc = (source_path is not None) if fatal_on_error is None else fatal_on_error
    try:
        if source_path is None:
            if not sys_lib.prompt_yes_no(
                "Would you like to import photos from an existing directory into Immich now "
                "(read-only copy; originals stay untouched)?",
                default=False,
            ):
                return 0
            browse_start = (
                Path(photo_dir).expanduser().parent
                if photo_dir and Path(photo_dir).expanduser().parent.is_dir()
                else base_cwd
            )
            while True:
                with sys_lib.directory_tab_completion(base_dir=base_cwd):
                    source_raw = _prompt_text(
                        "  Existing photo directory to import "
                        "(full path, Tab to complete, '?' to browse, Enter to skip): "
                    )
                if not source_raw:
                    return 0
                if source_raw == "?":
                    chosen = sys_lib.browse_directory(browse_start, allow_new=False)
                    if chosen is None:
                        continue
                    source_raw = str(chosen)
                    print(f"  Selected: {sys_lib.sanitize_terminal_text(source_raw)}")
                break
        else:
            source_raw = source_path.strip()
            if not source_raw:
                browse_start = (
                    Path(photo_dir).expanduser().parent
                    if photo_dir and Path(photo_dir).expanduser().parent.is_dir()
                    else base_cwd
                )
                while True:
                    with sys_lib.directory_tab_completion(base_dir=base_cwd):
                        source_raw = _prompt_text(
                            "Existing photo directory to import "
                            "(full path, Tab to complete, '?' to browse, Enter to cancel): "
                        )
                    if not source_raw:
                        return 0
                    if source_raw == "?":
                        chosen = sys_lib.browse_directory(browse_start, allow_new=False)
                        if chosen is None:
                            continue
                        source_raw = str(chosen)
                        print(f"  Selected: {source_raw}")
                    break

        resolved_source = Path(source_raw).expanduser()
        if not resolved_source.is_absolute():
            resolved_source = (base_cwd / resolved_source).resolve()

        if creds and creds.get("email") and creds.get("password"):
            email = creds["email"]
            password = creds["password"]
        else:
            email = _prompt_text("  Immich account email (press Enter to cancel): ")
            if not email:
                return 0
            password = getpass.getpass("  Immich account password (Will not be echoed): ")
            print()
            if not password:
                return 0

        def _resolve_label(current_label: str | None, is_admin: bool) -> str | None:
            if current_label:
                return None
            if not is_admin:
                print(
                    "Note: this Immich account has no storage label and is not an administrator; "
                    "an admin can set one under Administration -> Users -> Edit."
                )
                return None
            print(
                "Immich storage label is not set "
                "(files would be stored under library/<user-uuid>/)."
            )
            return _prompt_storage_label(
                "  Storage label for library/<label>/YYYY/MM (e.g. your name; Enter to keep UUID): "
            )

        print(f"Importing photos from '{resolved_source}' into Immich via immich-cli...")
        active_label = immich_lib.import_directory_via_cli(
            base_url,
            email,
            password,
            resolved_source,
            # Run ephemeral read-only immich-cli as the operator UID/GID so it can read
            # operator-owned source archives without requiring chown to mediabox.
            uid=os.getuid(),
            gid=os.getgid(),
            photo_dir=Path(photo_dir).expanduser() if photo_dir else None,
            external_photo_dir=(
                Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
            ),
            repo_root=REPO_ROOT,
            cli_version=cli_version,
            resolve_storage_label=_resolve_label,
        )
        if active_label and photo_dir:
            print(
                f"Immich photo import complete "
                f"(managed library: {photo_dir}/library/{active_label}/YYYY/MM/)."
            )
        else:
            print("Immich photo import complete.")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\nImmich photo import cancelled.", file=sys.stderr)
        return 1 if fail_rc else 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Warning: Immich photo import failed ({exc}).", file=sys.stderr)
        return 1 if fail_rc else 0


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse optional CLI arguments for mediabox.py."""
    parser = argparse.ArgumentParser(
        description="Mediabox initial setup, upgrade runner, and Immich photo import helper."
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help=(
            "Run a read-only audit of secret permissions, mount writability, Gluetun "
            "health, WUD overlay safety, disk space, and stale legacy items without "
            "stopping containers."
        ),
    )
    parser.add_argument(
        "--sync-homepage",
        action="store_true",
        help=(
            "Re-render prep/*.yaml into homepage/ using 3-way merge and restart only "
            "the homepage container without stopping the stack."
        ),
    )
    parser.add_argument(
        "--discover-keys",
        action="store_true",
        help=(
            "Auto-discover missing service API keys and backfill homepage/.env, "
            "plex-meta-manager/config.yml, and recyclarr/config/secrets.yml without "
            "stopping the stack."
        ),
    )
    parser.add_argument(
        "--import-immich",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help=(
            "Import an existing photo directory into a running Immich instance via "
            "immich-cli without stopping or reconfiguring containers."
        ),
    )
    return parser.parse_args(argv)


def _run_standalone_immich_import(source_arg: str, *, caller_cwd: Path) -> int:
    """Import photos into an already-running Immich instance without touching the stack."""
    env_path = Path(".env")
    if not env_path.is_file():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
        return 1

    locip = (env_lib.read_env_var(env_path, "IP_ADDRESS") or "").strip()
    if not locip:
        print("IP_ADDRESS is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1

    photo_dir = (env_lib.read_env_var(env_path, "PHOTODIR") or "").strip()
    if not photo_dir:
        print("PHOTODIR is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1
    external_photo_dir = (env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_PHOTODIR") or "").strip()

    cli_version = (
        env_lib.read_env_var(env_path, "IMMICH_CLI_VERSION")
        or immich_lib.DEFAULT_IMMICH_CLI_VERSION
    ).strip()

    base_url = f"http://{locip}:2283"
    try:
        cfg = immich_lib.wait_for_immich_ready(base_url, timeout=10.0)
    except ValueError as exc:
        print(f"Invalid IP_ADDRESS in .env ({exc}).", file=sys.stderr)
        return 1
    if cfg is None:
        print(
            f"Immich is not reachable at {base_url}. Ensure immich-server is running and try again.",
            file=sys.stderr,
        )
        return 1
    if not cfg.get("isInitialized"):
        print(
            f"Immich has no administrator account yet; create one at {base_url} before importing.",
            file=sys.stderr,
        )
        return 1

    return _prompt_immich_photo_import(
        locip,
        photo_dir=photo_dir,
        external_photo_dir=external_photo_dir,
        cli_version=cli_version,
        source_path=source_arg,
        caller_cwd=caller_cwd,
    )


def _run_doctor() -> int:
    """Run read-only health, security, and permission checks without altering state."""
    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        puid, pgid = os.getuid(), os.getgid()
    results = doctor_lib.run_doctor(REPO_ROOT, uid=puid, gid=pgid)
    print(doctor_lib.format_doctor_report(results))
    return 1 if doctor_lib.has_failures(results) else 0


def _run_sync_homepage() -> int:
    """Re-sync prep/*.yaml into homepage/ and restart only Homepage without stopping the stack."""
    env_path = Path(".env")
    if not env_path.is_file() or env_path.is_symlink():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
        return 1

    locip = (env_lib.read_env_var(env_path, "IP_ADDRESS") or "").strip()
    if not locip:
        print("IP_ADDRESS is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1
    thishost = (env_lib.read_env_var(env_path, "HOSTNAME") or "").strip() or socket.gethostname()

    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        puid, pgid = os.getuid(), os.getgid()

    try:
        if homepage_lib.ensure_homepage_env(Path("homepage")):
            print("Created starter homepage/.env (mode 600) for Homepage widget API keys.")
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    _sync_homepage_configs(locip, thishost, puid, pgid)
    _docker_service_cmd("restart", "homepage")
    return 0


def _run_discover_keys() -> int:
    """Backfill blank Homepage, Kometa, and Recyclarr API keys without stopping the stack."""
    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        print(
            "The user does not exist; execute below commands to create and try again:\n"
            "  > sudo adduser --no-create-home --shell /bin/false --group --system mediabox\n"
            "  > sudo usermod -aG docker mediabox",
            file=sys.stderr,
        )
        return 1

    try:
        homepage_lib.ensure_homepage_env(Path("homepage"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    speedtest_token_vars = (
        ("speedtest", "speedtest-tracker", "HOMEPAGE_VAR_SPEEDTEST_API_KEY"),
        ("speedtest-vpn", "speedtest-tracker-vpn", "HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY"),
    )
    empty_hp_vars = homepage_lib.find_empty_homepage_vars(
        Path("homepage"),
        (
            *(src.homepage_var for src in discovery.SERVICE_KEY_SOURCES),
            *(homepage_var for _, _, homepage_var in speedtest_token_vars),
        ),
    )
    speedtest_updates: dict[str, str] = {}
    for service, container, homepage_var in speedtest_token_vars:
        if homepage_var not in empty_hp_vars:
            continue
        try:
            speedtest_updates[homepage_var] = speedtest_lib.create_read_results_token(
                container, puid, pgid
            )
        except RuntimeError as exc:
            print(
                f"Warning: could not create the Homepage API token for {service} ({exc}).",
                file=sys.stderr,
            )

    kometa_cfg = Path("plex-meta-manager/config.yml")
    empty_kometa_sections = migrate.find_empty_kometa_sections(kometa_cfg)
    needed_services = {
        src.service
        for src in discovery.SERVICE_KEY_SOURCES
        if src.homepage_var in empty_hp_vars
        or (src.kometa_section is not None and src.kometa_section in empty_kometa_sections)
    }
    discovered_keys: dict[str, str] = {}
    any_updated = False
    homepage_env_changed = False

    if needed_services:
        disc = discovery.discover_service_api_keys(
            REPO_ROOT,
            puid=puid,
            pgid=pgid,
            needed_services=needed_services,
            wait_timeout=API_DISCOVERY_WAIT_TIMEOUT,
            status_stream=sys.stdout,
        )
        discovered_keys = disc.keys
        for warning in disc.warnings:
            print(f"Warning: {warning}", file=sys.stderr)

        kometa_updates = {
            src.kometa_section: disc.keys[src.service]
            for src in discovery.SERVICE_KEY_SOURCES
            if src.kometa_section is not None and src.service in disc.keys
        }
        if kometa_updates:
            try:
                updated_kometa = migrate.fill_kometa_missing_tokens(kometa_cfg, kometa_updates)
                if updated_kometa:
                    any_updated = True
                    print(
                        "Auto-populated Kometa tokens in plex-meta-manager/config.yml: "
                        f"{', '.join(updated_kometa)}"
                    )
                    _docker_service_cmd("restart", "kometa")
            except (PermissionError, OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not update {kometa_cfg} ({exc}).",
                    file=sys.stderr,
                )

    hp_updates = {
        src.homepage_var: discovered_keys[src.service]
        for src in discovery.SERVICE_KEY_SOURCES
        if src.service in discovered_keys
    }
    hp_updates.update(speedtest_updates)
    if hp_updates:
        try:
            updated_hp = homepage_lib.fill_homepage_env_keys(Path("homepage"), hp_updates)
            if updated_hp:
                any_updated = True
                homepage_env_changed = True
                print(f"Auto-populated homepage/.env keys: {', '.join(updated_hp)}")
        except (PermissionError, OSError, RuntimeError) as exc:
            print(
                f"Warning: could not update homepage/.env with discovered keys ({exc}).",
                file=sys.stderr,
            )

    recyclarr_cfg_dir = Path("recyclarr/config")
    if (recyclarr_cfg_dir / "recyclarr.yml").is_file():
        recyclarr_keys: dict[str, str] = {}
        for service, hp_var in (
            ("radarr", "HOMEPAGE_VAR_RADARR_API_KEY"),
            ("sonarr", "HOMEPAGE_VAR_SONARR_API_KEY"),
        ):
            val = discovered_keys.get(service, "").strip()
            if not val:
                hp_vals = [
                    item.strip()
                    for item in env_lib.read_env_values(Path("homepage/.env"), hp_var)
                    if item.strip()
                ]
                if hp_vals:
                    val = hp_vals[-1]
            recyclarr_keys[service] = val
        if recyclarr_keys["radarr"] or recyclarr_keys["sonarr"]:
            try:
                updated_recyclarr = recyclarr_lib.sync_recyclarr_secrets(
                    recyclarr_cfg_dir,
                    radarr_api_key=recyclarr_keys["radarr"],
                    sonarr_api_key=recyclarr_keys["sonarr"],
                    gid=pgid,
                )
                if updated_recyclarr:
                    any_updated = True
                    print(
                        "Auto-populated recyclarr/config/secrets.yml keys: "
                        f"{', '.join(updated_recyclarr)}"
                    )
            except (PermissionError, RuntimeError, ValueError, OSError) as exc:
                print(
                    f"Warning: could not update recyclarr/config/secrets.yml ({exc}).",
                    file=sys.stderr,
                )

    if homepage_env_changed:
        recreate = subprocess.run(
            ["docker", "compose", "up", "-d", "--force-recreate", "homepage"],
            check=False,
        )
        if recreate.returncode != 0:
            print(
                "Warning: could not recreate homepage to load updated homepage/.env; "
                "run 'docker compose up -d --force-recreate homepage'.",
                file=sys.stderr,
            )

    if not any_updated:
        print("All discoverable API keys are already populated.")
    return 0


def _warn_container_permissions(
    puid: int,
    pgid: int,
    book_dir: str,
    photo_dir: str,
    *,
    external_photo_dir: str = "",
    podcast_dir: str = "",
    dl_dir: str = "",
    media_root: str = "",
    backrest_repos_dir: str = "",
) -> None:
    """Warn if directories mounted by non-root user-mapped containers lack mediabox write access."""
    targets: list[tuple[Path, str, bool, bool]] = [
        # Walk audiobookshelf/ to catch legacy root-owned DB/config files from earlier releases.
        (Path("audiobookshelf"), "audiobookshelf", False, True),
        (Path("backrest/cache"), "backrest", False, False),
        (Path("backrest/config"), "backrest", False, False),
        (Path("backrest/data"), "backrest", False, False),
        (Path("beszel/agent"), "beszel-agent", False, False),
        (Path("beszel/data"), "beszel", False, False),
        (Path("beszel/socket"), "beszel / beszel-agent", False, False),
        (Path("cleanuparr"), "cleanuparr", False, False),
        (Path("dozzle"), "dozzle", False, False),
        (Path("metube"), "metube", False, False),
        (Path("ntfy/cache"), "ntfy", False, False),
        (Path("ntfy/data"), "ntfy", False, False),
        (Path("plex-meta-manager"), "kometa", False, False),
        (Path("recyclarr/config"), "recyclarr", False, False),
        (Path("seerr/config"), "seerr", False, False),
        (Path(book_dir, "Audio Books"), "audiobookshelf", False, False),
        (Path(photo_dir), "immich-server", False, False),
        (Path(photo_dir, "backups"), "immich-server / backrest", False, False),
        (Path(photo_dir, "library"), "immich-server", False, False),
        (Path("immich/cache"), "immich-server", False, False),
        (Path("immich/model-cache"), "immich-machine-learning", False, False),
        (Path("syncthing"), "syncthing", False, False),
        (Path("syncthing/config"), "syncthing", False, False),
        (Path("uptime-kuma"), "uptime-kuma", False, False),
    ]
    if dl_dir.strip():
        targets.extend(
            [
                (Path(dl_dir, "complete"), "deluge / sabnzbd / *arr", False, False),
                (Path(dl_dir, "complete", "books"), "lazylibrarian", False, False),
                (Path(dl_dir, "incomplete"), "deluge / sabnzbd", False, False),
            ]
        )
    if podcast_dir.strip():
        targets.append((Path(podcast_dir), "audiobookshelf", False, False))
    if external_photo_dir.strip():
        targets.append(
            (
                Path(external_photo_dir),
                "immich-server / syncthing (external photo library)",
                True,
                False,
            )
        )
    if media_root.strip():
        root_path = Path(media_root)
        for path in (
            root_path,
            root_path / "usenet",
            root_path / "media",
            *(root_path / sub for sub in migrate.UNIFIED_MEDIA_SUBDIRS),
        ):
            targets.append(
                (
                    path,
                    "downloaders / *arr / plex (unified /data media root)",
                    True,
                    False,
                )
            )
    if backrest_repos_dir.strip():
        targets.append(
            (
                Path(backrest_repos_dir),
                "backrest (Restic repositories)",
                True,
                False,
            )
        )
    for path, service, suggest_group_write, check_tree in targets:
        truncated = False
        try:
            is_dir = path.is_dir()
            if not is_dir:
                writable = True
            elif check_tree:
                writable, truncated = migrate.check_tree_writable_by_ids(path, puid, pgid)
            else:
                writable = migrate.check_dir_writable_by_ids(path, puid, pgid)
        except OSError as exc:
            print(
                f"Warning: could not check permissions on '{path}' for '{service}' ({exc}).",
                file=sys.stderr,
            )
            continue
        quoted = shlex.quote(str(path))
        if is_dir and not writable:
            if suggest_group_write:
                fix_hint = (
                    f"  sudo chgrp -R {LOCAL_USERNAME} {quoted} && "
                    f"sudo chmod -R g+rwX {quoted} && "
                    f"sudo find {quoted} -type d -exec chmod g+s {{}} +"
                )
            else:
                fix_hint = f"  sudo chown -R {puid}:{pgid} {quoted}"
            print(
                f"Warning: '{path}' is not writable by '{LOCAL_USERNAME}' ({puid}:{pgid}), "
                f"which '{service}' runs as. Fix with:\n"
                f"{fix_hint}",
                file=sys.stderr,
            )
        elif is_dir and truncated:
            print(
                f"Note: permission check on '{path}' for '{service}' stopped after inspecting "
                "the first 1000 entries. If upgrading from an older release where it ran as root, "
                "ensure full ownership with:\n"
                f"  sudo chown -R {puid}:{pgid} {quoted}",
                file=sys.stderr,
            )


def _docker_service_cmd(action: str, container: str) -> None:
    proc = _docker_quiet([action, container])
    if proc.returncode != 0:
        print(
            f"Warning: 'docker {action} {container}' exited with status {proc.returncode}.",
            file=sys.stderr,
        )


def _prompt_deluge_credentials() -> tuple[str, str]:
    """Prompt for non-empty Deluge daemon credentials free of ':' and newlines."""
    print("You need to set a username and password for programs to access\nthe Deluge daemon.")
    while True:
        daemonun = input("What would you like to use as the access username?: ").strip()
        if not daemonun:
            print("Deluge daemon username cannot be empty.", file=sys.stderr)
            continue
        if any(ch in daemonun for ch in (":", "\n", "\r")):
            print("Deluge daemon username cannot contain ':' or newlines.", file=sys.stderr)
            continue
        break

    while True:
        daemonpass = getpass.getpass(
            "What would you like to use as the access password? (Will not be echoed): "
        )
        print()
        if not daemonpass:
            print("Deluge daemon password cannot be empty.", file=sys.stderr)
            continue
        if any(ch in daemonpass for ch in (":", "\n", "\r")):
            print("Deluge daemon password cannot contain ':' or newlines.", file=sys.stderr)
            continue
        break

    return daemonun, daemonpass


def _prompt_kometa_tokens() -> dict[str, str]:
    """Optionally collect core Kometa tokens (hidden input, Enter to skip)."""
    if not sys_lib.prompt_yes_no(
        "Would you like to enter Kometa API tokens now "
        "(otherwise configure later via Kometa Quickstart)?",
        default=False,
    ):
        return {}

    print("\nEnter any Kometa tokens you have ready (input is hidden; press Enter to skip):")
    prompts = (
        ("plex", "  Plex token: "),
        ("tmdb", "  TMDb API key: "),
        ("tautulli", "  Tautulli API key: "),
        ("radarr", "  Radarr API token: "),
        ("sonarr", "  Sonarr API token: "),
    )
    tokens: dict[str, str] = {}
    for key, label in prompts:
        val = getpass.getpass(label).strip()
        if val:
            tokens[key] = val
    print()
    return tokens


def _sync_homepage_configs(locip: str, thishost: str, puid: int, pgid: int) -> None:
    """Sync prep/*.yaml into homepage/*.yaml using 3-way merge with .new fallback."""
    needs_review: list[tuple[Path, Path]] = []
    for filename in homepage_lib.HOMEPAGE_TEMPLATE_FILES:
        template_path = Path("prep") / filename
        target_path = Path("homepage") / filename
        base_path = Path("homepage/.base") / filename
        try:
            status = homepage_lib.sync_homepage_file(
                template_path, target_path, base_path, locip, thishost
            )
        except PermissionError as exc:
            print(
                f"Warning: could not update {target_path} ({exc}). "
                f"Container-owned files under homepage/ may be owned by {puid}:{pgid}.",
                file=sys.stderr,
            )
            continue
        except (OSError, RuntimeError) as exc:
            print(
                f"Warning: could not sync {target_path} ({exc}).",
                file=sys.stderr,
            )
            continue

        if status == "merged":
            print(f"Merged upstream updates into {target_path}.")
        elif status in ("conflict", "deferred"):
            needs_review.append((target_path, target_path.with_name(f"{filename}.new")))

    if needs_review:
        print(
            "\nHomepage notice: existing config file(s) were left untouched to preserve your edits.\n"
            "Review and merge new upstream template changes with:"
        )
        for live_path, new_path in needs_review:
            print(f"  diff -u {live_path} {new_path}")
        print("Then restart Homepage: docker compose restart homepage\n")


def _print_alerting_and_backrest_guidance(
    locip: str,
    *,
    ntfy_creds: tuple[str, str],
    backrest_repos_dir: str,
) -> None:
    """Print post-launch alerting/Backrest setup steps (never echoing secrets) and test prompt."""
    ntfy_topic, _ntfy_token = ntfy_creds
    ntfy_url = f"http://{locip}:{notify_lib.DEFAULT_NTFY_PORT}"
    print("\n--- Alerting & Backups Setup ---")
    print(f"  ntfy inbox:    {ntfy_url} (topic: {ntfy_topic})")
    print("  Credentials:   ntfy/.env (NTFY_ADMIN_USER / NTFY_ADMIN_PASSWORD to sign in;")
    print("                 NTFY_TOKEN is write-only for service hooks)")
    print(f"  Remote push:   sudo tailscale serve --bg --https=2586 {ntfy_url}")
    print(
        "  iOS push:      set NTFY_UPSTREAM_BASE_URL=https://ntfy.sh in docker-compose.override.yml"
    )
    print("  Auto-wired:    WUD, Sonarr/Radarr/Prowlarr (when API keys exist), and")
    print("                 change_vpn.sh --if-unhealthy (once added to crontab -e; see README.md)")
    print(
        f"  Manual hooks:  Beszel (http://{locip}:8091) & Backrest (http://{locip}:9898) -> "
        f"ntfy://:<NTFY_TOKEN>@ntfy:8080/{ntfy_topic}?scheme=http"
    )
    print(
        f"                 Uptime Kuma (http://{locip}:3001) -> http://ntfy:8080 "
        "with Access Token from ntfy/.env"
    )
    if backrest_repos_dir.strip():
        detected = migrate.find_restic_repos(Path(backrest_repos_dir))
        if detected:
            print(
                f"  Backrest repos detected: {', '.join(detected)} "
                "(attach in Backrest UI; schedule check/prune outside laptop backup windows)"
            )
    try:
        send_test = sys_lib.prompt_yes_no("Send a test ntfy notification now?", default=False)
    except (EOFError, KeyboardInterrupt):
        send_test = False
    if send_test:
        if notify_lib.send_ntfy_alert(
            "Mediabox notifications ready",
            f"Test alert from Mediabox ({locip}) on topic '{ntfy_topic}'.",
            priority="default",
            tags="white_check_mark",
        ):
            print(f"  Sent test notification to topic '{ntfy_topic}'.")
        else:
            print(
                "  Warning: could not send test ntfy notification; check "
                "'docker compose logs ntfy' and ntfy/.env.",
                file=sys.stderr,
            )


def _print_prowlarr_migration_guidance(locip: str, jackett_dir: Path) -> None:
    """Print a secret-free Jackett -> Prowlarr side-by-side migration checklist when needed."""
    indexers = migrate.find_jackett_indexers(jackett_dir)
    if not indexers:
        return
    print("\n--- Jackett -> Prowlarr Side-by-Side Migration ---")
    print(f"  Jackett (keep open as reference): http://{locip}:9117")
    print(f"  Prowlarr (add indexers natively): http://{locip}:9696")
    print(f"  Detected Jackett indexers ({len(indexers)}): {', '.join(indexers)}")
    print(
        "  FlareSolverr proxy: Settings -> Indexers -> Indexer Proxies -> "
        "http://flaresolverr:8191 (tag: flaresolverr)"
    )
    print(
        "  Sync *arr apps:     Settings -> Apps -> "
        "http://sonarr:8989 | http://radarr:7878 | http://lidarr:8686"
    )
    print(
        "  Cleanup:            Remove old Jackett Torznab feeds in *arr once Prowlarr sync "
        "is verified."
    )


def _configure_post_launch(
    locip: str,
    daemonun: str,
    daemonpass: str,
    is_upgrade: bool,
    puid: int,
    pgid: int,
    plex_url: str = "",
    plex_is_https: bool = False,
    photo_dir: str = "",
    external_photo_dir: str = "",
    previous_external_photo_dir: str = "",
    external_exclusions: tuple[str, ...] | None = None,
    cli_version: str = immich_lib.DEFAULT_IMMICH_CLI_VERSION,
    caller_cwd: Path | None = None,
    import_source: Path | None = None,
    prompt_import_if_unset: bool = True,
    unified_media: bool = False,
    backrest_repos_dir: str = "",
) -> int:
    print("Configuring Deluge and Jackett")
    print("This may take a few minutes...\n")

    core_conf = Path("delugevpn/config/core.conf")
    if not vpn_lib.wait_for_file(core_conf, timeout=120.0):
        print(
            "Timed out waiting for delugevpn/config/core.conf. "
            "Check 'docker compose logs gluetun deluge'.",
            file=sys.stderr,
        )
        return 1

    # Stop deluge before editing core.conf/auth because deluged overwrites them on exit.
    _docker_service_cmd("stop", "deluge")
    try:
        # Remove Deluge's stale backup file so it cannot shadow patched core.conf.
        Path("delugevpn/config/core.conf~").unlink(missing_ok=True)
        try:
            deluge_res = migrate.patch_deluge_core_conf(
                core_conf, is_upgrade=is_upgrade, unified_media=unified_media
            )
            if deluge_res["cleared_listen_interface"]:
                print("Cleared stale VPN IP from delugevpn/config/core.conf listen_interface.")
        except ValueError as exc:
            print(f"Warning: could not parse delugevpn/config/core.conf ({exc}).", file=sys.stderr)
        try:
            migrate.ensure_deluge_auth_entry(Path("delugevpn/config/auth"), daemonun, daemonpass)
        except ValueError as exc:
            print(f"Warning: could not update delugevpn/config/auth ({exc}).", file=sys.stderr)
    except PermissionError as exc:
        print(
            f"Warning: could not update Deluge config ({exc}). "
            f"Container-owned files under delugevpn/config may be owned by {puid}:{pgid}.\n"
            "If upgrading from binhex/arch-delugevpn, check for a stale VPN IP in "
            "delugevpn/config/core.conf:\n"
            "  grep -E '\"(allow_remote|listen_interface)\"' delugevpn/config/core.conf\n"
            f"To patch it as '{LOCAL_USERNAME}':\n"
            "  docker stop deluge\n"
            f"  sudo -u {LOCAL_USERNAME} python3 -c 'from pathlib import Path; "
            "from lib import migrate; "
            'print(migrate.patch_deluge_core_conf(Path("delugevpn/config/core.conf"), '
            "is_upgrade=True))'\n"
            "  docker start deluge",
            file=sys.stderr,
        )
    finally:
        _docker_service_cmd("start", "deluge")

    jackett_conf = Path("jackett/Jackett/ServerConfig.json")
    if not vpn_lib.wait_for_file(jackett_conf, timeout=120.0):
        print(
            "Timed out waiting for jackett/Jackett/ServerConfig.json. "
            "Check 'docker compose logs jackett'.",
            file=sys.stderr,
        )
        return 1

    # Stop jackett before editing ServerConfig.json so it does not overwrite our change on exit.
    _docker_service_cmd("stop", "jackett")
    try:
        migrate.patch_jackett_flaresolverr_url(jackett_conf, locip)
    except PermissionError as exc:
        print(
            f"Warning: could not update Jackett FlareSolverrUrl ({exc}). "
            f"Container-owned files under jackett/Jackett may be owned by {puid}:{pgid}.",
            file=sys.stderr,
        )
    except ValueError as exc:
        print(
            f"Warning: could not parse jackett/Jackett/ServerConfig.json ({exc}).", file=sys.stderr
        )
    finally:
        _docker_service_cmd("start", "jackett")

    # Auto-populate blank KEY= in beszel/.env from Beszel Hub's generated SSH public key
    # so the local beszel-agent authenticates without mounting beszel/data (private key).
    beszel_env = Path("beszel/.env")
    if (
        BESZEL_KEY_WAIT_TIMEOUT > 0
        and beszel_env.is_file()
        and not (env_lib.read_env_var(beszel_env, "KEY") or "").strip()
    ):
        beszel_pub = Path("beszel/data/id_ed25519.pub")
        if vpn_lib.wait_for_file(beszel_pub, timeout=BESZEL_KEY_WAIT_TIMEOUT):
            try:
                if env_lib.sync_beszel_agent_key(Path("beszel")):
                    print("Auto-populated Beszel agent public key in beszel/.env.")
                    recreate_agent = subprocess.run(
                        ["docker", "compose", "up", "-d", "--force-recreate", "beszel-agent"],
                        check=False,
                    )
                    if recreate_agent.returncode != 0:
                        print(
                            "Warning: could not recreate beszel-agent to load beszel/.env; "
                            "run 'docker compose up -d --force-recreate beszel-agent'.",
                            file=sys.stderr,
                        )
            except (PermissionError, OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not sync Beszel agent public key ({exc}); "
                    "copy the hub public key into beszel/.env (KEY=...) and run "
                    "'docker compose up -d --force-recreate beszel-agent'.",
                    file=sys.stderr,
                )
        else:
            print(
                f"Warning: timed out waiting for {beszel_pub}; check 'docker compose logs beszel' "
                "and re-run ./mediabox.sh so beszel-agent receives KEY=.",
                file=sys.stderr,
            )

    # Provision ntfy admin account and write-only publisher token once /v1/health reports
    # healthy, then wire WUD's optional ntfy batch trigger in wud/.env without overwriting edits.
    ntfy_creds: tuple[str, str] | None = None
    ntfy_env = Path("ntfy/.env")
    if NTFY_READY_WAIT_TIMEOUT > 0 and ntfy_env.is_file():
        ntfy_base_url = f"http://{locip}:{notify_lib.DEFAULT_NTFY_PORT}"
        if notify_lib.wait_for_ntfy_ready(ntfy_base_url, timeout=NTFY_READY_WAIT_TIMEOUT):
            try:
                ntfy_creds = notify_lib.provision_ntfy_auth(Path("ntfy"))
                if ntfy_creds is not None:
                    ntfy_topic, ntfy_token = ntfy_creds
                    if env_lib.sync_wud_ntfy_trigger(Path("wud"), ntfy_topic, ntfy_token):
                        print(f"Configured WUD ntfy trigger for topic '{ntfy_topic}' in wud/.env.")
                        recreate_wud = subprocess.run(
                            ["docker", "compose", "up", "-d", "--force-recreate", "wud"],
                            check=False,
                        )
                        if recreate_wud.returncode != 0:
                            print(
                                "Warning: could not recreate wud to load wud/.env; "
                                "run 'docker compose up -d --force-recreate wud'.",
                                file=sys.stderr,
                            )
            except (PermissionError, OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not provision ntfy auth or WUD trigger ({exc}); "
                    "check 'docker compose logs ntfy'.",
                    file=sys.stderr,
                )
        else:
            print(
                f"Warning: timed out waiting for {ntfy_base_url}/v1/health; check "
                "'docker compose logs ntfy' and re-run ./mediabox.sh to provision NTFY_TOKEN "
                "and WUD alerts.",
                file=sys.stderr,
            )

    # Defer homepage container recreate so PLEX_URL and discovered widget keys
    # trigger at most one `docker compose up -d --force-recreate homepage`.
    homepage_env_changed = False

    if not plex_is_https:
        plex_url, plex_is_https = plex_lib.discover_plex_url(
            locip, prefs_path=plex_lib.PLEX_PREFS_RELPATH
        )

    if plex_is_https:
        if homepage_lib.set_homepage_plex_url(Path("homepage"), plex_url, locip):
            print(f"Updated homepage/.env HOMEPAGE_VAR_PLEX_URL to {plex_url}.")
            homepage_env_changed = True

        tautulli_conf = Path("tautulli/config.ini")
        if vpn_lib.wait_for_file(tautulli_conf, timeout=30.0):
            _docker_service_cmd("stop", "tautulli")
            try:
                if plex_lib.patch_tautulli_plex_ssl(tautulli_conf, plex_url):
                    print(f"Configured Tautulli to connect to Plex over TLS ({plex_url}).")
            except PermissionError as exc:
                print(
                    f"Warning: could not update Tautulli Plex SSL config ({exc}). "
                    f"Container-owned files under tautulli/ may be owned by {puid}:{pgid}.\n"
                    "Enable Use SSL in Tautulli (Settings -> Plex Media Server -> Use SSL -> "
                    "Verify Server -> Save), or patch tautulli/config.ini as "
                    f"'{LOCAL_USERNAME}':\n"
                    "  docker stop tautulli\n"
                    f"  sudo -u {LOCAL_USERNAME} python3 -c 'from pathlib import Path; "
                    "from lib import plex; "
                    f'print(plex.patch_tautulli_plex_ssl(Path("tautulli/config.ini"), "{plex_url}"))\'\n'
                    "  docker start tautulli",
                    file=sys.stderr,
                )
            except (RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not update tautulli/config.ini ({exc}).",
                    file=sys.stderr,
                )
            finally:
                _docker_service_cmd("start", "tautulli")

    # Query only services that still have an empty homepage/.env var or blank
    # Kometa token so upgrades with populated keys skip disk and Docker work.
    speedtest_token_vars = (
        ("speedtest", "speedtest-tracker", "HOMEPAGE_VAR_SPEEDTEST_API_KEY"),
        ("speedtest-vpn", "speedtest-tracker-vpn", "HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY"),
    )
    empty_hp_vars = homepage_lib.find_empty_homepage_vars(
        Path("homepage"),
        (
            *(src.homepage_var for src in discovery.SERVICE_KEY_SOURCES),
            *(homepage_var for _, _, homepage_var in speedtest_token_vars),
        ),
    )
    speedtest_updates: dict[str, str] = {}
    for service, container, homepage_var in speedtest_token_vars:
        if homepage_var not in empty_hp_vars:
            continue
        try:
            speedtest_updates[homepage_var] = speedtest_lib.create_read_results_token(
                container, puid, pgid
            )
        except RuntimeError as exc:
            print(
                f"Warning: could not create the Homepage API token for {service} ({exc}).",
                file=sys.stderr,
            )

    kometa_cfg = Path("plex-meta-manager/config.yml")
    empty_kometa_sections = migrate.find_empty_kometa_sections(kometa_cfg)
    needed_services = {
        src.service
        for src in discovery.SERVICE_KEY_SOURCES
        if src.homepage_var in empty_hp_vars
        or (src.kometa_section is not None and src.kometa_section in empty_kometa_sections)
    }
    discovered_keys: dict[str, str] = {}
    if needed_services:
        disc = discovery.discover_service_api_keys(
            REPO_ROOT,
            puid=puid,
            pgid=pgid,
            needed_services=needed_services,
            wait_timeout=API_DISCOVERY_WAIT_TIMEOUT,
            status_stream=sys.stdout,
        )
        discovered_keys = disc.keys
        for warning in disc.warnings:
            print(f"Warning: {warning}", file=sys.stderr)

        kometa_updates = {
            src.kometa_section: disc.keys[src.service]
            for src in discovery.SERVICE_KEY_SOURCES
            if src.kometa_section is not None and src.service in disc.keys
        }
        if kometa_updates:
            try:
                updated_kometa = migrate.fill_kometa_missing_tokens(kometa_cfg, kometa_updates)
                if updated_kometa:
                    print(
                        "Auto-populated Kometa tokens in plex-meta-manager/config.yml: "
                        f"{', '.join(updated_kometa)}"
                    )
                    _docker_service_cmd("restart", "kometa")
            except PermissionError as exc:
                print(
                    f"Warning: could not update {kometa_cfg} with discovered tokens ({exc}).",
                    file=sys.stderr,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not update {kometa_cfg} ({exc}).",
                    file=sys.stderr,
                )

    hp_updates = {
        src.homepage_var: discovered_keys[src.service]
        for src in discovery.SERVICE_KEY_SOURCES
        if src.service in discovered_keys
    }
    hp_updates.update(speedtest_updates)

    # Persist discovered keys and minted Speedtest tokens before interactive Immich
    # prompts so cancelling Immich setup never loses already-collected Homepage secrets.
    if hp_updates:
        try:
            updated_hp = homepage_lib.fill_homepage_env_keys(Path("homepage"), hp_updates)
            if updated_hp:
                # Print variable names only; never echo discovered secret values.
                print(f"Auto-populated homepage/.env keys: {', '.join(updated_hp)}")
                homepage_env_changed = True
        except (PermissionError, OSError, RuntimeError) as exc:
            print(
                f"Warning: could not update homepage/.env with discovered keys ({exc}).",
                file=sys.stderr,
            )

    immich_creds: dict[str, str] = {}
    immich_status: dict[str, bool] = {}
    if IMMICH_READY_WAIT_TIMEOUT > 0 and homepage_lib.find_empty_homepage_vars(
        Path("homepage"), ("HOMEPAGE_VAR_IMMICH_API_KEY",)
    ):
        immich_key = _provision_immich_homepage_key(
            locip, creds_out=immich_creds, status_out=immich_status
        )
        if immich_key:
            try:
                updated_immich = homepage_lib.fill_homepage_env_keys(
                    Path("homepage"), {"HOMEPAGE_VAR_IMMICH_API_KEY": immich_key}
                )
                if updated_immich:
                    print("Auto-populated homepage/.env keys: HOMEPAGE_VAR_IMMICH_API_KEY")
                    homepage_env_changed = True
            except (PermissionError, OSError, RuntimeError) as exc:
                print(
                    f"Warning: could not save Immich API key to homepage/.env ({exc}).",
                    file=sys.stderr,
                )

    # Idempotently wire high-signal ntfy health/import-failure alerts into Sonarr, Radarr,
    # and Prowlarr.
    if ntfy_creds is not None:
        ntfy_topic, ntfy_token = ntfy_creds
        for service, port, hp_var, api_version in (
            ("sonarr", 8989, "HOMEPAGE_VAR_SONARR_API_KEY", "v3"),
            ("radarr", 7878, "HOMEPAGE_VAR_RADARR_API_KEY", "v3"),
            ("prowlarr", 9696, "HOMEPAGE_VAR_PROWLARR_API_KEY", "v1"),
        ):
            api_key = discovered_keys.get(service, "").strip()
            if not api_key:
                hp_vals = [
                    val.strip()
                    for val in env_lib.read_env_values(Path("homepage/.env"), hp_var)
                    if val.strip()
                ]
                if hp_vals:
                    api_key = hp_vals[-1]
            if not api_key:
                continue
            try:
                if notify_lib.ensure_servarr_ntfy_notification(
                    f"http://{locip}:{port}",
                    api_key,
                    api_version=api_version,
                    topic=ntfy_topic,
                    token=ntfy_token,
                ):
                    print(f"Configured high-signal ntfy alerts in {service.capitalize()}.")
            except (RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not configure ntfy notifications in "
                    f"{service.capitalize()} ({exc}).",
                    file=sys.stderr,
                )

    # Backfill blank *arr keys into recyclarr/config/secrets.yml and run an initial sync
    # when new secrets were written (Recyclarr never forces a library-wide re-search).
    recyclarr_cfg_dir = Path("recyclarr/config")
    if (recyclarr_cfg_dir / "recyclarr.yml").is_file():
        recyclarr_keys: dict[str, str] = {}
        for service, hp_var in (
            ("radarr", "HOMEPAGE_VAR_RADARR_API_KEY"),
            ("sonarr", "HOMEPAGE_VAR_SONARR_API_KEY"),
        ):
            val = discovered_keys.get(service, "").strip()
            if not val:
                hp_vals = [
                    item.strip()
                    for item in env_lib.read_env_values(Path("homepage/.env"), hp_var)
                    if item.strip()
                ]
                if hp_vals:
                    val = hp_vals[-1]
            recyclarr_keys[service] = val
        if recyclarr_keys["radarr"] or recyclarr_keys["sonarr"]:
            try:
                updated_recyclarr = recyclarr_lib.sync_recyclarr_secrets(
                    recyclarr_cfg_dir,
                    radarr_api_key=recyclarr_keys["radarr"],
                    sonarr_api_key=recyclarr_keys["sonarr"],
                    gid=pgid,
                )
                if updated_recyclarr:
                    print(
                        "Auto-populated recyclarr/config/secrets.yml keys: "
                        f"{', '.join(updated_recyclarr)}"
                    )
                if updated_recyclarr and recyclarr_keys["radarr"] and recyclarr_keys["sonarr"]:
                    sync_ok, sync_detail = recyclarr_lib.run_recyclarr_sync()
                    if sync_ok:
                        print(
                            "\n--- Recyclarr Space-Efficient Profiles Synced ---\n"
                            "  Synced 'Space-Efficient 1080p' (HEVC/x265 preferred, "
                            "preferred_ratio: 0.0)\n"
                            "  to Radarr and Sonarr with no library-wide re-search.\n"
                            "  Pick 'Space-Efficient 1080p' for new media; existing items "
                            "assigned to it\n"
                            "  upgrade passively via RSS. Preview edits with:\n"
                            "    docker exec recyclarr recyclarr sync --preview\n"
                        )
                    else:
                        print(
                            f"Warning: initial Recyclarr sync failed ({sync_detail}); "
                            "retry with 'docker exec recyclarr recyclarr sync'.",
                            file=sys.stderr,
                        )
            except (PermissionError, RuntimeError, ValueError, OSError) as exc:
                print(
                    f"Warning: could not update recyclarr/config/secrets.yml ({exc}).",
                    file=sys.stderr,
                )

    # Run Syncthing folder provisioning after Immich readiness so fresh installs
    # have ${PHOTODIR}/library/.immich initialized before registering immich-library.
    syncthing_api_key = discovered_keys.get("syncthing", "").strip()
    if not syncthing_api_key:
        hp_st_values = [
            val.strip()
            for val in env_lib.read_env_values(
                Path("homepage/.env"), "HOMEPAGE_VAR_SYNCTHING_API_KEY"
            )
            if val.strip()
        ]
        if hp_st_values:
            syncthing_api_key = hp_st_values[-1]
    if syncthing_api_key:
        _provision_syncthing_gui_auth(
            locip,
            syncthing_api_key,
            pgid=pgid,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
        )
    elif SYNCTHING_READY_WAIT_TIMEOUT > 0:
        print(
            "Warning: Syncthing API key was not discovered; set a Web UI login manually "
            f"under Settings -> GUI at http://{locip}:8384.",
            file=sys.stderr,
        )

    if homepage_env_changed:
        recreate = subprocess.run(
            ["docker", "compose", "up", "-d", "--force-recreate", "homepage"],
            check=False,
        )
        if recreate.returncode != 0:
            print(
                "Warning: could not recreate homepage to load updated homepage/.env; "
                "run 'docker compose up -d --force-recreate homepage'.",
                file=sys.stderr,
            )

    if external_photo_dir or previous_external_photo_dir:
        _provision_immich_external_library(
            locip,
            external_photo_dir=external_photo_dir,
            previous_external_photo_dir=previous_external_photo_dir,
            exclusion_patterns=external_exclusions,
            immich_creds=immich_creds,
            immich_status=immich_status,
        )

    if photo_dir and import_source is not None:
        can_import = bool(immich_creds)
        if not can_import and IMMICH_READY_WAIT_TIMEOUT > 0:
            base_url = f"http://{locip}:2283"
            quoted_src = shlex.quote(str(import_source))
            if immich_status.get("timed_out"):
                print(
                    "Skipping photo import because Immich did not respond in time; "
                    "run once Immich is up:\n"
                    f"  ./mediabox.sh --import-immich {quoted_src}",
                    file=sys.stderr,
                )
            else:
                print("Checking Immich readiness for photo import...")
                try:
                    cfg = immich_lib.wait_for_immich_ready(
                        base_url, timeout=IMMICH_READY_WAIT_TIMEOUT
                    )
                except (KeyboardInterrupt, EOFError):
                    print("\nSkipping Immich photo import.", file=sys.stderr)
                except ValueError as exc:
                    print(
                        f"Warning: invalid Immich URL ({exc}); skipping photo import.",
                        file=sys.stderr,
                    )
                else:
                    if cfg is None:
                        print(
                            "Warning: Immich did not respond in time "
                            "(check 'docker compose logs immich-server'); run once Immich is up:\n"
                            f"  ./mediabox.sh --import-immich {quoted_src}",
                            file=sys.stderr,
                        )
                    elif not cfg.get("isInitialized"):
                        print(
                            f"Warning: Immich has no administrator account yet; create one at "
                            f"{base_url} then run:\n"
                            f"  ./mediabox.sh --import-immich {quoted_src}",
                            file=sys.stderr,
                        )
                    else:
                        can_import = True
        if can_import:
            _prompt_immich_photo_import(
                locip,
                photo_dir=photo_dir,
                external_photo_dir=external_photo_dir,
                cli_version=cli_version,
                creds=immich_creds,
                source_path=str(import_source),
                caller_cwd=caller_cwd,
                fatal_on_error=False,
            )
    elif photo_dir and immich_creds and prompt_import_if_unset:
        # Preserve interactive post-launch import prompt when _configure_post_launch is called
        # directly without an upfront import_source decision from main().
        _prompt_immich_photo_import(
            locip,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
            cli_version=cli_version,
            creds=immich_creds,
            caller_cwd=caller_cwd,
            fatal_on_error=False,
        )

    if ntfy_creds is not None:
        _print_alerting_and_backrest_guidance(
            locip, ntfy_creds=ntfy_creds, backrest_repos_dir=backrest_repos_dir
        )

    _print_prowlarr_migration_guidance(locip, Path("jackett"))

    stale_ovpn = migrate.find_stale_openvpn_files(REPO_ROOT)
    if stale_ovpn:
        print(
            "\nSecurity notice: obsolete OpenVPN files from the legacy binhex VPN images "
            "still exist on disk (including plaintext credentials if present):"
        )
        for path in stale_ovpn:
            print(f"  - {path.relative_to(REPO_ROOT)}")
        print("Remove them once you confirm Gluetun, Deluge, and SABnzbd are working.\n")

    return 0


def main(argv: list[str] | None = None) -> int:
    caller_cwd = Path.cwd()
    os.chdir(REPO_ROOT)

    if os.geteuid() == 0:
        print("Please do not run this script as root or using sudo", file=sys.stderr)
        return 1

    args = _parse_args([] if argv is None else argv)
    selected_modes = [
        flag
        for flag, enabled in (
            ("--doctor", args.doctor),
            ("--sync-homepage", args.sync_homepage),
            ("--discover-keys", args.discover_keys),
            ("--import-immich", args.import_immich is not None),
        )
        if enabled
    ]
    if len(selected_modes) > 1:
        print(
            f"Cannot combine standalone options: {', '.join(selected_modes)}.",
            file=sys.stderr,
        )
        return 1
    if args.doctor:
        return _run_doctor()
    if args.sync_homepage:
        return _run_sync_homepage()
    if args.discover_keys:
        return _run_discover_keys()
    if args.import_immich is not None:
        return _run_standalone_immich_import(args.import_immich, caller_cwd=caller_cwd)

    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        print(
            "The user does not exist; execute below commands to create and try again:\n"
            "  > sudo adduser --no-create-home --shell /bin/false --group --system mediabox\n"
            "  > sudo usermod -aG docker mediabox",
            file=sys.stderr,
        )
        return 1

    compose_check = subprocess.run(["docker", "compose", "version"], check=False)
    if compose_check.returncode != 0:
        print(
            "The Docker Compose plugin is required. Install it with your package manager and try again.",
            file=sys.stderr,
        )
        return 1

    env_path = Path(".env")
    is_upgrade = env_path.is_file()

    # Read existing values and preserve any manual/extra variables (e.g. LOG_LEVEL).
    extra_env_lines = env_lib.collect_extra_env_lines(env_path) if is_upgrade else []
    existing_compose_file = env_lib.read_env_var(env_path, "COMPOSE_FILE") or ""
    daemonun = env_lib.read_env_var(env_path, "CPDAEMONUN") or ""
    daemonpass = env_lib.read_env_var(env_path, "CPDAEMONPASS") or ""
    piauname = env_lib.read_env_var(env_path, "PIAUNAME") or ""
    piapass = env_lib.read_env_var(env_path, "PIAPASS") or ""
    pmstoken = env_lib.read_env_var(env_path, "PMSTOKEN") or ""
    vpnregion = env_lib.read_env_var(env_path, "VPN_REGION") or ""
    # Preserve any existing Speedtest-Tracker APP_KEY verbatim so its DB stays decryptable.
    app_key = env_lib.read_env_var(env_path, "APP_KEY") or ""
    dirs = {
        key: env_lib.read_env_var(env_path, key) or ""
        for key in (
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
        )
    }

    previous_photodir = dirs["PHOTODIR"]
    previous_external_photodir = dirs["IMMICH_EXTERNAL_PHOTODIR"].strip()
    previous_backrest_repos_dir = dirs["BACKREST_REPOS_DIR"].strip()
    change_dirs = not is_upgrade
    change_pia = not is_upgrade
    change_vpn = not is_upgrade

    if is_upgrade:
        print("Existing .env detected; reviewing current Mediabox configuration.\n")
        print("These are the Media Directory paths currently configured:")
        print(f"  DOWNLOAD Directory:     {dirs['DLDIR']}")
        print(f"  TV Directory:           {dirs['TVDIR']}")
        print(f"  MISC Directory:         {dirs['MISCDIR']}")
        print(f"  MOVIE Directory:        {dirs['MOVIEDIR']}")
        print(f"  MUSIC Directory:        {dirs['MUSICDIR']}")
        print(f"  BOOK Directory:         {dirs['BOOKDIR']}")
        print(f"  AUDIO BOOK Directory:   {dirs['BOOKDIR']}/Audio Books")
        print(f"  PODCAST Directory:      {dirs['PODCASTDIR']}")
        print(f"  PHOTO DATA (Immich):    {dirs['PHOTODIR']}")
        ext_display = dirs["IMMICH_EXTERNAL_PHOTODIR"] or "(not configured)"
        media_root_display = dirs["MEDIAROOT"] or "(not configured)"
        backrest_repos_display = dirs["BACKREST_REPOS_DIR"] or "(not configured)"
        print(f"  EXTERNAL PHOTOS:        {ext_display}")
        print(f"  UNIFIED MEDIA ROOT:     {media_root_display}")
        print(f"  BACKREST REPOS DIR:     {backrest_repos_display}\n")
        change_dirs = not sys_lib.prompt_yes_no(
            "Are these directories still correct?", default=True
        )

        if change_dirs:
            dirs = _prompt_media_directories(existing=dirs)
            change_dirs = False
        else:
            if not dirs["PODCASTDIR"]:
                dirs["PODCASTDIR"] = _prompt_media_dir_path(
                    "PODCASTDIR is not set. Where do you store your PODCAST media? "
                    "(full path, '?' to browse, or Enter for ./content/podcasts): ",
                    browse_start=_infer_browse_start_dir(existing_dirs=dirs),
                )
            if not dirs["PHOTODIR"]:
                dirs["PHOTODIR"] = _prompt_media_dir_path(
                    "PHOTODIR is not set. Where should Immich (photo manager) store its managed "
                    "photo data (separate from existing photo archives; full path, '?' to browse, "
                    "or Enter for ./content/photos): ",
                    browse_start=_infer_browse_start_dir(existing_dirs=dirs),
                )

        change_pia = sys_lib.prompt_yes_no(
            "Do you need to change your PIA Credentials?", default=False
        )
        if vpnregion:
            print(f"\nYour PIA VPN Region is: {vpnregion}")
            if not vpn_lib.is_valid_wireguard_region(vpnregion):
                print("PIA WireGuard requires a single safe region; please choose one.")
                change_vpn = True
            else:
                change_vpn = sys_lib.prompt_yes_no(
                    "Do you need to change your PIA VPN Region (or refresh its WireGuard key)?",
                    default=False,
                )
        else:
            change_vpn = True

    if change_pia or not piauname:
        piauname = input("What is your PIA Username?: ").strip()
        piapass = getpass.getpass("What is your PIA Password? (Will not be echoed): ")
        print()

    if not is_upgrade:
        pmstoken = _prompt_text(
            "Enter your Plex Claim Token from https://www.plex.tv/claim/ (Optional): "
        )

    if not app_key:
        app_key = env_lib.generate_app_key()

    if change_dirs:
        dirs = _prompt_media_directories(existing=dirs)

    if not daemonun or not daemonpass:
        daemonun, daemonpass = _prompt_deluge_credentials()

    kometa_tokens: dict[str, str] = {}
    if not Path("plex-meta-manager/config.yml").exists():
        kometa_tokens = _prompt_kometa_tokens()

    effective_photo_dir = (
        Path(dirs["PHOTODIR"]).expanduser()
        if dirs["PHOTODIR"].strip()
        else REPO_ROOT / "content/photos"
    )
    external_photo_dir = dirs.get("IMMICH_EXTERNAL_PHOTODIR", "").strip()
    if external_photo_dir:
        try:
            validated_ext = immich_lib.validate_external_photo_dir(
                Path(external_photo_dir).expanduser(),
                effective_photo_dir,
                repo_root=REPO_ROOT,
            )
        except ValueError as exc:
            print(f"Error: invalid IMMICH_EXTERNAL_PHOTODIR ({exc}).", file=sys.stderr)
            return 1
        external_photo_dir = str(validated_ext)
        dirs["IMMICH_EXTERNAL_PHOTODIR"] = external_photo_dir
    else:
        dirs["IMMICH_EXTERNAL_PHOTODIR"] = ""

    media_root = dirs.get("MEDIAROOT", "").strip()
    if media_root:
        try:
            validated_media_root = migrate.validate_media_root(
                Path(media_root).expanduser(),
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=Path(external_photo_dir) if external_photo_dir else None,
            )
        except ValueError as exc:
            print(f"Error: invalid MEDIAROOT ({exc}).", file=sys.stderr)
            return 1
        media_root = str(validated_media_root)
        dirs["MEDIAROOT"] = media_root
    else:
        dirs["MEDIAROOT"] = ""

    backrest_repos_dir = dirs.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos_dir:
        try:
            validated_backrest_repos = migrate.validate_backrest_repos_dir(
                Path(backrest_repos_dir).expanduser(),
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=Path(external_photo_dir) if external_photo_dir else None,
                media_root=Path(media_root) if media_root else None,
            )
        except ValueError as exc:
            print(f"Error: invalid BACKREST_REPOS_DIR ({exc}).", file=sys.stderr)
            return 1
        backrest_repos_dir = str(validated_backrest_repos)
        dirs["BACKREST_REPOS_DIR"] = backrest_repos_dir
    else:
        dirs["BACKREST_REPOS_DIR"] = ""

    import_source = _prompt_immich_import_source(
        dirs["PHOTODIR"],
        caller_cwd=caller_cwd,
        external_photo_dir=external_photo_dir,
    )

    # Validate/create WUD, Immich, Gluetun, and Homepage secret files and resolve VPN region
    # BEFORE stopping the running stack or backing up .env so cancellation leaves state intact.
    try:
        env_lib.ensure_beszel_env(Path("beszel"))
        env_lib.ensure_ntfy_env(Path("ntfy"))
        env_lib.ensure_recyclarr_env(Path("recyclarr"))
        env_lib.ensure_wud_env(Path("wud"))
        env_lib.ensure_immich_env(Path("immich"))
        vpn_lib.ensure_gluetun_env(Path("gluetun"))
        created_hp_env = homepage_lib.ensure_homepage_env(Path("homepage"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if created_hp_env:
        print("Created starter homepage/.env (mode 600) for Homepage widget API keys.")

    if change_vpn or not vpnregion:
        selected = vpn_lib.select_vpn_region()
        if selected is None:
            print("A PIA VPN region is required to continue.", file=sys.stderr)
            return 1
        vpnregion = selected

    # Detect host parameters before touching running containers or .env.
    docker_grp = sys_lib.get_group_gid("docker")
    render_grp = sys_lib.get_group_gid("render")
    video_grp = sys_lib.get_group_gid("video")
    thishost = socket.gethostname()
    try:
        locip, lannet = sys_lib.detect_primary_ipv4_and_cidr()
        time_zone = sys_lib.detect_timezone()
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    # Verify write access to repo root and backup dir BEFORE stopping containers.
    unwritable = _find_unwritable_paths(
        (
            Path("."),
            Path("historical/env_files"),
            Path("beszel"),
            Path("gluetun"),
            Path("immich"),
            Path("ntfy"),
            Path("recyclarr"),
        )
    )
    if unwritable:
        listed = ", ".join(str(p) for p in unwritable)
        chown_targets = " ".join(str(p) for p in unwritable)
        print(
            f"Error: cannot write to required directory: {listed}.\n"
            "Fix ownership before re-running (containers were not stopped):\n"
            f'  sudo chown -R "$USER":"$USER" {chown_targets}',
            file=sys.stderr,
        )
        return 1

    try:
        if (
            change_pia
            or change_vpn
            or not vpn_lib.pia_wireguard_config_matches(Path("gluetun"), vpnregion)
        ):
            vpn_lib.configure_pia_wireguard(Path("gluetun"), piauname, piapass, vpnregion)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not configure PIA WireGuard: {exc}", file=sys.stderr)
        return 1

    if is_upgrade:
        target_photodir_pre = dirs["PHOTODIR"] or str(REPO_ROOT / "content/photos")
        if not _check_unchanged_immich_photodir_mounted(previous_photodir, target_photodir_pre):
            print(
                "Aborted before stopping containers; mount PHOTODIR and re-run ./mediabox.sh.",
                file=sys.stderr,
            )
            return 1
        if not _check_unchanged_backrest_repos_mounted(
            previous_backrest_repos_dir, backrest_repos_dir
        ):
            print(
                "Aborted before stopping containers; mount BACKREST_REPOS_DIR and re-run "
                "./mediabox.sh.",
                file=sys.stderr,
            )
            return 1

    # Probe Plex's *.plex.direct TLS certificate while Plex is still running on upgrades.
    plex_url, plex_is_https = plex_lib.discover_plex_url(
        locip, prefs_path=plex_lib.PLEX_PREFS_RELPATH
    )

    # Track stopped state so an exception or Ctrl-C after `docker compose stop`
    # prints the exact command to bring the stack back up.
    stack_stopped = False
    try:
        if is_upgrade:
            print("\nStopping current Mediabox containers...\n")
            stack_stopped = True
            stop_proc = subprocess.run(["docker", "compose", "stop"], check=False)
            if stop_proc.returncode != 0:
                print(
                    "Warning: 'docker compose stop' exited with a non-zero status; "
                    "continuing with upgrade.",
                    file=sys.stderr,
                )
            backup_dir = Path("historical/env_files")
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H:%M:%S")
            backup_file = backup_dir / f"{stamp}.env"
            shutil.copy2(env_path, backup_file)
            os.chmod(backup_file, 0o600)

            # Migrate Immich storage before creating new PHOTODIR or overwriting .env so a
            # failed move leaves .env retryable and does not launch immich-server broken.
            target_photodir = dirs["PHOTODIR"] or str(REPO_ROOT / "content/photos")
            if not _handle_immich_photodir_change(
                previous_photodir, target_photodir, puid=puid, pgid=pgid
            ):
                return 1

        unchanged_backrest = False
        if is_upgrade and previous_backrest_repos_dir and backrest_repos_dir:
            with contextlib.suppress(OSError):
                unchanged_backrest = (
                    Path(previous_backrest_repos_dir).expanduser().resolve()
                    == Path(backrest_repos_dir).expanduser().resolve()
                )
        dirs = _resolve_media_directories(dirs, skip_backrest_mkdir=unchanged_backrest)
        for rel_dir in SERVICE_DIRS:
            _safe_mkdir(Path(rel_dir))

        print("Creating the .env file with the values we have gathered\n")
        compose_file = _resolve_compose_file(
            render_grp,
            video_grp,
            existing_compose_file=existing_compose_file,
            external_photo_dir=external_photo_dir,
            media_root=media_root,
            backrest_repos_dir=backrest_repos_dir,
        )
        managed_values: list[tuple[str, str]] = []
        if compose_file is not None:
            managed_values.append(("COMPOSE_FILE", compose_file))
        managed_values.extend(
            [
                ("HOSTNAME", thishost),
                ("IP_ADDRESS", locip),
                ("PUID", str(puid)),
                ("PGID", str(pgid)),
                ("DOCKERGRP", "" if docker_grp is None else str(docker_grp)),
                ("RENDERGRP", "" if render_grp is None else str(render_grp)),
                ("VIDEOGRP", "" if video_grp is None else str(video_grp)),
                ("DLDIR", dirs["DLDIR"]),
                ("TVDIR", dirs["TVDIR"]),
                ("MISCDIR", dirs["MISCDIR"]),
                ("MOVIEDIR", dirs["MOVIEDIR"]),
                ("MUSICDIR", dirs["MUSICDIR"]),
                ("BOOKDIR", dirs["BOOKDIR"]),
                ("PODCASTDIR", dirs["PODCASTDIR"]),
                ("PHOTODIR", dirs["PHOTODIR"]),
                ("IMMICH_EXTERNAL_PHOTODIR", external_photo_dir),
                ("MEDIAROOT", media_root),
                ("BACKREST_REPOS_DIR", backrest_repos_dir),
                ("PIAUNAME", piauname),
                ("PIAPASS", piapass),
                ("CIDR_ADDRESS", lannet),
                ("TZ", time_zone),
                ("PMSTOKEN", pmstoken),
                ("VPN_REGION", vpnregion),
                ("CPDAEMONUN", daemonun),
                ("CPDAEMONPASS", daemonpass),
                ("APP_KEY", app_key),
            ]
        )
        _write_mediabox_env(env_path, managed_values, extra_env_lines)
        print(".env file creation complete\n")

        _archive_legacy_backups()
        _prepare_immich_permissions(puid, pgid, dirs["PHOTODIR"], media_root=media_root)
        _warn_container_permissions(
            puid,
            pgid,
            dirs["BOOKDIR"],
            dirs["PHOTODIR"],
            external_photo_dir=external_photo_dir,
            podcast_dir=dirs["PODCASTDIR"],
            dl_dir=dirs["DLDIR"],
            media_root=media_root,
            backrest_repos_dir=backrest_repos_dir,
        )
        legacy_completed = Path(dirs["DLDIR"], "completed")
        if legacy_completed.is_dir() and not legacy_completed.is_symlink():
            print(
                f"Note: legacy '{legacy_completed}' exists alongside '{Path(dirs['DLDIR'], 'complete')}'. "
                "Mediabox leaves existing 'completed/' untouched; move any leftover files into "
                "'complete/' and remove 'completed/' once no download clients reference it."
            )
        if homepage_lib.set_homepage_plex_url(Path("homepage"), plex_url, locip):
            print(f"Set homepage/.env HOMEPAGE_VAR_PLEX_URL to {plex_url}.")
        _sync_homepage_configs(locip, thishost, puid, pgid)
        try:
            if migrate.ensure_kometa_config(
                Path("plex-meta-manager"),
                locip=locip,
                tokens=kometa_tokens,
                gid=pgid,
                plex_url=plex_url,
            ):
                print(
                    "Created plex-meta-manager/config.yml from config.yml.template; "
                    "configure remaining tokens or OAuth via Kometa Quickstart."
                )
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"Warning: could not initialise Kometa config ({exc}).", file=sys.stderr)

        try:
            created_recyclarr = recyclarr_lib.ensure_recyclarr_configs(
                Path("recyclarr/config"), gid=pgid
            )
            if created_recyclarr:
                print(
                    "Created starter Recyclarr config(s) in recyclarr/config/: "
                    f"{', '.join(created_recyclarr)}"
                )
        except (RuntimeError, OSError) as exc:
            print(f"Warning: could not initialise Recyclarr config ({exc}).", file=sys.stderr)

        # Gracefully stop and remove retired containers (no SIGKILL) and archive muximux/.
        retired, retire_errors = migrate.retire_legacy_containers()
        if retired:
            print(f"Stopped and removed legacy containers: {', '.join(retired)}")
        for err in retire_errors:
            print(f"Warning: {err}", file=sys.stderr)
        archived_muximux = migrate.archive_legacy_dir(Path("muximux"), Path("historical/muximux"))
        if archived_muximux is not None:
            print(f"Archived legacy muximux directory to {archived_muximux}")

        print("The containers will now be pulled and launched")
        print("This may take a while depending on your download speed")
        input("Press Enter to continue... ")
        print()

        up_proc = subprocess.run(["docker", "compose", "up", "-d", "--remove-orphans"], check=False)
        if up_proc.returncode != 0:
            print(
                "Failed to start Mediabox containers. Check 'docker compose logs gluetun' for VPN errors.",
                file=sys.stderr,
            )
            return 1
        stack_stopped = False
    finally:
        if stack_stopped:
            print(
                "\nNotice: Mediabox containers are currently stopped. "
                "Run 'docker compose up -d --remove-orphans' to start them.",
                file=sys.stderr,
            )
    print()

    cli_version = (
        env_lib.read_env_var(env_path, "IMMICH_CLI_VERSION")
        or immich_lib.DEFAULT_IMMICH_CLI_VERSION
    ).strip()
    external_exclusions_raw = env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_EXCLUSIONS")
    try:
        external_exclusions = immich_lib.parse_external_exclusion_patterns(external_exclusions_raw)
    except ValueError as exc:
        print(f"Warning: {exc}; using default Immich external exclusions.", file=sys.stderr)
        external_exclusions = immich_lib.DEFAULT_EXTERNAL_EXCLUSION_PATTERNS
    rc = _configure_post_launch(
        locip,
        daemonun,
        daemonpass,
        is_upgrade,
        puid,
        pgid,
        plex_url=plex_url,
        plex_is_https=plex_is_https,
        photo_dir=dirs["PHOTODIR"],
        external_photo_dir=external_photo_dir,
        previous_external_photo_dir=previous_external_photodir,
        external_exclusions=external_exclusions,
        cli_version=cli_version,
        caller_cwd=caller_cwd,
        import_source=import_source,
        prompt_import_if_unset=False,
        unified_media=bool(media_root),
        backrest_repos_dir=backrest_repos_dir,
    )
    if rc != 0:
        return rc

    print("Setup Complete - Open a browser and go to:\n")
    print(f"http://{locip}\nOR http://{thishost} If you have appropriate DNS configured.\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.", file=sys.stderr)
        raise SystemExit(1) from None
