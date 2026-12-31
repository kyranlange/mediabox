"""Plex *.plex.direct TLS URL discovery and Tautulli SSL config patching."""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import ssl
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

PLEX_PREFS_RELPATH = Path("plex/Library/Application Support/Plex Media Server/Preferences.xml")

_CERT_HASH_RE = re.compile(r"^[0-9a-fA-F]{16,64}$")
_DER_PLEX_DIRECT_RE = re.compile(rb"\*\.([0-9a-fA-F]{16,64})\.plex\.direct")


def format_plex_direct_url(locip: str, cert_hash: str, port: int = 32400) -> str:
    """Build https://<ip-with-dashes>.<cert_hash>.plex.direct:<port> safely."""
    ipaddress.IPv4Address(locip)
    if not _CERT_HASH_RE.fullmatch(cert_hash):
        raise ValueError(f"Invalid Plex certificate hash: {cert_hash!r}")
    dashed_ip = locip.replace(".", "-")
    return f"https://{dashed_ip}.{cert_hash.lower()}.plex.direct:{port}"


def extract_plex_cert_hash_from_der(der_bytes: bytes) -> str | None:
    """Extract the <hash> from a *.plex.direct SAN/CN inside X.509 DER bytes."""
    # Stdlib ssl leaves getpeercert() empty under CERT_NONE, so scan raw DER for
    # the ASCII wildcard domain presented by Plex's *.plex.direct certificate.
    match = _DER_PLEX_DIRECT_RE.search(der_bytes)
    if match is None:
        return None
    return match.group(1).decode("ascii").lower()


def probe_plex_cert_hash(locip: str, port: int = 32400, timeout: float = 5.0) -> str | None:
    """Probe Plex's TLS port to learn its *.plex.direct wildcard cert hash.

    Uses CERT_NONE only to inspect the presented certificate's wildcard domain
    before clients connect with full TLS verification to *.plex.direct.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with (
            socket.create_connection((locip, port), timeout=timeout) as raw_sock,
            ctx.wrap_socket(raw_sock) as tls_sock,
        ):
            der = tls_sock.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError, TimeoutError):
        return None
    if not der:
        return None
    return extract_plex_cert_hash_from_der(der)


def read_plex_certificate_uuid(prefs_path: Path) -> str | None:
    """Read Plex's CertificateUUID from Preferences.xml when readable."""
    if not prefs_path.is_file():
        return None
    try:
        # Stdlib-only parser on local Plex Preferences.xml (Python 3.12 Expat disables XXE).
        tree = ET.parse(prefs_path)  # noqa: S314
    except (OSError, ET.ParseError):
        return None
    cert_uuid = tree.getroot().attrib.get("CertificateUUID", "").strip()
    if _CERT_HASH_RE.fullmatch(cert_uuid):
        return cert_uuid.lower()
    return None


def discover_plex_url(
    locip: str,
    prefs_path: Path | None = None,
    port: int = 32400,
    timeout: float = 5.0,
) -> tuple[str, bool]:
    """Discover Plex's *.plex.direct HTTPS URL, falling back to HTTP if unclaimed.

    Returns (url, is_https). Probes the live TLS certificate first (works even
    when Preferences.xml is unreadable by the operator), then falls back to
    Preferences.xml CertificateUUID when Plex is stopped.
    """
    cert_hash = probe_plex_cert_hash(locip, port=port, timeout=timeout)
    if cert_hash is None and prefs_path is not None:
        cert_hash = read_plex_certificate_uuid(prefs_path)
    if cert_hash is not None:
        return format_plex_direct_url(locip, cert_hash, port=port), True
    return f"http://{locip}:{port}", False


def _write_existing_regular_file(path: Path, content: str) -> None:
    """Overwrite an existing regular file in place (no symlink follow) to preserve ownership."""
    flags = os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def patch_tautulli_plex_ssl(config_path: Path, plex_url: str) -> bool:
    """Enable Plex SSL in Tautulli's config.ini [PMS] section without clobbering format.

    Only acts on https:// URLs. Preserves comments, other sections, and
    pms_url_manual so Tautulli can continue refreshing plex.direct URLs.
    Returns True if config_path was updated.
    """
    if config_path.is_symlink() or (config_path.exists() and not config_path.is_file()):
        raise RuntimeError(f"{config_path} exists and is not a regular file.")
    if not plex_url.startswith("https://") or not config_path.is_file():
        return False

    parsed = urlparse(plex_url)
    if not parsed.hostname:
        raise ValueError(f"Invalid Plex URL: {plex_url!r}")
    port = parsed.port or 32400

    desired = {
        "pms_ssl": "1",
        "pms_port": str(port),
        "pms_url": f'"{plex_url}"',
    }

    # Edit [PMS] line-by-line rather than via configparser so Tautulli's ConfigObj
    # quoting, comments, and unrelated sections stay intact.
    original = config_path.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    out: list[str] = []
    in_pms = False
    found_pms = False
    seen_keys: set[str] = set()

    def _flush_missing() -> None:
        for key, val in desired.items():
            if key not in seen_keys:
                out.append(f"{key} = {val}\n")

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_pms:
                _flush_missing()
            in_pms = stripped == "[PMS]"
            if in_pms:
                found_pms = True
            out.append(line)
            continue

        if in_pms and "=" in stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip()
            if key in desired:
                seen_keys.add(key)
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"{key} = {desired[key]}{newline}")
                continue

        out.append(line)

    if in_pms:
        _flush_missing()
    elif not found_pms:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append("\n[PMS]\n")
        _flush_missing()

    updated = "".join(out)
    if updated == original:
        return False

    _write_existing_regular_file(config_path, updated)
    return True
