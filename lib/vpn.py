"""Gluetun VPN credential generation, PIA region selection, and bounded file waits."""

from __future__ import annotations

import os
import secrets
import sys
import time
from pathlib import Path
from typing import TextIO

from lib.system import write_secret_file

# Curated Gluetun PIA SERVER_REGIONS verified with port_forward=true via
# `qmcgaw/gluetun format-servers -private-internet-access -format json`.
PIA_PF_REGIONS: tuple[str, ...] = (
    "AU Adelaide",
    "AU Sydney",
    "AU Melbourne",
    "AU Perth",
    "AU Brisbane",
    "New Zealand",
    "Singapore",
    "JP Tokyo",
    "CA Toronto",
    "CA Montreal",
    "CA Vancouver",
    "Switzerland",
    "Netherlands",
    "DE Berlin",
    "DE Frankfurt",
    "SE Stockholm",
    "UK London",
    "UK Manchester",
)

_UNSAFE_REGION_CHARS = set("#$'\"`")


def ensure_gluetun_env(gluetun_dir: Path = Path("gluetun")) -> None:
    """Ensure matching Gluetun HTTP proxy and read-only control-server credentials exist.

    Preserves complete existing sets without rotating credentials and restores
    permissions (700 on auth/, 600 on the 3 secret files). Fails on partial or
    non-regular targets and cleans up newly created files on write errors.
    """
    env_file = gluetun_dir / ".env"
    deluge_env_file = gluetun_dir / "deluge.env"
    auth_dir = gluetun_dir / "auth"
    auth_config_file = auth_dir / "config.toml"
    targets = (env_file, deluge_env_file, auth_config_file)

    for target in targets:
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise RuntimeError(f"{target} exists and is not a regular file.")

    # All three files share generated credentials (deluge.env and auth/config.toml share
    # ctrl_pass); fail on partial state rather than silently desyncing auth.
    existing_count = sum(1 for target in targets if target.is_file())
    if existing_count == len(targets):
        os.chmod(auth_dir, 0o700)
        for target in targets:
            os.chmod(target, 0o600)
        return

    if existing_count > 0:
        raise RuntimeError(
            f"Partial Gluetun credential state in {gluetun_dir}. "
            f"Expected all or none of: {env_file}, {deluge_env_file}, {auth_config_file}. "
            "Restore missing files or remove the remaining ones so credentials stay in sync."
        )

    auth_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(auth_dir, 0o700)

    ctrl_pass = secrets.token_hex(32)
    proxy_pass = secrets.token_hex(32)

    env_content = f"HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD={proxy_pass}\n"
    deluge_content = (
        f"GLUETUN_CONTROL_SERVER_USERNAME=gluetun\nGLUETUN_CONTROL_SERVER_PASSWORD={ctrl_pass}\n"
    )
    # Minimal read-only routes required by binhex/arch-deluge's Gluetun port-forwarding hook.
    toml_content = (
        "[[roles]]\n"
        'name = "deluge-portforward"\n'
        "routes = [\n"
        '    "GET /v1/portforward",\n'
        '    "GET /v1/openvpn/portforwarded",\n'
        '    "GET /v1/publicip/ip",\n'
        '    "GET /v1/vpn/status"\n'
        "]\n"
        'auth = "basic"\n'
        'username = "gluetun"\n'
        f'password = "{ctrl_pass}"\n'
    )

    written: list[Path] = []
    try:
        for path, content in (
            (env_file, env_content),
            (deluge_env_file, deluge_content),
            (auth_config_file, toml_content),
        ):
            write_secret_file(path, content, mode=0o600)
            written.append(path)
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        raise


def select_vpn_region(
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> str | None:
    """Prompt for a PIA port-forwarding region or custom Gluetun SERVER_REGIONS value.

    Rejects dotenv-unsafe characters (#, $, quotes, backticks) and returns None
    if the user cancels ('c') or stdin reaches EOF.
    """
    inp = sys.stdin if input_stream is None else input_stream
    out = sys.stderr if output_stream is None else output_stream
    count = len(PIA_PF_REGIONS)

    out.write("Select a PIA region that supports port forwarding (for Gluetun):\n")
    for idx, region in enumerate(PIA_PF_REGIONS, start=1):
        out.write(f"  {idx:2d}) {region}\n")
    out.write(
        f"Enter a number (1-{count}), 'custom' for another Gluetun PIA region list, or 'c' to cancel:\n"
    )

    while True:
        out.write("> ")
        out.flush()
        raw = inp.readline()
        if raw == "":
            return None
        choice = raw.strip()

        if choice.lower() == "c":
            return None

        if choice == "custom":
            out.write(
                "Enter Gluetun PIA SERVER_REGIONS value (e.g. Switzerland or AU Sydney,AU Melbourne): "
            )
            out.flush()
            raw_custom = inp.readline()
            if raw_custom == "":
                return None
            custom_region = raw_custom.strip()
            if not custom_region:
                out.write("Region cannot be empty.\n")
                continue
            if any(ch in _UNSAFE_REGION_CHARS for ch in custom_region):
                out.write("Region cannot contain #, $, quotes, or backticks.\n")
                continue
            return custom_region

        if choice.isascii() and choice.isdigit():
            # int(..., 10) ensures leading zeros (08, 09, 010) parse as decimal.
            num = int(choice, 10)
            if 1 <= num <= count:
                return PIA_PF_REGIONS[num - 1]

        out.write(f"'{choice}' is not a valid option.\n")


def wait_for_file(
    path: Path,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> bool:
    """Poll until path exists as a regular file or timeout seconds elapse."""
    deadline = time.monotonic() + timeout
    while not path.is_file():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll_interval, remaining))
    return True
