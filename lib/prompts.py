"""Interactive terminal prompts and path validation helpers for Mediabox setup."""

from __future__ import annotations

import contextlib
import getpass
import os
import sys
from pathlib import Path

from lib import dozzle as dozzle_lib
from lib import immich as immich_lib
from lib import migrate
from lib import storage as storage_lib
from lib import system as sys_lib


def prompt_text(prompt: str, default: str = "") -> str:
    """Read a stripped line of input, returning default when blank."""
    value = input(prompt).strip()
    return value if value else default


def infer_browse_start_dir(
    current_value: str = "",
    existing_dirs: dict[str, str] | None = None,
    fallback: Path | None = None,
) -> Path:
    """Pick a sensible starting folder for interactive directory browsing."""
    if current_value.strip():
        candidate = Path(current_value.strip()).expanduser()
        if candidate.is_dir():
            return candidate
        if candidate.parent.is_dir():
            return candidate.parent

    if existing_dirs:
        parents: list[str] = []
        for val in existing_dirs.values():
            cleaned = val.strip()
            if not cleaned:
                continue
            p = Path(cleaned).expanduser()
            parent = p.parent if p.parent != p else p
            if parent.is_dir():
                parents.append(str(parent.resolve()))
        if parents:
            with contextlib.suppress(ValueError):
                common = Path(os.path.commonpath(parents))
                if common.is_dir():
                    return common

    if fallback is not None and fallback.is_dir():
        return fallback
    return Path("/")


def prompt_media_dir_path(
    prompt: str,
    *,
    default: str = "",
    browse_start: Path | None = None,
    allow_new: bool = True,
) -> str:
    """Prompt for a directory path with Tab completion, '?' browsing, and unwritable-parent guard."""
    while True:
        with sys_lib.directory_tab_completion():
            value = prompt_text(prompt, default=default)
        if not value:
            return ""
        if value == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=allow_new)
            if chosen is None:
                continue
            value = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(value)}")

        if any(ch in value for ch in (":", "\n", "\r")):
            print(
                "Warning: directory path cannot contain ':', newlines, or carriage returns.",
                file=sys.stderr,
            )
            continue

        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(value)}' is a relative path; "
                "enter an absolute path (starting with '/' or '~/') so Docker mounts a host "
                "directory.",
                file=sys.stderr,
            )
            continue
        normalized = str(candidate)
        if candidate.is_symlink():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' is a symlink; "
                "enter the real target directory path instead.",
                file=sys.stderr,
            )
            continue
        if candidate.is_dir():
            return normalized
        if candidate.exists():
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' exists and is not "
                "a directory.",
                file=sys.stderr,
            )
            if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                continue
            return normalized
        unwritable = storage_lib.find_unwritable_paths((candidate,))
        if unwritable:
            print(
                f"Warning: '{sys_lib.sanitize_terminal_text(normalized)}' does not exist and "
                f"cannot be created under '{unwritable[0]}' "
                "(permission denied — check for a typo).",
                file=sys.stderr,
            )
            if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                continue
        return normalized


def prompt_external_photo_dir_path(
    *,
    repo_root: Path,
    default: str = "",
    photo_dir: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional existing Immich external photo directory (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional Immich/Syncthing EXTERNAL photo library "
            "(mounted read-write in place; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional Immich/Syncthing EXTERNAL photo library "
            "(mounted read-write in place; Enter to skip, full path - /path/to/existing-photos): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else repo_root / "content/photos"
    )
    while True:
        with sys_lib.directory_tab_completion():
            raw = prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=False)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = immich_lib.validate_external_photo_dir(
                candidate, effective_photo_dir, repo_root=repo_root
            )
            return str(validated)
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )


