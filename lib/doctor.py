"""Read-only health, security, permission, VPN, WUD, disk, and legacy audit checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib import env as env_lib
from lib import migrate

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
    "plex-meta-manager/config.yml",
    "recyclarr/config/secrets.yml",
)
PRIVATE_DIRS: tuple[str, ...] = (
    "syncthing/config",
    "backrest/cache",
    "backrest/config",
    "backrest/data",
    "beszel/data",
    "beszel/socket",
    "cleanuparr",
    "ntfy/cache",
    "ntfy/data",
    "recyclarr/config",
    "seerr/config",
    "uptime-kuma",
)
WUD_EXCLUDED_SERVICES: tuple[str, ...] = (
    "backrest",
    "gluetun",
    "immich-machine-learning",
    "immich-postgres",
    "immich-redis",
    "immich-server",
    "syncthing",
)
REPO_MOUNT_DIRS: tuple[str, ...] = (
    "backrest/cache",
    "backrest/config",
    "backrest/data",
    "beszel/agent",
    "beszel/data",
    "beszel/socket",
    "cleanuparr",
    "dozzle",
    "immich/cache",
    "immich/model-cache",
    "ntfy/cache",
    "ntfy/data",
    "plex-meta-manager",
    "recyclarr/config",
    "seerr/config",
    "syncthing",
    "syncthing/config",
    "uptime-kuma",
)
_SERVICE_HEADER_RE = re.compile(r"^    ([a-z0-9][a-z0-9-]*):\s*$")
_DIR_ENV_KEYS: tuple[str, ...] = (
    "DLDIR",
    "BOOKDIR",
    "PODCASTDIR",
    "PHOTODIR",
    "IMMICH_EXTERNAL_PHOTODIR",
    "MEDIAROOT",
    "BACKREST_REPOS_DIR",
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


def _lstat_if_present(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def check_secret_permissions(repo_root: Path) -> CheckResult:
    """Verify modes and non-symlink status on secret files and private directories."""
    issues: list[str] = []
    fixes: list[str] = []

    strict_paths: list[Path] = [repo_root / rel for rel in STRICT_SECRET_FILES]
    hist_dir = repo_root / "historical/env_files"
    hist_st = _lstat_if_present(hist_dir)
    if hist_st is not None and stat.S_ISDIR(hist_st.st_mode):
        try:
            for entry in sorted(os.scandir(hist_dir), key=lambda item: item.name):
                if entry.name.endswith(".env"):
                    strict_paths.append(Path(entry.path))
        except OSError:
            pass

    for path in strict_paths:
        st = _lstat_if_present(path)
        if st is None:
            continue
        rel = path.relative_to(repo_root)
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{rel} is a symlink")
            fixes.append(f"replace symlink {rel} with a regular chmod 600 file")
            continue
        if not stat.S_ISREG(st.st_mode):
            issues.append(f"{rel} is not a regular file")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o077:
            issues.append(f"{rel} has mode {mode:04o} (expected 0600)")
            fixes.append(f"chmod 600 '{path}'")

    for rel_name in GROUP_SECRET_FILES:
        path = repo_root / rel_name
        st = _lstat_if_present(path)
        if st is None:
            continue
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{rel_name} is a symlink")
            fixes.append(f"replace symlink {rel_name} with a regular chmod 640 file")
            continue
        if not stat.S_ISREG(st.st_mode):
            issues.append(f"{rel_name} is not a regular file")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o007:
            issues.append(f"{rel_name} has mode {mode:04o} (expected 0640)")
            fixes.append(f"sudo chgrp mediabox '{path}' && sudo chmod 640 '{path}'")

    for rel_name in PRIVATE_DIRS:
        path = repo_root / rel_name
        st = _lstat_if_present(path)
        if st is None:
            continue
        if stat.S_ISLNK(st.st_mode):
            issues.append(f"{rel_name} is a symlink")
            fixes.append(f"replace symlink {rel_name} with a real directory")
            continue
        if not stat.S_ISDIR(st.st_mode):
            issues.append(f"{rel_name} is not a directory")
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o007:
            issues.append(f"{rel_name} has mode {mode:04o} (expected no world access)")
            fixes.append(f"chmod o-rwx '{path}'")

    if issues:
        return CheckResult(
            "Secrets",
            "FAIL",
            "; ".join(issues),
            " && ".join(dict.fromkeys(fixes)),
        )
    return CheckResult("Secrets", "PASS", "all present secret files and private directories locked")


def check_mount_permissions(
    repo_root: Path,
    *,
    uid: int,
    gid: int,
    dirs: dict[str, str],
) -> CheckResult:
    """Verify non-root mediabox write access on repo mounts and configured directories."""
    unwritable: list[str] = []
    uninspectable: list[str] = []

    abs_dir = repo_root / "audiobookshelf"
    if _lstat_if_present(abs_dir) is not None and not abs_dir.is_symlink() and abs_dir.is_dir():
        try:
            ok, _truncated = migrate.check_tree_writable_by_ids(abs_dir, uid, gid)
            if not ok:
                unwritable.append("audiobookshelf")
        except PermissionError:
            uninspectable.append("audiobookshelf")
        except OSError:
            unwritable.append("audiobookshelf")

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
        candidates.append((Path(media_root), media_root))
    backrest_repos = dirs.get("BACKREST_REPOS_DIR", "").strip()
    if backrest_repos:
        candidates.append((Path(backrest_repos), backrest_repos))

    for path, label in candidates:
        st = _lstat_if_present(path)
        if st is None or stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            continue
        try:
            if not migrate.check_dir_writable_by_ids(path, uid, gid):
                unwritable.append(label)
        except PermissionError:
            uninspectable.append(label)
        except OSError:
            unwritable.append(label)

    if unwritable:
        joined = ", ".join(unwritable)
        return CheckResult(
            "Mounts",
            "FAIL",
            f"not writable by {uid}:{gid}: {joined}",
            f"Fix ownership/mode with sudo chgrp -R {gid} <path> && sudo chmod -R g+rwX <path>",
        )
    if uninspectable:
        return CheckResult(
            "Mounts",
            "WARN",
            f"could not inspect (permission denied): {', '.join(uninspectable)}",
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
        detail = (inspect_proc.stderr or inspect_proc.stdout or "").strip()
        lowered = detail.lower()
        if any(
            token in lowered for token in ("cannot connect", "permission denied", "no such object")
        ):
            return CheckResult("Gluetun", "SKIP", detail or "gluetun container unavailable")
        return CheckResult("Gluetun", "FAIL", detail or "failed to inspect gluetun")

    raw_state = (inspect_proc.stdout or "").strip()
    state, _, health = raw_state.partition("|")
    if state != "running" or health == "unhealthy":
        return CheckResult(
            "Gluetun",
            "FAIL",
            f"gluetun state={state or 'unknown'} health={health or 'none'}",
            "Run ./change_vpn.sh --if-unhealthy (or check 'docker compose logs gluetun').",
        )

    try:
        pf_proc = run(
            [
                "docker",
                "exec",
                "gluetun",
                "wget",
                "-qO-",
                "http://127.0.0.1:8000/v1/portforward",
            ]
        )
    except (subprocess.TimeoutExpired, OSError):
        return CheckResult(
            "Gluetun",
            "WARN",
            f"gluetun {health or state}; forwarded port query unavailable",
        )

    if pf_proc.returncode != 0:
        return CheckResult(
            "Gluetun",
            "WARN",
            f"gluetun {health or state}; could not query forwarded port",
        )
    try:
        payload = json.loads(pf_proc.stdout or "{}")
    except ValueError:
        payload = {}
    port = payload.get("port") if isinstance(payload, dict) else None
    if isinstance(port, int) and not isinstance(port, bool) and port > 0:
        return CheckResult(
            "Gluetun",
            "PASS",
            f"healthy; PIA forwarded port {port}",
        )
    return CheckResult(
        "Gluetun",
        "WARN",
        f"gluetun {health or state}; forwarded port is not assigned",
        "Check 'docker compose logs gluetun' or run ./change_vpn.sh --refresh.",
    )


def _extract_compose_services(compose_text: str) -> dict[str, str]:
    """Slice top-level service blocks from docker-compose.yml without PyYAML."""
    if "\nservices:\n" in compose_text:
        body = compose_text.split("\nservices:\n", 1)[1]
    elif compose_text.startswith("services:\n"):
        body = compose_text.split("services:\n", 1)[1]
    else:
        return {}
    body = body.split("\nnetworks:\n", 1)[0]

    services: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        match = _SERVICE_HEADER_RE.match(line)
        if match:
            current = match.group(1)
            services[current] = []
            continue
        if current is not None:
            services[current].append(line)
    return {name: "\n".join(lines) for name, lines in services.items()}


def check_wud_overlay_safety(repo_root: Path, *, compose_file: str = "") -> CheckResult:
    """Confirm WUD excludes overlay-sensitive services and COMPOSE_FILE ordering is safe."""
    compose_path = repo_root / "docker-compose.yml"
    if not compose_path.is_file():
        return CheckResult("WUD", "SKIP", "docker-compose.yml not found")

    services = _extract_compose_services(compose_path.read_text(encoding="utf-8"))
    issues: list[str] = []

    for svc in WUD_EXCLUDED_SERVICES:
        block = services.get(svc)
        if block is None:
            continue
        if "wud.trigger.exclude=dockercompose.local" not in block:
            issues.append(f"{svc} missing wud.trigger.exclude=dockercompose.local")

    raw_entries = [entry.strip() for entry in compose_file.split(":") if entry.strip()]
    for entry in raw_entries:
        candidate = Path(entry)
        resolved = candidate if candidate.is_absolute() else repo_root / candidate
        if not resolved.is_file():
            issues.append(f"COMPOSE_FILE entry missing: {entry}")
    override_positions = [
        idx
        for idx, entry in enumerate(raw_entries)
        if Path(entry).name == "docker-compose.override.yml"
    ]
    if override_positions and override_positions[-1] != len(raw_entries) - 1:
        issues.append("docker-compose.override.yml must be last in COMPOSE_FILE")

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
    worst: CheckStatus = "PASS"

    for path in paths:
        st = _lstat_if_present(path)
        if st is None or not stat.S_ISDIR(st.st_mode):
            continue
        try:
            dev_stat = os.stat(path)
        except OSError:
            continue
        if dev_stat.st_dev in seen_devs:
            continue
        seen_devs.add(dev_stat.st_dev)
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        if usage.total <= 0:
            continue
        used_pct = (usage.used / usage.total) * 100.0
        free_gib = usage.free / (1024**3)
        summaries.append(f"{path}: {used_pct:.0f}% used ({free_gib:.1f} GiB free)")
        if used_pct >= fail_percent:
            worst = "FAIL"
        elif used_pct >= warn_percent and worst != "FAIL":
            worst = "WARN"

    if not summaries:
        return CheckResult("Disk", "SKIP", "no accessible paths to measure")
    remediation = (
        "Free disk space or prune unused Docker images ('docker image prune')."
        if worst != "PASS"
        else ""
    )
    return CheckResult("Disk", worst, "; ".join(summaries), remediation)


def check_stale_legacy(
    repo_root: Path,
    *,
    dl_dir: str = "",
    runner: CommandRunner | None = None,
) -> CheckResult:
    """Detect obsolete OpenVPN files, retired containers, legacy completed/, and .new files."""
    found: list[str] = []

    for ovpn_path in migrate.find_stale_openvpn_files(repo_root):
        found.append(str(ovpn_path.relative_to(repo_root)))

    run = _default_runner if runner is None else runner
    try:
        ps_proc = run(["docker", "ps", "-a", "--format", "{{.Names}}"])
        if ps_proc.returncode == 0:
            existing = {line.strip() for line in ps_proc.stdout.splitlines() if line.strip()}
            for name in migrate.LEGACY_CONTAINERS:
                if name in existing:
                    found.append(f"container:{name}")
    except (subprocess.TimeoutExpired, OSError):
        pass

    if dl_dir.strip():
        legacy_completed = Path(dl_dir, "completed")
        st = _lstat_if_present(legacy_completed)
        if st is not None and stat.S_ISDIR(st.st_mode):
            found.append(str(legacy_completed))

    hp_dir = repo_root / "homepage"
    hp_st = _lstat_if_present(hp_dir)
    if hp_st is not None and stat.S_ISDIR(hp_st.st_mode):
        try:
            for entry in sorted(os.scandir(hp_dir), key=lambda item: item.name):
                if entry.name.endswith(".yaml.new"):
                    entry_st = _lstat_if_present(Path(entry.path))
                    if entry_st is not None and stat.S_ISREG(entry_st.st_mode):
                        found.append(f"homepage/{entry.name}")
        except OSError:
            pass

    if found:
        return CheckResult(
            "Legacy",
            "WARN",
            f"stale items present: {', '.join(found)}",
            "Review and remove obsolete files/containers once replacements are verified.",
        )
    return CheckResult("Legacy", "PASS", "no stale legacy files or retired containers detected")


def run_doctor(
    repo_root: Path,
    *,
    uid: int,
    gid: int,
    runner: CommandRunner | None = None,
) -> list[CheckResult]:
    """Run all read-only Mediabox doctor checks without altering files or containers."""
    env_path = repo_root / ".env"
    dirs: dict[str, str] = {}
    compose_file = ""
    if env_path.is_file() and not env_path.is_symlink():
        for key in _DIR_ENV_KEYS:
            dirs[key] = (env_lib.read_env_var(env_path, key) or "").strip()
        compose_file = (env_lib.read_env_var(env_path, "COMPOSE_FILE") or "").strip()

    disk_paths: list[Path] = [repo_root]
    for key in ("DLDIR", "PHOTODIR", "MEDIAROOT", "BACKREST_REPOS_DIR"):
        raw = dirs.get(key, "")
        if raw:
            disk_paths.append(Path(raw))

    return [
        check_secret_permissions(repo_root),
        check_mount_permissions(repo_root, uid=uid, gid=gid, dirs=dirs),
        check_gluetun_health(runner=runner),
        check_wud_overlay_safety(repo_root, compose_file=compose_file),
        check_disk_space(disk_paths),
        check_stale_legacy(repo_root, dl_dir=dirs.get("DLDIR", ""), runner=runner),
    ]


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
        lines.append(f"  [{item.status}] {item.name}: {item.summary}")
        if item.remediation:
            lines.append(f"         Fix: {item.remediation}")
    lines.append(
        f"Summary: {counts['PASS']} passed, {counts['WARN']} warned, "
        f"{counts['FAIL']} failed, {counts['SKIP']} skipped."
    )
    return "\n".join(lines)
