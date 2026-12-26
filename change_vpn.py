#!/usr/bin/env python3
"""Interactive PIA VPN region switcher for Gluetun, Deluge, and SABnzbd."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from lib import env as env_lib
from lib import vpn as vpn_lib

REPO_ROOT = Path(__file__).resolve().parent


def main() -> int:
    os.chdir(REPO_ROOT)

    if os.geteuid() == 0:
        print("Please do not run this script as root or using sudo", file=sys.stderr)
        return 1

    env_path = Path(".env")
    if not env_path.is_file():
        print("No .env file found. Run ./mediabox.py first.", file=sys.stderr)
        return 1

    required_gluetun = (
        Path("gluetun/.env"),
        Path("gluetun/deluge.env"),
        Path("gluetun/auth/config.toml"),
    )
    if not all(path.is_file() for path in required_gluetun):
        print("Gluetun is not initialised yet. Run ./mediabox.py first.", file=sys.stderr)
        return 1

    compose_check = subprocess.run(
        ["docker", "compose", "version"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if compose_check.returncode != 0:
        print(
            "The Docker Compose plugin is required. Install it with your package manager and try again.",
            file=sys.stderr,
        )
        return 1

    # Prompt before modifying .env or restarting containers so cancelling is a no-op.
    region = vpn_lib.select_vpn_region()
    if region is None:
        print("VPN region change cancelled.")
        return 0

    pia_username = env_lib.read_env_var(env_path, "PIAUNAME")
    pia_password = env_lib.read_env_var(env_path, "PIAPASS")
    if not pia_username or not pia_password:
        print("PIA credentials are missing from .env; run ./mediabox.py first.", file=sys.stderr)
        return 1
    try:
        vpn_lib.configure_pia_wireguard(
            Path("gluetun"), pia_username, pia_password, region
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not configure PIA WireGuard: {exc}", file=sys.stderr)
        return 1

    env_lib.set_env_var(env_path, "VPN_REGION", region)
    env_lib.remove_env_var(env_path, "VPN_REMOTE")

    # Recreate every Gluetun namespace consumer so downloaders and the tracker
    # attach to the new VPN_REGION.
    result = subprocess.run(
        [
            "docker",
            "compose",
            "up",
            "-d",
            "--force-recreate",
            "gluetun",
            "deluge",
            "sabnzbd",
            "speedtest-vpn",
        ],
        check=False,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