def prompt_media_root_path(
    *,
    repo_root: Path,
    default: str = "",
    photo_dir: str = "",
    external_photo_dir: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional unified /data media root for hardlinks (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional unified /data media root for hardlinks & atomic moves "
            "(mounts at /data; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional unified /data media root for hardlinks & atomic moves "
            "(mounts at /data; Enter to skip, full path - /path/to/data): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else repo_root / "content/photos"
    )
    effective_ext_photo_dir = (
        Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    )
    while True:
        with sys_lib.directory_tab_completion():
            raw = prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=True)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = migrate.validate_media_root(
                candidate,
                repo_root=repo_root,
                photo_dir=effective_photo_dir,
                external_photo_dir=effective_ext_photo_dir,
            )
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )
            continue

        if not validated.exists():
            unwritable = storage_lib.find_unwritable_paths((validated,))
            if unwritable:
                print(
                    f"Warning: '{sys_lib.sanitize_terminal_text(str(validated))}' does not exist "
                    f"and cannot be created under '{unwritable[0]}' "
                    "(permission denied — check for a typo).",
                    file=sys.stderr,
                )
                if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                    continue
        return str(validated)


def prompt_backrest_repos_dir_path(
    *,
    repo_root: Path,
    default: str = "",
    photo_dir: str = "",
    external_photo_dir: str = "",
    media_root: str = "",
    browse_start: Path | None = None,
) -> str:
    """Prompt for an optional Backrest Restic repositories dir (or 'none' to clear)."""
    if default:
        prompt = (
            "Where is your optional Backrest Restic repositories directory "
            "(mounts at /repos; Enter to keep, 'none' to disable) "
            f"[{default}]: "
        )
    else:
        prompt = (
            "Where is your optional Backrest Restic repositories directory "
            "(mounts at /repos; Enter to skip, full path - /path/to/restic-repos): "
        )
    effective_photo_dir = (
        Path(photo_dir).expanduser() if photo_dir.strip() else repo_root / "content/photos"
    )
    effective_ext_photo_dir = (
        Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    )
    effective_media_root = Path(media_root).expanduser() if media_root.strip() else None
    while True:
        with sys_lib.directory_tab_completion():
            raw = prompt_text(prompt, default=default)
        if not raw:
            return ""
        if default and raw.lower() == "none":
            return ""
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=True)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")

        candidate = Path(raw).expanduser()
        try:
            validated = migrate.validate_backrest_repos_dir(
                candidate,
                repo_root=repo_root,
                photo_dir=effective_photo_dir,
                external_photo_dir=effective_ext_photo_dir,
                media_root=effective_media_root,
            )
        except ValueError as exc:
            print(
                f"Warning: {sys_lib.sanitize_terminal_text(str(exc))}",
                file=sys.stderr,
            )
            continue

        if not validated.exists():
            unwritable = storage_lib.find_unwritable_paths((validated,))
            if unwritable:
                print(
                    f"Warning: '{sys_lib.sanitize_terminal_text(str(validated))}' does not exist "
                    f"and cannot be created under '{unwritable[0]}' "
                    "(permission denied — check for a typo).",
                    file=sys.stderr,
                )
                if sys_lib.prompt_yes_no("Re-enter this path?", default=True):
                    continue
        return str(validated)


