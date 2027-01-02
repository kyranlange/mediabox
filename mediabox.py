#!/usr/bin/env python3
"""Mediabox initial setup and non-destructive upgrade runner."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import shutil
import socket
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from lib import doctor as doctor_lib
from lib import dozzle as dozzle_lib
from lib import env as env_lib
from lib import homepage as homepage_lib
from lib import immich as immich_lib
from lib import migrate
from lib import plex as plex_lib
from lib import prompts as prompts_lib
from lib import provision as provision_lib
from lib import recyclarr as recyclarr_lib
from lib import storage as storage_lib
from lib import system as sys_lib
from lib import vpn as vpn_lib

REPO_ROOT = Path(__file__).resolve().parent
LOCAL_USERNAME = storage_lib.LOCAL_USERNAME
API_DISCOVERY_WAIT_TIMEOUT = 20.0
BESZEL_KEY_WAIT_TIMEOUT = 20.0
IMMICH_READY_WAIT_TIMEOUT = 120.0
NTFY_READY_WAIT_TIMEOUT = 20.0
SYNCTHING_READY_WAIT_TIMEOUT = 30.0
ENV_HEADER = storage_lib.ENV_HEADER
SERVICE_DIRS = storage_lib.SERVICE_DIRS


def _prompt_media_dir_path(
    prompt: str,
    *,
    default: str = "",
    browse_start: Path | None = None,
    allow_new: bool = True,
) -> str:
    return prompts_lib.prompt_media_dir_path(
        prompt, default=default, browse_start=browse_start, allow_new=allow_new
    )


def _prompt_media_directories(existing: dict[str, str] | None = None) -> dict[str, str]:
    return prompts_lib.prompt_media_directories(repo_root=REPO_ROOT, existing=existing)


def _prompt_deluge_credentials() -> tuple[str, str]:
    return prompts_lib.prompt_deluge_credentials()


def _prompt_dozzle_credentials() -> tuple[str, str]:
    return prompts_lib.prompt_dozzle_credentials()


def _prompt_kometa_tokens() -> dict[str, str]:
    return prompts_lib.prompt_kometa_tokens()


def _prompt_immich_import_source(
    photo_dir: str,
    *,
    caller_cwd: Path,
    external_photo_dir: str = "",
) -> Path | None:
    return prompts_lib.prompt_immich_import_source(
        photo_dir,
        repo_root=REPO_ROOT,
        caller_cwd=caller_cwd,
        external_photo_dir=external_photo_dir,
    )


def _safe_mkdir(path: Path) -> None:
    storage_lib.safe_mkdir(path)


def _resolve_media_directories(
    dirs: dict[str, str], *, skip_backrest_mkdir: bool = False
) -> dict[str, str]:
    return storage_lib.resolve_media_directories(
        dirs, repo_root=REPO_ROOT, skip_backrest_mkdir=skip_backrest_mkdir
    )


def _resolve_compose_file(
    render_grp: int | None,
    video_grp: int | None,
    *,
    existing_compose_file: str = "",
    external_photo_dir: str = "",
    media_root: str = "",
    backrest_repos_dir: str = "",
    dri_path: Path = Path("/dev/dri"),
    override_path: Path = Path("docker-compose.override.yml"),
) -> str | None:
    return storage_lib.resolve_compose_file(
        render_grp,
        video_grp,
        existing_compose_file=existing_compose_file,
        external_photo_dir=external_photo_dir,
        media_root=media_root,
        backrest_repos_dir=backrest_repos_dir,
        dri_path=dri_path,
        override_path=override_path,
    )


def _prepare_immich_permissions(
    puid: int, pgid: int, photo_dir: str, *, media_root: str = ""
) -> None:
    storage_lib.prepare_container_permissions(puid, pgid, photo_dir, media_root=media_root)


def _warn_container_permissions(
    puid: int,
    pgid: int,
    book_dir: str,
    photo_dir: str,
    *,
    external_photo_dir: str = "",
    podcast_dir: str = "",
    dl_dir: str = "",
    media_root: str = "",
    backrest_repos_dir: str = "",
) -> None:
    storage_lib.warn_container_permissions(
        puid,
        pgid,
        book_dir,
        photo_dir,
        local_username=LOCAL_USERNAME,
        external_photo_dir=external_photo_dir,
        podcast_dir=podcast_dir,
        dl_dir=dl_dir,
        media_root=media_root,
        backrest_repos_dir=backrest_repos_dir,
    )


def _check_unchanged_immich_photodir_mounted(
    old_photo_dir: str,
    new_photo_dir: str,
    *,
    postgres_dir: Path = Path("immich/postgres"),
) -> bool:
    return storage_lib.check_unchanged_immich_photodir_mounted(
        old_photo_dir, new_photo_dir, postgres_dir=postgres_dir
    )


def _check_unchanged_backrest_repos_mounted(old_repos_dir: str, new_repos_dir: str) -> bool:
    return storage_lib.check_unchanged_backrest_repos_mounted(old_repos_dir, new_repos_dir)


def _handle_immich_photodir_change(
    old_photo_dir: str,
    new_photo_dir: str,
    *,
    postgres_dir: Path = Path("immich/postgres"),
    puid: int,
    pgid: int,
) -> bool:
    return storage_lib.handle_immich_photodir_change(
        old_photo_dir, new_photo_dir, postgres_dir=postgres_dir, puid=puid, pgid=pgid
    )


def _docker_service_cmd(action: str, container: str) -> bool:
    return provision_lib.docker_service_cmd(action, container)


def _sync_homepage_configs(locip: str, thishost: str, puid: int, pgid: int) -> bool:
    return provision_lib.sync_homepage_configs(locip, thishost, puid, pgid)


def _provision_immich_homepage_key(
    locip: str,
    *,
    creds_out: dict[str, str] | None = None,
    status_out: dict[str, bool] | None = None,
) -> str | None:
    return provision_lib.provision_immich_homepage_key(
        locip,
        ready_timeout=IMMICH_READY_WAIT_TIMEOUT,
        creds_out=creds_out,
        status_out=status_out,
    )


def _prompt_immich_photo_import(
    locip: str,
    *,
    photo_dir: str,
    external_photo_dir: str = "",
    cli_version: str = immich_lib.DEFAULT_IMMICH_CLI_VERSION,
    creds: dict[str, str] | None = None,
    source_path: str | None = None,
    caller_cwd: Path | None = None,
    fatal_on_error: bool | None = None,
) -> int:
    return provision_lib.prompt_immich_photo_import(
        locip,
        repo_root=REPO_ROOT,
        photo_dir=photo_dir,
        external_photo_dir=external_photo_dir,
        cli_version=cli_version,
        creds=creds,
        source_path=source_path,
        caller_cwd=caller_cwd,
        fatal_on_error=fatal_on_error,
    )


def _configure_post_launch(
    locip: str,
    daemonun: str,
    daemonpass: str,
    is_upgrade: bool,
    puid: int,
    pgid: int,
    plex_url: str = "",
    plex_is_https: bool = False,
    photo_dir: str = "",
    external_photo_dir: str = "",
    previous_external_photo_dir: str = "",
    external_exclusions: tuple[str, ...] | None = None,
    cli_version: str = immich_lib.DEFAULT_IMMICH_CLI_VERSION,
    caller_cwd: Path | None = None,
    import_source: Path | None = None,
    prompt_import_if_unset: bool = True,
    unified_media: bool = False,
    backrest_repos_dir: str = "",
) -> int:
    return provision_lib.configure_post_launch(
        locip,
        daemonun,
        daemonpass,
        is_upgrade,
        puid,
        pgid,
        repo_root=REPO_ROOT,
        local_username=LOCAL_USERNAME,
        api_discovery_wait_timeout=API_DISCOVERY_WAIT_TIMEOUT,
        beszel_key_wait_timeout=BESZEL_KEY_WAIT_TIMEOUT,
        immich_ready_wait_timeout=IMMICH_READY_WAIT_TIMEOUT,
        ntfy_ready_wait_timeout=NTFY_READY_WAIT_TIMEOUT,
        syncthing_ready_wait_timeout=SYNCTHING_READY_WAIT_TIMEOUT,
        docker_service_cmd_fn=_docker_service_cmd,
        plex_url=plex_url,
        plex_is_https=plex_is_https,
        photo_dir=photo_dir,
        external_photo_dir=external_photo_dir,
        previous_external_photo_dir=previous_external_photo_dir,
        external_exclusions=external_exclusions,
        cli_version=cli_version,
        caller_cwd=caller_cwd,
        import_source=import_source,
        prompt_import_if_unset=prompt_import_if_unset,
        unified_media=unified_media,
        backrest_repos_dir=backrest_repos_dir,
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse optional CLI arguments for mediabox.py."""
    parser = argparse.ArgumentParser(
        description="Mediabox initial setup, upgrade runner, and Immich photo import helper."
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help=(
            "Run a read-only audit of secret permissions, mount writability, Gluetun "
            "health, WUD overlay safety, disk space, and stale legacy items without "
            "stopping containers."
        ),
    )
    parser.add_argument(
        "--sync-homepage",
        action="store_true",
        help=(
            "Re-render prep/*.yaml into homepage/ using 3-way merge and restart only "
            "the homepage container without stopping the stack."
        ),
    )
    parser.add_argument(
        "--discover-keys",
        action="store_true",
        help=(
            "Auto-discover missing service API keys and backfill homepage/.env, "
            "plex-meta-manager/config.yml, and recyclarr/config/secrets.yml without "
            "stopping the stack."
        ),
    )
    parser.add_argument(
        "--set-dozzle-login",
        action="store_true",
        help=(
            "Set or rotate the Dozzle Web UI login (dozzle/users.yml) and recreate "
            "only dozzle without stopping the stack."
        ),
    )
    parser.add_argument(
        "--import-immich",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help=(
            "Import an existing photo directory into a running Immich instance via "
            "immich-cli without stopping or reconfiguring containers."
        ),
    )
    return parser.parse_args(argv)


