"""Safe container retirement, Deluge/Jackett JSON patching, and permission checks."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

LEGACY_CONTAINERS: tuple[str, ...] = (
    "muximux",
    "delugevpn",
    "sabnzbdvpn",
    "homer",
    "ouroboros",
    "plex-meta-manager",
    "netdata",
    "ombi",
)
IMMICH_SYSTEM_FOLDERS: tuple[str, ...] = (
    "backups",
    "encoded-video",
    "library",
    "profile",
    "thumbs",
    "upload",
)
UNIFIED_MEDIA_SUBDIRS: tuple[str, ...] = (
    "torrents",
    "usenet/complete",
    "usenet/incomplete",
    "media/movies",
    "media/tv",
    "media/music",
    "media/books",
)

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _default_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)


def retire_legacy_containers(
    names: tuple[str, ...] = LEGACY_CONTAINERS,
    runner: CommandRunner | None = None,
) -> tuple[list[str], list[str]]:
    """Gracefully stop then remove any present legacy containers (no SIGKILL).

    Returns (retired_names, error_messages) so one failure does not abort
    cleanup of remaining legacy containers.
    """
    run = _default_runner if runner is None else runner
    ps_proc = run(["docker", "ps", "-a", "--format", "{{.Names}}"])
    if ps_proc.returncode != 0:
        detail = ps_proc.stderr.strip() or f"exit status {ps_proc.returncode}"
        return [], [f"Unable to list Docker containers: {detail}"]

    existing = {line.strip() for line in ps_proc.stdout.splitlines() if line.strip()}
    retired: list[str] = []
    errors: list[str] = []

    for name in names:
        if name not in existing:
            continue
        stop_proc = run(["docker", "stop", name])
        if stop_proc.returncode != 0:
            detail = stop_proc.stderr.strip() or f"exit status {stop_proc.returncode}"
            errors.append(f"Failed to stop legacy container '{name}': {detail}")
            continue
        rm_proc = run(["docker", "rm", name])
        if rm_proc.returncode != 0:
            detail = rm_proc.stderr.strip() or f"exit status {rm_proc.returncode}"
            errors.append(f"Failed to remove legacy container '{name}': {detail}")
            continue
        retired.append(name)

    return retired, errors


def archive_legacy_dir(src: Path, dest: Path, stamp: str | None = None) -> Path | None:
    """Move a retired service directory into historical/ without nesting."""
    if not src.is_dir():
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        suffix = stamp or datetime.now().strftime("%Y-%m-%d_%H:%M:%S")
        target = dest.with_name(f"{dest.name}_{suffix}")
    else:
        target = dest
    shutil.move(str(src), str(target))
    return target


def _parse_concatenated_json(text: str) -> list[dict[str, Any]]:
    """Parse one or more back-to-back JSON objects (Deluge 2.x header + body)."""
    decoder = json.JSONDecoder()
    objs: list[dict[str, Any]] = []
    idx = 0
    length = len(text)
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        obj, idx = decoder.raw_decode(text, idx)
        if not isinstance(obj, dict):
            raise ValueError("Expected JSON object in Deluge core.conf.")
        objs.append(obj)
    if not objs:
        raise ValueError("Deluge core.conf is empty.")
    return objs


def _is_ip_literal(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip())
    except ValueError:
        return False
    return True


def patch_deluge_core_conf(
    path: Path, is_upgrade: bool, *, unified_media: bool = False
) -> dict[str, bool]:
    """Update Deluge core.conf safely for Gluetun and remote daemon access.

    Handles Deluge 2.x's two concatenated JSON objects, clears any stale IP
    pinned in listen_interface by binhex/arch-delugevpn (preserving 'tun0' or
    ''), and preserves existing move_completed settings on upgrades. On fresh
    installs, aligns uncustomised move_completed_path defaults with /data/torrents
    (when unified_media is enabled) or /data/complete.
    """
    # Deluge 2.x stores a metadata header object followed by the settings object.
    objs = _parse_concatenated_json(path.read_text(encoding="utf-8"))
    config = objs[-1]
    config["allow_remote"] = True

    if not is_upgrade:
        config["move_completed"] = True
        target_completed = "/data/torrents" if unified_media else "/data/complete"
        # Align fresh Deluge installs with Mediabox's /data mount while preserving
        # custom paths and existing upgrade configs.
        if config.get("move_completed_path") in (
            None,
            "",
            "/data/completed",
            "/home/nobody/Downloads",
            "/home/nobody/Completed",
        ):
            config["move_completed_path"] = target_completed

    # Legacy binhex/arch-delugevpn pinned the ephemeral VPN tunnel IP here, which
    # prevents Deluge from binding inside Gluetun's shared network namespace.
    cleared_listen_interface = False
    listen_iface = config.get("listen_interface")
    if isinstance(listen_iface, str) and listen_iface.strip() and _is_ip_literal(listen_iface):
        config["listen_interface"] = ""
        cleared_listen_interface = True

    rendered = "".join(json.dumps(obj, indent=4, sort_keys=True) for obj in objs) + "\n"
    path.write_text(rendered, encoding="utf-8")
    return {"cleared_listen_interface": cleared_listen_interface}


def ensure_deluge_auth_entry(auth_path: Path, username: str, password: str) -> bool:
    """Add username:password:10 to Deluge's auth file only if username is absent.

    Rejects empty values, colons, and newlines because Deluge's auth parser only
    accepts 2 or 3 colon-separated fields per line.
    """
    if not username or not username.strip():
        raise ValueError("Deluge daemon username cannot be empty.")
    if not password:
        raise ValueError("Deluge daemon password cannot be empty.")
    if any(ch in username for ch in (":", "\n", "\r")):
        raise ValueError(
            "Deluge daemon username cannot contain ':', newlines, or carriage returns."
        )
    if any(ch in password for ch in (":", "\n", "\r")):
        raise ValueError(
            "Deluge daemon password cannot contain ':', newlines, or carriage returns."
        )

    existing = auth_path.read_text(encoding="utf-8") if auth_path.is_file() else ""
    for line in existing.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.split(":", 1)[0] == username:
            return False

    # Auth level 10 grants administrator RPC access for external clients (*arr, etc.).
    prefix = "\n" if existing and not existing.endswith("\n") else ""
    with auth_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{prefix}{username}:{password}:10\n")
    return True


def find_stale_openvpn_files(repo_root: Path) -> list[Path]:
    """Find obsolete OpenVPN credential and profile files left from binhex VPN images."""
    found: list[Path] = []
    for rel_dir in ("delugevpn/config/openvpn", "sabnzbdvpn/config/openvpn"):
        ovpn_dir = repo_root / rel_dir
        if not ovpn_dir.is_dir():
            continue
        for entry in sorted(ovpn_dir.iterdir()):
            if entry.is_file() and (entry.name == "credentials.conf" or entry.suffix == ".ovpn"):
                found.append(entry)
    return found


def patch_jackett_flaresolverr_url(config_path: Path, locip: str) -> bool:
    """Set Jackett's FlareSolverrUrl via JSON parsing (handles null and old URLs)."""
    data = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {config_path}")

    target_url = f"http://{locip}:8191"
    if data.get("FlareSolverrUrl") == target_url:
        return False

    data["FlareSolverrUrl"] = target_url
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def _has_mode_bits_for_ids(st: os.stat_result, uid: int, gid: int, required: int) -> bool:
    """Return True when uid/gid holds the required POSIX permission bits (e.g. 0o6 or 0o7).

    Evaluates POSIX first-match semantics (owner -> group -> other) rather than
    falling through from a matching UID or GID to weaker permission classes.
    """
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid == uid:
        return ((mode >> 6) & required) == required
    if st.st_gid == gid:
        return ((mode >> 3) & required) == required
    return (mode & required) == required