def prompt_media_directories(
    *, repo_root: Path, existing: dict[str, str] | None = None
) -> dict[str, str]:
    """Prompt for all Mediabox media directories and optional overlay folders."""
    current = existing or {}
    has_existing = any(current.values())
    if has_existing:
        print(
            "\nEnter updated full paths for any media directories you want to change.\n"
            "Press Enter to keep the current path in [brackets] (or use ./content if unset).\n"
            "Tip: press Tab to autocomplete paths, or enter '?' to browse folders.\n"
        )
    else:
        print(
            "\nIf you already have media directories you want to use, enter their full paths next.\n"
            "Press Enter to let Mediabox create default directories under ./content.\n"
            "Tip: press Tab to autocomplete paths, or enter '?' to browse folders.\n"
        )

    specs = (
        ("DLDIR", "Where do you store your DOWNLOADS?", "/path/to/downloads"),
        ("TVDIR", "Where do you store your TV media?", "/path/to/tv"),
        ("MISCDIR", "Where do you store your MISC media?", "/path/to/misc"),
        ("MOVIEDIR", "Where do you store your MOVIE media?", "/path/to/movies"),
        ("MUSICDIR", "Where do you store your MUSIC media?", "/path/to/music"),
        ("BOOKDIR", "Where do you store your BOOK media?", "/path/to/books"),
        ("PODCASTDIR", "Where do you store your PODCAST media?", "/path/to/podcasts"),
        (
            "PHOTODIR",
            "Where should Immich (photo manager) store its managed photo data "
            "(library, uploads, thumbnails; separate from existing photo archives)?",
            "/path/to/immich-data",
        ),
    )
    resolved: dict[str, str] = {}
    for key, question, example in specs:
        prev = current.get(key, "").strip()
        prompt = f"{question} [{prev}]: " if prev else f"{question} (full path - {example}): "
        browse_start = infer_browse_start_dir(prev, existing_dirs={**current, **resolved})
        resolved[key] = prompt_media_dir_path(prompt, default=prev, browse_start=browse_start)

    prev_ext = current.get("IMMICH_EXTERNAL_PHOTODIR", "").strip()
    ext_browse_start = infer_browse_start_dir(prev_ext, existing_dirs={**current, **resolved})
    resolved["IMMICH_EXTERNAL_PHOTODIR"] = prompt_external_photo_dir_path(
        repo_root=repo_root,
        default=prev_ext,
        photo_dir=resolved["PHOTODIR"],
        browse_start=ext_browse_start,
    )

    prev_media_root = current.get("MEDIAROOT", "").strip()
    media_root_browse_start = infer_browse_start_dir(
        prev_media_root, existing_dirs={**current, **resolved}
    )
    resolved["MEDIAROOT"] = prompt_media_root_path(
        repo_root=repo_root,
        default=prev_media_root,
        photo_dir=resolved["PHOTODIR"],
        external_photo_dir=resolved["IMMICH_EXTERNAL_PHOTODIR"],
        browse_start=media_root_browse_start,
    )

    prev_backrest_repos = current.get("BACKREST_REPOS_DIR", "").strip()
    backrest_browse_start = infer_browse_start_dir(
        prev_backrest_repos, existing_dirs={**current, **resolved}
    )
    resolved["BACKREST_REPOS_DIR"] = prompt_backrest_repos_dir_path(
        repo_root=repo_root,
        default=prev_backrest_repos,
        photo_dir=resolved["PHOTODIR"],
        external_photo_dir=resolved["IMMICH_EXTERNAL_PHOTODIR"],
        media_root=resolved["MEDIAROOT"],
        browse_start=backrest_browse_start,
    )
    return resolved


def prompt_storage_label(prompt_text_msg: str) -> str | None:
    """Prompt for an optional Immich storage label, validating safe folder characters."""
    while True:
        raw = prompt_text(prompt_text_msg)
        if not raw:
            return None
        try:
            return immich_lib.validate_storage_label(raw)
        except ValueError as exc:
            print(
                f"Invalid storage label '{raw}' ({exc}); try again or press Enter to skip.",
                file=sys.stderr,
            )


