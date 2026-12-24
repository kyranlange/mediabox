"""Post-launch auto-discovery of local service API keys and tokens."""

from __future__ import annotations

import errno
import os
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib.plex import PLEX_PREFS_RELPATH

MAX_CONFIG_BYTES = 1_048_576
DOCKER_EXEC_TIMEOUT_SECONDS = 10.0

ConfigFormat = Literal["servarr_xml", "sabnzbd_ini", "tautulli_ini", "plex_xml"]
CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class ServiceKeySource:
    service: str
    host_relpath: Path
    container: str
    container_path: str
    format: ConfigFormat
    homepage_var: str
    kometa_section: str | None


@dataclass(frozen=True)
class DiscoveryResult:
    keys: dict[str, str]
    warnings: list[str]


SERVICE_KEY_SOURCES: tuple[ServiceKeySource, ...] = (
    ServiceKeySource(
        service="radarr",
        host_relpath=Path("radarr/config.xml"),
        container="radarr",
        container_path="/config/config.xml",
        format="servarr_xml",
        homepage_var="HOMEPAGE_VAR_RADARR_API_KEY",
        kometa_section="radarr",
    ),
    ServiceKeySource(
        service="sonarr",
        host_relpath=Path("sonarr/config.xml"),
        container="sonarr",
        container_path="/config/config.xml",
        format="servarr_xml",
        homepage_var="HOMEPAGE_VAR_SONARR_API_KEY",
        kometa_section="sonarr",
    ),
    ServiceKeySource(
        service="lidarr",
        host_relpath=Path("lidarr/config.xml"),
        container="lidarr",
        container_path="/config/config.xml",
        format="servarr_xml",
        homepage_var="HOMEPAGE_VAR_LIDARR_API_KEY",
        kometa_section=None,
    ),
    ServiceKeySource(
        service="sabnzbd",
        host_relpath=Path("sabnzbdvpn/config/sabnzbd.ini"),
        container="sabnzbd",
        container_path="/config/sabnzbd.ini",
        format="sabnzbd_ini",
        homepage_var="HOMEPAGE_VAR_SABNZBD_API_KEY",
        kometa_section=None,
    ),
    ServiceKeySource(
        service="tautulli",
        host_relpath=Path("tautulli/config.ini"),
        container="tautulli",
        container_path="/config/config.ini",
        format="tautulli_ini",
        homepage_var="HOMEPAGE_VAR_TAUTULLI_API_KEY",
        kometa_section="tautulli",
    ),
    ServiceKeySource(
        service="plex",
        host_relpath=PLEX_PREFS_RELPATH,
        container="plex",
        container_path="/config/Library/Application Support/Plex Media Server/Preferences.xml",
        format="plex_xml",
        homepage_var="HOMEPAGE_VAR_PLEX_TOKEN",
        kometa_section="plex",
    ),
)


def _is_valid_api_key(value: str) -> bool:
    return bool(value) and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def parse_servarr_api_key(text: str) -> str | None:
    """Extract <ApiKey> from Radarr, Sonarr, or Lidarr config.xml."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    elem = root.find("ApiKey")
    if elem is None or elem.text is None:
        return None
    value = elem.text.strip()
    return value if _is_valid_api_key(value) else None


def parse_ini_section_value(text: str, section: str, key: str) -> str | None:
    """Extract key from a top-level [section] in ConfigObj/INI files (SABnzbd, Tautulli).

    Avoids configparser because SABnzbd uses ConfigObj preamble keys and
    [[subsection]] headers that configparser rejects.
    """
    target_section = section.lower()
    in_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            if stripped.startswith("[["):
                in_section = False
            else:
                in_section = stripped[1:-1].strip().lower() == target_section
            continue
        if not in_section or "=" not in stripped:
            continue
        left, right = stripped.split("=", 1)
        if left.strip() != key:
            continue
        val = right.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1].strip()
        return val if _is_valid_api_key(val) else None
    return None


def parse_plex_token(text: str) -> str | None:
    """Extract PlexOnlineToken from Plex Preferences.xml when the server is claimed."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    value = root.attrib.get("PlexOnlineToken", "").strip()
    return value if _is_valid_api_key(value) else None


