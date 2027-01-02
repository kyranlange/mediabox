"""Post-launch provisioning, API key sync, Homepage rendering, and migration guidance."""

from __future__ import annotations

import getpass
import io
import os
import shlex
import subprocess
import sys
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from lib import bazarr as bazarr_lib
from lib import discovery, migrate
from lib import env as env_lib
from lib import homepage as homepage_lib
from lib import immich as immich_lib
from lib import lazylibrarian as lazylibrarian_lib
from lib import notify as notify_lib
from lib import plex as plex_lib
from lib import prompts as prompts_lib
from lib import prowlarr as prowlarr_lib
from lib import recyclarr as recyclarr_lib
from lib import speedtest as speedtest_lib
from lib import storage as storage_lib
from lib import syncthing as syncthing_lib
from lib import system as sys_lib
from lib import vpn as vpn_lib

_SPEEDTEST_TOKEN_VARS: tuple[tuple[str, str, str], ...] = (
    ("speedtest", "speedtest-tracker", "HOMEPAGE_VAR_SPEEDTEST_API_KEY"),
    ("speedtest-vpn", "speedtest-tracker-vpn", "HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY"),
)


@dataclass
class KeyDiscoverySyncResult:
    """Outcome from discovering missing API keys and syncing Homepage/Kometa."""

    discovered_keys: dict[str, str] = field(default_factory=dict)
    any_updated: bool = False
    homepage_env_changed: bool = False