def validate_media_root(
    candidate: Path,
    *,
    repo_root: Path,
    photo_dir: Path | None = None,
    external_photo_dir: Path | None = None,
) -> Path:
    """Validate an optional unified MEDIAROOT path before mounting it at /data.

    Rejects relative paths, '/', symlinks, existing non-directories, colons or
    newlines (including after resolving ancestor symlinks), and paths overlapping
    repo_root (secret .env files), photo_dir (Immich managed storage), or
    external_photo_dir (Immich/Syncthing external photo library).
    """
    raw = str(candidate)
    if any(ch in raw for ch in (":", "\n", "\r")):
        raise ValueError("MEDIAROOT cannot contain ':', newlines, or carriage returns.")

    expanded = candidate.expanduser()
    if not expanded.is_absolute():
        raise ValueError("MEDIAROOT must be an absolute path (starting with '/' or '~/').")
    if expanded.is_symlink():
        raise ValueError(
            f"MEDIAROOT '{expanded}' cannot be a symlink; use the real directory path."
        )
    if expanded.exists() and not expanded.is_dir():
        raise ValueError(f"MEDIAROOT '{expanded}' exists and is not a directory.")

    resolved = expanded.resolve()
    if any(ch in str(resolved) for ch in (":", "\n", "\r")):
        raise ValueError(
            "MEDIAROOT resolved path cannot contain ':', newlines, or carriage returns."
        )
    if resolved == Path("/"):
        raise ValueError("MEDIAROOT cannot be the host root directory '/'.")

    def _overlaps(first: Path, second: Path) -> bool:
        return first == second or first in second.parents or second in first.parents

    repo_resolved = repo_root.expanduser().resolve()
    if _overlaps(resolved, repo_resolved):
        raise ValueError(
            f"MEDIAROOT '{resolved}' overlaps the Mediabox repository '{repo_resolved}'."
        )

    if photo_dir is not None:
        photo_resolved = photo_dir.expanduser().resolve()
        if _overlaps(resolved, photo_resolved):
            raise ValueError(f"MEDIAROOT '{resolved}' overlaps Immich PHOTODIR '{photo_resolved}'.")

    if external_photo_dir is not None:
        ext_resolved = external_photo_dir.expanduser().resolve()
        if _overlaps(resolved, ext_resolved):
            raise ValueError(
                f"MEDIAROOT '{resolved}' overlaps IMMICH_EXTERNAL_PHOTODIR '{ext_resolved}'."
            )

    return resolved