def _parse_service_config(source: ServiceKeySource, text: str) -> str | None:
    if source.format == "servarr_xml":
        return parse_servarr_api_key(text)
    if source.format == "sabnzbd_ini":
        return parse_ini_section_value(text, "misc", "api_key")
    if source.format == "tautulli_ini":
        return parse_ini_section_value(text, "General", "api_key")
    return parse_plex_token(text)


def _read_host_config(path: Path) -> str:
    """Read a regular host config file without following symlinks."""
    try:
        if path.is_symlink():
            raise ValueError(f"refusing to read symlink {path}")
    except PermissionError:
        raise

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"refusing to read symlink {path}") from exc
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path} is not a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)

    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError(f"{path} exceeds {MAX_CONFIG_BYTES} bytes")
    return raw.decode("utf-8")


def _default_exec_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=DOCKER_EXEC_TIMEOUT_SECONDS,
        check=False,
    )


def _read_container_config(
    source: ServiceKeySource,
    puid: int,
    pgid: int,
    runner: CommandRunner,
) -> tuple[str | None, str | None]:
    """Fallback read via docker exec as mediabox when host config is mode 0600."""
    cmd = [
        "docker",
        "exec",
        "--user",
        f"{puid}:{pgid}",
        source.container,
        "cat",
        "--",
        source.container_path,
    ]
    try:
        proc = runner(cmd)
    except subprocess.TimeoutExpired:
        return None, "docker exec timed out"
    except OSError as exc:
        return None, str(exc)

    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit status {proc.returncode}"
        return None, detail
    if len(proc.stdout.encode("utf-8")) > MAX_CONFIG_BYTES:
        return None, f"config exceeds {MAX_CONFIG_BYTES} bytes"
    return proc.stdout, None


def discover_service_api_keys(
    repo_root: Path,
    puid: int,
    pgid: int,
    needed_services: set[str] | None = None,
    wait_timeout: float = 20.0,
    poll_interval: float = 1.0,
    runner: CommandRunner | None = None,
) -> DiscoveryResult:
    """Discover local service API keys from mounted configs after container launch.

    Reads host files first (rejecting symlinks and non-regular files) and falls
    back to `docker exec --user <puid>:<pgid> <container> cat -- <path>` only on
    PermissionError (e.g. mode-0600 sabnzbd.ini or Plex Preferences.xml). Never
    includes secret values in returned warnings.
    """
    run = _default_exec_runner if runner is None else runner
    sources = [
        src
        for src in SERVICE_KEY_SOURCES
        if needed_services is None or src.service in needed_services
    ]
    if not sources:
        return DiscoveryResult(keys={}, warnings=[])

    pending: dict[str, ServiceKeySource] = {src.service: src for src in sources}
    keys: dict[str, str] = {}
    warnings: list[str] = []
    deadline = time.monotonic() + max(0.0, wait_timeout)

    while pending:
        for service, source in list(pending.items()):
            host_path = repo_root / source.host_relpath
            text: str | None = None
            try:
                text = _read_host_config(host_path)
            except FileNotFoundError:
                continue
            except PermissionError:
                text, err = _read_container_config(source, puid, pgid, run)
                if text is None:
                    if err and "no such file" in err.lower():
                        continue
                    warnings.append(
                        f"Could not read {source.service} config for API key discovery ({err})."
                    )
                    del pending[service]
                    continue
            except (ValueError, UnicodeDecodeError, OSError) as exc:
                warnings.append(f"Skipped {source.service} API key discovery ({exc}).")
                del pending[service]
                continue

            parsed = _parse_service_config(source, text)
            if parsed is not None:
                keys[service] = parsed
            del pending[service]

        if not pending or time.monotonic() >= deadline:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))

    return DiscoveryResult(keys=keys, warnings=warnings)
