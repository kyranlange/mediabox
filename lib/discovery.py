"""Post-launch auto-discovery of local service API keys and tokens."""

from __future__ import annotations

import errno
import json
import os
import selectors
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

from lib.plex import PLEX_PREFS_RELPATH

MAX_CONFIG_BYTES = 1_048_576
MAX_STDERR_BYTES = 4_096
DOCKER_EXEC_TIMEOUT_SECONDS = 10.0
# Guard against container-side symlinks even when the host directory is 0700;
# check test -L before ! test -e so dangling symlinks fail immediately while
# genuinely missing files report "No such file" for retry until wait_timeout.
_CONTAINER_CAT_SH = (
    'if test -L "$1"; then echo "refusing symlink" >&2; exit 2; fi; '
    'if ! test -e "$1"; then echo "No such file or directory" >&2; exit 3; fi; '
    'test -f "$1" && exec cat -- "$1"'
)

ConfigFormat = Literal[
    "servarr_xml",
    "sabnzbd_ini",
    "tautulli_ini",
    "plex_xml",
    "syncthing_xml",
    "seerr_json",
    "bazarr_yaml",
]
CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[bytes]]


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


# Container names and /config paths must stay aligned with docker-compose.yml.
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
        service="prowlarr",
        host_relpath=Path("prowlarr/config.xml"),
        container="prowlarr",
        container_path="/config/config.xml",
        format="servarr_xml",
        homepage_var="HOMEPAGE_VAR_PROWLARR_API_KEY",
        kometa_section=None,
    ),
    ServiceKeySource(
        service="seerr",
        host_relpath=Path("seerr/config/settings.json"),
        container="seerr",
        container_path="/app/config/settings.json",
        format="seerr_json",
        homepage_var="HOMEPAGE_VAR_SEERR_API_KEY",
        kometa_section=None,
    ),
    ServiceKeySource(
        service="bazarr",
        host_relpath=Path("bazarr/config/config.yaml"),
        container="bazarr",
        container_path="/config/config/config.yaml",
        format="bazarr_yaml",
        homepage_var="HOMEPAGE_VAR_BAZARR_API_KEY",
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
    ServiceKeySource(
        service="syncthing",
        host_relpath=Path("syncthing/config/config.xml"),
        container="syncthing",
        container_path="/var/syncthing/config/config.xml",
        format="syncthing_xml",
        homepage_var="HOMEPAGE_VAR_SYNCTHING_API_KEY",
        kometa_section=None,
    ),
)


def _is_valid_api_key(value: str) -> bool:
    """Reject empty strings, whitespace, and control chars to block injection or inline comments."""
    return bool(value) and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def parse_servarr_api_key(text: str) -> str | None:
    """Extract <ApiKey> from Radarr, Sonarr, Lidarr, or Prowlarr config.xml."""
    try:
        # Stdlib-only parser on bounded local service config XML (Python 3.12 Expat disables XXE).
        root = ET.fromstring(text)  # noqa: S314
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
            # ConfigObj subsections (e.g. SABnzbd's [[*]]) leave the top-level section.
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
        # Stdlib-only parser on bounded local service config XML (Python 3.12 Expat disables XXE).
        root = ET.fromstring(text)  # noqa: S314
    except ET.ParseError:
        return None
    value = root.attrib.get("PlexOnlineToken", "").strip()
    return value if _is_valid_api_key(value) else None


def parse_syncthing_api_key(text: str) -> str | None:
    """Extract <gui><apikey> from Syncthing config.xml."""
    try:
        # Stdlib-only parser on bounded local service config XML (Python 3.12 Expat disables XXE).
        root = ET.fromstring(text)  # noqa: S314
    except ET.ParseError:
        return None
    elem = root.find("gui/apikey")
    if elem is None or elem.text is None:
        return None
    value = elem.text.strip()
    return value if _is_valid_api_key(value) else None


