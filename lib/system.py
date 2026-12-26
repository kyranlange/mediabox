"""Host detection, prompt normalization, and secure secret file helpers."""

from __future__ import annotations

import grp
import ipaddress
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path
from typing import TextIO

_UNSET = object()
# Virtual/container interfaces skipped when falling back to global interface scanning.
_IGNORED_IFACE_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "cni", "podman")


def write_secret_file(path: Path, content: str, mode: int = 0o600) -> None:
    """Create or overwrite a secret file atomically with restrictive permissions.

    Refuses symlinks and non-regular targets, and opens with O_NOFOLLOW and
    mode 0600 from creation so secrets are never briefly world-readable.
    """
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"{path} exists and is not a regular file.")

    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd = os.open(path, flags, mode)
    try:
        # Enforce exact permissions regardless of process umask or pre-existing mode.
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
    finally:
        if fd != -1:
            os.close(fd)


def calc_cidr_network(ip: str, prefix_len: str | int) -> str:
    """Return the masked IPv4 network CIDR (e.g. '172.16.0.0/16')."""
    if isinstance(prefix_len, bool):
        raise TypeError("Invalid prefix length.")
    try:
        prefix = int(str(prefix_len).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid prefix length: {prefix_len!r}") from exc
    if not 0 <= prefix <= 32:
        raise ValueError(f"Prefix length out of range: {prefix}")

    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 address: {ip!r}") from exc

    network = ipaddress.IPv4Interface(f"{addr}/{prefix}").network
    return str(network)


def detect_primary_ipv4_and_cidr() -> tuple[str, str]:
    """Detect the host's primary LAN IPv4 address and true masked CIDR.

    Uses `ip -j -4` (standard on Ubuntu 24.04+) to avoid Docker bridge and
    IPv6 addresses returned by `hostname -I`.
    """
    dev: str | None = None
    prefsrc: str | None = None

    # Kernel routing lookup (sends no packets) to identify the primary LAN NIC and source IP.
    route_proc = subprocess.run(
        ["ip", "-j", "-4", "route", "get", "1.1.1.1"],
        capture_output=True,
        text=True,
        check=False,
    )
    if route_proc.returncode == 0 and route_proc.stdout.strip():
        try:
            routes = json.loads(route_proc.stdout)
            if routes:
                dev = routes[0].get("dev")
                prefsrc = routes[0].get("prefsrc")
        except (ValueError, KeyError, TypeError):
            dev = None
            prefsrc = None

    addr_cmd = ["ip", "-j", "-4", "addr", "show"]
    if dev:
        addr_cmd += ["dev", dev]
    else:
        addr_cmd += ["scope", "global"]

    addr_proc = subprocess.run(addr_cmd, capture_output=True, text=True, check=False)
    if addr_proc.returncode != 0 or not addr_proc.stdout.strip():
        raise RuntimeError("Unable to detect host IPv4 address via 'ip -j -4 addr'.")

    interfaces = json.loads(addr_proc.stdout)
    fallback: tuple[str, int] | None = None
    for iface in interfaces:
        ifname = iface.get("ifname", "")
        if not dev and ifname.startswith(_IGNORED_IFACE_PREFIXES):
            continue
        for info in iface.get("addr_info", []):
            if info.get("family") != "inet":
                continue
            local_ip = info.get("local")
            prefixlen = info.get("prefixlen")
            if not local_ip or prefixlen is None:
                continue
            if prefsrc and local_ip == prefsrc:
                return local_ip, calc_cidr_network(local_ip, prefixlen)
            if fallback is None:
                fallback = (local_ip, prefixlen)

    if fallback is not None:
        return fallback[0], calc_cidr_network(fallback[0], fallback[1])

    raise RuntimeError("No usable IPv4 address found on host.")


def detect_timezone(
    localtime_path: Path = Path("/etc/localtime"),
    timezone_path: Path = Path("/etc/timezone"),
    timedatectl_output: str | None | object = _UNSET,
) -> str:
    """Detect the host IANA timezone on Ubuntu 24.04+ and older Debian/Ubuntu.

    Checks `timedatectl` first, then `/etc/localtime` symlink into `zoneinfo/`,
    then falls back to `/etc/timezone`.
    """
    # Prefer timedatectl and /etc/localtime because Ubuntu 24.04+ no longer ships /etc/timezone.
    if timedatectl_output is _UNSET:
        try:
            proc = subprocess.run(
                ["timedatectl", "show", "-p", "Timezone", "--value"],
                capture_output=True,
                text=True,
                check=False,
            )
            timedatectl_output = proc.stdout if proc.returncode == 0 else None
        except FileNotFoundError:
            timedatectl_output = None

    if isinstance(timedatectl_output, str) and timedatectl_output.strip():
        return timedatectl_output.strip()

    if localtime_path.is_symlink():
        target = os.readlink(localtime_path)
        marker = "zoneinfo/"
        if marker in target:
            tz = target.split(marker, 1)[1].strip()
            if tz:
                return tz

    if timezone_path.is_file():
        tz = timezone_path.read_text(encoding="utf-8").strip()
        if tz:
            return tz

    raise RuntimeError(
        "Unable to detect host timezone from timedatectl, /etc/localtime, or /etc/timezone."
    )


def normalize_yes_no(raw: str, default: bool) -> bool:
    """Normalize a yes/no response with an explicit default on empty input."""
    cleaned = raw.strip().lower()
    if cleaned == "":
        return default
    if cleaned in ("y", "yes"):
        return True
    if cleaned in ("n", "no"):
        return False
    raise ValueError(f"Expected y/n response, got: {raw!r}")


def prompt_yes_no(
    question: str,
    default: bool,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> bool:
    """Prompt until the user enters y/n or presses Enter for the default."""
    inp = sys.stdin if input_stream is None else input_stream
    out = sys.stdout if output_stream is None else output_stream
    hint = "[Y/n]" if default else "[y/N]"

    while True:
        out.write(f"{question} {hint} ")
        out.flush()
        line = inp.readline()
        if line == "":
            raise EOFError("Input closed while waiting for confirmation.")
        try:
            return normalize_yes_no(line, default=default)
        except ValueError:
            out.write("Please answer y or n.\n")


def get_user_ids(username: str) -> tuple[int, int]:
    """Return (uid, gid) for a local system account."""
    entry = pwd.getpwnam(username)
    return entry.pw_uid, entry.pw_gid


def get_group_gid(groupname: str) -> int | None:
    """Return the numeric GID for a host group, or None if absent."""
    try:
        return grp.getgrnam(groupname).gr_gid
    except KeyError:
        return None
