"""Safe container retirement, Deluge/Jackett JSON patching, and permission checks."""

from __future__ import annotations

import ipaddress
import json
import shutil
import stat
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

LEGACY_CONTAINERS: tuple[str, ...] = (
    "muximux",
    "delugevpn",
    "sabnzbdvpn",
    "homer",
    "ouroboros",
    "plex-meta-manager",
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


def patch_deluge_core_conf(path: Path, is_upgrade: bool) -> dict[str, bool]:
    """Update Deluge core.conf safely for Gluetun and remote daemon access.

    Handles Deluge 2.x's two concatenated JSON objects, clears any stale IP
    pinned in listen_interface by binhex/arch-delugevpn (preserving 'tun0' or
    ''), and preserves existing move_completed on upgrades.
    """
    objs = _parse_concatenated_json(path.read_text(encoding="utf-8"))
    config = objs[-1]
    config["allow_remote"] = True

    if not is_upgrade:
        config["move_completed"] = True

    cleared_listen_interface = False
    listen_iface = config.get("listen_interface")
    if isinstance(listen_iface, str) and listen_iface.strip() and _is_ip_literal(listen_iface):
        config["listen_interface"] = ""
        cleared_listen_interface = True

    rendered = "".join(json.dumps(obj, indent=4, sort_keys=True) for obj in objs) + "\n"
    path.write_text(rendered, encoding="utf-8")
    return {"cleared_listen_interface": cleared_listen_interface}


def ensure_deluge_auth_entry(auth_path: Path, username: str, password: str) -> bool:
    """Add username:password:10 to Deluge's auth file only if username is absent."""
    existing = auth_path.read_text(encoding="utf-8") if auth_path.is_file() else ""
    for line in existing.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.split(":", 1)[0] == username:
            return False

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


def check_dir_writable_by_ids(path: Path, uid: int, gid: int) -> bool:
    """Return True if uid/gid has POSIX rwx access to directory path."""
    st = path.stat()
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid == uid and (mode & 0o700) == 0o700:
        return True
    if st.st_gid == gid and (mode & 0o070) == 0o070:
        return True
    return (mode & 0o007) == 0o007
