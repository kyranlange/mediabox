#!/usr/bin/env python3
"""Mediabox initial setup and non-destructive upgrade runner."""

from __future__ import annotations

import getpass
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from lib import env as env_lib
from lib import system as sys_lib
from lib import vpn as vpn_lib

REPO_ROOT = Path(__file__).resolve().parent
LOCAL_USERNAME = "mediabox"

ENV_HEADER = """\
###  ------------------------------------------------
###  M E D I A B O X   C O N F I G   S E T T I N G S
###  ------------------------------------------------
###  The values configured here are applied during
###  $ docker compose up
###  -----------------------------------------------
###  DOCKER COMPOSE ENVIRONMENT VARIABLES BEGIN HERE
###  -----------------------------------------------
###"""

SERVICE_DIRS: tuple[str, ...] = (
    "audiobookshelf/metadata",
    "delugevpn/config",
    "glances",
    "gluetun",
    "flaresolverr",
    "historical/env_files",
    "homepage",
    "jackett",
    "jellyfin",
    "kometa-quickstart",
    "lazylibrarian",
    "lidarr",
    "metube",
    "sabnzbdvpn/config",
    "ombi",
    "plex/Library/Application Support/Plex Media Server/Logs",
    "portainer",
    "radarr",
    "sonarr",
    "speedtest",
    "tautulli",
    "wud/store",
)


def _prompt_text(prompt: str, default: str = "") -> str:
    value = input(prompt).strip()
    return value if value else default


def _prompt_media_directories() -> dict[str, str]:
    print(
        "\nIf you already have media directories you want to use, enter their full paths next.\n"
        "Press Enter to let Mediabox create default directories under ./content.\n"
    )
    return {
        "DLDIR": _prompt_text(
            "Where do you store your DOWNLOADS? (full path - /path/to/downloads): "
        ),
        "TVDIR": _prompt_text("Where do you store your TV media? (full path - /path/to/tv): "),
        "MISCDIR": _prompt_text(
            "Where do you store your MISC media? (full path - /path/to/misc): "
        ),
        "MOVIEDIR": _prompt_text(
            "Where do you store your MOVIE media? (full path - /path/to/movies): "
        ),
        "MUSICDIR": _prompt_text(
            "Where do you store your MUSIC media? (full path - /path/to/music): "
        ),
        "BOOKDIR": _prompt_text(
            "Where do you store your BOOK media? (full path - /path/to/books): "
        ),
        "PODCASTDIR": _prompt_text(
            "Where do you store your PODCAST media? (full path - /path/to/podcasts): "
        ),
    }


def _resolve_media_directories(dirs: dict[str, str]) -> dict[str, str]:
    resolved = dict(dirs)
    if not resolved["DLDIR"]:
        Path("content/completed").mkdir(parents=True, exist_ok=True)
        Path("content/incomplete").mkdir(parents=True, exist_ok=True)
        resolved["DLDIR"] = str(REPO_ROOT / "content")
    else:
        Path(resolved["DLDIR"], "completed").mkdir(parents=True, exist_ok=True)
        Path(resolved["DLDIR"], "incomplete").mkdir(parents=True, exist_ok=True)

    defaults = {
        "TVDIR": "content/tv",
        "MISCDIR": "content/misc",
        "MOVIEDIR": "content/movies",
        "MUSICDIR": "content/music",
        "BOOKDIR": "content/books",
        "PODCASTDIR": "content/podcasts",
    }
    for key, rel_path in defaults.items():
        if not resolved[key]:
            target = REPO_ROOT / rel_path
            target.mkdir(parents=True, exist_ok=True)
            if key == "BOOKDIR":
                (target / "audiobooks").mkdir(parents=True, exist_ok=True)
            resolved[key] = str(target)
    return resolved