def validate_backrest_repos_dir(
    candidate: Path,
    *,
    repo_root: Path,
    photo_dir: Path | None = None,
    external_photo_dir: Path | None = None,
    media_root: Path | None = None,
) -> Path:
    """Validate an optional BACKREST_REPOS_DIR path before mounting it at /repos.

    Rejects relative paths, '/', symlinks, existing non-directories, colons or
    newlines (including after resolving ancestor symlinks), and paths overlapping
    repo_root (secret .env files), photo_dir (Immich managed storage),
    external_photo_dir (Immich/Syncthing external photo library), or media_root
    (unified /data media root).
    """
    raw = str(candidate)
    if any(ch in raw for ch in (":", "\n", "\r")):
        raise ValueError("BACKREST_REPOS_DIR cannot contain ':', newlines, or carriage returns.")

    expanded = candidate.expanduser()
    if not expanded.is_absolute():
        raise ValueError("BACKREST_REPOS_DIR must be an absolute path (starting with '/' or '~/').")
    if expanded.is_symlink():
        raise ValueError(
            f"BACKREST_REPOS_DIR '{expanded}' cannot be a symlink; use the real directory path."
        )
    if expanded.exists() and not expanded.is_dir():
        raise ValueError(f"BACKREST_REPOS_DIR '{expanded}' exists and is not a directory.")

    resolved = expanded.resolve()
    if any(ch in str(resolved) for ch in (":", "\n", "\r")):
        raise ValueError(
            "BACKREST_REPOS_DIR resolved path cannot contain ':', newlines, or carriage returns."
        )
    if resolved == Path("/"):
        raise ValueError("BACKREST_REPOS_DIR cannot be the host root directory '/'.")

    def _overlaps(first: Path, second: Path) -> bool:
        return first == second or first in second.parents or second in first.parents

    repo_resolved = repo_root.expanduser().resolve()
    if _overlaps(resolved, repo_resolved):
        raise ValueError(
            f"BACKREST_REPOS_DIR '{resolved}' overlaps the Mediabox repository '{repo_resolved}'."
        )

    if photo_dir is not None:
        photo_resolved = photo_dir.expanduser().resolve()
        if _overlaps(resolved, photo_resolved):
            raise ValueError(
                f"BACKREST_REPOS_DIR '{resolved}' overlaps Immich PHOTODIR '{photo_resolved}'."
            )

    if external_photo_dir is not None:
        ext_resolved = external_photo_dir.expanduser().resolve()
        if _overlaps(resolved, ext_resolved):
            raise ValueError(
                f"BACKREST_REPOS_DIR '{resolved}' overlaps IMMICH_EXTERNAL_PHOTODIR '{ext_resolved}'."
            )

    if media_root is not None:
        media_resolved = media_root.expanduser().resolve()
        if _overlaps(resolved, media_resolved):
            raise ValueError(
                f"BACKREST_REPOS_DIR '{resolved}' overlaps MEDIAROOT '{media_resolved}'."
            )

    return resolved


