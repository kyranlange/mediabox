#!/usr/bin/env python3
"""PIA VPN region switcher and WireGuard refresher for Gluetun, Deluge, and SABnzbd."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from lib import env as env_lib
from lib import notify as notify_lib
from lib import vpn as vpn_lib

REPO_ROOT = Path(__file__).resolve().parent


def _notify_unhealthy_failure(enabled: bool, detail: str) -> None:
    """Send a best-effort ntfy alert when --if-unhealthy refresh fails."""
    if not enabled:
        return
    notify_lib.send_ntfy_alert(
        "Mediabox Gluetun VPN refresh failed",
        detail,
        priority="high",
        tags="warning,lock",
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse CLI options for interactive switching or automated WireGuard refresh."""
    parser = argparse.ArgumentParser(
        description="Switch PIA VPN region or refresh PIA WireGuard credentials for Gluetun."
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Re-provision WireGuard for the current VPN_REGION in .env without prompting.",
    )
    parser.add_argument(
        "--if-unhealthy",
        action="store_true",
        help="Only refresh when the gluetun container is running and unhealthy (implies --refresh).",
    )
    return parser.parse_args(argv)


def _check_gluetun_needs_refresh() -> bool | None:
    """Return True when gluetun is running and unhealthy, False to skip, or None on error."""
    inspect = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.State.Status}}:{{if .State.Health}}{{.State.Health.Status}}{{end}}",
            "gluetun",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if inspect.returncode != 0:
        err = inspect.stderr.strip()
        # Skip cleanly if the stack is stopped/removed rather than restarting it unexpectedly.
        if "No such" in err:
            print("Gluetun container is not created; skipping WireGuard refresh.")
            return False
        print(
            f"Could not inspect gluetun container: {err or 'docker inspect failed'}",
            file=sys.stderr,
        )
        return None

    state = inspect.stdout.strip()
    if state == "running:unhealthy":
        return True
    print(f"Gluetun state is {state or 'unknown'}; skipping WireGuard refresh.")
    return False


def main(argv: list[str] | None = None) -> int:
    """Switch PIA regions interactively or refresh WireGuard for the configured region."""
    args = _parse_args([] if argv is None else argv)
    refresh_mode = args.refresh or args.if_unhealthy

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

    if args.if_unhealthy:
        needs_refresh = _check_gluetun_needs_refresh()
        if needs_refresh is None:
            _notify_unhealthy_failure(
                True, "Could not inspect the gluetun container during --if-unhealthy check."
            )
            return 1
        if not needs_refresh:
            return 0

    if refresh_mode:
        region = env_lib.read_env_var(env_path, "VPN_REGION")
        if not region or not vpn_lib.is_valid_wireguard_region(region):
            print(
                "VPN_REGION in .env is missing or invalid for WireGuard; "
                "run ./change_vpn.py interactively.",
                file=sys.stderr,
            )
            _notify_unhealthy_failure(
                args.if_unhealthy, "VPN_REGION in .env is missing or invalid for WireGuard."
            )
            return 1
    else:
        # Prompt before modifying .env or restarting containers so cancelling is a no-op.
        region = vpn_lib.select_vpn_region()
        if region is None:
            print("VPN region change cancelled.")
            return 0

    pia_username = env_lib.read_env_var(env_path, "PIAUNAME")
    pia_password = env_lib.read_env_var(env_path, "PIAPASS")
    if not pia_username or not pia_password:
        print("PIA credentials are missing from .env; run ./mediabox.py first.", file=sys.stderr)
        _notify_unhealthy_failure(args.if_unhealthy, "PIA credentials are missing from .env.")
        return 1
    try:
        vpn_lib.configure_pia_wireguard(Path("gluetun"), pia_username, pia_password, region)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not configure PIA WireGuard: {exc}", file=sys.stderr)
        _notify_unhealthy_failure(
            args.if_unhealthy, f"Could not refresh PIA WireGuard for {region}: {exc}"
        )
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
    if result.returncode != 0:
        _notify_unhealthy_failure(
            args.if_unhealthy,
            f"docker compose recreate failed for Gluetun stack (exit {result.returncode}).",
        )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