def prompt_immich_import_source(
    photo_dir: str,
    *,
    repo_root: Path,
    caller_cwd: Path,
    external_photo_dir: str = "",
) -> Path | None:
    """Optionally collect and validate an existing photo directory before stopping containers."""
    if not sys_lib.prompt_yes_no(
        "Would you like to import photos from an existing directory into Immich (photo manager) "
        "after startup (read-only copy; originals stay untouched)?",
        default=False,
    ):
        return None

    photo_dir_path = Path(photo_dir).expanduser() if photo_dir else repo_root / "content/photos"
    ext_dir_path = Path(external_photo_dir).expanduser() if external_photo_dir.strip() else None
    browse_start = photo_dir_path.parent if photo_dir_path.parent.is_dir() else caller_cwd
    while True:
        with sys_lib.directory_tab_completion(base_dir=caller_cwd):
            raw = prompt_text(
                "  Existing photo directory to import "
                "(full path, Tab to complete, '?' to browse, Enter to skip): "
            )
        if not raw:
            return None
        if raw == "?":
            chosen = sys_lib.browse_directory(browse_start, allow_new=False)
            if chosen is None:
                continue
            raw = str(chosen)
            print(f"  Selected: {sys_lib.sanitize_terminal_text(raw)}")
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = (caller_cwd / candidate).resolve()
        try:
            return immich_lib.validate_import_source(
                candidate,
                photo_dir_path,
                repo_root=repo_root,
                external_photo_dir=ext_dir_path,
            )
        except ValueError as exc:
            print(f"Invalid import source ({exc}). Please try another path.", file=sys.stderr)


def prompt_deluge_credentials() -> tuple[str, str]:
    """Prompt for non-empty Deluge daemon credentials free of ':' and newlines."""
    print("You need to set a username and password for programs to access\nthe Deluge daemon.")
    while True:
        daemonun = input("What would you like to use as the access username?: ").strip()
        if not daemonun:
            print("Deluge daemon username cannot be empty.", file=sys.stderr)
            continue
        if any(ch in daemonun for ch in (":", "\n", "\r")):
            print("Deluge daemon username cannot contain ':' or newlines.", file=sys.stderr)
            continue
        break

    while True:
        daemonpass = getpass.getpass(
            "What would you like to use as the access password? (Will not be echoed): "
        )
        print()
        if not daemonpass:
            print("Deluge daemon password cannot be empty.", file=sys.stderr)
            continue
        if any(ch in daemonpass for ch in (":", "\n", "\r")):
            print("Deluge daemon password cannot contain ':' or newlines.", file=sys.stderr)
            continue
        break

    return daemonun, daemonpass


def prompt_dozzle_credentials(*, default_username: str = "admin") -> tuple[str, str]:
    """Prompt for a Dozzle Web UI username and confirmed password (hidden input)."""
    while True:
        raw_user = input(f"  Dozzle username [{default_username}]: ").strip() or default_username
        try:
            username = dozzle_lib.validate_dozzle_username(raw_user)
            break
        except ValueError as exc:
            print(f"Warning: {exc}", file=sys.stderr)

    while True:
        password = getpass.getpass("  Dozzle password (Will not be echoed): ")
        try:
            dozzle_lib.validate_dozzle_password(password)
        except ValueError as exc:
            print(f"Warning: {exc}", file=sys.stderr)
            continue
        confirm = getpass.getpass("  Confirm Dozzle password (Will not be echoed): ")
        if password != confirm:
            print("Warning: passwords did not match; please try again.", file=sys.stderr)
            continue
        break

    return username, password


def prompt_kometa_tokens() -> dict[str, str]:
    """Optionally collect core Kometa tokens (hidden input, Enter to skip)."""
    if not sys_lib.prompt_yes_no(
        "Would you like to enter Kometa API tokens now "
        "(otherwise configure later via Kometa Quickstart)?",
        default=False,
    ):
        return {}

    print("\nEnter any Kometa tokens you have ready (input is hidden; press Enter to skip):")
    prompts = (
        ("plex", "  Plex token: "),
        ("tmdb", "  TMDb API key: "),
        ("tautulli", "  Tautulli API key: "),
        ("radarr", "  Radarr API token: "),
        ("sonarr", "  Sonarr API token: "),
    )
    tokens: dict[str, str] = {}
    for key, label in prompts:
        val = getpass.getpass(label).strip()
        if val:
            tokens[key] = val
    print()
    return tokens