def _is_restic_repo(path: Path) -> bool:
    """Return True if path holds non-symlink Restic markers (config, data/, keys/)."""
    root_st = _lstat_or_none(path)
    if root_st is None or not stat.S_ISDIR(root_st.st_mode):
        return False
    cfg_st = _lstat_or_none(path / "config")
    data_st = _lstat_or_none(path / "data")
    keys_st = _lstat_or_none(path / "keys")
    return (
        cfg_st is not None
        and stat.S_ISREG(cfg_st.st_mode)
        and data_st is not None
        and stat.S_ISDIR(data_st.st_mode)
        and keys_st is not None
        and stat.S_ISDIR(keys_st.st_mode)
    )


def find_restic_repos(repos_dir: Path) -> list[str]:
    """Return container /repos paths for existing Restic repos at root or one level deep.

    Inspects repos_dir read-only without following symlinks so operators can
    attach existing repositories in Backrest's UI without mediabox.py editing
    backrest/config/config.json.
    """
    root_st = _lstat_or_none(repos_dir)
    if root_st is None or not stat.S_ISDIR(root_st.st_mode):
        return []
    if _is_restic_repo(repos_dir):
        return ["/repos"]

    found: list[str] = []
    with contextlib.suppress(OSError):
        for entry in os.scandir(repos_dir):
            child = Path(entry.path)
            if _is_restic_repo(child):
                found.append(f"/repos/{entry.name}")
    return sorted(found)


def find_jackett_indexers(jackett_dir: Path) -> list[str]:
    """Return sorted stems of regular Jackett indexer JSON configs without reading contents.

    Inspects jackett_dir/Jackett/Indexers read-only without following symlinks so
    mediabox.py can print a secret-free Jackett -> Prowlarr migration checklist.
    """
    for segment in (jackett_dir, jackett_dir / "Jackett", jackett_dir / "Jackett" / "Indexers"):
        st = _lstat_or_none(segment)
        if st is None or not stat.S_ISDIR(st.st_mode):
            return []

    indexers_dir = jackett_dir / "Jackett" / "Indexers"
    names: list[str] = []
    with contextlib.suppress(OSError):
        for entry in os.scandir(indexers_dir):
            if entry.name.startswith(".") or not entry.name.endswith(".json"):
                continue
            entry_st = _lstat_or_none(Path(entry.path))
            if entry_st is not None and stat.S_ISREG(entry_st.st_mode):
                names.append(entry.name[:-5])
    return sorted(names)


def check_dir_writable_by_ids(path: Path, uid: int, gid: int) -> bool:
    """Return True if uid/gid has POSIX rwx access to directory path."""
    return _has_mode_bits_for_ids(path.stat(), uid, gid, 0o7)


def check_tree_writable_by_ids(
    path: Path,
    uid: int,
    gid: int,
    *,
    max_entries: int = 1000,
) -> tuple[bool, bool]:
    """Return (writable, truncated) for path and its nested dirs/files under uid:gid.

    Catches legacy root-owned files (such as AudioBookShelf's absdatabase.sqlite)
    inside an otherwise writable host directory. Never follows symlinks, lets
    PermissionError from os.scandir propagate so unreadable mediabox-owned 0700
    subdirectories are reported as uninspectable rather than unwritable, and
    signals truncation when traversal hits max_entries.
    """
    if not check_dir_writable_by_ids(path, uid, gid):
        return False, False

    stack: list[Path] = [path]
    inspected = 0
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                if inspected >= max_entries:
                    return True, True
                inspected += 1
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    return False, False
                if stat.S_ISLNK(st.st_mode):
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if not _has_mode_bits_for_ids(st, uid, gid, 0o7):
                        return False, False
                    stack.append(Path(entry.path))
                elif stat.S_ISREG(st.st_mode) and not _has_mode_bits_for_ids(st, uid, gid, 0o6):
                    return False, False
    return True, False