def docker_quiet(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a docker subcommand with stdout and stderr suppressed."""
    return subprocess.run(
        ["docker", *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )


def docker_service_cmd(action: str, container: str) -> bool:
    """Run a quiet docker lifecycle action on a container, warning on failure."""
    proc = docker_quiet([action, container])
    if proc.returncode != 0:
        print(
            f"Warning: 'docker {action} {container}' exited with status {proc.returncode}.",
            file=sys.stderr,
        )
        return False
    return True


def derive_beszel_public_key_from_container() -> str:
    """Derive the Beszel Hub public key without writing its private key to disk."""
    try:
        copied = subprocess.run(
            ["docker", "cp", "beszel:/beszel_data/id_ed25519", "-"],
            capture_output=True,
            check=False,
            timeout=20,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Timed out copying the Beszel Hub private-key archive.") from exc
    if copied.returncode != 0:
        raise RuntimeError(
            f"Could not copy the Beszel Hub private-key archive (docker cp exited "
            f"with status {copied.returncode})."
        )

    try:
        with tarfile.open(fileobj=io.BytesIO(copied.stdout), mode="r:") as archive:
            members = archive.getmembers()
            if (
                len(members) != 1
                or members[0].name != "id_ed25519"
                or not members[0].isfile()
                or members[0].size <= 0
                or members[0].size > 64 * 1024
            ):
                raise RuntimeError("Docker returned an invalid Beszel private key archive.")
            private_key_file = archive.extractfile(members[0])
            if private_key_file is None:
                raise RuntimeError("Docker returned an unreadable Beszel private key archive.")
            private_key = private_key_file.read()
            if len(private_key) != members[0].size:
                raise RuntimeError("Docker returned a truncated Beszel private key archive.")
    except (tarfile.TarError, OSError) as exc:
        raise RuntimeError("Docker returned an invalid Beszel private key archive.") from exc

    try:
        derived = subprocess.run(
            ["ssh-keygen", "-y", "-f", "/dev/stdin"],
            input=private_key,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ssh-keygen is unavailable; install openssh-client.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Timed out deriving the Beszel Hub public key.") from exc
    if derived.returncode != 0:
        raise RuntimeError(
            f"ssh-keygen could not derive the Beszel Hub public key "
            f"(exited with status {derived.returncode})."
        )
    try:
        public_key = derived.stdout.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise RuntimeError("ssh-keygen returned a non-ASCII Beszel public key.") from exc
    if (
        len(public_key.splitlines()) != 1
        or len(public_key.split()) < 2
        or not public_key.startswith("ssh-ed25519 ")
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in public_key)
    ):
        raise RuntimeError("ssh-keygen returned an invalid Beszel Ed25519 public key.")
    return public_key


def provision_beszel_agent_key(
    beszel_dir: Path = Path("beszel"), *, wait_timeout: float = 20.0
) -> None:
    """Populate Beszel agent KEY from the Hub key and recreate the agent."""
    env_file = beszel_dir / ".env"
    if (
        wait_timeout <= 0
        or not env_file.is_file()
        or (env_lib.read_env_var(env_file, "KEY") or "").strip()
    ):
        return

    private_key = beszel_dir / "data" / "id_ed25519"
    if not vpn_lib.wait_for_file(private_key, timeout=wait_timeout):
        print(
            f"Warning: timed out waiting for {private_key}; check 'docker compose logs beszel' "
            "and re-run ./mediabox.sh so beszel-agent receives KEY=.",
            file=sys.stderr,
        )
        return

    try:
        public_key = derive_beszel_public_key_from_container()
        if not env_lib.sync_beszel_agent_key(beszel_dir, public_key=public_key):
            return
        print("Auto-populated Beszel agent public key in beszel/.env.")
        recreate_agent = subprocess.run(
            ["docker", "compose", "up", "-d", "--force-recreate", "beszel-agent"],
            check=False,
        )
        if recreate_agent.returncode != 0:
            print(
                "Warning: could not recreate beszel-agent to load beszel/.env; "
                "run 'docker compose up -d --force-recreate beszel-agent'.",
                file=sys.stderr,
            )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(
            f"Warning: could not automatically configure Beszel agent key ({exc}).", file=sys.stderr
        )


def sync_homepage_configs(locip: str, thishost: str, puid: int, pgid: int) -> bool:
    """Sync prep/*.yaml into homepage/*.yaml using 3-way merge with .new fallback."""
    needs_review: list[tuple[Path, Path]] = []
    had_errors = False
    for filename in homepage_lib.HOMEPAGE_TEMPLATE_FILES:
        template_path = Path("prep") / filename
        target_path = Path("homepage") / filename
        base_path = Path("homepage/.base") / filename
        try:
            status = homepage_lib.sync_homepage_file(
                template_path, target_path, base_path, locip, thishost
            )
        except PermissionError as exc:
            print(
                f"Warning: could not update {target_path} ({exc}). "
                f"Container-owned files under homepage/ may be owned by {puid}:{pgid}.",
                file=sys.stderr,
            )
            had_errors = True
            continue
        except (OSError, RuntimeError) as exc:
            print(
                f"Warning: could not sync {target_path} ({exc}).",
                file=sys.stderr,
            )
            had_errors = True
            continue

        if status == "merged":
            print(f"Merged upstream updates into {target_path}.")
        elif status in ("conflict", "deferred"):
            needs_review.append((target_path, target_path.with_name(f"{filename}.new")))

    if needs_review:
        print(
            "\nHomepage notice: existing config file(s) were left untouched to preserve your edits.\n"
            "Review and merge new upstream template changes with:"
        )
        for live_path, new_path in needs_review:
            print(f"  diff -u {live_path} {new_path}")
        print("Then restart Homepage: docker compose restart homepage\n")
    return not had_errors


def discover_and_sync_api_keys(
    repo_root: Path,
    *,
    puid: int,
    pgid: int,
    wait_timeout: float,
    docker_service_cmd_fn: Callable[[str, str], object] = docker_service_cmd,
) -> KeyDiscoverySyncResult:
    """Mint Speedtest tokens and backfill missing Homepage and Kometa API keys without echoing values."""
    # Query only services that still have an empty homepage/.env var or blank
    # Kometa token so upgrades with populated keys skip disk and Docker work.
    empty_hp_vars = homepage_lib.find_empty_homepage_vars(
        Path("homepage"),
        (
            *(src.homepage_var for src in discovery.SERVICE_KEY_SOURCES),
            *(homepage_var for _, _, homepage_var in _SPEEDTEST_TOKEN_VARS),
        ),
    )
    speedtest_updates: dict[str, str] = {}
    for service, container, homepage_var in _SPEEDTEST_TOKEN_VARS:
        if homepage_var not in empty_hp_vars:
            continue
        try:
            speedtest_updates[homepage_var] = speedtest_lib.create_read_results_token(
                container, puid, pgid
            )
        except RuntimeError as exc:
            print(
                f"Warning: could not create the Homepage API token for {service} ({exc}).",
                file=sys.stderr,
            )

    kometa_cfg = Path("plex-meta-manager/config.yml")
    empty_kometa_sections = migrate.find_empty_kometa_sections(kometa_cfg)
    needed_services = {
        src.service
        for src in discovery.SERVICE_KEY_SOURCES
        if src.homepage_var in empty_hp_vars
        or (src.kometa_section is not None and src.kometa_section in empty_kometa_sections)
    }
    discovered_keys: dict[str, str] = {}
    any_updated = False
    homepage_env_changed = False

    if needed_services:
        disc = discovery.discover_service_api_keys(
            repo_root,
            puid=puid,
            pgid=pgid,
            needed_services=needed_services,
            wait_timeout=wait_timeout,
            status_stream=sys.stdout,
        )
        discovered_keys = disc.keys
        for warning in disc.warnings:
            print(f"Warning: {warning}", file=sys.stderr)

        kometa_updates = {
            src.kometa_section: disc.keys[src.service]
            for src in discovery.SERVICE_KEY_SOURCES
            if src.kometa_section is not None and src.service in disc.keys
        }
        if kometa_updates:
            try:
                updated_kometa = migrate.fill_kometa_missing_tokens(kometa_cfg, kometa_updates)
                if updated_kometa:
                    any_updated = True
                    print(
                        "Auto-populated Kometa tokens in plex-meta-manager/config.yml: "
                        f"{', '.join(updated_kometa)}"
                    )
                    docker_service_cmd_fn("restart", "kometa")
            except PermissionError as exc:
                print(
                    f"Warning: could not update {kometa_cfg} with discovered tokens ({exc}).",
                    file=sys.stderr,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not update {kometa_cfg} ({exc}).",
                    file=sys.stderr,
                )

    hp_updates = {
        src.homepage_var: discovered_keys[src.service]
        for src in discovery.SERVICE_KEY_SOURCES
        if src.service in discovered_keys
    }
    hp_updates.update(speedtest_updates)

    # Persist discovered keys and minted Speedtest tokens before interactive Immich
    # prompts so cancelling Immich setup never loses already-collected Homepage secrets.
    if hp_updates:
        try:
            updated_hp = homepage_lib.fill_homepage_env_keys(Path("homepage"), hp_updates)
            if updated_hp:
                # Print variable names only; never echo discovered secret values.
                print(f"Auto-populated homepage/.env keys: {', '.join(updated_hp)}")
                any_updated = True
                homepage_env_changed = True
        except (PermissionError, OSError, RuntimeError) as exc:
            print(
                f"Warning: could not update homepage/.env with discovered keys ({exc}).",
                file=sys.stderr,
            )

    return KeyDiscoverySyncResult(
        discovered_keys=discovered_keys,
        any_updated=any_updated,
        homepage_env_changed=homepage_env_changed,
    )


def sync_recyclarr_from_keys(
    discovered_keys: dict[str, str],
    *,
    pgid: int,
    run_initial_sync: bool = False,
) -> list[str]:
    """Backfill blank Radarr/Sonarr keys into recyclarr/config/secrets.yml and optionally sync."""
    recyclarr_cfg_dir = Path("recyclarr/config")
    if not (recyclarr_cfg_dir / "recyclarr.yml").is_file():
        return []
    recyclarr_keys: dict[str, str] = {}
    for service, hp_var in (
        ("radarr", "HOMEPAGE_VAR_RADARR_API_KEY"),
        ("sonarr", "HOMEPAGE_VAR_SONARR_API_KEY"),
    ):
        val = discovered_keys.get(service, "").strip()
        if not val:
            hp_vals = [
                item.strip()
                for item in env_lib.read_env_values(Path("homepage/.env"), hp_var)
                if item.strip()
            ]
            if hp_vals:
                val = hp_vals[-1]
        recyclarr_keys[service] = val
    if not (recyclarr_keys["radarr"] or recyclarr_keys["sonarr"]):
        return []
    try:
        updated_recyclarr = recyclarr_lib.sync_recyclarr_secrets(
            recyclarr_cfg_dir,
            radarr_api_key=recyclarr_keys["radarr"],
            sonarr_api_key=recyclarr_keys["sonarr"],
            gid=pgid,
        )
        if updated_recyclarr:
            print(
                f"Auto-populated recyclarr/config/secrets.yml keys: {', '.join(updated_recyclarr)}"
            )
        if (
            run_initial_sync
            and updated_recyclarr
            and recyclarr_keys["radarr"]
            and recyclarr_keys["sonarr"]
        ):
            sync_ok, sync_detail = recyclarr_lib.run_recyclarr_sync()
            if sync_ok:
                print(
                    "\n--- Recyclarr Space-Efficient Profiles Synced ---\n"
                    "  Synced 'Space-Efficient 1080p' (HEVC/x265 preferred, "
                    "preferred_ratio: 0.0)\n"
                    "  to Radarr and Sonarr with no library-wide re-search.\n"
                    "  Pick 'Space-Efficient 1080p' for new media; existing items "
                    "assigned to it\n"
                    "  upgrade passively via RSS. Preview edits with:\n"
                    "    docker exec recyclarr recyclarr sync --preview\n"
                )
            else:
                print(
                    f"Warning: initial Recyclarr sync failed ({sync_detail}); "
                    "retry with 'docker exec recyclarr recyclarr sync'.",
                    file=sys.stderr,
                )
        return updated_recyclarr
    except (PermissionError, RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not update recyclarr/config/secrets.yml ({exc}).",
            file=sys.stderr,
        )
        return []


def _warn_if_nondefault_syncthing_folder_id(
    base_url: str,
    api_key: str,
    *,
    container_path: str,
    default_id: str,
    cli_flag: str,
) -> None:
    """Surface pre-existing non-default NAS folder IDs so laptop setup can match them."""
    try:
        existing = syncthing_lib.find_folder_by_path(base_url, api_key, container_path)
    except (RuntimeError, ValueError, OSError):
        return
    if not existing:
        return
    existing_id = str(existing.get("id", "")).strip()
    if existing_id and existing_id != default_id:
        print(
            f"Note: existing Syncthing folder at {container_path} uses ID '{existing_id}' "
            f"(not '{default_id}'). Pass '{cli_flag} {existing_id}' to ./setup_syncthing_client.py."
        )


def provision_syncthing_folders(
    base_url: str,
    api_key: str,
    *,
    pgid: int | None = None,
    photo_dir: str = "",
    external_photo_dir: str = "",
) -> None:
    """Idempotently provision Mediabox's NAS Syncthing folders and seed .stignore."""
    created_folders: list[str] = []
    if photo_dir.strip():
        marker_path = Path(photo_dir).expanduser() / "library" / ".immich"
        try:
            marker_ready = marker_path.is_file()
        except OSError:
            marker_ready = True
        if not marker_ready:
            print(
                f"Note: {marker_path} does not exist yet; Syncthing's 'Immich Library' folder "
                "will finish initializing once Immich starts and Syncthing rescans.",
                file=sys.stderr,
            )

    try:
        if syncthing_lib.ensure_folder(
            base_url,
            api_key,
            folder_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
            label=syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL,
            path=syncthing_lib.IMMICH_LIBRARY_CONTAINER_PATH,
            folder_type="sendonly",
            marker_name=syncthing_lib.IMMICH_LIBRARY_MARKER_NAME,
        ):
            created_folders.append(syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL)
        else:
            _warn_if_nondefault_syncthing_folder_id(
                base_url,
                api_key,
                container_path=syncthing_lib.IMMICH_LIBRARY_CONTAINER_PATH,
                default_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
                cli_flag="--immich-folder-id",
            )
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            "Warning: could not provision Syncthing folder "
            f"'{syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL}' ({exc}).",
            file=sys.stderr,
        )

    ext_dir = external_photo_dir.strip()
    if ext_dir:
        stignore_ok = False
        try:
            if syncthing_lib.ensure_stignore(
                Path(ext_dir).expanduser(),
                gid=pgid,
                world_readable_fallback=True,
            ):
                print(f"Created default Syncthing ignore rules at {ext_dir}/.stignore.")
            stignore_ok = True
        except (RuntimeError, OSError) as exc:
            print(
                f"Warning: could not seed {ext_dir}/.stignore ({exc}); skipping Syncthing "
                f"folder '{syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL}' until .stignore is "
                "fixed and writable, then re-run ./mediabox.sh.",
                file=sys.stderr,
            )

        if stignore_ok:
            try:
                if syncthing_lib.ensure_folder(
                    base_url,
                    api_key,
                    folder_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                    label=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL,
                    path=syncthing_lib.EXTERNAL_PHOTOS_CONTAINER_PATH,
                    folder_type="sendreceive",
                    staggered_max_age_days=syncthing_lib.DEFAULT_STAGGERED_MAX_AGE_DAYS,
                ):
                    created_folders.append(syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL)
                else:
                    _warn_if_nondefault_syncthing_folder_id(
                        base_url,
                        api_key,
                        container_path=syncthing_lib.EXTERNAL_PHOTOS_CONTAINER_PATH,
                        default_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                        cli_flag="--photos-folder-id",
                    )
            except (RuntimeError, ValueError, OSError) as exc:
                print(
                    "Warning: could not provision Syncthing folder "
                    f"'{syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL}' ({exc}).",
                    file=sys.stderr,
                )

    if created_folders:
        print(f"Configured Syncthing folder(s): {', '.join(created_folders)}.")
        try:
            status = syncthing_lib.get_system_status(base_url, api_key)
        except (RuntimeError, ValueError, OSError):
            status = {}
        my_id = str(status.get("myID", "")).strip()
        if my_id:
            print(
                f"Syncthing NAS Device ID: {my_id} "
                "(pair a Linux laptop with ./setup_syncthing_client.py)."
            )


def provision_syncthing_gui_auth(
    locip: str,
    api_key: str,
    *,
    ready_timeout: float,
    pgid: int | None = None,
    photo_dir: str = "",
    external_photo_dir: str = "",
) -> None:
    """Provision NAS Syncthing folders, then optionally set Web UI login when unconfigured."""
    if ready_timeout <= 0 or not api_key.strip():
        return
    base_url = f"http://{locip}:8384"
    try:
        gui_cfg = syncthing_lib.wait_for_gui_config(base_url, api_key, timeout=ready_timeout)
        if gui_cfg is None:
            print(
                "Warning: Syncthing did not respond in time (check 'docker compose logs "
                f"syncthing'); set a Web UI login under Settings -> GUI at {base_url}.",
                file=sys.stderr,
            )
            return
        # Provision folders before PATCH /rest/config/gui, which briefly reloads
        # Syncthing's HTTP listener, and so folders exist even if GUI auth is skipped.
        provision_syncthing_folders(
            base_url,
            api_key,
            pgid=pgid,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
        )
        if syncthing_lib.is_gui_auth_configured(gui_cfg):
            return
        if not sys_lib.prompt_yes_no(
            "Syncthing has no Web UI login yet. Set a Syncthing Web UI username and password now?",
            default=True,
        ):
            return
        username = prompts_lib.prompt_text("  Syncthing Web UI username [admin]: ", default="admin")
        if not username:
            return
        password = ""
        while True:
            password = getpass.getpass(
                "  Syncthing Web UI password (Will not be echoed; press Enter to skip): "
            )
            print()
            if not password:
                return
            confirm = getpass.getpass("  Confirm Syncthing Web UI password (Will not be echoed): ")
            print()
            if password != confirm:
                print("Passwords did not match; please try again.", file=sys.stderr)
                continue
            break
        syncthing_lib.set_gui_credentials(base_url, api_key, username, password)
        print(f"Configured Syncthing Web UI login for '{username}'.")
    except (KeyboardInterrupt, EOFError):
        print(
            "\nSkipping Syncthing Web UI login setup; configure it later under Settings -> GUI.",
            file=sys.stderr,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not set Syncthing Web UI login ({exc}). "
            "If GUI HTTPS is enabled or the API key was rotated, update "
            f"HOMEPAGE_VAR_SYNCTHING_API_KEY in homepage/.env or configure Settings -> GUI at "
            f"{base_url}.",
            file=sys.stderr,
        )


def provision_immich_homepage_key(
    locip: str,
    *,
    ready_timeout: float,
    creds_out: dict[str, str] | None = None,
    status_out: dict[str, bool] | None = None,
) -> str | None:
    """Optionally create the first Immich admin, set storageLabel, and mint a Homepage API key."""
    base_url = f"http://{locip}:2283"
    try:
        print("Checking Immich readiness for optional Homepage API key setup...")
        cfg = immich_lib.wait_for_immich_ready(base_url, timeout=ready_timeout)
        if cfg is None:
            if status_out is not None:
                status_out["timed_out"] = True
            print(
                "Warning: Immich did not respond in time (check 'docker compose logs "
                f"immich-server'); create HOMEPAGE_VAR_IMMICH_API_KEY later at {base_url}.",
                file=sys.stderr,
            )
            return None

        is_initialized = bool(cfg.get("isInitialized"))
        if not is_initialized:
            if not sys_lib.prompt_yes_no(
                "Immich has no administrator account yet. Create one and generate a "
                "Homepage API key now?",
                default=True,
            ):
                return None
            email = prompts_lib.prompt_text("  Immich admin email (press Enter to skip): ")
            if not email:
                return None
            name = prompts_lib.prompt_text("  Immich admin display name [Admin]: ", default="Admin")
            password = ""
            while True:
                password = getpass.getpass(
                    "  Immich admin password (Will not be echoed; press Enter to skip): "
                )
                print()
                if not password:
                    return None
                confirm = getpass.getpass("  Confirm Immich admin password (Will not be echoed): ")
                print()
                if password != confirm:
                    print("Passwords did not match; please try again.", file=sys.stderr)
                    continue
                break
            storage_label = prompts_lib.prompt_storage_label(
                "  Immich storage label for library/<label>/YYYY/MM "
                "(optional, e.g. your name; Enter to keep Immich's default 'admin'): "
            )
            try:
                immich_lib.sign_up_admin(base_url, email, password, name)
                api_key = immich_lib.login_and_create_homepage_api_key(
                    base_url,
                    email,
                    password,
                    storage_label=storage_label,
                    replace_storage_label=True,
                )
                if creds_out is not None:
                    creds_out["email"] = email
                    creds_out["password"] = password
                return api_key
            except (RuntimeError, ValueError, OSError) as exc:
                print(
                    f"Warning: could not provision Immich admin/API key ({exc}).",
                    file=sys.stderr,
                )
                return None

        if not sys_lib.prompt_yes_no(
            "Immich is already initialized. Sign in as an admin to generate a "
            "Homepage API key (server.statistics) now?",
            default=False,
        ):
            return None
        email = prompts_lib.prompt_text("  Immich admin email (press Enter to skip): ")
        if not email:
            return None
        password = getpass.getpass("  Immich admin password (Will not be echoed): ")
        print()
        if not password:
            return None
        try:
            api_key = immich_lib.login_and_create_homepage_api_key(base_url, email, password)
            if creds_out is not None:
                creds_out["email"] = email
                creds_out["password"] = password
            return api_key
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"Warning: could not generate Immich Homepage API key ({exc}).", file=sys.stderr)
            return None
    except (KeyboardInterrupt, EOFError):
        print(
            "\nSkipping Immich setup; you can configure it later in the Immich web UI.",
            file=sys.stderr,
        )
        return None


def provision_immich_external_library(
    locip: str,
    *,
    external_photo_dir: str,
    previous_external_photo_dir: str,
    ready_timeout: float,
    exclusion_patterns: tuple[str, ...] | None = None,
    immich_creds: dict[str, str],
    immich_status: dict[str, bool],
) -> None:
    """Register/scan /external-photos on initial setup or warn on repoint/disable transitions."""
    container_path = immich_lib.EXTERNAL_LIBRARY_CONTAINER_PATH
    current_ext = storage_lib.normalize_optional_path(external_photo_dir)
    previous_ext = storage_lib.normalize_optional_path(previous_external_photo_dir)

    if not current_ext and not previous_ext:
        return
    if not current_ext:
        print(
            f"Notice: IMMICH_EXTERNAL_PHOTODIR was disabled; {container_path} (Immich) and "
            "/data/photos (Syncthing) are no longer mounted. Remove the unused external library "
            "under Immich Administration -> External Libraries and pause/remove any /data/photos "
            "folder in Syncthing."
        )
        return
    if previous_ext and previous_ext != current_ext:
        print(
            f"Notice: IMMICH_EXTERNAL_PHOTODIR changed from '{previous_ext}' to '{current_ext}' "
            f"({container_path} in Immich and /data/photos in Syncthing now mount the new host "
            "folder; existing Immich assets from the previous path will be marked offline on the "
            "next scan). Review Immich Administration -> External Libraries and Syncthing before "
            "scanning or syncing."
        )
        return

    base_url = f"http://{locip}:2283"
    email = immich_creds.get("email", "")
    password = immich_creds.get("password", "")
    prompted_creds = False

    try:
        if not (email and password):
            if previous_ext:
                print(
                    f"Immich external photo library mounted at {container_path} "
                    "(manage under Immich Administration -> External Libraries)."
                )
                return
            if ready_timeout <= 0:
                return
            if immich_status.get("timed_out"):
                print(
                    "Skipping Immich external library registration because Immich did not respond "
                    f"in time; add '{container_path}' under Immich Administration -> "
                    "External Libraries.",
                    file=sys.stderr,
                )
                return
            print("Checking Immich readiness for external photo library setup...")
            try:
                cfg = immich_lib.wait_for_immich_ready(base_url, timeout=ready_timeout)
            except ValueError as exc:
                print(
                    f"Warning: invalid Immich URL ({exc}); skipping external library registration.",
                    file=sys.stderr,
                )
                return
            if cfg is None:
                immich_status["timed_out"] = True
                print(
                    "Warning: Immich did not respond in time "
                    "(check 'docker compose logs immich-server'); add "
                    f"'{container_path}' under Immich Administration -> External Libraries "
                    "once up.",
                    file=sys.stderr,
                )
                return
            if not cfg.get("isInitialized"):
                print(
                    f"Warning: Immich has no administrator account yet; create one at {base_url} "
                    f"then add '{container_path}' under Administration -> External Libraries.",
                    file=sys.stderr,
                )
                return
            if not sys_lib.prompt_yes_no(
                f"Sign in as an Immich admin to register and scan the external photo library "
                f"({container_path}) now?",
                default=True,
            ):
                return
            email = prompts_lib.prompt_text("  Immich admin email (press Enter to skip): ")
            if not email:
                return
            password = getpass.getpass("  Immich admin password (Will not be echoed): ")
            print()
            if not password:
                return
            prompted_creds = True

        try:
            _lib_id, created = immich_lib.ensure_external_library(
                base_url,
                email,
                password,
                exclusion_patterns=exclusion_patterns,
            )
            if prompted_creds:
                # Cache credentials only after authentication succeeds so rejected passwords
                # are never reused by a queued post-launch photo import.
                immich_creds["email"] = email
                immich_creds["password"] = password
            if created:
                print(
                    f"Registered Immich external photo library ({container_path}) "
                    "and triggered an initial scan."
                )
            else:
                print(f"Immich external photo library ({container_path}) is already registered.")
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not register Immich external photo library ({exc}); "
                f"add '{container_path}' under Immich Administration -> External Libraries.",
                file=sys.stderr,
            )
    except (KeyboardInterrupt, EOFError):
        print("\nSkipping Immich external library registration.", file=sys.stderr)


def prompt_immich_photo_import(
    locip: str,
    *,
    repo_root: Path,
    photo_dir: str,
    external_photo_dir: str = "",
    cli_version: str = immich_lib.DEFAULT_IMMICH_CLI_VERSION,
    creds: dict[str, str] | None = None,
    source_path: str | None = None,
    caller_cwd: Path | None = None,
    fatal_on_error: bool | None = None,
) -> int:
    """Optionally import an existing photo directory into Immich via immich-cli."""
    base_url = f"http://{locip}:2283"
    base_cwd = Path.cwd() if caller_cwd is None else caller_cwd
    fail_rc = (source_path is not None) if fatal_on_error is None else fatal_on_error
    try:
        if source_path is None:
            if not sys_lib.prompt_yes_no(
                "Would you like to import photos from an existing directory into Immich now "
                "(read-only copy; originals stay untouched)?",
                default=False,
            ):
                return 0
            browse_start = (
                Path(photo_dir).expanduser().parent
                if photo_dir and Path(photo_dir).expanduser().parent.is_dir()
                else base_cwd
            )
            while True:
                with sys_lib.directory_tab_completion(base_dir=base_cwd):
                    source_raw = prompts_lib.prompt_text(
                        "  Existing photo directory to import "
                        "(full path, Tab to complete, '?' to browse, Enter to skip): "
                    )
                if not source_raw:
                    return 0
                if source_raw == "?":
                    chosen = sys_lib.browse_directory(browse_start, allow_new=False)
                    if chosen is None:
                        continue
                    source_raw = str(chosen)
                    print(f"  Selected: {sys_lib.sanitize_terminal_text(source_raw)}")
                break
        else:
            source_raw = source_path.strip()
            if not source_raw:
                browse_start = (
                    Path(photo_dir).expanduser().parent
                    if photo_dir and Path(photo_dir).expanduser().parent.is_dir()
                    else base_cwd
                )
                while True:
                    with sys_lib.directory_tab_completion(base_dir=base_cwd):
                        source_raw = prompts_lib.prompt_text(
                            "Existing photo directory to import "
                            "(full path, Tab to complete, '?' to browse, Enter to cancel): "
                        )
                    if not source_raw:
                        return 0
                    if source_raw == "?":
                        chosen = sys_lib.browse_directory(browse_start, allow_new=False)
                        if chosen is None:
                            continue
                        source_raw = str(chosen)
                        print(f"  Selected: {source_raw}")
                    break

        resolved_source = Path(source_raw).expanduser()
        if not resolved_source.is_absolute():
            resolved_source = (base_cwd / resolved_source).resolve()

        if creds and creds.get("email") and creds.get("password"):
            email = creds["email"]
            password = creds["password"]
        else:
            email = prompts_lib.prompt_text("  Immich account email (press Enter to cancel): ")
            if not email:
                return 0
            password = getpass.getpass("  Immich account password (Will not be echoed): ")
            print()
            if not password:
                return 0

        def _resolve_label(current_label: str | None, is_admin: bool) -> str | None:
            if current_label:
                return None
            if not is_admin:
                print(
                    "Note: this Immich account has no storage label and is not an administrator; "
                    "an admin can set one under Administration -> Users -> Edit."
                )
                return None
            print(
                "Immich storage label is not set "
                "(files would be stored under library/<user-uuid>/)."
            )
            return prompts_lib.prompt_storage_label(
                "  Storage label for library/<label>/YYYY/MM (e.g. your name; Enter to keep UUID): "
            )

        print(f"Importing photos from '{resolved_source}' into Immich via immich-cli...")
        active_label = immich_lib.import_directory_via_cli(
            base_url,
            email,
            password,
            resolved_source,
            # Run ephemeral read-only immich-cli as the operator UID/GID so it can read
            # operator-owned source archives without requiring chown to mediabox.
            uid=os.getuid(),
            gid=os.getgid(),
            photo_dir=Path(photo_dir).expanduser() if photo_dir else None,
            external_photo_dir=(
                Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
            ),
            repo_root=repo_root,
            cli_version=cli_version,
            resolve_storage_label=_resolve_label,
        )
        if active_label and photo_dir:
            print(
                f"Immich photo import complete "
                f"(managed library: {photo_dir}/library/{active_label}/YYYY/MM/)."
            )
        else:
            print("Immich photo import complete.")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\nImmich photo import cancelled.", file=sys.stderr)
        return 1 if fail_rc else 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Warning: Immich photo import failed ({exc}).", file=sys.stderr)
        return 1 if fail_rc else 0


def print_alerting_and_backrest_guidance(
    locip: str,
    *,
    ntfy_creds: tuple[str, str],
    backrest_repos_dir: str,
) -> None:
    """Print post-launch alerting/Backrest setup steps (never echoing secrets) and test prompt."""
    ntfy_topic, _ntfy_token = ntfy_creds
    ntfy_url = f"http://{locip}:{notify_lib.DEFAULT_NTFY_PORT}"
    print("\n--- Alerting & Backups Setup ---")
    print(f"  ntfy inbox:    {ntfy_url} (topic: {ntfy_topic})")
    print("  Credentials:   ntfy/.env (NTFY_ADMIN_USER / NTFY_ADMIN_PASSWORD to sign in;")
    print("                 NTFY_TOKEN is write-only for service hooks)")
    print(f"  Remote push:   sudo tailscale serve --bg --https=2586 {ntfy_url}")
    print(
        "  iOS push:      set NTFY_UPSTREAM_BASE_URL=https://ntfy.sh in docker-compose.override.yml"
    )
    print("  Auto-wired:    WUD, Sonarr/Radarr/Prowlarr (when API keys exist), and")
    print("                 change_vpn.sh --if-unhealthy (once added to crontab -e; see README.md)")
    print(
        f"  Manual hooks:  Beszel (http://{locip}:8091) & Backrest (http://{locip}:9898) -> "
        f"ntfy://:<NTFY_TOKEN>@ntfy:8080/{ntfy_topic}?scheme=http"
    )
    print(
        f"                 Uptime Kuma (http://{locip}:3001) -> http://ntfy:8080 "
        "with Access Token from ntfy/.env"
    )
    if backrest_repos_dir.strip():
        detected = migrate.find_restic_repos(Path(backrest_repos_dir))
        if detected:
            print(
                f"  Backrest repos detected: {', '.join(detected)} "
                "(attach in Backrest UI; schedule check/prune outside laptop backup windows)"
            )
    try:
        send_test = sys_lib.prompt_yes_no("Send a test ntfy notification now?", default=False)
    except (EOFError, KeyboardInterrupt):
        send_test = False
    if send_test:
        if notify_lib.send_ntfy_alert(
            "Mediabox notifications ready",
            f"Test alert from Mediabox ({locip}) on topic '{ntfy_topic}'.",
            priority="default",
            tags="white_check_mark",
        ):
            print(f"  Sent test notification to topic '{ntfy_topic}'.")
        else:
            print(
                "  Warning: could not send test ntfy notification; check "
                "'docker compose logs ntfy' and ntfy/.env.",
                file=sys.stderr,
            )


def _resolve_service_api_key(
    discovered_keys: dict[str, str], service: str, homepage_var: str
) -> str:
    """Return a service API key from discovery results or homepage/.env fallback."""
    direct = discovered_keys.get(service, "").strip()
    if direct:
        return direct
    hp_vals = [
        val.strip()
        for val in env_lib.read_env_values(Path("homepage/.env"), homepage_var)
        if val.strip()
    ]
    return hp_vals[-1] if hp_vals else ""


def _read_last_env_var(env_path: Path, key: str) -> str | None:
    """Return the last KEY=... value from env_path, matching Compose dotenv semantics."""
    vals = env_lib.read_env_values(env_path, key)
    return vals[-1] if vals else None


def provision_bazarr_defaults(
    locip: str,
    discovered_keys: dict[str, str],
    *,
    ready_timeout: float = 0.0,
) -> list[str]:
    """Idempotently configure Bazarr Sonarr/Radarr links, English profile, and defaults."""
    bazarr_key = _resolve_service_api_key(discovered_keys, "bazarr", "HOMEPAGE_VAR_BAZARR_API_KEY")
    if not bazarr_key:
        return []
    base_url = f"http://{locip}:6767"
    if ready_timeout > 0 and not bazarr_lib.wait_for_bazarr_ready(
        base_url, bazarr_key, timeout=ready_timeout
    ):
        print(
            f"Warning: Bazarr was not ready at {base_url}; skipping default configuration.",
            file=sys.stderr,
        )
        return []
    sonarr_key = _resolve_service_api_key(discovered_keys, "sonarr", "HOMEPAGE_VAR_SONARR_API_KEY")
    radarr_key = _resolve_service_api_key(discovered_keys, "radarr", "HOMEPAGE_VAR_RADARR_API_KEY")
    try:
        configured = bazarr_lib.ensure_bazarr_defaults(
            base_url,
            bazarr_key,
            sonarr_api_key=sonarr_key,
            radarr_api_key=radarr_key,
        )
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Warning: could not configure Bazarr defaults ({exc}).", file=sys.stderr)
        return []
    if configured:
        print(f"Configured Bazarr defaults: {', '.join(configured)}.")
    return configured


def _provision_lazylibrarian_in_prowlarr(
    locip: str,
    base_url: str,
    prowlarr_key: str,
    *,
    lazylibrarian_dir: Path,
    ready_timeout: float,
    puid: int | None,
    pgid: int | None,
    local_username: str,
    docker_service_cmd_fn: Callable[[str, str], object],
) -> bool:
    """Enable LazyLibrarian's API when unconfigured and connect it in Prowlarr.

    Returns False only on ProwlarrTransportError so callers can skip remaining
    Prowlarr requests when Prowlarr is unreachable.
    """
    ll_conf = lazylibrarian_dir / "config.ini"
    host_config_present = True
    try:
        ll_conf.lstat()
    except FileNotFoundError:
        host_config_present = False
    except NotADirectoryError:
        return True
    except PermissionError:
        # Directory is likely mode 0700 owned by mediabox; continue to Prowlarr check
        # and container-read fallback rather than raising (Py 3.12) or timing out (Py 3.14).
        host_config_present = True
    except OSError as exc:
        safe_exc = sys_lib.sanitize_terminal_text(str(exc))
        print(
            f"Warning: could not stat {ll_conf} ({safe_exc}); skipping LazyLibrarian "
            "Prowlarr integration.",
            file=sys.stderr,
        )
        return True

    if not host_config_present:
        if ready_timeout <= 0 or not lazylibrarian_dir.is_dir():
            return True
        running = discovery._list_running_containers(None)
        if running is not None and "lazylibrarian" not in running:
            return True
        if not vpn_lib.wait_for_file(ll_conf, timeout=ready_timeout):
            print(
                f"Warning: timed out waiting for {ll_conf}; skipping LazyLibrarian "
                "Prowlarr integration.",
                file=sys.stderr,
            )
            return True

    try:
        if prowlarr_lib.has_prowlarr_application(base_url, prowlarr_key, "LazyLibrarian"):
            return True
    except prowlarr_lib.ProwlarrTransportError as exc:
        print(
            f"Warning: could not query LazyLibrarian in Prowlarr ({exc}); "
            "skipping remaining Prowlarr steps.",
            file=sys.stderr,
        )
        return False
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not query LazyLibrarian in Prowlarr ({exc}).",
            file=sys.stderr,
        )
        return True

    try:
        state = lazylibrarian_lib.read_lazylibrarian_api_state(ll_conf)
    except PermissionError as exc:
        resolved: lazylibrarian_lib.LazyLibrarianApiState | None = None
        if puid is not None and pgid is not None:
            source = discovery.ServiceKeySource(
                service="lazylibrarian",
                host_relpath=ll_conf,
                container="lazylibrarian",
                container_path="/config/config.ini",
                format="tautulli_ini",
                homepage_var="",
                kometa_section=None,
            )
            raw_text, err = discovery._read_container_config(source, puid, pgid, None)
            if raw_text is not None:
                try:
                    fallback_state = lazylibrarian_lib.parse_lazylibrarian_api_state(raw_text)
                except (RuntimeError, ValueError, OSError):
                    fallback_state = None
                if fallback_state is not None and (
                    fallback_state.api_key or fallback_state.user_disabled
                ):
                    resolved = fallback_state
            else:
                safe_err = sys_lib.sanitize_terminal_text(str(err))
                exc = PermissionError(f"{exc}; container read failed: {safe_err}")
        if resolved is None:
            safe_exc = sys_lib.sanitize_terminal_text(str(exc))
            print(
                f"Warning: could not read {ll_conf} ({safe_exc}). As '{local_username}' or in "
                "LazyLibrarian (Config -> Interface -> Enable API), enable the API and "
                "re-run ./mediabox.sh.",
                file=sys.stderr,
            )
            return True
        state = resolved
    except (RuntimeError, ValueError, OSError) as exc:
        safe_exc = sys_lib.sanitize_terminal_text(str(exc))
        print(f"Warning: could not read {ll_conf} ({safe_exc}).", file=sys.stderr)
        return True

    if state.user_disabled:
        return True

    ll_key: str | None
    if state.needs_enable:
        stopped = docker_service_cmd_fn("stop", "lazylibrarian")
        if stopped is False:
            print(
                "Warning: could not stop lazylibrarian before editing config.ini; "
                "skipping LazyLibrarian Prowlarr integration.",
                file=sys.stderr,
            )
            return True
        try:
            ll_key, patched = lazylibrarian_lib.enable_lazylibrarian_api_in_config(ll_conf)
            if patched:
                print(f"Enabled LazyLibrarian API in {ll_conf}.")
        except (PermissionError, RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not enable LazyLibrarian API in {ll_conf} ({exc}).",
                file=sys.stderr,
            )
            return True
        finally:
            started = docker_service_cmd_fn("start", "lazylibrarian")
        if started is False:
            return True
    else:
        ll_key = state.api_key

    if not ll_key:
        return True

    ll_host_url = f"http://{locip}:{lazylibrarian_lib.DEFAULT_LAZYLIBRARIAN_PORT}"
    if ready_timeout > 0 and not lazylibrarian_lib.wait_for_lazylibrarian_ready(
        ll_host_url, ll_key, timeout=ready_timeout
    ):
        print(
            f"Warning: LazyLibrarian API was not ready at {ll_host_url}; "
            "skipping LazyLibrarian Prowlarr registration.",
            file=sys.stderr,
        )
        return True

    try:
        if prowlarr_lib.ensure_prowlarr_application(
            base_url,
            prowlarr_key,
            "LazyLibrarian",
            app_url="http://lazylibrarian:5299",
            app_api_key=ll_key,
        ):
            print("Connected LazyLibrarian (fullSync) in Prowlarr.")
    except prowlarr_lib.ProwlarrTransportError as exc:
        print(
            f"Warning: could not connect LazyLibrarian in Prowlarr ({exc}); "
            "skipping remaining Prowlarr steps.",
            file=sys.stderr,
        )
        return False
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not connect LazyLibrarian in Prowlarr ({exc}).",
            file=sys.stderr,
        )
    return True


def provision_prowlarr_integrations(
    locip: str,
    discovered_keys: dict[str, str],
    *,
    env_path: Path = Path(".env"),
    gluetun_dir: Path = Path("gluetun"),
    lazylibrarian_dir: Path = Path("lazylibrarian"),
    ready_timeout: float = 0.0,
    puid: int | None = None,
    pgid: int | None = None,
    local_username: str = storage_lib.LOCAL_USERNAME,
    docker_service_cmd_fn: Callable[[str, str], object] = docker_service_cmd,
) -> None:
    """Idempotently configure Prowlarr proxies, *arr apps, and opt-in .env indexers."""
    prowlarr_key = _resolve_service_api_key(
        discovered_keys, "prowlarr", "HOMEPAGE_VAR_PROWLARR_API_KEY"
    )
    if not prowlarr_key:
        return

    base_url = f"http://{locip}:9696"
    if ready_timeout > 0 and not prowlarr_lib.wait_for_prowlarr_ready(
        base_url, prowlarr_key, timeout=ready_timeout
    ):
        print(
            f"Warning: Prowlarr was not ready at {base_url}; skipping automated configuration.",
            file=sys.stderr,
        )
        return

    try:
        if prowlarr_lib.ensure_prowlarr_flaresolverr_proxy(base_url, prowlarr_key):
            print("Configured FlareSolverr indexer proxy in Prowlarr (tag: flaresolverr).")
    except prowlarr_lib.ProwlarrTransportError as exc:
        print(
            f"Warning: could not configure FlareSolverr proxy in Prowlarr ({exc}); "
            "skipping remaining Prowlarr steps.",
            file=sys.stderr,
        )
        return
    except (RuntimeError, ValueError, OSError) as exc:
        print(
            f"Warning: could not configure FlareSolverr proxy in Prowlarr ({exc}).",
            file=sys.stderr,
        )

    try:
        vpn_creds = prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Warning: could not read Gluetun HTTP proxy credentials ({exc}).", file=sys.stderr)
        vpn_creds = None
    if vpn_creds is not None:
        vpn_user, vpn_pass = vpn_creds
        try:
            if prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                base_url,
                prowlarr_key,
                username=vpn_user,
                password=vpn_pass,
            ):
                print("Configured Gluetun VPN HTTP proxy in Prowlarr (tag: vpn).")
        except prowlarr_lib.ProwlarrTransportError as exc:
            print(
                f"Warning: could not configure Gluetun VPN proxy in Prowlarr ({exc}); "
                "skipping remaining Prowlarr steps.",
                file=sys.stderr,
            )
            return
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not configure Gluetun VPN proxy in Prowlarr ({exc}).",
                file=sys.stderr,
            )

    for service, impl, app_url, hp_var in (
        ("sonarr", "Sonarr", "http://sonarr:8989", "HOMEPAGE_VAR_SONARR_API_KEY"),
        ("radarr", "Radarr", "http://radarr:7878", "HOMEPAGE_VAR_RADARR_API_KEY"),
        ("lidarr", "Lidarr", "http://lidarr:8686", "HOMEPAGE_VAR_LIDARR_API_KEY"),
    ):
        app_key = _resolve_service_api_key(discovered_keys, service, hp_var)
        if not app_key:
            continue
        try:
            if prowlarr_lib.ensure_prowlarr_application(
                base_url,
                prowlarr_key,
                impl,
                app_url=app_url,
                app_api_key=app_key,
            ):
                print(f"Connected {impl} (fullSync) in Prowlarr.")
        except prowlarr_lib.ProwlarrTransportError as exc:
            print(
                f"Warning: could not connect {impl} in Prowlarr ({exc}); "
                "skipping remaining Prowlarr steps.",
                file=sys.stderr,
            )
            return
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not connect {impl} in Prowlarr ({exc}).",
                file=sys.stderr,
            )

    if not _provision_lazylibrarian_in_prowlarr(
        locip,
        base_url,
        prowlarr_key,
        lazylibrarian_dir=lazylibrarian_dir,
        ready_timeout=ready_timeout,
        puid=puid,
        pgid=pgid,
        local_username=local_username,
        docker_service_cmd_fn=docker_service_cmd_fn,
    ):
        return

    raw_indexers = _read_last_env_var(env_path, "PROWLARR_INDEXERS")
    try:
        indexer_defs = prowlarr_lib.parse_prowlarr_indexers_env(raw_indexers)
    except ValueError as exc:
        print(f"Warning: invalid PROWLARR_INDEXERS in {env_path} ({exc}).", file=sys.stderr)
        return
    if not indexer_defs:
        return

    tag_ids: tuple[int, ...] = ()
    raw_tag = (_read_last_env_var(env_path, "PROWLARR_INDEXER_TAG") or "").strip()
    if raw_tag:
        safe_tag = sys_lib.sanitize_terminal_text(raw_tag)
        try:
            tag_id = prowlarr_lib.get_prowlarr_tag_id(base_url, prowlarr_key, raw_tag)
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not look up Prowlarr indexer tag '{safe_tag}' ({exc}); "
                "skipping PROWLARR_INDEXERS to avoid untagged direct seeding.",
                file=sys.stderr,
            )
            return
        if tag_id is None:
            print(
                f"Warning: skipping PROWLARR_INDEXERS because Prowlarr tag '{safe_tag}' "
                "does not exist (no backing indexer proxy).",
                file=sys.stderr,
            )
            return
        # Fail closed when no indexer proxy carries the requested tag so Prowlarr
        # cannot silently route newly seeded indexers over the direct host IP.
        try:
            has_proxy = prowlarr_lib.has_prowlarr_proxy_for_tag(base_url, prowlarr_key, tag_id)
        except (RuntimeError, ValueError, OSError) as exc:
            print(
                f"Warning: could not verify proxy for Prowlarr tag '{safe_tag}' ({exc}); "
                "skipping PROWLARR_INDEXERS.",
                file=sys.stderr,
            )
            return
        if not has_proxy:
            print(
                f"Warning: skipping PROWLARR_INDEXERS because no Prowlarr indexer proxy "
                f"carries tag '{safe_tag}'.",
                file=sys.stderr,
            )
            return
        tag_ids = (tag_id,)

    try:
        added, warnings = prowlarr_lib.ensure_prowlarr_indexers(
            base_url, prowlarr_key, indexer_defs, tag_ids=tag_ids
        )
    except prowlarr_lib.ProwlarrTransportError as exc:
        if exc.added:
            print(f"Added Prowlarr indexers from PROWLARR_INDEXERS: {', '.join(exc.added)}.")
        for warning in exc.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        print(
            f"Warning: could not seed Prowlarr indexers ({exc}); "
            "stopping remaining indexer requests.",
            file=sys.stderr,
        )
        return
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Warning: could not seed Prowlarr indexers ({exc}).", file=sys.stderr)
        return
    if added:
        print(f"Added Prowlarr indexers from PROWLARR_INDEXERS: {', '.join(added)}.")
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)


def print_prowlarr_migration_guidance(locip: str, jackett_dir: Path) -> None:
    """Print a secret-free Jackett -> Prowlarr side-by-side migration checklist when needed."""
    indexers = migrate.find_jackett_indexers(jackett_dir)
    if not indexers:
        return
    print("\n--- Jackett -> Prowlarr Side-by-Side Migration ---")
    print(f"  Jackett (keep open as reference): http://{locip}:9117")
    print(f"  Prowlarr (add indexers natively): http://{locip}:9696")
    print(f"  Detected Jackett indexers ({len(indexers)}): {', '.join(indexers)}")
    print(
        "  FlareSolverr proxy: Settings -> Indexers -> Indexer Proxies -> "
        "http://flaresolverr:8191 (tag: flaresolverr)"
    )
    print(
        "  Sync *arr apps:     Settings -> Apps -> "
        "http://sonarr:8989 | http://radarr:7878 | http://lidarr:8686 | "
        "http://lazylibrarian:5299"
    )
    print(
        "  Cleanup:            Remove old Jackett Torznab feeds in *arr once Prowlarr sync "
        "is verified."
    )


def configure_post_launch(
    locip: str,
    daemonun: str,
    daemonpass: str,
    is_upgrade: bool,
    puid: int,
    pgid: int,
    *,
    repo_root: Path,
    local_username: str = storage_lib.LOCAL_USERNAME,
    api_discovery_wait_timeout: float = 20.0,
    beszel_key_wait_timeout: float = 20.0,
    immich_ready_wait_timeout: float = 120.0,
    ntfy_ready_wait_timeout: float = 20.0,
    syncthing_ready_wait_timeout: float = 30.0,
    docker_service_cmd_fn: Callable[[str, str], object] = docker_service_cmd,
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
    """Configure running services post-launch: Deluge, Jackett, Beszel, ntfy, TLS, keys, and UI guides."""
    print("Configuring Deluge and Jackett")
    print("This may take a few minutes...\n")

    core_conf = Path("delugevpn/config/core.conf")
    if not vpn_lib.wait_for_file(core_conf, timeout=120.0):
        print(
            "Timed out waiting for delugevpn/config/core.conf. "
            "Check 'docker compose logs gluetun deluge'.",
            file=sys.stderr,
        )
        return 1

    # Stop deluge before editing core.conf/auth because deluged overwrites them on exit.
    docker_service_cmd_fn("stop", "deluge")
    try:
        # Remove Deluge's stale backup file so it cannot shadow patched core.conf.
        Path("delugevpn/config/core.conf~").unlink(missing_ok=True)
        try:
            deluge_res = migrate.patch_deluge_core_conf(
                core_conf, is_upgrade=is_upgrade, unified_media=unified_media
            )
            if deluge_res["cleared_listen_interface"]:
                print("Cleared stale VPN IP from delugevpn/config/core.conf listen_interface.")
        except ValueError as exc:
            print(f"Warning: could not parse delugevpn/config/core.conf ({exc}).", file=sys.stderr)
        try:
            migrate.ensure_deluge_auth_entry(Path("delugevpn/config/auth"), daemonun, daemonpass)
        except ValueError as exc:
            print(f"Warning: could not update delugevpn/config/auth ({exc}).", file=sys.stderr)
    except PermissionError as exc:
        print(
            f"Warning: could not update Deluge config ({exc}). "
            f"Container-owned files under delugevpn/config may be owned by {puid}:{pgid}.\n"
            "If upgrading from binhex/arch-delugevpn, check for a stale VPN IP in "
            "delugevpn/config/core.conf:\n"
            "  grep -E '\"(allow_remote|listen_interface)\"' delugevpn/config/core.conf\n"
            f"To patch it as '{local_username}':\n"
            "  docker stop deluge\n"
            f"  sudo -u {local_username} python3 -c 'from pathlib import Path; "
            "from lib import migrate; "
            'print(migrate.patch_deluge_core_conf(Path("delugevpn/config/core.conf"), '
            "is_upgrade=True))'\n"
            "  docker start deluge",
            file=sys.stderr,
        )
    finally:
        docker_service_cmd_fn("start", "deluge")

    jackett_conf = Path("jackett/Jackett/ServerConfig.json")
    if not vpn_lib.wait_for_file(jackett_conf, timeout=120.0):
        print(
            "Timed out waiting for jackett/Jackett/ServerConfig.json. "
            "Check 'docker compose logs jackett'.",
            file=sys.stderr,
        )
        return 1

    # Stop jackett before editing ServerConfig.json so it does not overwrite our change on exit.
    docker_service_cmd_fn("stop", "jackett")
    try:
        migrate.patch_jackett_flaresolverr_url(jackett_conf, locip)
    except PermissionError as exc:
        print(
            f"Warning: could not update Jackett FlareSolverrUrl ({exc}). "
            f"Container-owned files under jackett/Jackett may be owned by {puid}:{pgid}.",
            file=sys.stderr,
        )
    except ValueError as exc:
        print(
            f"Warning: could not parse jackett/Jackett/ServerConfig.json ({exc}).", file=sys.stderr
        )
    finally:
        docker_service_cmd_fn("start", "jackett")

    provision_beszel_agent_key(wait_timeout=beszel_key_wait_timeout)

    # Provision ntfy admin account and write-only publisher token once /v1/health reports
    # healthy, then wire WUD's optional ntfy batch trigger in wud/.env without overwriting edits.
    ntfy_creds: tuple[str, str] | None = None
    ntfy_env = Path("ntfy/.env")
    if ntfy_ready_wait_timeout > 0 and ntfy_env.is_file():
        ntfy_base_url = f"http://{locip}:{notify_lib.DEFAULT_NTFY_PORT}"
        if notify_lib.wait_for_ntfy_ready(ntfy_base_url, timeout=ntfy_ready_wait_timeout):
            try:
                ntfy_creds = notify_lib.provision_ntfy_auth(Path("ntfy"))
                if ntfy_creds is not None:
                    ntfy_topic, ntfy_token = ntfy_creds
                    if env_lib.sync_wud_ntfy_trigger(Path("wud"), ntfy_topic, ntfy_token):
                        print(f"Configured WUD ntfy trigger for topic '{ntfy_topic}' in wud/.env.")
                        recreate_wud = subprocess.run(
                            ["docker", "compose", "up", "-d", "--force-recreate", "wud"],
                            check=False,
                        )
                        if recreate_wud.returncode != 0:
                            print(
                                "Warning: could not recreate wud to load wud/.env; "
                                "run 'docker compose up -d --force-recreate wud'.",
                                file=sys.stderr,
                            )
            except (PermissionError, OSError, RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not provision ntfy auth or WUD trigger ({exc}); "
                    "check 'docker compose logs ntfy'.",
                    file=sys.stderr,
                )
        else:
            print(
                f"Warning: timed out waiting for {ntfy_base_url}/v1/health; check "
                "'docker compose logs ntfy' and re-run ./mediabox.sh to provision NTFY_TOKEN "
                "and WUD alerts.",
                file=sys.stderr,
            )

    # Defer homepage container recreate so PLEX_URL and discovered widget keys
    # trigger at most one `docker compose up -d --force-recreate homepage`.
    homepage_env_changed = False

    if not plex_is_https:
        plex_url, plex_is_https = plex_lib.discover_plex_url(
            locip, prefs_path=plex_lib.PLEX_PREFS_RELPATH
        )

    if plex_is_https:
        if homepage_lib.set_homepage_plex_url(Path("homepage"), plex_url, locip):
            print(f"Updated homepage/.env HOMEPAGE_VAR_PLEX_URL to {plex_url}.")
            homepage_env_changed = True

        tautulli_conf = Path("tautulli/config.ini")
        if vpn_lib.wait_for_file(tautulli_conf, timeout=30.0):
            docker_service_cmd_fn("stop", "tautulli")
            try:
                if plex_lib.patch_tautulli_plex_ssl(tautulli_conf, plex_url):
                    print(f"Configured Tautulli to connect to Plex over TLS ({plex_url}).")
            except PermissionError as exc:
                print(
                    f"Warning: could not update Tautulli Plex SSL config ({exc}). "
                    f"Container-owned files under tautulli/ may be owned by {puid}:{pgid}.\n"
                    "Enable Use SSL in Tautulli (Settings -> Plex Media Server -> Use SSL -> "
                    "Verify Server -> Save), or patch tautulli/config.ini as "
                    f"'{local_username}':\n"
                    "  docker stop tautulli\n"
                    f"  sudo -u {local_username} python3 -c 'from pathlib import Path; "
                    "from lib import plex; "
                    f'print(plex.patch_tautulli_plex_ssl(Path("tautulli/config.ini"), "{plex_url}"))\'\n'
                    "  docker start tautulli",
                    file=sys.stderr,
                )
            except (RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not update tautulli/config.ini ({exc}).",
                    file=sys.stderr,
                )
            finally:
                docker_service_cmd_fn("start", "tautulli")

    disc_sync = discover_and_sync_api_keys(
        repo_root,
        puid=puid,
        pgid=pgid,
        wait_timeout=api_discovery_wait_timeout,
        docker_service_cmd_fn=docker_service_cmd_fn,
    )
    discovered_keys = disc_sync.discovered_keys
    if disc_sync.homepage_env_changed:
        homepage_env_changed = True

    immich_creds: dict[str, str] = {}
    immich_status: dict[str, bool] = {}
    if immich_ready_wait_timeout > 0 and homepage_lib.find_empty_homepage_vars(
        Path("homepage"), ("HOMEPAGE_VAR_IMMICH_API_KEY",)
    ):
        immich_key = provision_immich_homepage_key(
            locip,
            ready_timeout=immich_ready_wait_timeout,
            creds_out=immich_creds,
            status_out=immich_status,
        )
        if immich_key:
            try:
                updated_immich = homepage_lib.fill_homepage_env_keys(
                    Path("homepage"), {"HOMEPAGE_VAR_IMMICH_API_KEY": immich_key}
                )
                if updated_immich:
                    print("Auto-populated homepage/.env keys: HOMEPAGE_VAR_IMMICH_API_KEY")
                    homepage_env_changed = True
            except (PermissionError, OSError, RuntimeError) as exc:
                print(
                    f"Warning: could not save Immich API key to homepage/.env ({exc}).",
                    file=sys.stderr,
                )

    # Idempotently wire high-signal ntfy health/import-failure alerts into Sonarr, Radarr,
    # and Prowlarr.
    if ntfy_creds is not None:
        ntfy_topic, ntfy_token = ntfy_creds
        for service, port, hp_var, api_version in (
            ("sonarr", 8989, "HOMEPAGE_VAR_SONARR_API_KEY", "v3"),
            ("radarr", 7878, "HOMEPAGE_VAR_RADARR_API_KEY", "v3"),
            ("prowlarr", 9696, "HOMEPAGE_VAR_PROWLARR_API_KEY", "v1"),
        ):
            api_key = discovered_keys.get(service, "").strip()
            if not api_key:
                hp_vals = [
                    val.strip()
                    for val in env_lib.read_env_values(Path("homepage/.env"), hp_var)
                    if val.strip()
                ]
                if hp_vals:
                    api_key = hp_vals[-1]
            if not api_key:
                continue
            try:
                if notify_lib.ensure_servarr_ntfy_notification(
                    f"http://{locip}:{port}",
                    api_key,
                    api_version=api_version,
                    topic=ntfy_topic,
                    token=ntfy_token,
                ):
                    print(f"Configured high-signal ntfy alerts in {service.capitalize()}.")
            except (RuntimeError, ValueError) as exc:
                print(
                    f"Warning: could not configure ntfy notifications in "
                    f"{service.capitalize()} ({exc}).",
                    file=sys.stderr,
                )

    # Backfill blank *arr keys into recyclarr/config/secrets.yml and run an initial sync
    # when new secrets were written (Recyclarr never forces a library-wide re-search).
    sync_recyclarr_from_keys(discovered_keys, pgid=pgid, run_initial_sync=True)

    # Idempotently configure Bazarr (Sonarr/Radarr links, English profile, free providers)
    # and Prowlarr (FlareSolverr/VPN proxies, *arr fullSync apps, opt-in PROWLARR_INDEXERS).
    provision_bazarr_defaults(locip, discovered_keys, ready_timeout=api_discovery_wait_timeout)
    provision_prowlarr_integrations(
        locip,
        discovered_keys,
        ready_timeout=api_discovery_wait_timeout,
        puid=puid,
        pgid=pgid,
        local_username=local_username,
        docker_service_cmd_fn=docker_service_cmd_fn,
    )

    # Run Syncthing folder provisioning after Immich readiness so fresh installs
    # have ${PHOTODIR}/library/.immich initialized before registering immich-library.
    syncthing_api_key = discovered_keys.get("syncthing", "").strip()
    if not syncthing_api_key:
        hp_st_values = [
            val.strip()
            for val in env_lib.read_env_values(
                Path("homepage/.env"), "HOMEPAGE_VAR_SYNCTHING_API_KEY"
            )
            if val.strip()
        ]
        if hp_st_values:
            syncthing_api_key = hp_st_values[-1]
    if syncthing_api_key:
        provision_syncthing_gui_auth(
            locip,
            syncthing_api_key,
            ready_timeout=syncthing_ready_wait_timeout,
            pgid=pgid,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
        )
    elif syncthing_ready_wait_timeout > 0:
        print(
            "Warning: Syncthing API key was not discovered; set a Web UI login manually "
            f"under Settings -> GUI at http://{locip}:8384.",
            file=sys.stderr,
        )

    if homepage_env_changed:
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

    if external_photo_dir or previous_external_photo_dir:
        provision_immich_external_library(
            locip,
            external_photo_dir=external_photo_dir,
            previous_external_photo_dir=previous_external_photo_dir,
            ready_timeout=immich_ready_wait_timeout,
            exclusion_patterns=external_exclusions,
            immich_creds=immich_creds,
            immich_status=immich_status,
        )

    if photo_dir and import_source is not None:
        can_import = bool(immich_creds)
        if not can_import and immich_ready_wait_timeout > 0:
            base_url = f"http://{locip}:2283"
            quoted_src = shlex.quote(str(import_source))
            if immich_status.get("timed_out"):
                print(
                    "Skipping photo import because Immich did not respond in time; "
                    "run once Immich is up:\n"
                    f"  ./mediabox.sh --import-immich {quoted_src}",
                    file=sys.stderr,
                )
            else:
                print("Checking Immich readiness for photo import...")
                try:
                    cfg = immich_lib.wait_for_immich_ready(
                        base_url, timeout=immich_ready_wait_timeout
                    )
                except (KeyboardInterrupt, EOFError):
                    print("\nSkipping Immich photo import.", file=sys.stderr)
                except ValueError as exc:
                    print(
                        f"Warning: invalid Immich URL ({exc}); skipping photo import.",
                        file=sys.stderr,
                    )
                else:
                    if cfg is None:
                        print(
                            "Warning: Immich did not respond in time "
                            "(check 'docker compose logs immich-server'); run once Immich is up:\n"
                            f"  ./mediabox.sh --import-immich {quoted_src}",
                            file=sys.stderr,
                        )
                    elif not cfg.get("isInitialized"):
                        print(
                            f"Warning: Immich has no administrator account yet; create one at "
                            f"{base_url} then run:\n"
                            f"  ./mediabox.sh --import-immich {quoted_src}",
                            file=sys.stderr,
                        )
                    else:
                        can_import = True
        if can_import:
            prompt_immich_photo_import(
                locip,
                repo_root=repo_root,
                photo_dir=photo_dir,
                external_photo_dir=external_photo_dir,
                cli_version=cli_version,
                creds=immich_creds,
                source_path=str(import_source),
                caller_cwd=caller_cwd,
                fatal_on_error=False,
            )
    elif photo_dir and immich_creds and prompt_import_if_unset:
        # Preserve interactive post-launch import prompt when _configure_post_launch is called
        # directly without an upfront import_source decision from main().
        prompt_immich_photo_import(
            locip,
            repo_root=repo_root,
            photo_dir=photo_dir,
            external_photo_dir=external_photo_dir,
            cli_version=cli_version,
            creds=immich_creds,
            caller_cwd=caller_cwd,
            fatal_on_error=False,
        )

    if ntfy_creds is not None:
        print_alerting_and_backrest_guidance(
            locip, ntfy_creds=ntfy_creds, backrest_repos_dir=backrest_repos_dir
        )

    print_prowlarr_migration_guidance(locip, Path("jackett"))

    stale_ovpn = migrate.find_stale_openvpn_files(repo_root)
    if stale_ovpn:
        print(
            "\nSecurity notice: obsolete OpenVPN files from the legacy binhex VPN images "
            "still exist on disk (including plaintext credentials if present):"
        )
        for path in stale_ovpn:
            print(f"  - {path.relative_to(repo_root)}")
        print("Remove them once you confirm Gluetun, Deluge, and SABnzbd are working.\n")

    return 0