def _write_mediabox_env(
    env_path: Path,
    managed_values: list[tuple[str, str]],
    extra_lines: list[str],
) -> None:
    """Write .env atomically, preserving any non-managed manual variables."""
    lines = ENV_HEADER.splitlines()
    for key, value in managed_values:
        lines.append(env_lib.format_env_line(key, value))
    if extra_lines:
        lines.append("")
        lines.append("### Preserved custom environment variables")
        lines.extend(extra_lines)

    # WUD bind-mounts ./.env:/opt/mediabox/.env:ro, so preserve existing .env
    # permissions on upgrade rather than forcing a mode WUD may not read.
    env_lib.write_env_lines(env_path, lines)


def _archive_legacy_backups() -> None:
    dest = Path("historical/env_files")
    dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("20*.env", "historical/20*.env"):
        for candidate in Path(".").glob(pattern):
            if candidate.is_file():
                shutil.move(str(candidate), str(dest / candidate.name))


def _docker_quiet(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )


def _configure_post_launch(locip: str, thishost: str, daemonun: str, daemonpass: str) -> int:
    print("Configuring Deluge, Jackett, and Homepage")
    print("This may take a few minutes...\n")

    core_conf = Path("delugevpn/config/core.conf")
    if not vpn_lib.wait_for_file(core_conf, timeout=120.0):
        print(
            "Timed out waiting for delugevpn/config/core.conf. "
            "Check 'docker compose logs gluetun deluge'.",
            file=sys.stderr,
        )
        return 1

    _docker_quiet(["stop", "deluge"])
    Path("delugevpn/config/core.conf~").unlink(missing_ok=True)
    core_text = core_conf.read_text(encoding="utf-8")
    core_text = core_text.replace('"allow_remote": false,', '"allow_remote": true,')
    core_text = core_text.replace('"move_completed": false,', '"move_completed": true,')
    core_conf.write_text(core_text, encoding="utf-8")
    _docker_quiet(["start", "deluge"])

    jackett_conf = Path("jackett/Jackett/ServerConfig.json")
    while not jackett_conf.is_file():
        time.sleep(1)
    _docker_quiet(["stop", "jackett"])
    jackett_text = jackett_conf.read_text(encoding="utf-8")
    jackett_text = re.sub(
        r'"FlareSolverrUrl": ".*",',
        f'"FlareSolverrUrl": "http://{locip}:8191",',
        jackett_text,
    )
    jackett_conf.write_text(jackett_text, encoding="utf-8")
    _docker_quiet(["start", "jackett"])

    auth_file = Path("delugevpn/config/auth")
    with auth_file.open("a", encoding="utf-8") as handle:
        handle.write(f"{daemonun}:{daemonpass}:10\n")

    homepage_services = Path("homepage/services.yaml")
    while not homepage_services.is_file():
        time.sleep(1)
    _docker_quiet(["stop", "homepage"])
    for filename in ("services.yaml", "settings.yaml", "docker.yaml", "bookmarks.yaml"):
        shutil.copyfile(Path("prep") / filename, Path("homepage") / filename)

    for target_name, replacements in (
        ("services.yaml", (("locip", locip), ("daemonpass", daemonpass))),
        ("docker.yaml", (("locip", locip),)),
        ("settings.yaml", (("thishost", thishost),)),
    ):
        target_path = Path("homepage") / target_name
        content = target_path.read_text(encoding="utf-8")
        for old, new in replacements:
            content = content.replace(old, new)
        target_path.write_text(content, encoding="utf-8")

    _docker_quiet(["start", "homepage"])
    return 0