def ensure_dir_group_writable(path: Path, uid: int, gid: int) -> bool:
    """Ensure a directory is writable by uid:gid via group ownership and setgid+g+rwx.

    Avoids requiring sudo chown when the operator belongs to the container group
    (mediabox). Never follows symlinks and never loosens permissions if chgrp fails.
    """
    try:
        if path.is_symlink() or not path.is_dir():
            return False
        if check_dir_writable_by_ids(path, uid, gid):
            return True
        os.chown(path, -1, gid)
        current_mode = stat.S_IMODE(path.stat().st_mode)
        # Setgid + group rwx for shared mediabox container mounts without widening world bits.
        os.chmod(path, current_mode | 0o2070)  # noqa: S103
        return check_dir_writable_by_ids(path, uid, gid)
    except OSError:
        return False


_KOMETA_TOKEN_FIELDS: dict[str, str] = {
    "plex": "token",
    "tmdb": "apikey",
    "tautulli": "apikey",
    "radarr": "token",
    "sonarr": "token",
}

# Line-level scanning keeps Kometa helpers stdlib-only and preserves comments
# and formatting written by Kometa Quickstart.
_YAML_BLANK_SCALARS: frozenset[str] = frozenset({"", '""', "''", "null", "Null", "NULL", "~"})


def _is_blank_yaml_value(raw: str) -> bool:
    stripped = raw.strip()
    return stripped in _YAML_BLANK_SCALARS or stripped.startswith("#")


def find_empty_kometa_sections(config_path: Path) -> set[str]:
    """Return Kometa sections whose token/apikey field is currently blank."""
    if config_path.is_symlink() or not config_path.is_file():
        return set()
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return set()

    empty: set[str] = set()
    current_section: str | None = None
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0 and ":" in stripped:
            current_section = stripped.split(":", 1)[0].strip()
            continue
        if current_section in _KOMETA_TOKEN_FIELDS:
            field = _KOMETA_TOKEN_FIELDS[current_section]
            if stripped.startswith(f"{field}:") and _is_blank_yaml_value(
                stripped[len(field) + 1 :]
            ):
                empty.add(current_section)
    return empty