def parse_seerr_api_key(text: str) -> str | None:
    """Extract main.apiKey from Seerr settings.json."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    main = data.get("main")
    if not isinstance(main, dict):
        return None
    raw = main.get("apiKey")
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    return value if _is_valid_api_key(value) else None


def parse_bazarr_api_key(text: str) -> str | None:
    """Extract auth.apikey from Bazarr config/config.yaml without PyYAML."""
    in_auth = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        if indent == 0:
            in_auth = stripped.split(":", 1)[0].strip() == "auth"
            continue
        if not in_auth or ":" not in stripped:
            continue
        key, raw_val = stripped.split(":", 1)
        if key.strip() != "apikey":
            continue
        val = raw_val.strip()
        if val.startswith(("'", '"')) and len(val) >= 2:
            quote = val[0]
            end = val.find(quote, 1)
            if end == -1:
                return None
            val = val[1:end].strip()
        else:
            val = val.split("#", 1)[0].strip()
            if val.lower() in ("", "null", "~"):
                return None
        return val if _is_valid_api_key(val) else None
    return None


def _parse_service_config(source: ServiceKeySource, text: str) -> str | None:
    if source.format == "servarr_xml":
        return parse_servarr_api_key(text)
    if source.format == "sabnzbd_ini":
        return parse_ini_section_value(text, "misc", "api_key")
    if source.format == "tautulli_ini":
        return parse_ini_section_value(text, "General", "api_key")
    if source.format == "syncthing_xml":
        return parse_syncthing_api_key(text)
    if source.format == "seerr_json":
        return parse_seerr_api_key(text)
    if source.format == "bazarr_yaml":
        return parse_bazarr_api_key(text)
    return parse_plex_token(text)


def _read_host_config(path: Path) -> str:
    """Read a regular host config file without following symlinks."""
    # Raise ValueError (not PermissionError) on symlinks so discovery never falls
    # back to docker exec for a host-side symlink.
    if path.is_symlink():
        raise ValueError(f"refusing to read symlink {path}")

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
            # Read one byte past the limit to detect oversized files without buffering them.
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)

    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError(f"{path} exceeds {MAX_CONFIG_BYTES} bytes")
    return raw.decode("utf-8")


def _run_bounded_command(
    args: list[str],
    max_bytes: int = MAX_CONFIG_BYTES,
    timeout: float = DOCKER_EXEC_TIMEOUT_SECONDS,
) -> tuple[int, bytes, bytes, bool]:
    """Run args streaming stdout/stderr as raw bytes, killing on overflow or timeout.

    Returns (returncode, stdout_bytes, stderr_bytes, truncated). Never buffers
    more than max_bytes + 1 bytes of stdout or MAX_STDERR_BYTES of stderr.
    """
    # Stream both pipes concurrently as raw bytes so oversized output is killed
    # before buffering, stderr cannot deadlock stdout, and invalid UTF-8 never raises here.
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.stdout is None or proc.stderr is None:
        raise RuntimeError("subprocess pipes unavailable")

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    truncated = False
    deadline = time.monotonic() + max(0.0, timeout)

    selector = selectors.DefaultSelector()
    try:
        selector.register(proc.stdout, selectors.EVENT_READ, data="stdout")
        selector.register(proc.stderr, selectors.EVENT_READ, data="stderr")

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait()
                raise subprocess.TimeoutExpired(args, timeout)

            events = selector.select(timeout=remaining)
            if not events:
                continue

            for key, _mask in events:
                fd = key.fileobj.fileno() if not isinstance(key.fileobj, int) else key.fileobj
                if key.data == "stdout":
                    to_read = min(65_536, (max_bytes + 1) - len(stdout_buf))
                    chunk = os.read(fd, max(1, to_read))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    stdout_buf.extend(chunk)
                    if len(stdout_buf) > max_bytes:
                        truncated = True
                        proc.kill()
                        proc.wait()
                        return (
                            proc.returncode if proc.returncode not in (None, 0) else -9,
                            bytes(stdout_buf),
                            bytes(stderr_buf),
                            True,
                        )
                else:
                    chunk = os.read(fd, 4_096)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    if len(stderr_buf) < MAX_STDERR_BYTES:
                        stderr_buf.extend(chunk[: MAX_STDERR_BYTES - len(stderr_buf)])

        remaining = max(0.0, deadline - time.monotonic())
        try:
            rc = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        return rc, bytes(stdout_buf), bytes(stderr_buf), truncated
    finally:
        selector.close()
        proc.stdout.close()
        proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _to_bytes(data: bytes | str | None) -> bytes:
    if data is None:
        return b""
    if isinstance(data, bytes):
        return data
    return data.encode("utf-8")


def _read_container_config(
    source: ServiceKeySource,
    puid: int,
    pgid: int,
    runner: CommandRunner | None,
) -> tuple[str | None, str | None]:
    """Fallback read via docker exec as mediabox when host config is mode 0600.

    Refuses symlinks and non-regular files inside the container (`test -f &&
    test ! -L`), enforces MAX_CONFIG_BYTES via bounded streaming, and catches
    invalid UTF-8 without raising.
    """
    # Run as the container's mediabox UID/GID (not root) to read mode-0600 files
    # such as sabnzbd.ini and Plex Preferences.xml.
    cmd = [
        "docker",
        "exec",
        "--user",
        f"{puid}:{pgid}",
        source.container,
        "sh",
        "-c",
        _CONTAINER_CAT_SH,
        "_",
        source.container_path,
    ]
    try:
        if runner is None:
            rc, raw_out, raw_err, truncated = _run_bounded_command(
                cmd, max_bytes=MAX_CONFIG_BYTES, timeout=DOCKER_EXEC_TIMEOUT_SECONDS
            )
        else:
            proc = runner(cmd)
            rc = proc.returncode
            raw_out = _to_bytes(proc.stdout)
            raw_err = _to_bytes(proc.stderr)
            truncated = len(raw_out) > MAX_CONFIG_BYTES
    except subprocess.TimeoutExpired:
        return None, "docker exec timed out"
    except OSError as exc:
        return None, str(exc)

    if truncated or len(raw_out) > MAX_CONFIG_BYTES:
        return None, f"config exceeds {MAX_CONFIG_BYTES} bytes"
    if rc != 0:
        detail = raw_err.decode("utf-8", errors="replace").strip() or f"exit status {rc}"
        return None, detail
    try:
        return raw_out.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "invalid UTF-8 in config"


def _list_running_containers(runner: CommandRunner | None) -> set[str] | None:
    """Return running container names, or None if docker ps is unavailable."""
    # Run as the container's mediabox UID/GID (not root) to read mode-0600 files
    # such as sabnzbd.ini and Plex Preferences.xml.
    cmd = ["docker", "ps", "--format", "{{.Names}}"]
    try:
        if runner is None:
            rc, raw_out, _raw_err, truncated = _run_bounded_command(
                cmd, max_bytes=65_536, timeout=DOCKER_EXEC_TIMEOUT_SECONDS
            )
            if truncated:
                return None
        else:
            proc = runner(cmd)
            rc = proc.returncode
            raw_out = _to_bytes(proc.stdout)
    except (subprocess.TimeoutExpired, OSError):
        return None

    if rc != 0:
        return None
    text = raw_out.decode("utf-8", errors="replace")
    return {line.strip() for line in text.splitlines() if line.strip()}


def discover_service_api_keys(
    repo_root: Path,
    puid: int,
    pgid: int,
    needed_services: set[str] | None = None,
    wait_timeout: float = 20.0,
    poll_interval: float = 1.0,
    runner: CommandRunner | None = None,
    status_stream: TextIO | None = None,
) -> DiscoveryResult:
    """Discover local service API keys from mounted configs after container launch.

    Reads host files first (rejecting symlinks and non-regular files) and falls
    back to `docker exec --user <puid>:<pgid>` with symlink refusal and bounded
    streaming only on PermissionError (e.g. mode-0600 sabnzbd.ini or Plex
    Preferences.xml). Skips polling for services whose containers are not
    running and never includes secret values in returned warnings.
    """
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
    checked_running = False

    while pending:
        for service, source in list(pending.items()):
            host_path = repo_root / source.host_relpath
            text: str | None = None
            try:
                text = _read_host_config(host_path)
            except FileNotFoundError:
                # Config may still be initializing on first launch; retry until deadline.
                continue
            except PermissionError:
                text, err = _read_container_config(source, puid, pgid, runner)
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

            # Treat a readable config lacking a key as terminal so unclaimed Plex
            # (Preferences.xml without PlexOnlineToken) does not stall every run.
            parsed = _parse_service_config(source, text)
            if parsed is not None:
                keys[service] = parsed
            del pending[service]

        if not pending or time.monotonic() >= deadline:
            break

        if not checked_running:
            # Query docker ps only when configs are missing after pass 1 so stopped
            # services do not block for wait_timeout and healthy upgrades pay zero cost.
            checked_running = True
            running = _list_running_containers(runner)
            if running is not None:
                for service, source in list(pending.items()):
                    if source.container not in running:
                        del pending[service]
                if not pending:
                    break
            if status_stream is not None:
                waiting_on = ", ".join(sorted(pending))
                status_stream.write(
                    f"Waiting up to {int(wait_timeout)}s for {waiting_on} "
                    "to generate config files...\n"
                )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))

    return DiscoveryResult(keys=keys, warnings=warnings)