def _run_standalone_immich_import(source_arg: str, *, caller_cwd: Path) -> int:
    """Import photos into an already-running Immich instance without touching the stack."""
    env_path = Path(".env")
    if not env_path.is_file():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
        return 1

    configured_ip = (env_lib.read_env_var(env_path, "IP_ADDRESS") or "").strip()
    if not configured_ip:
        print("IP_ADDRESS is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1
    try:
        locip, _lannet = sys_lib.detect_primary_ipv4_and_cidr()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not detect the host IPv4 address ({exc}).", file=sys.stderr)
        return 1
    if configured_ip != locip:
        print(
            f"IP_ADDRESS in .env ({configured_ip}) no longer matches the host's current "
            f"primary IPv4 address ({locip}); run './mediabox.sh' before importing.",
            file=sys.stderr,
        )
        return 1

    photo_dir = (env_lib.read_env_var(env_path, "PHOTODIR") or "").strip()
    if not photo_dir:
        print("PHOTODIR is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1
    external_photo_dir = (env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_PHOTODIR") or "").strip()

    cli_version = (
        env_lib.read_env_var(env_path, "IMMICH_CLI_VERSION")
        or immich_lib.DEFAULT_IMMICH_CLI_VERSION
    ).strip()

    base_url = f"http://{locip}:2283"
    try:
        cfg = immich_lib.wait_for_immich_ready(base_url, timeout=10.0)
    except ValueError as exc:
        print(f"Invalid IP_ADDRESS in .env ({exc}).", file=sys.stderr)
        return 1
    if cfg is None:
        print(
            f"Immich is not reachable at {base_url}. Ensure immich-server is running and try again.",
            file=sys.stderr,
        )
        return 1
    if not cfg.get("isInitialized"):
        print(
            f"Immich has no administrator account yet; create one at {base_url} before importing.",
            file=sys.stderr,
        )
        return 1

    return _prompt_immich_photo_import(
        locip,
        photo_dir=photo_dir,
        external_photo_dir=external_photo_dir,
        cli_version=cli_version,
        source_path=source_arg,
        caller_cwd=caller_cwd,
    )


def _run_doctor() -> int:
    """Run read-only health, security, and permission checks without altering state."""
    puid: int | None
    pgid: int | None
    try:
        puid, pgid = sys_lib.get_user_ids(LOCAL_USERNAME)
    except KeyError:
        puid, pgid = None, None
    results = doctor_lib.run_doctor(REPO_ROOT, uid=puid, gid=pgid)
    print(doctor_lib.format_doctor_report(results))
    return 1 if doctor_lib.has_failures(results) else 0


def _run_sync_homepage() -> int:
    """Re-sync prep/*.yaml into homepage/ and restart only Homepage without stopping the stack."""
    env_path = Path(".env")
    if not env_path.is_file() or env_path.is_symlink():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
        return 1

    locip = (env_lib.read_env_var(env_path, "IP_ADDRESS") or "").strip()
    if not locip:
        print("IP_ADDRESS is missing from .env; run './mediabox.sh' first.", file=sys.stderr)
        return 1
    thishost = (env_lib.read_env_var(env_path, "HOSTNAME") or "").strip() or socket.gethostname()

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

    try:
        if homepage_lib.ensure_homepage_env(Path("homepage")):
            print("Created starter homepage/.env (mode 600) for Homepage widget API keys.")
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not _sync_homepage_configs(locip, thishost, puid, pgid):
        return 1
    if not _docker_service_cmd("restart", "homepage"):
        return 1
    return 0


def _run_discover_keys() -> int:
    """Backfill blank Homepage, Kometa, and Recyclarr API keys without stopping the stack."""
    env_path = Path(".env")
    if not env_path.is_file() or env_path.is_symlink():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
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

    try:
        homepage_lib.ensure_homepage_env(Path("homepage"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    disc_sync = provision_lib.discover_and_sync_api_keys(
        REPO_ROOT,
        puid=puid,
        pgid=pgid,
        wait_timeout=API_DISCOVERY_WAIT_TIMEOUT,
        docker_service_cmd_fn=_docker_service_cmd,
    )
    updated_recyclarr = provision_lib.sync_recyclarr_from_keys(
        disc_sync.discovered_keys, pgid=pgid, run_initial_sync=False
    )
    any_updated = disc_sync.any_updated or bool(updated_recyclarr)

    if disc_sync.homepage_env_changed:
        recreate = subprocess.run(
            ["docker", "compose", "up", "-d", "--force-recreate", "homepage"],
            check=False,
        )
        if recreate.returncode != 0:
            print(
                "Warning: could not recreate homepage to load updated homepage/.env; "
                "run 'docker compose up -d --force-recreate homepage'.",
                file=sys.stderr,
            )

    if not any_updated:
        print("All discoverable API keys are already populated.")
    return 0


def _tighten_dozzle_dir(dozzle_dir: Path, puid: int, pgid: int) -> None:
    """Apply group-writable non-world-accessible permissions on dozzle/ and warn on failure."""
    if not migrate.ensure_dir_group_writable(dozzle_dir, puid, pgid):
        print(
            f"Warning: could not apply group-writable permissions to {dozzle_dir} "
            f"(group {pgid}); run: sudo chgrp mediabox '{dozzle_dir}' && sudo chmod 2770 '{dozzle_dir}'.",
            file=sys.stderr,
        )
    try:
        dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        dir_fd = os.open(dozzle_dir, dir_flags)
        try:
            st = os.fstat(dir_fd)
            if stat.S_ISDIR(st.st_mode):
                mode = stat.S_IMODE(st.st_mode)
                if mode & 0o007:
                    os.fchmod(dir_fd, mode & ~0o007)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        print(
            f"Warning: could not strip world permissions on {dozzle_dir} ({exc}); "
            f"run: sudo chmod 2770 '{dozzle_dir}'.",
            file=sys.stderr,
        )


def _run_set_dozzle_login() -> int:
    """Set or rotate Dozzle's bcrypt login in dozzle/users.yml and recreate only dozzle."""
    env_path = Path(".env")
    if not env_path.is_file() or env_path.is_symlink():
        print("No .env found; run './mediabox.sh' first to initialize Mediabox.", file=sys.stderr)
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

    dozzle_dir = Path("dozzle")
    unwritable = storage_lib.find_unwritable_paths((dozzle_dir,))
    if unwritable:
        listed = ", ".join(str(p) for p in unwritable)
        chown_targets = " ".join(str(p) for p in unwritable)
        print(
            f"Error: cannot write to required directory: {listed}.\n"
            "Fix ownership before re-running:\n"
            f'  sudo chown -R "$USER":"$USER" {chown_targets}',
            file=sys.stderr,
        )
        return 1

    try:
        existing = dozzle_lib.find_dozzle_users_file(dozzle_dir)
        if existing is not None:
            dozzle_lib.check_dozzle_users_file_mode(existing)
        dozzle_lib.check_dozzle_session_secret_path(dozzle_dir)
    except (PermissionError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if existing is not None:
        print(f"Existing Dozzle login file {existing} will be replaced.")

    username, password = _prompt_dozzle_credentials()
    print("Generating Dozzle credentials (first run may pull amir20/dozzle:latest)...")
    try:
        written = dozzle_lib.provision_dozzle_users(
            dozzle_dir, username, password, gid=pgid, overwrite=True
        )
    except (PermissionError, RuntimeError, ValueError, OSError) as exc:
        print(f"Could not configure Dozzle login: {exc}", file=sys.stderr)
        return 1

    _tighten_dozzle_dir(dozzle_dir, puid, pgid)
    try:
        dozzle_lib.invalidate_dozzle_sessions(dozzle_dir)
    except (RuntimeError, OSError) as exc:
        print(f"Could not invalidate existing Dozzle sessions: {exc}", file=sys.stderr)
        return 1

    recreate = subprocess.run(
        ["docker", "compose", "up", "-d", "--force-recreate", "dozzle"],
        check=False,
    )
    if recreate.returncode != 0:
        print(
            "Error: could not recreate dozzle to apply the updated login; "
            "run 'docker compose up -d --force-recreate dozzle'.",
            file=sys.stderr,
        )
        return 1

    print(
        f"Updated Dozzle login in {written}, invalidated existing sessions, and recreated dozzle."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run Mediabox initial setup, upgrade flow, or a standalone subcommand."""
    caller_cwd = Path.cwd()
    os.chdir(REPO_ROOT)

    if os.geteuid() == 0:
        print("Please do not run this script as root or using sudo", file=sys.stderr)
        return 1

    args = _parse_args([] if argv is None else argv)
    selected_modes = [
        flag
        for flag, enabled in (
            ("--doctor", args.doctor),
            ("--sync-homepage", args.sync_homepage),
            ("--discover-keys", args.discover_keys),
            ("--set-dozzle-login", args.set_dozzle_login),
            ("--import-immich", args.import_immich is not None),
        )
        if enabled
    ]
    if len(selected_modes) > 1:
        print(
            f"Cannot combine standalone options: {', '.join(selected_modes)}.",
            file=sys.stderr,
        )
        return 1
    if args.doctor:
        return _run_doctor()
    if args.sync_homepage:
        return _run_sync_homepage()
    if args.discover_keys:
        return _run_discover_keys()
    if args.set_dozzle_login:
        return _run_set_dozzle_login()
    if args.import_immich is not None:
        return _run_standalone_immich_import(args.import_immich, caller_cwd=caller_cwd)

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

    # Read existing values and preserve any manual/extra variables (e.g. LOG_LEVEL).
    extra_env_lines = env_lib.collect_extra_env_lines(env_path) if is_upgrade else []
    existing_compose_file = env_lib.read_env_var(env_path, "COMPOSE_FILE") or ""
    daemonun = env_lib.read_env_var(env_path, "CPDAEMONUN") or ""
    daemonpass = env_lib.read_env_var(env_path, "CPDAEMONPASS") or ""
    piauname = env_lib.read_env_var(env_path, "PIAUNAME") or ""
    piapass = env_lib.read_env_var(env_path, "PIAPASS") or ""
    pmstoken = env_lib.read_env_var(env_path, "PMSTOKEN") or ""
    vpnregion = env_lib.read_env_var(env_path, "VPN_REGION") or ""
    # Preserve any existing Speedtest-Tracker APP_KEY verbatim so its DB stays decryptable.
    app_key = env_lib.read_env_var(env_path, "APP_KEY") or ""
    dirs = {
        key: env_lib.read_env_var(env_path, key) or ""
        for key in (
            "DLDIR",
            "TVDIR",
            "MISCDIR",
            "MOVIEDIR",
            "MUSICDIR",
            "BOOKDIR",
            "PODCASTDIR",
            "PHOTODIR",
            "IMMICH_EXTERNAL_PHOTODIR",
            "MEDIAROOT",
            "BACKREST_REPOS_DIR",
        )
    }

    previous_photodir = dirs["PHOTODIR"]
    previous_external_photodir = dirs["IMMICH_EXTERNAL_PHOTODIR"].strip()
    previous_backrest_repos_dir = dirs["BACKREST_REPOS_DIR"].strip()
    change_dirs = not is_upgrade
    change_pia = not is_upgrade
    change_vpn = not is_upgrade

    if is_upgrade:
        print("Existing .env detected; reviewing current Mediabox configuration.\n")
        print("These are the Media Directory paths currently configured:")
        print(f"  DOWNLOAD Directory:     {dirs['DLDIR']}")
        print(f"  TV Directory:           {dirs['TVDIR']}")
        print(f"  MISC Directory:         {dirs['MISCDIR']}")
        print(f"  MOVIE Directory:        {dirs['MOVIEDIR']}")
        print(f"  MUSIC Directory:        {dirs['MUSICDIR']}")
        print(f"  BOOK Directory:         {dirs['BOOKDIR']}")
        print(f"  AUDIO BOOK Directory:   {dirs['BOOKDIR']}/Audio Books")
        print(f"  PODCAST Directory:      {dirs['PODCASTDIR']}")
        print(f"  PHOTO DATA (Immich):    {dirs['PHOTODIR']}")
        ext_display = dirs["IMMICH_EXTERNAL_PHOTODIR"] or "(not configured)"
        media_root_display = dirs["MEDIAROOT"] or "(not configured)"
        backrest_repos_display = dirs["BACKREST_REPOS_DIR"] or "(not configured)"
        print(f"  EXTERNAL PHOTOS:        {ext_display}")
        print(f"  UNIFIED MEDIA ROOT:     {media_root_display}")
        print(f"  BACKREST REPOS DIR:     {backrest_repos_display}\n")
        change_dirs = not sys_lib.prompt_yes_no(
            "Are these directories still correct?", default=True
        )

        if change_dirs:
            dirs = _prompt_media_directories(existing=dirs)
            change_dirs = False
        else:
            if not dirs["PODCASTDIR"]:
                dirs["PODCASTDIR"] = _prompt_media_dir_path(
                    "PODCASTDIR is not set. Where do you store your PODCAST media? "
                    "(full path, '?' to browse, or Enter for ./content/podcasts): ",
                    browse_start=prompts_lib.infer_browse_start_dir(existing_dirs=dirs),
                )
            if not dirs["PHOTODIR"]:
                dirs["PHOTODIR"] = _prompt_media_dir_path(
                    "PHOTODIR is not set. Where should Immich (photo manager) store its managed "
                    "photo data (separate from existing photo archives; full path, '?' to browse, "
                    "or Enter for ./content/photos): ",
                    browse_start=prompts_lib.infer_browse_start_dir(existing_dirs=dirs),
                )

        change_pia = sys_lib.prompt_yes_no(
            "Do you need to change your PIA Credentials?", default=False
        )
        if vpnregion:
            print(f"\nYour PIA VPN Region is: {vpnregion}")
            if not vpn_lib.is_valid_wireguard_region(vpnregion):
                print("PIA WireGuard requires a single safe region; please choose one.")
                change_vpn = True
            else:
                change_vpn = sys_lib.prompt_yes_no(
                    "Do you need to change your PIA VPN Region (or refresh its WireGuard key)?",
                    default=False,
                )
        else:
            change_vpn = True

    if change_pia or not piauname:
        piauname = input("What is your PIA Username?: ").strip()
        piapass = getpass.getpass("What is your PIA Password? (Will not be echoed): ")
        print()

    if not is_upgrade:
        pmstoken = prompts_lib.prompt_text(
            "Enter your Plex Claim Token from https://www.plex.tv/claim/ (Optional): "
        )

    if not app_key:
        app_key = env_lib.generate_app_key()

    if change_dirs:
        dirs = _prompt_media_directories(existing=dirs)

    if not daemonun or not daemonpass:
        daemonun, daemonpass = _prompt_deluge_credentials()

    kometa_tokens: dict[str, str] = {}
    if not Path("plex-meta-manager/config.yml").exists():
        kometa_tokens = _prompt_kometa_tokens()

    effective_photo_dir = (
        Path(dirs["PHOTODIR"]).expanduser()
        if dirs["PHOTODIR"].strip()
        else REPO_ROOT / "content/photos"
    )
    external_photo_dir = dirs.get("IMMICH_EXTERNAL_PHOTODIR", "").strip()
    if external_photo_dir:
        try:
            validated_ext = immich_lib.validate_external_photo_dir(
                Path(external_photo_dir).expanduser(),
                effective_photo_dir,
                repo_root=REPO_ROOT,
            )
        except ValueError as exc:
            print(f"Error: invalid IMMICH_EXTERNAL_PHOTODIR ({exc}).", file=sys.stderr)
            return 1
        external_photo_dir = str(validated_ext)
        dirs["IMMICH_EXTERNAL_PHOTODIR"] = external_photo_dir
    else:
        dirs["IMMICH_EXTERNAL_PHOTODIR"] = ""

    media_root = dirs.get("MEDIAROOT", "").strip()
    if media_root:
        try:
            validated_media_root = migrate.validate_media_root(
                Path(media_root).expanduser(),
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=Path(external_photo_dir) if external_photo_dir else None,
            )
        except ValueError as exc:
            print(f"Error: invalid MEDIAROOT ({exc}).", file=sys.stderr)
            return 1
        media_root = str(validated_media_root)
        dirs["MEDIAROOT"] = media_root
    else:
        dirs["MEDIAROOT"] = ""

    backrest_repos_dir = dirs.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos_dir:
        try:
            validated_backrest_repos = migrate.validate_backrest_repos_dir(
                Path(backrest_repos_dir).expanduser(),
                repo_root=REPO_ROOT,
                photo_dir=effective_photo_dir,
                external_photo_dir=Path(external_photo_dir) if external_photo_dir else None,
                media_root=Path(media_root) if media_root else None,
            )
        except ValueError as exc:
            print(f"Error: invalid BACKREST_REPOS_DIR ({exc}).", file=sys.stderr)
            return 1
        backrest_repos_dir = str(validated_backrest_repos)
        dirs["BACKREST_REPOS_DIR"] = backrest_repos_dir
    else:
        dirs["BACKREST_REPOS_DIR"] = ""

    import_source = _prompt_immich_import_source(
        dirs["PHOTODIR"],
        caller_cwd=caller_cwd,
        external_photo_dir=external_photo_dir,
    )

    # Validate/create WUD, Immich, Gluetun, and Homepage secret files and resolve VPN region
    # BEFORE stopping the running stack or backing up .env so cancellation leaves state intact.
    try:
        env_lib.ensure_beszel_env(Path("beszel"))
        env_lib.ensure_ntfy_env(Path("ntfy"))
        env_lib.ensure_recyclarr_env(Path("recyclarr"))
        env_lib.ensure_wud_env(Path("wud"))
        env_lib.ensure_immich_env(Path("immich"))
        vpn_lib.ensure_gluetun_env(Path("gluetun"))
        created_hp_env = homepage_lib.ensure_homepage_env(Path("homepage"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if created_hp_env:
        print("Created starter homepage/.env (mode 600) for Homepage widget API keys.")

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

    # Verify write access to repo root and backup dir BEFORE stopping containers.
    unwritable = storage_lib.find_unwritable_paths(
        (
            Path("."),
            Path("historical/env_files"),
            Path("beszel"),
            Path("dozzle"),
            Path("gluetun"),
            Path("immich"),
            Path("ntfy"),
            Path("recyclarr"),
        )
    )
    if unwritable:
        listed = ", ".join(str(p) for p in unwritable)
        chown_targets = " ".join(str(p) for p in unwritable)
        print(
            f"Error: cannot write to required directory: {listed}.\n"
            "Fix ownership before re-running (containers were not stopped):\n"
            f'  sudo chown -R "$USER":"$USER" {chown_targets}',
            file=sys.stderr,
        )
        return 1

    try:
        existing_dozzle = dozzle_lib.find_dozzle_users_file(Path("dozzle"))
    except (RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if existing_dozzle is None:
        print("Dozzle requires a Web UI login (hashed into dozzle/users.yml).")
        dozzle_user, dozzle_pass = _prompt_dozzle_credentials()
        print("Generating Dozzle credentials (first run may pull amir20/dozzle:latest)...")
        try:
            dozzle_lib.provision_dozzle_users(
                Path("dozzle"), dozzle_user, dozzle_pass, gid=pgid
            )
        except (PermissionError, RuntimeError, ValueError, OSError) as exc:
            print(f"Could not configure Dozzle login: {exc}", file=sys.stderr)
            return 1
        _tighten_dozzle_dir(Path("dozzle"), puid, pgid)

    try:
        if (
            change_pia
            or change_vpn
            or not vpn_lib.pia_wireguard_config_matches(Path("gluetun"), vpnregion)
        ):
            vpn_lib.configure_pia_wireguard(Path("gluetun"), piauname, piapass, vpnregion)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not configure PIA WireGuard: {exc}", file=sys.stderr)
        return 1

    if is_upgrade:
        target_photodir_pre = dirs["PHOTODIR"] or str(REPO_ROOT / "content/photos")
        if not _check_unchanged_immich_photodir_mounted(previous_photodir, target_photodir_pre):
            print(
                "Aborted before stopping containers; mount PHOTODIR and re-run ./mediabox.sh.",
                file=sys.stderr,
            )
            return 1
        if not _check_unchanged_backrest_repos_mounted(
            previous_backrest_repos_dir, backrest_repos_dir
        ):
            print(
                "Aborted before stopping containers; mount BACKREST_REPOS_DIR and re-run "
                "./mediabox.sh.",
                file=sys.stderr,
            )
            return 1

    # Probe Plex's *.plex.direct TLS certificate while Plex is still running on upgrades.
    plex_url, plex_is_https = plex_lib.discover_plex_url(
        locip, prefs_path=plex_lib.PLEX_PREFS_RELPATH
    )

    # Track stopped state so an exception or Ctrl-C after `docker compose stop`
    # prints the exact command to bring the stack back up.
    stack_stopped = False
    try:
        if is_upgrade:
            print("\nStopping current Mediabox containers...\n")
            stack_stopped = True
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
            backup_file = backup_dir / f"{stamp}.env"
            shutil.copy2(env_path, backup_file)
            os.chmod(backup_file, 0o600)

            # Migrate Immich storage before creating new PHOTODIR or overwriting .env so a
            # failed move leaves .env retryable and does not launch immich-server broken.
            target_photodir = dirs["PHOTODIR"] or str(REPO_ROOT / "content/photos")
            if not _handle_immich_photodir_change(
                previous_photodir, target_photodir, puid=puid, pgid=pgid
            ):
                return 1

        unchanged_backrest = False
        if is_upgrade and previous_backrest_repos_dir and backrest_repos_dir:
            with contextlib.suppress(OSError):
                unchanged_backrest = (
                    Path(previous_backrest_repos_dir).expanduser().resolve()
                    == Path(backrest_repos_dir).expanduser().resolve()
                )
        dirs = _resolve_media_directories(dirs, skip_backrest_mkdir=unchanged_backrest)
        for rel_dir in SERVICE_DIRS:
            _safe_mkdir(Path(rel_dir))

        print("Creating the .env file with the values we have gathered\n")
        compose_file = _resolve_compose_file(
            render_grp,
            video_grp,
            existing_compose_file=existing_compose_file,
            external_photo_dir=external_photo_dir,
            media_root=media_root,
            backrest_repos_dir=backrest_repos_dir,
        )
        managed_values: list[tuple[str, str]] = []
        if compose_file is not None:
            managed_values.append(("COMPOSE_FILE", compose_file))
        managed_values.extend(
            [
                ("HOSTNAME", thishost),
                ("IP_ADDRESS", locip),
                ("PUID", str(puid)),
                ("PGID", str(pgid)),
                ("DOCKERGRP", "" if docker_grp is None else str(docker_grp)),
                ("RENDERGRP", "" if render_grp is None else str(render_grp)),
                ("VIDEOGRP", "" if video_grp is None else str(video_grp)),
                ("DLDIR", dirs["DLDIR"]),
                ("TVDIR", dirs["TVDIR"]),
                ("MISCDIR", dirs["MISCDIR"]),
                ("MOVIEDIR", dirs["MOVIEDIR"]),
                ("MUSICDIR", dirs["MUSICDIR"]),
                ("BOOKDIR", dirs["BOOKDIR"]),
                ("PODCASTDIR", dirs["PODCASTDIR"]),
                ("PHOTODIR", dirs["PHOTODIR"]),
                ("IMMICH_EXTERNAL_PHOTODIR", external_photo_dir),
                ("MEDIAROOT", media_root),
                ("BACKREST_REPOS_DIR", backrest_repos_dir),
                ("PIAUNAME", piauname),
                ("PIAPASS", piapass),
                ("CIDR_ADDRESS", lannet),
                ("TZ", time_zone),
                ("PMSTOKEN", pmstoken),
                ("VPN_REGION", vpnregion),
                ("CPDAEMONUN", daemonun),
                ("CPDAEMONPASS", daemonpass),
                ("APP_KEY", app_key),
            ]
        )
        storage_lib.write_mediabox_env(env_path, managed_values, extra_env_lines)
        print(".env file creation complete\n")

        storage_lib.archive_legacy_backups()
        _prepare_immich_permissions(puid, pgid, dirs["PHOTODIR"], media_root=media_root)
        _warn_container_permissions(
            puid,
            pgid,
            dirs["BOOKDIR"],
            dirs["PHOTODIR"],
            external_photo_dir=external_photo_dir,
            podcast_dir=dirs["PODCASTDIR"],
            dl_dir=dirs["DLDIR"],
            media_root=media_root,
            backrest_repos_dir=backrest_repos_dir,
        )
        legacy_completed = Path(dirs["DLDIR"], "completed")
        if legacy_completed.is_dir() and not legacy_completed.is_symlink():
            print(
                f"Note: legacy '{legacy_completed}' exists alongside '{Path(dirs['DLDIR'], 'complete')}'. "
                "Mediabox leaves existing 'completed/' untouched; move any leftover files into "
                "'complete/' and remove 'completed/' once no download clients reference it."
            )
        if homepage_lib.set_homepage_plex_url(Path("homepage"), plex_url, locip):
            print(f"Set homepage/.env HOMEPAGE_VAR_PLEX_URL to {plex_url}.")
        _sync_homepage_configs(locip, thishost, puid, pgid)
        try:
            if migrate.ensure_kometa_config(
                Path("plex-meta-manager"),
                locip=locip,
                tokens=kometa_tokens,
                gid=pgid,
                plex_url=plex_url,
            ):
                print(
                    "Created plex-meta-manager/config.yml from config.yml.template; "
                    "configure remaining tokens or OAuth via Kometa Quickstart."
                )
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"Warning: could not initialise Kometa config ({exc}).", file=sys.stderr)

        try:
            created_recyclarr = recyclarr_lib.ensure_recyclarr_configs(
                Path("recyclarr/config"), gid=pgid
            )
            if created_recyclarr:
                print(
                    "Created starter Recyclarr config(s) in recyclarr/config/: "
                    f"{', '.join(created_recyclarr)}"
                )
        except (RuntimeError, OSError) as exc:
            print(f"Warning: could not initialise Recyclarr config ({exc}).", file=sys.stderr)

        # Gracefully stop and remove retired containers (no SIGKILL) and archive muximux/.
        retired, retire_errors = migrate.retire_legacy_containers()
        if retired:
            print(f"Stopped and removed legacy containers: {', '.join(retired)}")
        for err in retire_errors:
            print(f"Warning: {err}", file=sys.stderr)
        archived_muximux = migrate.archive_legacy_dir(Path("muximux"), Path("historical/muximux"))
        if archived_muximux is not None:
            print(f"Archived legacy muximux directory to {archived_muximux}")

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
        stack_stopped = False
    finally:
        if stack_stopped:
            print(
                "\nNotice: Mediabox containers are currently stopped. "
                "Run 'docker compose up -d --remove-orphans' to start them.",
                file=sys.stderr,
            )
    print()

    cli_version = (
        env_lib.read_env_var(env_path, "IMMICH_CLI_VERSION")
        or immich_lib.DEFAULT_IMMICH_CLI_VERSION
    ).strip()
    external_exclusions_raw = env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_EXCLUSIONS")
    try:
        external_exclusions = immich_lib.parse_external_exclusion_patterns(external_exclusions_raw)
    except ValueError as exc:
        print(f"Warning: {exc}; using default Immich external exclusions.", file=sys.stderr)
        external_exclusions = immich_lib.DEFAULT_EXTERNAL_EXCLUSION_PATTERNS
    rc = _configure_post_launch(
        locip,
        daemonun,
        daemonpass,
        is_upgrade,
        puid,
        pgid,
        plex_url=plex_url,
        plex_is_https=plex_is_https,
        photo_dir=dirs["PHOTODIR"],
        external_photo_dir=external_photo_dir,
        previous_external_photo_dir=previous_external_photodir,
        external_exclusions=external_exclusions,
        cli_version=cli_version,
        caller_cwd=caller_cwd,
        import_source=import_source,
        prompt_import_if_unset=False,
        unified_media=bool(media_root),
        backrest_repos_dir=backrest_repos_dir,
    )
    if rc != 0:
        return rc

    print("Setup Complete - Open a browser and go to:\n")
    print(f"http://{locip}\nOR http://{thishost} If you have appropriate DNS configured.\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.", file=sys.stderr)
        raise SystemExit(1) from None