def fill_kometa_missing_tokens(config_path: Path, tokens: dict[str, str]) -> list[str]:
    """Backfill only blank token/apikey fields in an existing Kometa config.yml.

    Refuses symlinks, non-regular files, and world-readable files (mode & 0o004)
    so auto-discovered secrets are never written into a world-readable config.
    Writes atomically via a temp file in the same directory, preserving exact
    group ownership and mode (aborting without loosening permissions if chown
    raises PermissionError). Returns the list of section names that were updated.
    """
    # lstat avoids following symlinks and captures the original gid/mode before reading.
    try:
        st = config_path.lstat()
    except FileNotFoundError:
        return []

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"{config_path} exists and is not a regular file.")
    if not tokens:
        return []

    file_mode = stat.S_IMODE(st.st_mode)
    original = config_path.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    current_section: str | None = None
    updated_sections: list[str] = []
    out: list[str] = []

    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue

        indent = len(line) - len(stripped)
        if indent == 0 and ":" in stripped:
            current_section = stripped.split(":", 1)[0].strip()
            out.append(line)
            continue

        if current_section in _KOMETA_TOKEN_FIELDS:
            field = _KOMETA_TOKEN_FIELDS[current_section]
            token_val = tokens.get(current_section, "").strip()
            if (
                token_val
                and stripped.startswith(f"{field}:")
                and _is_blank_yaml_value(stripped[len(field) + 1 :])
            ):
                if "\n" in token_val or "\r" in token_val:
                    raise ValueError(
                        f"Kometa token for '{current_section}' cannot contain newlines."
                    )
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"{' ' * indent}{field}: {json.dumps(token_val)}{newline}")
                if current_section not in updated_sections:
                    updated_sections.append(current_section)
                continue

        out.append(line)

    if not updated_sections:
        return []

    # Refuse world-readable files so auto-harvested secrets (including Plex's
    # account-wide PlexOnlineToken) are never exposed to other local users.
    if file_mode & 0o004:
        raise PermissionError(
            f"Refusing to write auto-discovered tokens into world-readable {config_path} "
            f"(mode {file_mode:04o}); tighten permissions with: "
            f"sudo chgrp mediabox '{config_path}' && sudo chmod 640 '{config_path}'"
        )

    # Atomic replace avoids leaving a 0-byte or torn file on write failure or concurrent read.
    # Preserve the existing group (mediabox); if chown fails, abort rather than falling back
    # to 0644 or the operator's primary group (which would break kometa).
    fd, tmp_name = tempfile.mkstemp(prefix=".config.yml.tmp.", dir=config_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write("".join(out))
        os.chown(tmp_path, -1, st.st_gid)
        os.chmod(tmp_path, file_mode)
        os.replace(tmp_path, config_path)
    except Exception:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise

    return updated_sections


def _apply_kometa_tokens(text: str, tokens: dict[str, str]) -> str:
    """Inject optional YAML-quoted tokens into matching Kometa config sections."""
    lines = text.splitlines(keepends=True)
    current_section: str | None = None
    out: list[str] = []

    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue

        indent = len(line) - len(stripped)
        if indent == 0 and ":" in stripped:
            section = stripped.split(":", 1)[0].strip()
            current_section = section
            out.append(line)
            continue

        if current_section in _KOMETA_TOKEN_FIELDS:
            field = _KOMETA_TOKEN_FIELDS[current_section]
            token_val = tokens.get(current_section, "").strip()
            if token_val and stripped.startswith(f"{field}:"):
                if "\n" in token_val or "\r" in token_val:
                    raise ValueError(
                        f"Kometa token for '{current_section}' cannot contain newlines."
                    )
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"{' ' * indent}{field}: {json.dumps(token_val)}{newline}")
                continue

        out.append(line)

    return "".join(out)


def ensure_kometa_config(
    kometa_dir: Path = Path("plex-meta-manager"),
    locip: str | None = None,
    tokens: dict[str, str] | None = None,
    gid: int | None = None,
    warning_stream: TextIO | None = None,
    plex_url: str | None = None,
) -> bool:
    """Render config.yml.template to config.yml only when config.yml does not exist.

    Substitutes locip literally, optionally injects YAML-quoted tokens for plex,
    tmdb, tautulli, radarr, and sonarr, and sets group ownership to gid with mode
    0640 when gid is given (falling back to 0644 with a warning if the operator
    is not in the mediabox group). Never overwrites an existing live config.yml.
    Returns True if created.
    """
    template = kometa_dir / "config.yml.template"
    live = kometa_dir / "config.yml"

    if live.is_symlink() or (live.exists() and not live.is_file()):
        raise RuntimeError(f"{live} exists and is not a regular file.")

    if live.is_file():
        return False

    if not template.is_file():
        raise RuntimeError(f"Missing Kometa config template: {template}")

    content = template.read_text(encoding="utf-8")
    # Substitute plex_url before generic locip replacement so *.plex.direct URLs stay intact.
    if plex_url:
        content = content.replace("http://locip:32400", plex_url)
    if locip:
        content = content.replace("locip", locip)
    if tokens:
        content = _apply_kometa_tokens(content, tokens)

    # Create atomically starting at 0600 so tokens are never briefly world-readable.
    fd, tmp_name = tempfile.mkstemp(prefix=".config.yml.tmp.", dir=kometa_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
        if gid is not None:
            try:
                os.chown(tmp_path, -1, gid)
                os.chmod(tmp_path, 0o640)
            except PermissionError:
                os.chmod(tmp_path, 0o644)
                warn = sys.stderr if warning_stream is None else warning_stream
                warn.write(
                    f"Warning: could not set group ownership on {live}; left mode 0644 so Kometa "
                    "can read it. Add your user to the 'mediabox' group "
                    '(sudo usermod -aG mediabox "$USER") and tighten permissions with:\n'
                    f"  sudo chgrp mediabox '{live}' && sudo chmod 640 '{live}'\n"
                )
        else:
            os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, live)
    except Exception:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise

    return True


