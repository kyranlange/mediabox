"""Host detection, prompt normalization, and secure secret file helpers."""

from __future__ import annotations

import contextlib
import grp
import ipaddress
import json
import os
import pwd
import subprocess
import sys
from collections.abc import Iterator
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


_COMPLETION_CACHE: tuple[str, Path | None, list[str]] | None = None


def _is_control_char(ch: str) -> bool:
    code = ord(ch)
    return code < 32 or 0x7F <= code <= 0x9F


def sanitize_terminal_text(text: str) -> str:
    """Replace C0, DEL, and C1 control characters before printing untrusted directory names."""
    return "".join("?" if _is_control_char(ch) else ch for ch in text)


def _nearest_existing_dir(path: Path | None) -> Path:
    """Walk up from path until an existing directory is found, defaulting to '/'."""
    candidate = Path("/") if path is None else path.expanduser()
    while not candidate.is_dir() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate if candidate.is_dir() else Path("/")


def _scan_directory_matches(text: str, base_dir: Path | None) -> list[str]:
    """Collect sorted subdirectory completion matches using os.scandir."""
    if text == "~":
        return [f"~{os.sep}"]

    expanded = os.path.expanduser(text)
    if text.endswith(os.sep):
        search_dir = Path(expanded) if expanded else Path("/")
        if not search_dir.is_absolute() and base_dir is not None:
            search_dir = base_dir / search_dir
        prefix = ""
        display_base = text
    elif os.sep in text:
        parent_str, prefix = text.rsplit(os.sep, 1)
        search_dir = Path(os.path.expanduser(parent_str or os.sep))
        if not search_dir.is_absolute() and base_dir is not None:
            search_dir = base_dir / search_dir
        display_base = f"{parent_str}{os.sep}"
    else:
        search_dir = Path(".") if base_dir is None else base_dir
        prefix = text
        display_base = ""

    names: list[str] = []
    try:
        with os.scandir(search_dir) as entries:
            for entry in entries:
                name = entry.name
                if name.startswith(".") and not prefix.startswith("."):
                    continue
                if not name.startswith(prefix):
                    continue
                with contextlib.suppress(OSError):
                    if entry.is_dir():
                        names.append(name)
    except OSError:
        return []

    names.sort(key=str.lower)
    return [f"{display_base}{name}{os.sep}" for name in names]


def complete_directory_path(
    text: str,
    state: int,
    *,
    base_dir: Path | None = None,
) -> str | None:
    """Readline completer returning matching subdirectory paths with trailing '/'.

    Caches the scan on state == 0 so repeated readline state lookups stay linear
    instead of rescanning large directories per match.
    """
    global _COMPLETION_CACHE
    if state == 0 or _COMPLETION_CACHE is None or _COMPLETION_CACHE[:2] != (text, base_dir):
        _COMPLETION_CACHE = (text, base_dir, _scan_directory_matches(text, base_dir))
    matches = _COMPLETION_CACHE[2]
    return matches[state] if state < len(matches) else None


@contextlib.contextmanager
def directory_tab_completion(base_dir: Path | None = None) -> Iterator[None]:
    """Enable readline directory Tab completion for interactive TTY input prompts."""
    if not sys.stdin.isatty():
        yield
        return
    try:
        import readline
    except ImportError:
        yield
        return

    def _completer(text: str, state: int) -> str | None:
        return complete_directory_path(text, state, base_dir=base_dir)

    prev_completer = readline.get_completer()
    prev_delims = readline.get_completer_delims()
    try:
        # Keep spaces and path separators intact so paths like '/mnt/Family Photos' complete cleanly.
        readline.set_completer_delims("\t\n")
        readline.set_completer(_completer)
        readline.parse_and_bind("tab: complete")
        yield
    finally:
        readline.set_completer(prev_completer)
        readline.set_completer_delims(prev_delims)


def browse_directory(
    start_dir: Path | None = None,
    *,
    allow_new: bool = True,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> Path | None:
    """Interactive stdlib numbered directory picker for headless terminals."""
    inp = sys.stdin if input_stream is None else input_stream
    out = sys.stdout if output_stream is None else output_stream
    current = _nearest_existing_dir(start_dir).resolve()

    while True:
        subdirs: list[Path] = []
        read_error: str | None = None
        try:
            names: list[str] = []
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    with contextlib.suppress(OSError):
                        if entry.is_dir():
                            names.append(entry.name)
            names.sort(key=str.lower)
            subdirs = [current / name for name in names]
        except OSError as exc:
            read_error = str(exc)

        safe_current = sanitize_terminal_text(str(current))
        out.write(f"\nBrowsing: {safe_current}\n")
        out.write(f"  [0] Select this directory ({safe_current})\n")
        if allow_new:
            out.write("  [n] Enter a new subfolder name here\n")
        if current != current.parent:
            safe_parent = sanitize_terminal_text(str(current.parent))
            out.write(f"  [..] Parent directory ({safe_parent})\n")
        if read_error is not None:
            out.write(f"  (cannot list subdirectories: {sanitize_terminal_text(read_error)})\n")
        elif not subdirs:
            out.write("  (no subdirectories)\n")
        else:
            for idx, sub in enumerate(subdirs, start=1):
                out.write(f"  [{idx}] {sanitize_terminal_text(sub.name)}/\n")

        actions = "number, .., n, or q to cancel" if allow_new else "number, .., or q to cancel"
        out.write(f"Choice ({actions}): ")
        out.flush()
        raw = inp.readline()
        if raw == "":
            raise EOFError("Input closed while browsing directories.")
        choice = raw.strip()
        lower = choice.lower()

        if lower in ("", "q", "quit"):
            return None
        if choice == "0":
            return current
        if choice == "..":
            current = current.parent
            continue
        if lower == "n" and allow_new:
            while True:
                out.write(f"  New subfolder name inside {safe_current} (Enter to go back): ")
                out.flush()
                name_raw = inp.readline()
                if name_raw == "":
                    raise EOFError("Input closed while entering subfolder name.")
                name = name_raw.strip()
                if not name:
                    break
                if (
                    name in (".", "..")
                    or "/" in name
                    or "\\" in name
                    or any(_is_control_char(ch) for ch in name)
                ):
                    out.write("  Invalid folder name; enter a single subfolder name.\n")
                    continue
                return current / name
            continue
        if choice.isascii() and choice.isdigit():
            idx = int(choice)
            if 1 <= idx <= len(subdirs):
                current = subdirs[idx - 1]
                continue
        out.write("Invalid choice; try again.\n")
