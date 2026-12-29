#!/usr/bin/env python3
"""Configure a Linux desktop/laptop Syncthing client to sync photos with Mediabox.

Runs as the local user (never root), never installs system packages, creates
.stignore before touching Syncthing, enables the user systemd service, adds
the Mediabox NAS device with direct LAN addresses, and registers the Photos
(Send & Receive) and Immich Library (Receive Only) folders with staggered
versioning and blank encryption passwords.
"""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from lib import discovery
from lib import syncthing as syncthing_lib

DEFAULT_GUI_URL = "http://127.0.0.1:8384"
CONFIG_WAIT_TIMEOUT = 15.0
CONFIG_WAIT_INTERVAL = 0.5
GUI_WAIT_TIMEOUT = 30.0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse CLI arguments for setup_syncthing_client.py."""
    parser = argparse.ArgumentParser(
        description=(
            "Configure local Linux Syncthing to sync Photos and Immich Library with Mediabox."
        )
    )
    parser.add_argument(
        "--gui-url",
        default=DEFAULT_GUI_URL,
        help=f"Local Syncthing GUI URL (default: {DEFAULT_GUI_URL}).",
    )
    return parser.parse_args(argv)


def _validate_nas_host(raw: str) -> str:
    """Validate a NAS IP address or hostname (without scheme, path, or port)."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("NAS IP or hostname cannot be empty.")
    if any(
        ch.isspace() or ch in ("/", "\\", "@", ":") or ord(ch) < 32 or ord(ch) == 127
        for ch in cleaned
    ):
        raise ValueError("Enter only the NAS IP or hostname (no http:// prefix, port, or spaces).")
    return cleaned


def _prompt_nas_host() -> str:
    """Prompt until a valid NAS IP address or hostname is entered."""
    while True:
        raw = input("Mediabox NAS IP address or hostname (e.g. 192.168.1.50): ")
        try:
            return _validate_nas_host(raw)
        except ValueError as exc:
            print(f"Invalid NAS address: {exc}", file=sys.stderr)


def _prompt_nas_device_id() -> str:
    """Prompt until a valid Syncthing Device ID is entered."""
    while True:
        raw = input("Mediabox NAS Syncthing Device ID (Actions -> Show ID on NAS): ")
        try:
            return syncthing_lib.validate_device_id(raw)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)


def _prompt_optional_folder(prompt: str, default: Path) -> Path | None:
    """Prompt for a local folder path, accepting Enter for default or 'none' to skip."""
    while True:
        raw = input(f"{prompt} [{default}] (or 'none' to skip): ").strip()
        if not raw:
            candidate = default
        elif raw.lower() == "none":
            return None
        else:
            candidate = Path(raw).expanduser()
        if candidate.is_symlink():
            print(f"Refusing symlink folder path: {candidate}", file=sys.stderr)
            continue
        return candidate.resolve()


def _paths_overlap(first: Path, second: Path) -> bool:
    """Return True when two resolved paths are equal or one contains the other."""
    return first == second or first in second.parents or second in first.parents


def _candidate_config_paths() -> list[Path]:
    """Return local Syncthing config.xml locations in XDG state/config priority order."""
    home = Path.home()
    candidates: list[Path] = []
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state and Path(xdg_state).is_absolute():
        candidates.append(Path(xdg_state) / "syncthing" / "config.xml")
    candidates.append(home / ".local" / "state" / "syncthing" / "config.xml")
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config and Path(xdg_config).is_absolute():
        candidates.append(Path(xdg_config) / "syncthing" / "config.xml")
    candidates.append(home / ".config" / "syncthing" / "config.xml")
    # Preserve order while removing duplicates when XDG_* matches the default path.
    deduped: list[Path] = []
    for path in candidates:
        if path not in deduped:
            deduped.append(path)
    return deduped