def _lstat_or_none(path: Path) -> os.stat_result | None:
    """Return os.lstat(path), or None only when path does not exist.

    Propagates PermissionError and other OS errors instead of swallowing them
    the way Path.exists()/is_dir()/is_file() do.
    """
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _is_regular_non_symlink_file(path: Path) -> bool:
    """Return True when path is an existing regular file (not a symlink)."""
    st = _lstat_or_none(path)
    return st is not None and stat.S_ISREG(st.st_mode)


def _is_real_non_symlink_dir(path: Path) -> bool:
    """Return True when path is an existing directory (not a symlink)."""
    st = _lstat_or_none(path)
    return st is not None and stat.S_ISDIR(st.st_mode)


def _nearest_existing_ancestor(path: Path) -> Path:
    """Walk up from path via lstat until an existing path is found."""
    candidate = path
    while _lstat_or_none(candidate) is None and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def has_immich_storage_markers(photo_dir: Path) -> bool:
    """Return True when all 6 Immich system folders contain non-symlink .immich markers."""
    if not _is_real_non_symlink_dir(photo_dir):
        return False
    return all(
        _is_real_non_symlink_dir(photo_dir / name)
        and _is_regular_non_symlink_file(photo_dir / name / ".immich")
        for name in IMMICH_SYSTEM_FOLDERS
    )


def find_immich_system_folders(photo_dir: Path) -> list[str]:
    """Return Immich system folder names present under photo_dir with a .immich marker."""
    if not _is_real_non_symlink_dir(photo_dir):
        return []
    return [
        name
        for name in IMMICH_SYSTEM_FOLDERS
        if _is_real_non_symlink_dir(photo_dir / name)
        and _is_regular_non_symlink_file(photo_dir / name / ".immich")
    ]


def init_immich_storage_markers(photo_dir: Path, *, puid: int, pgid: int) -> None:
    """Create Immich's 6 system folders and .immich markers safely without following symlinks."""
    photo_st = _lstat_or_none(photo_dir)
    if photo_st is not None and not stat.S_ISDIR(photo_st.st_mode):
        raise RuntimeError(f"Refusing to initialize Immich markers at non-directory '{photo_dir}'.")
    photo_dir.mkdir(parents=True, exist_ok=True)
    ensure_dir_group_writable(photo_dir, puid, pgid)

    for name in IMMICH_SYSTEM_FOLDERS:
        sub = photo_dir / name
        sub_st = _lstat_or_none(sub)
        if sub_st is not None and not stat.S_ISDIR(sub_st.st_mode):
            raise RuntimeError(f"Refusing to traverse symlink or non-directory '{sub}'.")
        sub.mkdir(parents=True, exist_ok=True)
        ensure_dir_group_writable(sub, puid, pgid)
        marker = sub / ".immich"
        marker_st = _lstat_or_none(marker)
        if marker_st is not None:
            if stat.S_ISLNK(marker_st.st_mode):
                raise RuntimeError(f"Refusing to follow symlinked Immich marker '{marker}'.")
            if not stat.S_ISREG(marker_st.st_mode):
                raise RuntimeError(f"Immich marker '{marker}' exists and is not a regular file.")
            continue
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(marker, flags, 0o664)
        try:
            with contextlib.suppress(PermissionError, OSError):
                os.fchown(fd, -1, pgid)
                os.fchmod(fd, 0o664)
        finally:
            os.close(fd)