def main() -> int:
    os.chdir(REPO_ROOT)

    if os.geteuid() == 0:
        print("Please do not run this script as root or using sudo", file=sys.stderr)
        return 1

    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        print(
            "The user does not exist; execute below commands to create and try again:\n"
            "  > sudo adduser --no-create-home --shell /bin/false --group --system mediabox\n"
            "  > sudo usermod -aG docker mediabox",
            file=sys.stderr,
        )
        return 1

    compose_check = subprocess.run(["docker", "compose", "version"], check=False)
    if compose_check.returncode != 0:
        print(
            "The Docker Compose plugin is required. Install it with your package manager and try again.",
            file=sys.stderr,
        )
        return 1

    env_path = Path(".env")
    is_upgrade = env_path.is_file()

    # Read existing values and preserve any manual/extra variables (e.g. APP_KEY).
    extra_env_lines = env_lib.collect_extra_env_lines(env_path) if is_upgrade else []
    daemonun = env_lib.read_env_var(env_path, "CPDAEMONUN") or ""
    daemonpass = env_lib.read_env_var(env_path, "CPDAEMONPASS") or ""
    piauname = env_lib.read_env_var(env_path, "PIAUNAME") or ""
    piapass = env_lib.read_env_var(env_path, "PIAPASS") or ""
    pmstag = env_lib.read_env_var(env_path, "PMSTAG") or ""
    pmstoken = env_lib.read_env_var(env_path, "PMSTOKEN") or ""
    vpnregion = env_lib.read_env_var(env_path, "VPN_REGION") or ""
    dirs = {
        key: env_lib.read_env_var(env_path, key) or ""
        for key in ("DLDIR", "TVDIR", "MISCDIR", "MOVIEDIR", "MUSICDIR", "BOOKDIR", "PODCASTDIR")
    }

    change_dirs = not is_upgrade
    change_pms = not is_upgrade
    change_pia = not is_upgrade
    change_vpn = not is_upgrade

    if is_upgrade:
        print("Existing .env detected; reviewing current Mediabox configuration.\n")
        print("These are the Media Directory paths currently configured:")
        print(f"  DOWNLOAD Directory:   {dirs['DLDIR']}")
        print(f"  TV Directory:         {dirs['TVDIR']}")
        print(f"  MISC Directory:       {dirs['MISCDIR']}")
        print(f"  MOVIE Directory:      {dirs['MOVIEDIR']}")
        print(f"  MUSIC Directory:      {dirs['MUSICDIR']}")
        print(f"  BOOK Directory:       {dirs['BOOKDIR']}")
        print(f"  AUDIO BOOK Directory: {dirs['BOOKDIR']}/Audio Books")
        print(f"  PODCAST Directory:    {dirs['PODCASTDIR']}\n")
        change_dirs = not sys_lib.prompt_yes_no("Are these directories still correct?", default=True)

        if not change_dirs and not dirs["PODCASTDIR"]:
            dirs["PODCASTDIR"] = _prompt_text(
                "PODCASTDIR is not set. Where do you store your PODCAST media? "
                "(full path, or press Enter for ./content/podcasts): "
            )

        print(f"\nYour PLEX Release Type is: {pmstag or '(unset)'}")
        change_pms = sys_lib.prompt_yes_no(
            "Do you need to change your PLEX Release Type?", default=False
        )
        change_pia = sys_lib.prompt_yes_no(
            "Do you need to change your PIA Credentials?", default=False
        )
        if vpnregion:
            print(f"\nYour PIA VPN Region is: {vpnregion}")
            change_vpn = sys_lib.prompt_yes_no(
                "Do you need to change your PIA VPN Region?", default=False
            )
        else:
            change_vpn = True

    if change_pia or not piauname:
        piauname = input("What is your PIA Username?: ").strip()
        piapass = getpass.getpass("What is your PIA Password? (Will not be echoed): ")
        print()

    if change_pms or not pmstag:
        pmstag = _prompt_text(
            "Which PLEX release do you want to run? By default 'public' will be used. "
            "(latest, public, plexpass): ",
            default="public",
        )
        pmstoken = _prompt_text(
            "If you have PLEXPASS what is your Claim Token from https://www.plex.tv/claim/ (Optional): "
        )

    if change_dirs:
        dirs = _prompt_media_directories()

    if not daemonun:
        print(
            "You need to set a username and password for programs to access\n"
            "the Deluge daemon."
        )
        daemonun = input("What would you like to use as the access username?: ").strip()
        daemonpass = getpass.getpass(
            "What would you like to use as the access password? (Will not be echoed): "
        )
        print()

    # Validate/create WUD and Gluetun secret files and resolve VPN region BEFORE
    # stopping the running stack or backing up .env so cancellation leaves state intact.
    try:
        env_lib.ensure_wud_env(Path("wud"))
        vpn_lib.ensure_gluetun_env(Path("gluetun"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if change_vpn or not vpnregion:
        selected = vpn_lib.select_vpn_region()
        if selected is None:
            print("A PIA VPN region is required to continue.", file=sys.stderr)
            return 1
        vpnregion = selected

    # Detect host parameters before touching running containers or .env.
    docker_grp = sys_lib.get_group_gid("docker")
    render_grp = sys_lib.get_group_gid("render")
    video_grp = sys_lib.get_group_gid("video")
    thishost = socket.gethostname()
    try:
        locip, lannet = sys_lib.detect_primary_ipv4_and_cidr()
        time_zone = sys_lib.detect_timezone()
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if is_upgrade:
        print("\nStopping current Mediabox containers...\n")
        stop_proc = subprocess.run(["docker", "compose", "stop"], check=False)
        if stop_proc.returncode != 0:
            print(
                "Warning: 'docker compose stop' exited with a non-zero status; "
                "continuing with upgrade.",
                file=sys.stderr,
            )
        backup_dir = Path("historical/env_files")
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H:%M:%S")
        shutil.copy2(env_path, backup_dir / f"{stamp}.env")

    dirs = _resolve_media_directories(dirs)
    for rel_dir in SERVICE_DIRS:
        Path(rel_dir).mkdir(parents=True, exist_ok=True)

    print("Creating the .env file with the values we have gathered\n")
    managed_values = [
        ("LOCALUSER", LOCAL_USERNAME),
        ("HOSTNAME", thishost),
        ("IP_ADDRESS", locip),
        ("PUID", str(puid)),
        ("PGID", str(pgid)),
        ("DOCKERGRP", "" if docker_grp is None else str(docker_grp)),
        ("RENDERGRP", "" if render_grp is None else str(render_grp)),
        ("VIDEOGRP", "" if video_grp is None else str(video_grp)),
        ("PWD", str(REPO_ROOT)),
        ("DLDIR", dirs["DLDIR"]),
        ("TVDIR", dirs["TVDIR"]),
        ("MISCDIR", dirs["MISCDIR"]),
        ("MOVIEDIR", dirs["MOVIEDIR"]),
        ("MUSICDIR", dirs["MUSICDIR"]),
        ("BOOKDIR", dirs["BOOKDIR"]),
        ("PODCASTDIR", dirs["PODCASTDIR"]),
        ("PIAUNAME", piauname),
        ("PIAPASS", piapass),
        ("CIDR_ADDRESS", lannet),
        ("TZ", time_zone),
        ("PMSTAG", pmstag),
        ("PMSTOKEN", pmstoken),
        ("VPN_REGION", vpnregion),
        ("CPDAEMONUN", daemonun),
        ("CPDAEMONPASS", daemonpass),
    ]
    _write_mediabox_env(env_path, managed_values, extra_env_lines)
    print(".env file creation complete\n")

    _archive_legacy_backups()

    # Adjust for removal of Muximux and archived binhex VPN containers.
    _docker_quiet(["rm", "-f", "muximux"])
    muximux_dir = Path("muximux")
    if muximux_dir.is_dir():
        shutil.move(str(muximux_dir), "historical/muximux")
    _docker_quiet(["rm", "-f", "delugevpn", "sabnzbdvpn"])

    print("The containers will now be pulled and launched")
    print("This may take a while depending on your download speed")
    input("Press Enter to continue... ")
    print()

    up_proc = subprocess.run(["docker", "compose", "up", "-d", "--remove-orphans"], check=False)
    if up_proc.returncode != 0:
        print(
            "Failed to start Mediabox containers. Check 'docker compose logs gluetun' for VPN errors.",
            file=sys.stderr,
        )
        return 1
    print()

    rc = _configure_post_launch(locip, thishost, daemonun, daemonpass)
    if rc != 0:
        return rc

    print("Setup Complete - Open a browser and go to:\n")
    print(f"http://{locip}\nOR http://{thishost} If you have appropriate DNS configured.\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.", file=sys.stderr)
        raise SystemExit(1)
