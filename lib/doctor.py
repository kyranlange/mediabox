"""Read-only health, security, permission, VPN, WUD, disk, and legacy audit checks."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib import env as env_lib
from lib import migrate
from lib import storage as storage_lib
from lib import system as sys_lib

CheckStatus = Literal["PASS", "WARN", "FAIL", "SKIP"]
CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]

STRICT_SECRET_FILES: tuple[str, ...] = (
    ".env",
    "beszel/.env",
    "homepage/.env",
    "immich/.env",
    "ntfy/.env",
    "recyclarr/.env",
    "wud/.env",
    "gluetun/.env",
    "gluetun/deluge.env",
    "gluetun/auth/config.toml",
)
GROUP_SECRET_FILES: tuple[str, ...] = (
    "dozzle/users.yml",
    "dozzle/users.yaml",
    "plex-meta-manager/config.yml",
    "recyclarr/config/secrets.yml",
)
# Directories restricted to owner-only (0700) access, unlike PRIVATE_DIRS (no world bits).
STRICT_PRIVATE_DIRS: tuple[str, ...] = ("gluetun/auth",)
PRIVATE_DIRS: tuple[str, ...] = storage_lib.PRIVATE_SERVICE_DIRS
WUD_EXCLUDED_SERVICES: tuple[str, ...] = (
    "backrest",
    "gluetun",
    "immich-machine-learning",
    "immich-postgres",
    "immich-redis",
    "immich-server",
    "syncthing",
)
REPO_MOUNT_DIRS: tuple[str, ...] = tuple(
    rel for rel, _service in storage_lib.REPO_CONTAINER_MOUNT_DIRS
)
_DIR_ENV_KEYS: tuple[str, ...] = (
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
_SERVICES_HEADER_RE = re.compile(r"^services:\s*(?:#.*)?$")
_SERVICE_NAME_RE = re.compile(r"^( +)([a-zA-Z0-9][a-zA-Z0-9_.-]*):\s*(?:#.*)?$")
# Gluetun writes the active PIA forwarded port here without needing basic-auth HTTP credentials.
_GLUETUN_PORT_FORWARD_FILE = "/tmp/gluetun/forwarded_port"  # noqa: S108
_WUD_EXCLUDE_LABEL_KEY = "wud.trigger.exclude"
_WUD_EXCLUDE_LABEL_VALUE = "dockercompose.local"
_ADDUSER_REMEDIATION = (
    "sudo adduser --no-create-home --shell /bin/false --group --system mediabox && "
    "sudo usermod -aG docker mediabox"
)


@dataclass(frozen=True)
class CheckResult:
    """Result of one read-only doctor check."""

    name: str
    status: CheckStatus
    summary: str
    remediation: str = ""


def _default_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=15.0, check=False)


def _sanitize(text: str) -> str:
    return sys_lib.sanitize_terminal_text(text)


def _has_control_chars(text: str) -> bool:
    return _sanitize(text) != text


def _safe_lstat(path: Path) -> tuple[os.stat_result | None, OSError | None]:
    try:
        return os.lstat(path), None
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except OSError as exc:
        return None, exc


def _format_remediation(commands: list[str], notes: list[str]) -> str:
    dedup_cmds = list(dict.fromkeys(commands))
    dedup_notes = list(dict.fromkeys(notes))
    parts: list[str] = []
    if dedup_cmds:
        parts.append(" && ".join(dedup_cmds))
    if dedup_notes:
        parts.append("; ".join(dedup_notes))
    return "; ".join(parts)


def check_secret_permissions(repo_root: Path, *, gid: int | None = None) -> CheckResult:
    """Verify modes, group ownership, and non-symlink status on secrets and private dirs."""
    issues: list[str] = []
    warnings: list[str] = []
    commands: list[str] = []
    notes: list[str] = []
    checked_ancestors: set[str] = set()
    blocked_ancestors: set[str] = set()

    def _check_ancestors(rel_name: str) -> bool:
        parts = Path(rel_name).parts[:-1]
        current = Path()
        for part in parts:
            current = current / part
            anc_rel = str(current)
            if anc_rel in blocked_ancestors:
                return False
            if anc_rel in checked_ancestors:
                continue
            checked_ancestors.add(anc_rel)
            st, err = _safe_lstat(repo_root / current)
            if err is not None:
                warnings.append(f"could not inspect {_sanitize(anc_rel)} ({_sanitize(str(err))})")
                blocked_ancestors.add(anc_rel)
                return False
            if st is None:
                continue
            if stat.S_ISLNK(st.st_mode):
                issues.append(f"{_sanitize(anc_rel)} is a symlink")
                notes.append(f"replace symlink {_sanitize(anc_rel)} with a real directory")
                blocked_ancestors.add(anc_rel)
                return False
            if not stat.S_ISDIR(st.st_mode):
                issues.append(f"{_sanitize(anc_rel)} is not a directory")
                blocked_ancestors.add(anc_rel)
                return False
        return True

    def _add_cmd_or_note(path: Path, cmd: str, fallback_note: str) -> None:
        if _has_control_chars(str(path)):
            notes.append(_sanitize(fallback_note))
        else:
            commands.append(cmd)

    strict_rels: list[str] = list(STRICT_SECRET_FILES)
    hist_rel = "historical/env_files"
    if _check_ancestors(hist_rel):
        hist_dir = repo_root / hist_rel
        hist_st, hist_err = _safe_lstat(hist_dir)
        if hist_err is not None:
            warnings.append(f"could not inspect {hist_rel} ({_sanitize(str(hist_err))})")
        elif hist_st is not None:
            if stat.S_ISLNK(hist_st.st_mode):
                issues.append(f"{hist_rel} is a symlink")
                notes.append(f"replace symlink {hist_rel} with a real directory")
            elif not stat.S_ISDIR(hist_st.st_mode):
                issues.append(f"{hist_rel} is not a directory")
            else:
                try:
                    for entry in sorted(os.scandir(hist_dir), key=lambda item: item.name):
                        if entry.name.endswith(".env"):
                            strict_rels.append(f"{hist_rel}/{entry.name}")
                except OSError as exc:
                    warnings.append(f"could not scan {hist_rel} ({_sanitize(str(exc))})")

    for rel_name in strict_rels:
        if not _check_ancestors(rel_name):
            continue
        path = repo_root / rel_name
        st, err = _safe_lstat(path)
        if err is not None:
            warnings.append(f"could not inspect {_sanitize(rel_name)} ({_sanitize(str(err))})")
            continue
        if st is None:
            continue
        safe_rel = _sanitize(rel_name)
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{safe_rel} is a symlink")
            notes.append(f"replace symlink {safe_rel} with a regular chmod 600 file")
            continue
        if not stat.S_ISREG(st.st_mode):
            issues.append(f"{safe_rel} is not a regular file")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o077:
            issues.append(f"{safe_rel} has mode {mode:04o} (expected 0600)")
            _add_cmd_or_note(
                path,
                f"chmod 600 {shlex.quote(str(path))}",
                f"run chmod 600 on {safe_rel}",
            )

    for rel_name in GROUP_SECRET_FILES:
        if not _check_ancestors(rel_name):
            continue
        path = repo_root / rel_name
        st, err = _safe_lstat(path)
        if err is not None:
            warnings.append(f"could not inspect {_sanitize(rel_name)} ({_sanitize(str(err))})")
            continue
        if st is None:
            continue
        safe_rel = _sanitize(rel_name)
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{safe_rel} is a symlink")
            notes.append(f"replace symlink {safe_rel} with a regular chmod 640 file")
            continue
        if not stat.S_ISREG(st.st_mode):
            issues.append(f"{safe_rel} is not a regular file")
            continue
        mode = stat.S_IMODE(st.st_mode)
        bad_mode = bool(mode & 0o027)
        bad_gid = gid is not None and st.st_gid != gid
        if bad_mode:
            issues.append(f"{safe_rel} has mode {mode:04o} (expected 0640)")
        if bad_gid:
            issues.append(f"{safe_rel} has gid {st.st_gid} (expected {gid})")
        if bad_mode or bad_gid:
            quoted = shlex.quote(str(path))
            _add_cmd_or_note(
                path,
                f"sudo chgrp mediabox {quoted} && sudo chmod 640 {quoted}",
                f"set group mediabox and mode 0640 on {safe_rel}",
            )

    for rel_name in STRICT_PRIVATE_DIRS:
        if not _check_ancestors(rel_name):
            continue
        path = repo_root / rel_name
        st, err = _safe_lstat(path)
        if err is not None:
            warnings.append(f"could not inspect {_sanitize(rel_name)} ({_sanitize(str(err))})")
            continue
        if st is None:
            continue
        safe_rel = _sanitize(rel_name)
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{safe_rel} is a symlink")
            notes.append(f"replace symlink {safe_rel} with a real chmod 700 directory")
            continue
        if not stat.S_ISDIR(st.st_mode):
            issues.append(f"{safe_rel} is not a directory")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o077:
            issues.append(f"{safe_rel} has mode {mode:04o} (expected 0700)")
            _add_cmd_or_note(
                path,
                f"chmod 700 {shlex.quote(str(path))}",
                f"run chmod 700 on {safe_rel}",
            )

    for rel_name in PRIVATE_DIRS:
        if not _check_ancestors(rel_name):
            continue
        path = repo_root / rel_name
        st, err = _safe_lstat(path)
        if err is not None:
            warnings.append(f"could not inspect {_sanitize(rel_name)} ({_sanitize(str(err))})")
            continue
        if st is None:
            continue
        safe_rel = _sanitize(rel_name)
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{safe_rel} is a symlink")
            notes.append(f"replace symlink {safe_rel} with a real directory")
            continue
        if not stat.S_ISDIR(st.st_mode):
            issues.append(f"{safe_rel} is not a directory")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o007:
            issues.append(f"{safe_rel} has mode {mode:04o} (expected no world access)")
            _add_cmd_or_note(
                path,
                f"chmod o-rwx {shlex.quote(str(path))}",
                f"run chmod o-rwx on {safe_rel}",
            )

    remediation = _format_remediation(commands, notes)
    if issues:
        summary = "; ".join([*issues, *warnings])
        return CheckResult("Secrets", "FAIL", summary, remediation)
    if warnings:
        return CheckResult("Secrets", "WARN", "; ".join(warnings), remediation)
    return CheckResult("Secrets", "PASS", "all present secret files and private directories locked")


def check_mount_permissions(
    repo_root: Path,
    *,
    uid: int,
    gid: int,
    dirs: dict[str, str],
) -> CheckResult:
    """Verify non-root mediabox write access on repo mounts and configured directories."""
    unwritable: list[tuple[Path, str]] = []
    uninspectable: list[str] = []
    truncated_dirs: list[tuple[Path, str]] = []

    abs_dir = repo_root / "audiobookshelf"
    abs_st, abs_err = _safe_lstat(abs_dir)
    if abs_err is not None:
        uninspectable.append("audiobookshelf")
    elif abs_st is not None:
        if stat.S_ISLNK(abs_st.st_mode):
            try:
                abs_dir = abs_dir.resolve(strict=True)
            except (OSError, RuntimeError):
                uninspectable.append("audiobookshelf")
                abs_st = None
            else:
                abs_st, abs_err = _safe_lstat(abs_dir)
                if abs_err is not None or abs_st is None:
                    uninspectable.append("audiobookshelf")
        if abs_st is not None and stat.S_ISDIR(abs_st.st_mode):
            try:
                ok, truncated = migrate.check_tree_writable_by_ids(abs_dir, uid, gid)
                if not ok:
                    unwritable.append((abs_dir, "audiobookshelf"))
                elif truncated:
                    truncated_dirs.append((abs_dir, "audiobookshelf"))
            except PermissionError:
                uninspectable.append("audiobookshelf")
            except OSError:
                unwritable.append((abs_dir, "audiobookshelf"))

    candidates: list[tuple[Path, str]] = [(repo_root / rel, rel) for rel in REPO_MOUNT_DIRS]
    photo_dir = dirs.get("PHOTODIR", "").strip()
    if photo_dir:
        candidates.extend(
            [
                (Path(photo_dir), photo_dir),
                (Path(photo_dir, "backups"), str(Path(photo_dir, "backups"))),
                (Path(photo_dir, "library"), str(Path(photo_dir, "library"))),
            ]
        )
    ext_dir = dirs.get("IMMICH_EXTERNAL_PHOTODIR", "").strip()
    if ext_dir:
        candidates.append((Path(ext_dir), ext_dir))
    book_dir = dirs.get("BOOKDIR", "").strip()
    if book_dir:
        audio_books = Path(book_dir, "Audio Books")
        candidates.append((audio_books, str(audio_books)))
    podcast_dir = dirs.get("PODCASTDIR", "").strip()
    if podcast_dir:
        candidates.append((Path(podcast_dir), podcast_dir))
    dl_dir = dirs.get("DLDIR", "").strip()
    if dl_dir:
        candidates.extend(
            [
                (Path(dl_dir, "complete"), str(Path(dl_dir, "complete"))),
                (Path(dl_dir, "complete", "books"), str(Path(dl_dir, "complete", "books"))),
                (Path(dl_dir, "incomplete"), str(Path(dl_dir, "incomplete"))),
            ]
        )
    media_root = dirs.get("MEDIAROOT", "").strip()
    if media_root:
        candidates.extend(
            (path, str(path)) for path in storage_lib.unified_media_mount_paths(media_root)
        )
    backrest_repos = dirs.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos:
        candidates.append((Path(backrest_repos), backrest_repos))

    for path, label in candidates:
        st, err = _safe_lstat(path)
        if err is not None:
            uninspectable.append(label)
            continue
        if st is None:
            continue
        if stat.S_ISLNK(st.st_mode):
            try:
                path = path.resolve(strict=True)
            except (OSError, RuntimeError):
                uninspectable.append(label)
                continue
            st, err = _safe_lstat(path)
            if err is not None or st is None:
                uninspectable.append(label)
                continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        try:
            if not migrate.check_dir_writable_by_ids(path, uid, gid):
                unwritable.append((path, label))
        except PermissionError:
            uninspectable.append(label)
        except OSError:
            unwritable.append((path, label))

    if unwritable:
        joined = ", ".join(_sanitize(label) for _path, label in unwritable)
        commands: list[str] = []
        notes: list[str] = []
        for path, label in unwritable:
            if _has_control_chars(str(path)):
                notes.append(f"fix ownership/mode on {_sanitize(label)} for {uid}:{gid}")
            else:
                quoted = shlex.quote(str(path))
                commands.append(f"sudo chgrp -R {gid} {quoted} && sudo chmod -R g+rwX {quoted}")
        return CheckResult(
            "Mounts",
            "FAIL",
            f"not writable by {uid}:{gid}: {joined}",
            _format_remediation(commands, notes),
        )
    if uninspectable or truncated_dirs:
        parts: list[str] = []
        commands = []
        notes = []
        if uninspectable:
            parts.append(
                f"could not inspect (permission denied): "
                f"{', '.join(_sanitize(label) for label in uninspectable)}"
            )
        if truncated_dirs:
            labels = ", ".join(_sanitize(label) for _path, label in truncated_dirs)
            parts.append(f"check stopped after inspecting the first 1000 entries: {labels}")
            for path, label in truncated_dirs:
                if _has_control_chars(str(path)):
                    notes.append(f"ensure full ownership on {_sanitize(label)} for {uid}:{gid}")
                else:
                    commands.append(f"sudo chown -R {uid}:{gid} {shlex.quote(str(path))}")
        return CheckResult(
            "Mounts",
            "WARN",
            "; ".join(parts),
            _format_remediation(commands, notes),
        )
    return CheckResult("Mounts", "PASS", f"all present mounts writable by {uid}:{gid}")


def check_gluetun_health(*, runner: CommandRunner | None = None) -> CheckResult:
    """Inspect Gluetun container health and forwarded VPN port without modifying state."""
    run = _default_runner if runner is None else runner
    try:
        inspect_proc = run(
            [
                "docker",
                "inspect",
                "--format",
                "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                "gluetun",
            ]
        )
    except (subprocess.TimeoutExpired, OSError):
        return CheckResult("Gluetun", "SKIP", "Docker CLI unavailable")

    if inspect_proc.returncode != 0:
        detail = _sanitize((inspect_proc.stderr or inspect_proc.stdout or "").strip())
        lowered = detail.lower()
        if any(
            token in lowered for token in ("cannot connect", "permission denied", "no such object")
        ):
            return CheckResult("Gluetun", "SKIP", detail or "gluetun container unavailable")
        return CheckResult("Gluetun", "FAIL", detail or "failed to inspect gluetun")

    raw_state = (inspect_proc.stdout or "").strip()
    state, _, health = raw_state.partition("|")
    safe_state = _sanitize(state or "unknown")
    safe_health = _sanitize(health or "none")
    if state != "running" or health == "unhealthy":
        if state == "running" and health == "unhealthy":
            remediation = (
                "Run ./change_vpn.sh --if-unhealthy (or check 'docker compose logs gluetun')."
            )
        else:
            remediation = (
                "Check 'docker compose logs gluetun' and recreate gluetun, deluge, sabnzbd, "
                "and speedtest-vpn together ('docker compose up -d --force-recreate gluetun "
                "deluge sabnzbd speedtest-vpn')."
            )
        return CheckResult(
            "Gluetun",
            "FAIL",
            f"gluetun state={safe_state} health={safe_health}",
            remediation,
        )

    try:
        pf_proc = run(["docker", "exec", "gluetun", "cat", _GLUETUN_PORT_FORWARD_FILE])
    except (subprocess.TimeoutExpired, OSError):
        return CheckResult(
            "Gluetun",
            "WARN",
            f"gluetun {_sanitize(health or state)}; forwarded port query unavailable",
        )

    if pf_proc.returncode != 0:
        return CheckResult(
            "Gluetun",
            "WARN",
            f"gluetun {_sanitize(health or state)}; could not read forwarded port",
        )
    raw_port = (pf_proc.stdout or "").strip()
    if raw_port.isascii() and raw_port.isdigit():
        port = int(raw_port)
        if 1 <= port <= 65535:
            return CheckResult("Gluetun", "PASS", f"healthy; PIA forwarded port {port}")
    return CheckResult(
        "Gluetun",
        "WARN",
        f"gluetun {_sanitize(health or state)}; forwarded port is not assigned",
        "Check 'docker compose logs gluetun' or run ./change_vpn.sh --refresh.",
    )


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    idx = 0
    while idx < len(line):
        ch = line[idx]
        if ch == "'" and not in_double:
            if in_single and idx + 1 < len(line) and line[idx + 1] == "'":
                idx += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "\\" and in_double:
            idx += 2
            continue
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
        idx += 1
    return line


def _unquote_yaml_scalar(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        return cleaned[1:-1]
    return cleaned


def _extract_compose_services(compose_text: str) -> dict[str, list[str]]:
    """Slice top-level service blocks from docker-compose.yml without PyYAML."""
    lines = compose_text.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if _SERVICES_HEADER_RE.match(line):
            start_idx = idx + 1
            break
    if start_idx is None:
        return {}

    section_lines: list[str] = []
    for line in lines[start_idx:]:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not line.startswith((" ", "\t")):
            break
        section_lines.append(line)

    services: dict[str, list[str]] = {}
    service_indent: str | None = None
    current: str | None = None
    for line in section_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if current is not None:
                services[current].append(line)
            continue
        match = _SERVICE_NAME_RE.match(line)
        if match and (service_indent is None or match.group(1) == service_indent):
            service_indent = match.group(1)
            current = match.group(2)
            services[current] = []
            continue
        if current is not None:
            services[current].append(line)
    return services


def _service_has_wud_exclude_label(block_lines: list[str]) -> bool:
    """Return True when a service block declares wud.trigger.exclude=dockercompose.local in labels."""
    key_indent: int | None = None
    for line in block_lines:
        cleaned = _strip_yaml_comment(line)
        if cleaned.strip():
            indent = len(cleaned) - len(cleaned.lstrip(" "))
            if key_indent is None or indent < key_indent:
                key_indent = indent
    if key_indent is None:
        return False

    in_labels = False
    for line in block_lines:
        cleaned = _strip_yaml_comment(line)
        stripped = cleaned.strip()
        if not stripped:
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        if indent <= key_indent:
            in_labels = indent == key_indent and stripped == "labels:"
            continue
        if not in_labels:
            continue
        if stripped.startswith("- "):
            item = _unquote_yaml_scalar(stripped[2:])
            if item == f"{_WUD_EXCLUDE_LABEL_KEY}={_WUD_EXCLUDE_LABEL_VALUE}":
                return True
        elif ":" in stripped:
            key, val = stripped.split(":", 1)
            if (
                _unquote_yaml_scalar(key) == _WUD_EXCLUDE_LABEL_KEY
                and _unquote_yaml_scalar(val) == _WUD_EXCLUDE_LABEL_VALUE
            ):
                return True
    return False


def check_wud_overlay_safety(repo_root: Path, *, compose_file: str = "") -> CheckResult:
    """Confirm WUD excludes overlay-sensitive services and COMPOSE_FILE ordering is safe."""
    compose_path = repo_root / "docker-compose.yml"
    compose_st, compose_err = _safe_lstat(compose_path)
    if compose_err is not None:
        return CheckResult(
            "WUD",
            "FAIL",
            f"could not inspect docker-compose.yml ({_sanitize(str(compose_err))})",
        )
    if compose_st is None:
        return CheckResult("WUD", "SKIP", "docker-compose.yml not found")
    if stat.S_ISLNK(compose_st.st_mode) or not stat.S_ISREG(compose_st.st_mode):
        return CheckResult("WUD", "FAIL", "docker-compose.yml is not a regular file")

    try:
        services = _extract_compose_services(compose_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return CheckResult(
            "WUD",
            "FAIL",
            f"could not read docker-compose.yml ({_sanitize(str(exc))})",
        )

    issues: list[str] = []
    for svc in WUD_EXCLUDED_SERVICES:
        block = services.get(svc)
        if block is None:
            issues.append(f"{svc} service missing from docker-compose.yml")
        elif not _service_has_wud_exclude_label(block):
            issues.append(f"{svc} missing {_WUD_EXCLUDE_LABEL_KEY}={_WUD_EXCLUDE_LABEL_VALUE}")

    raw_entries = [entry.strip() for entry in compose_file.split(":") if entry.strip()]
    if raw_entries:
        for entry in raw_entries:
            safe_entry = _sanitize(entry)
            candidate = Path(entry)
            resolved = candidate if candidate.is_absolute() else repo_root / candidate
            try:
                exists = resolved.is_file()
            except OSError as exc:
                issues.append(
                    f"COMPOSE_FILE entry unreadable: {safe_entry} ({_sanitize(str(exc))})"
                )
                continue
            if not exists:
                issues.append(f"COMPOSE_FILE entry missing: {safe_entry}")
        if not any(Path(entry).name == "docker-compose.yml" for entry in raw_entries):
            issues.append("COMPOSE_FILE must include docker-compose.yml")
        override_positions = [
            idx
            for idx, entry in enumerate(raw_entries)
            if Path(entry).name == "docker-compose.override.yml"
        ]
        if len(override_positions) > 1:
            issues.append("docker-compose.override.yml listed more than once in COMPOSE_FILE")
        elif override_positions and override_positions[-1] != len(raw_entries) - 1:
            issues.append("docker-compose.override.yml must be last in COMPOSE_FILE")
        elif not override_positions:
            override_st, override_err = _safe_lstat(repo_root / "docker-compose.override.yml")
            if override_err is not None:
                issues.append(
                    f"could not inspect docker-compose.override.yml ({_sanitize(str(override_err))})"
                )
            elif override_st is not None:
                issues.append(
                    "docker-compose.override.yml exists on disk but is omitted from COMPOSE_FILE"
                )

    if issues:
        return CheckResult(
            "WUD",
            "FAIL",
            "; ".join(issues),
            "Restore wud.trigger.exclude labels or re-run ./mediabox.sh to rebuild COMPOSE_FILE.",
        )
    return CheckResult("WUD", "PASS", "WUD exclusions and COMPOSE_FILE ordering look safe")


def check_disk_space(
    paths: Iterable[Path],
    *,
    warn_percent: float = 85.0,
    fail_percent: float = 95.0,
) -> CheckResult:
    """Report disk usage across deduplicated mount devices."""
    seen_devs: set[int] = set()
    summaries: list[str] = []
    warnings: list[str] = []
    worst: CheckStatus = "PASS"

    for path in paths:
        safe_path = _sanitize(str(path))
        st, err = _safe_lstat(path)
        if err is not None:
            warnings.append(f"could not inspect {safe_path} ({_sanitize(str(err))})")
            continue
        if st is None or not stat.S_ISDIR(st.st_mode):
            continue
        try:
            dev_stat = os.stat(path)
        except OSError as exc:
            warnings.append(f"could not inspect {safe_path} ({_sanitize(str(exc))})")
            continue
        if dev_stat.st_dev in seen_devs:
            continue
        seen_devs.add(dev_stat.st_dev)
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            warnings.append(f"could not measure {safe_path} ({_sanitize(str(exc))})")
            continue
        if usage.total <= 0:
            continue
        used_pct = (usage.used / usage.total) * 100.0
        free_gib = usage.free / (1024**3)
        summaries.append(f"{safe_path}: {used_pct:.0f}% used ({free_gib:.1f} GiB free)")
        if used_pct >= fail_percent:
            worst = "FAIL"
        elif used_pct >= warn_percent and worst != "FAIL":
            worst = "WARN"

    if warnings and worst == "PASS":
        worst = "WARN"
    if not summaries and not warnings:
        return CheckResult("Disk", "SKIP", "no accessible paths to measure")
    remediation = (
        "Free disk space or prune unused Docker images ('docker image prune')."
        if any(marker in summary for summary in summaries for marker in ("% used",))
        and (worst == "FAIL" or (worst == "WARN" and not warnings))
        else ""
    )
    return CheckResult("Disk", worst, "; ".join([*summaries, *warnings]), remediation)


def check_stale_legacy(
    repo_root: Path,
    *,
    dl_dir: str = "",
    runner: CommandRunner | None = None,
) -> CheckResult:
    """Detect obsolete OpenVPN files, retired containers, legacy completed/, and .new files."""
    found: list[str] = []
    warnings: list[str] = []

    try:
        for ovpn_path in migrate.find_stale_openvpn_files(repo_root):
            found.append(_sanitize(str(ovpn_path.relative_to(repo_root))))
    except OSError:
        # Fall back to scanning each OpenVPN dir separately so readable entries still surface.
        for rel_dir in ("delugevpn/config/openvpn", "sabnzbdvpn/config/openvpn"):
            ovpn_dir = repo_root / rel_dir
            ovpn_st, ovpn_err = _safe_lstat(ovpn_dir)
            if ovpn_err is not None:
                warnings.append(f"could not inspect {rel_dir} ({_sanitize(str(ovpn_err))})")
                continue
            if (
                ovpn_st is None
                or stat.S_ISLNK(ovpn_st.st_mode)
                or not stat.S_ISDIR(ovpn_st.st_mode)
            ):
                continue
            try:
                for entry in sorted(os.scandir(ovpn_dir), key=lambda item: item.name):
                    if entry.name == "credentials.conf" or entry.name.endswith(".ovpn"):
                        found.append(_sanitize(f"{rel_dir}/{entry.name}"))
            except OSError as exc:
                warnings.append(f"could not scan {rel_dir} ({_sanitize(str(exc))})")

    run = _default_runner if runner is None else runner
    try:
        ps_proc = run(["docker", "ps", "-a", "--format", "{{.Names}}"])
    except (subprocess.TimeoutExpired, OSError) as exc:
        warnings.append(f"could not inspect containers ({_sanitize(str(exc))})")
    else:
        if ps_proc.returncode == 0:
            existing = {line.strip() for line in ps_proc.stdout.splitlines() if line.strip()}
            for name in migrate.LEGACY_CONTAINERS:
                if name in existing:
                    found.append(f"container:{_sanitize(name)}")
        else:
            detail = _sanitize((ps_proc.stderr or ps_proc.stdout or "").strip())
            suffix = f": {detail}" if detail else f" (exit {ps_proc.returncode})"
            warnings.append(f"could not inspect containers{suffix}")

    if dl_dir.strip():
        legacy_completed = Path(dl_dir, "completed")
        completed_st, completed_err = _safe_lstat(legacy_completed)
        if completed_err is not None:
            warnings.append(
                f"could not inspect {_sanitize(str(legacy_completed))} "
                f"({_sanitize(str(completed_err))})"
            )
        elif completed_st is not None and stat.S_ISDIR(completed_st.st_mode):
            found.append(_sanitize(str(legacy_completed)))

    hp_dir = repo_root / "homepage"
    hp_st, hp_err = _safe_lstat(hp_dir)
    if hp_err is not None:
        warnings.append(f"could not inspect homepage ({_sanitize(str(hp_err))})")
    elif hp_st is not None:
        if stat.S_ISLNK(hp_st.st_mode):
            warnings.append("homepage is a symlink; could not inspect .yaml.new files")
        elif not stat.S_ISDIR(hp_st.st_mode):
            warnings.append("homepage is not a directory; could not inspect .yaml.new files")
        else:
            try:
                for entry in sorted(os.scandir(hp_dir), key=lambda item: item.name):
                    if entry.name.endswith(".yaml.new"):
                        entry_st, entry_err = _safe_lstat(Path(entry.path))
                        if entry_err is not None:
                            warnings.append(
                                f"could not inspect homepage/{_sanitize(entry.name)} "
                                f"({_sanitize(str(entry_err))})"
                            )
                        elif entry_st is not None and stat.S_ISREG(entry_st.st_mode):
                            found.append(f"homepage/{_sanitize(entry.name)}")
            except OSError as exc:
                warnings.append(f"could not scan homepage ({_sanitize(str(exc))})")

    if found or warnings:
        parts: list[str] = []
        if found:
            parts.append(f"stale items present: {', '.join(found)}")
        if warnings:
            parts.append("; ".join(warnings))
        remediation = (
            "Review and remove obsolete files/containers once replacements are verified."
            if found
            else "Ensure Docker is reachable and directory permissions allow read-only inspection."
        )
        return CheckResult("Legacy", "WARN", "; ".join(parts), remediation)
    return CheckResult("Legacy", "PASS", "no stale legacy files or retired containers detected")


def run_doctor(
    repo_root: Path,
    *,
    uid: int | None,
    gid: int | None,
    runner: CommandRunner | None = None,
) -> list[CheckResult]:
    """Run all read-only Mediabox doctor checks without altering files or containers."""
    results: list[CheckResult] = []
    env_path = repo_root / ".env"
    dirs: dict[str, str] = {}
    compose_file = ""

    env_st, env_err = _safe_lstat(env_path)
    if env_err is not None:
        results.append(
            CheckResult(
                "Config",
                "FAIL",
                f"could not inspect .env ({_sanitize(str(env_err))})",
            )
        )
    elif env_st is not None and stat.S_ISREG(env_st.st_mode):
        try:
            for key in _DIR_ENV_KEYS:
                dirs[key] = (env_lib.read_env_var(env_path, key) or "").strip()
            compose_file = (env_lib.read_env_var(env_path, "COMPOSE_FILE") or "").strip()
        except (OSError, UnicodeDecodeError) as exc:
            results.append(
                CheckResult(
                    "Config",
                    "FAIL",
                    f"could not read .env ({_sanitize(str(exc))})",
                )
            )

    disk_paths: list[Path] = [repo_root]
    for key in _DIR_ENV_KEYS:
        raw = dirs.get(key, "")
        if raw:
            disk_paths.append(Path(raw))

    if uid is None or gid is None:
        results.append(
            CheckResult(
                "Account",
                "FAIL",
                "system user 'mediabox' does not exist",
                _ADDUSER_REMEDIATION,
            )
        )
        results.append(check_secret_permissions(repo_root, gid=None))
        results.append(
            CheckResult(
                "Mounts",
                "SKIP",
                "skipped because system user 'mediabox' does not exist",
            )
        )
    else:
        results.append(check_secret_permissions(repo_root, gid=gid))
        results.append(check_mount_permissions(repo_root, uid=uid, gid=gid, dirs=dirs))

    results.extend(
        [
            check_gluetun_health(runner=runner),
            check_wud_overlay_safety(repo_root, compose_file=compose_file),
            check_disk_space(disk_paths),
            check_stale_legacy(repo_root, dl_dir=dirs.get("DLDIR", ""), runner=runner),
        ]
    )
    return results


def has_failures(results: Iterable[CheckResult]) -> bool:
    """Return True if any doctor check reported FAIL."""
    return any(item.status == "FAIL" for item in results)


def format_doctor_report(results: Iterable[CheckResult]) -> str:
    """Format doctor results as a concise human-readable report without secrets."""
    items = list(results)
    lines: list[str] = ["Mediabox doctor (read-only audit):"]
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0, "SKIP": 0}
    for item in items:
        counts[item.status] += 1
        lines.append(f"  [{item.status}] {_sanitize(item.name)}: {_sanitize(item.summary)}")
        if item.remediation:
            lines.append(f"         Fix: {_sanitize(item.remediation)}")
    lines.append(
        f"Summary: {counts['PASS']} passed, {counts['WARN']} warned, "
        f"{counts['FAIL']} failed, {counts['SKIP']} skipped."
    )
    return "\n".join(lines)