def migrate_immich_storage_folders(
    old_photo_dir: Path,
    new_photo_dir: Path,
    *,
    puid: int,
    pgid: int,
) -> list[str]:
    """Atomically move marked Immich system folders on the same filesystem and init markers.

    Preflights symlink safety, destination collisions, existing destination
    markers, nested overlap, same-filesystem device identity, and operator write
    permissions before creating or mutating new_photo_dir. Uses atomic POSIX
    os.rename (replacing empty destination directories directly) with rollback
    covering both renames and marker initialization so partial failures never
    split Immich storage across two directories.
    """
    old_st = _lstat_or_none(old_photo_dir)
    if old_st is not None and stat.S_ISLNK(old_st.st_mode):
        raise RuntimeError(f"Refusing to migrate from symlink '{old_photo_dir}'.")
    new_st = _lstat_or_none(new_photo_dir)
    if new_st is not None and not stat.S_ISDIR(new_st.st_mode):
        raise RuntimeError(f"Refusing to migrate into non-directory '{new_photo_dir}'.")

    to_move = find_immich_system_folders(old_photo_dir)
    to_move_set = set(to_move)

    # Preflight destination entries before creating new_photo_dir or mutating permissions.
    if new_st is not None:
        for name in IMMICH_SYSTEM_FOLDERS:
            dst = new_photo_dir / name
            dst_st = _lstat_or_none(dst)
            if dst_st is None:
                continue
            if stat.S_ISLNK(dst_st.st_mode):
                raise RuntimeError(f"Refusing to overwrite symlink '{dst}'.")
            if not stat.S_ISDIR(dst_st.st_mode):
                raise RuntimeError(f"Destination '{dst}' exists and is not a directory.")
            if name in to_move_set:
                if any(dst.iterdir()):
                    raise RuntimeError(
                        f"Destination '{dst}' is non-empty; resolve manually to avoid splitting "
                        "Immich storage."
                    )
            else:
                marker = dst / ".immich"
                marker_st = _lstat_or_none(marker)
                if marker_st is not None and not stat.S_ISREG(marker_st.st_mode):
                    raise RuntimeError(
                        f"Destination marker '{marker}' is a symlink or non-regular file."
                    )

    if to_move:
        old_resolved = old_photo_dir.resolve()
        new_resolved = new_photo_dir.resolve()
        for name in to_move:
            old_sub = old_resolved / name
            if (
                new_resolved == old_sub
                or new_resolved.is_relative_to(old_sub)
                or old_sub.is_relative_to(new_resolved)
            ):
                raise RuntimeError(
                    f"Destination '{new_resolved}' overlaps Immich folder '{old_sub}'; "
                    "choose a disjoint directory."
                )

        dst_ancestor = _nearest_existing_ancestor(new_photo_dir)
        dst_ancestor_st = dst_ancestor.stat()
        if not stat.S_ISDIR(dst_ancestor_st.st_mode):
            raise RuntimeError(f"Destination parent '{dst_ancestor}' is not a directory.")
        if old_photo_dir.stat().st_dev != dst_ancestor_st.st_dev:
            raise RuntimeError(
                f"Cannot automatically move Immich storage across filesystems from "
                f"'{old_photo_dir}' to '{new_photo_dir}'; copy manually with rsync -a and "
                f"sudo chown -R {puid}:{pgid} before restarting immich-server."
            )

        # Linux rename(2) across parent directories requires write access on both parents
        # and on each moved subdirectory itself (to update its '..' link).
        if not os.access(old_photo_dir, os.W_OK | os.X_OK):
            raise PermissionError(
                f"Operator lacks write permission on '{old_photo_dir}' to move Immich folders."
            )
        if not os.access(dst_ancestor, os.W_OK | os.X_OK):
            raise PermissionError(
                f"Operator lacks write permission on '{dst_ancestor}' to move Immich folders."
            )
        for name in to_move:
            src = old_photo_dir / name
            if not os.access(src, os.W_OK | os.X_OK):
                raise PermissionError(
                    f"Operator lacks write permission on '{src}' to rename it into "
                    f"'{new_photo_dir}'."
                )

    new_photo_dir.mkdir(parents=True, exist_ok=True)
    ensure_dir_group_writable(new_photo_dir, puid, pgid)

    renamed: list[tuple[Path, Path, str]] = []
    try:
        for name in to_move:
            src = old_photo_dir / name
            dst = new_photo_dir / name
            # POSIX rename(2) atomically replaces an existing empty destination directory.
            os.rename(src, dst)
            renamed.append((src, dst, name))
        init_immich_storage_markers(new_photo_dir, puid=puid, pgid=pgid)
    except (OSError, RuntimeError):
        for src, dst, _ in reversed(renamed):
            with contextlib.suppress(OSError):
                os.rename(dst, src)
        raise

    return [name for _, _, name in renamed]
