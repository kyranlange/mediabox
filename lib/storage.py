"""Host directory layout, Compose overlay resolution, env writing, and permission helpers."""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import stat
import sys
from pathlib import Path

from lib import env as env_lib
from lib import migrate
from lib import system as sys_lib

LOCAL_USERNAME = "mediabox"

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

# Directories holding private keys, auth DBs, cached alert/repo data, or local sockets
# that should have world permission bits stripped (2770) when running non-root.
PRIVATE_SERVICE_DIRS: tuple[str, ...] = (
    "syncthing/config",
    "backrest/cache",
    "backrest/config",
    "backrest/data",
    "beszel/data",
    "beszel/socket",
    "cleanuparr",
    "ntfy/cache",
    "ntfy/data",
    "recyclarr/config",
    "seerr/config",
    "uptime-kuma",
)


def safe_mkdir(path: Path) -> None:
    """Create a directory tree, warning instead of raising on OS errors."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"Warning: could not create directory '{path}' ({exc}); "
            "ensure it exists and is writable by the 'mediabox' account.",
            file=sys.stderr,
        )


def find_unwritable_paths(paths: tuple[Path, ...]) -> list[Path]:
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


def normalize_optional_path(raw: str) -> str:
    """Normalize an optional host directory path for transition comparisons."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    try:
        return str(Path(cleaned).expanduser().resolve())
    except OSError:
        return cleaned


def resolve_media_directories(
    dirs: dict[str, str], *, repo_root: Path, skip_backrest_mkdir: bool = False
) -> dict[str, str]:
    """Fill unset media paths under repo_root/content and pre-create bind-mounted subfolders."""
    resolved = dict(dirs)
    if not resolved["DLDIR"]:
        resolved["DLDIR"] = str(repo_root / "content")
    # Match docker-compose.yml's ${DLDIR}/complete and ${DLDIR}/complete/books mounts so
    # Docker does not auto-create them as root:root; existing DLDIR/completed is left intact.
    safe_mkdir(Path(resolved["DLDIR"], "complete"))
    safe_mkdir(Path(resolved["DLDIR"], "complete", "books"))
    safe_mkdir(Path(resolved["DLDIR"], "incomplete"))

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
            target = repo_root / rel_path
            safe_mkdir(target)
            resolved[key] = str(target)

    # Match docker-compose.yml's `${BOOKDIR}/Audio Books:/audiobooks`,
    # `${PHOTODIR}:/data`, `${PHOTODIR}/backups:/userdata/immich-backups:ro`, and
    # `${PHOTODIR}/library:/data/immich-library:ro` mounts so Docker does not
    # auto-create them as root:root.
    safe_mkdir(Path(resolved["BOOKDIR"], "Audio Books"))
    safe_mkdir(Path(resolved["PHOTODIR"], "backups"))
    safe_mkdir(Path(resolved["PHOTODIR"], "library"))

    media_root = resolved.get("MEDIAROOT", "").strip()
    if media_root:
        root_path = Path(media_root)
        for sub in migrate.UNIFIED_MEDIA_SUBDIRS:
            safe_mkdir(root_path / sub)

    backrest_repos_dir = resolved.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos_dir and not skip_backrest_mkdir:
        safe_mkdir(Path(backrest_repos_dir))
    return resolved


def has_vaapi_render_node(dri_path: Path) -> bool:
    """Return True when dri_path contains at least one DRM render node (/dev/dri/renderD*)."""
    try:
        return dri_path.is_dir() and any(
            entry.name.startswith("renderD") for entry in dri_path.iterdir()
        )
    except OSError:
        return False


def resolve_compose_file(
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
        render_grp is not None and video_grp is not None and has_vaapi_render_node(dri_path)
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


def write_mediabox_env(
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


def archive_legacy_backups() -> None:
    """Move timestamped .env backups from legacy repo-root/historical locations into env_files/."""
    dest = Path("historical/env_files")
    dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("20*.env", "historical/20*.env"):
        for candidate in Path(".").glob(pattern):
            if candidate.is_file():
                archived = dest / candidate.name
                shutil.move(str(candidate), str(archived))
                os.chmod(archived, 0o600)


def prepare_container_permissions(
    puid: int, pgid: int, photo_dir: str, *, media_root: str = ""
) -> None:
    """Apply group-writable mediabox permissions on user-mapped non-root container mounts."""
    photo_backups = Path(photo_dir, "backups")
    with contextlib.suppress(OSError):
        photo_backups.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = [
        Path("audiobookshelf"),
        Path("audiobookshelf/metadata"),
        Path("backrest/cache"),
        Path("backrest/config"),
        Path("backrest/data"),
        Path("beszel/agent"),
        Path("beszel/data"),
        Path("beszel/socket"),
        Path("cleanuparr"),
        Path("dozzle"),
        Path(photo_dir),
        photo_backups,
        Path(photo_dir, "library"),
        Path("immich/cache"),
        Path("immich/model-cache"),
        Path("ntfy/cache"),
        Path("ntfy/data"),
        Path("recyclarr/config"),
        Path("seerr/config"),
        Path("syncthing"),
        Path("syncthing/config"),
        Path("uptime-kuma"),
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
    for rel_dir in PRIVATE_SERVICE_DIRS:
        private_dir = Path(rel_dir)
        with contextlib.suppress(OSError):
            if private_dir.is_dir() and not private_dir.is_symlink():
                mode = stat.S_IMODE(private_dir.stat().st_mode)
                if mode & 0o007:
                    os.chmod(private_dir, mode & ~0o007)


def warn_container_permissions(
    puid: int,
    pgid: int,
    book_dir: str,
    photo_dir: str,
    *,
    local_username: str = LOCAL_USERNAME,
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
                    f"  sudo chgrp -R {local_username} {quoted} && "
                    f"sudo chmod -R g+rwX {quoted} && "
                    f"sudo find {quoted} -type d -exec chmod g+s {{}} +"
                )
            else:
                fix_hint = f"  sudo chown -R {puid}:{pgid} {quoted}"
            print(
                f"Warning: '{path}' is not writable by '{local_username}' ({puid}:{pgid}), "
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


def is_immich_db_initialized(postgres_dir: Path) -> bool:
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


def check_unchanged_immich_photodir_mounted(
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
    if not is_immich_db_initialized(postgres_dir):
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


def check_unchanged_backrest_repos_mounted(old_repos_dir: str, new_repos_dir: str) -> bool:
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


def handle_immich_photodir_change(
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
    if not is_immich_db_initialized(postgres_dir):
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