def _read_regular_text(path: Path) -> str:
    """Read a bounded regular file without following symlinks."""
    if path.is_symlink():
        raise RuntimeError(f"Refusing symlink Syncthing config: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeError(f"Refusing symlink Syncthing config: {path}") from exc
        raise
    with os.fdopen(fd, "rb") as handle:
        raw = handle.read(discovery.MAX_CONFIG_BYTES + 1)
    if len(raw) > discovery.MAX_CONFIG_BYTES:
        raise RuntimeError(f"Syncthing config exceeds maximum allowed size: {path}")
    return raw.decode("utf-8", errors="replace")


def _wait_for_local_api_key(
    *,
    timeout: float = CONFIG_WAIT_TIMEOUT,
    poll_interval: float = CONFIG_WAIT_INTERVAL,
) -> str:
    """Wait for local Syncthing config.xml and extract its GUI API key."""
    deadline = time.monotonic() + max(0.0, timeout)
    candidates = _candidate_config_paths()
    while True:
        for cfg_path in candidates:
            if cfg_path.is_symlink():
                raise RuntimeError(f"Refusing symlink Syncthing config: {cfg_path}")
            if cfg_path.is_file():
                api_key = discovery.parse_syncthing_api_key(_read_regular_text(cfg_path))
                if api_key:
                    return api_key
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            checked = ", ".join(str(p) for p in candidates)
            raise RuntimeError(
                f"Could not find local Syncthing API key in {checked}. "
                "Start Syncthing once and retry."
            )
        time.sleep(min(poll_interval, remaining))


def _enable_user_syncthing_service() -> None:
    """Enable and start the systemd user syncthing.service when systemctl is available."""
    if not shutil.which("systemctl"):
        print(
            "Note: systemctl not found; ensure Syncthing is running before syncing.",
            file=sys.stderr,
        )
        return
    proc = subprocess.run(
        ["systemctl", "--user", "enable", "--now", "syncthing.service"],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        print(
            f"Warning: 'systemctl --user enable --now syncthing.service' failed ({detail}). "
            "Continuing in case Syncthing is already running.",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    """Run the interactive Linux Syncthing laptop setup helper."""
    if os.geteuid() == 0:
        print(
            "Error: run setup_syncthing_client.py as your regular user, not as root/sudo.",
            file=sys.stderr,
        )
        return 1

    args = _parse_args(argv)
    try:
        gui_url = syncthing_lib.validate_base_url(args.gui_url)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not shutil.which("syncthing"):
        print(
            "Error: 'syncthing' is not installed on this machine.\n"
            "Install it with your package manager, then re-run this script:\n"
            "  Arch / EndeavourOS: sudo pacman -S syncthing\n"
            "  Debian / Ubuntu:    sudo apt install syncthing\n"
            "  Fedora:             sudo dnf install syncthing",
            file=sys.stderr,
        )
        return 1

    try:
        nas_host = _prompt_nas_host()
        nas_device_id = _prompt_nas_device_id()
        nas_name = input("Friendly name for your NAS [mediabox]: ").strip() or "mediabox"
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in nas_name):
            print("Error: NAS device name cannot contain control characters.", file=sys.stderr)
            return 1

        home = Path.home()
        photos_dir = _prompt_optional_folder(
            "Local Photos folder (Send & Receive)",
            home / "Pictures" / "Photos",
        )
        immich_dir = _prompt_optional_folder(
            "Local Immich mobile mirror folder (Receive Only)",
            home / "Pictures" / "Immich_Mobile",
        )
    except (KeyboardInterrupt, EOFError):
        print("\nSetup cancelled.", file=sys.stderr)
        return 1

    if photos_dir is None and immich_dir is None:
        print("No folders selected; nothing to configure.", file=sys.stderr)
        return 1
    if photos_dir is not None and immich_dir is not None and _paths_overlap(photos_dir, immich_dir):
        print(
            "Error: Photos and Immich mobile folders must not overlap.",
            file=sys.stderr,
        )
        return 1

    # Create local folders and .stignore BEFORE enabling or configuring Syncthing so
    # local databases and trash are excluded from the very first folder scan.
    try:
        if photos_dir is not None:
            photos_dir.mkdir(parents=True, exist_ok=True)
            if syncthing_lib.ensure_stignore(photos_dir):
                print(f"Created {photos_dir / '.stignore'}.")
            else:
                print(f"Kept existing {photos_dir / '.stignore'}.")
        if immich_dir is not None:
            immich_dir.mkdir(parents=True, exist_ok=True)
    except (RuntimeError, OSError) as exc:
        print(f"Error preparing local photo directories: {exc}", file=sys.stderr)
        return 1

    _enable_user_syncthing_service()

    try:
        api_key = _wait_for_local_api_key()
        gui_cfg = syncthing_lib.wait_for_gui_config(gui_url, api_key, timeout=GUI_WAIT_TIMEOUT)
        if gui_cfg is None:
            print(
                f"Error: local Syncthing GUI did not respond at {gui_url}. "
                "Check 'systemctl --user status syncthing.service'.",
                file=sys.stderr,
            )
            return 1

        status = syncthing_lib.get_system_status(gui_url, api_key)
        laptop_id = str(status.get("myID", "")).strip()

        nas_addresses = [
            "dynamic",
            f"tcp://{nas_host}:22000",
            f"quic://{nas_host}:22000",
        ]
        dev_created = syncthing_lib.ensure_device(
            gui_url,
            api_key,
            nas_device_id,
            nas_name,
            addresses=nas_addresses,
        )
        print(
            f"{'Added' if dev_created else 'Kept existing'} NAS device '{nas_name}' "
            f"with LAN addresses ({nas_host}:22000)."
        )

        configured_labels: list[str] = []
        if photos_dir is not None:
            created = syncthing_lib.ensure_folder(
                gui_url,
                api_key,
                folder_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                label=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL,
                path=str(photos_dir),
                folder_type="sendreceive",
                staggered_max_age_days=syncthing_lib.DEFAULT_STAGGERED_MAX_AGE_DAYS,
                device_ids=[nas_device_id],
            )
            configured_labels.append(syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL)
            print(
                f"{'Added' if created else 'Kept existing'} folder "
                f"'{syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL}' ({photos_dir}, Send & Receive)."
            )

        if immich_dir is not None:
            created = syncthing_lib.ensure_folder(
                gui_url,
                api_key,
                folder_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
                label=syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL,
                path=str(immich_dir),
                folder_type="receiveonly",
                staggered_max_age_days=syncthing_lib.DEFAULT_STAGGERED_MAX_AGE_DAYS,
                device_ids=[nas_device_id],
            )
            configured_labels.append(syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL)
            print(
                f"{'Added' if created else 'Kept existing'} folder "
                f"'{syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL}' ({immich_dir}, Receive Only)."
            )
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Error configuring local Syncthing: {exc}", file=sys.stderr)
        return 1

    print("\nLocal Syncthing is configured. Finish pairing on the Mediabox NAS:")
    if laptop_id:
        print(f"  1. This laptop's Device ID: {laptop_id}")
    print(f"  2. Open NAS Syncthing at http://{nas_host}:8384 and accept this laptop.")
    print(
        f"  3. Share {', '.join(configured_labels)} with this laptop under each folder's "
        "Edit -> Sharing tab."
    )
    print(
        "  4. Leave Encryption Password completely blank (browser password managers often "
        "autofill it, which causes 'Failed to verify encryption consistency')."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
