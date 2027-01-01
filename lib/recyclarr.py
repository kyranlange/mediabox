"""Declarative space-efficient Recyclarr v9 config, secrets backfill, and sync helpers."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

DEFAULT_SETTINGS_YAML = """\
# yaml-language-server: $schema=https://schemas.recyclarr.dev/latest/settings-schema.json

# Recyclarr v9 built-in scheduler (daily at 04:00; never triggers a library search).
server:
  schedule:
    enabled: true
    cron: "0 4 * * *"
"""

DEFAULT_RECYCLARR_YAML = """\
# yaml-language-server: $schema=https://schemas.recyclarr.dev/latest/config-schema.json

# Space-efficient 1080p presets with HEVC/x265 preferred and HDR allowed.
# Recyclarr only syncs Quality Definitions, Quality Profiles, and Custom Formats;
# it never triggers a library re-search. Radarr/Sonarr apply these profiles to new
# media and upgrade existing items passively as RSS feeds surface better matches.

radarr:
  movies:
    base_url: http://radarr:7878
    api_key: !secret radarr_api_key
    delete_old_custom_formats: true

    # Target the lower end of each quality's size range to save disk space.
    quality_definition:
      type: movie
      preferred_ratio: 0.0

    quality_profiles:
      - trash_id: d1d67249d3890e49bc12e275d989a7e9 # HD Bluray + WEB
        name: Space-Efficient 1080p
        reset_unmatched_scores:
          enabled: true
        upgrade:
          allowed: true

    custom_formats:
      # Prefer space-saving HEVC/x265 encodes without overriding TRaSH LQ/CAM blocks.
      - trash_ids:
          - dc98083864ea246d05a42df0d05f81cc # x265 (HD)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 250
      # Never penalize non-HDR 1080p x265 releases.
      - trash_ids:
          - 839bea857ed2c0a8e084f3cbdbd65ecb # x265 (no HDR/DV)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0

sonarr:
  series:
    base_url: http://sonarr:8989
    api_key: !secret sonarr_api_key
    delete_old_custom_formats: true

    # Target the lower end of each quality's size range to save disk space.
    quality_definition:
      type: series
      preferred_ratio: 0.0

    quality_profiles:
      - trash_id: 72dae194fc92bf828f32cde7744e51a1 # WEB-1080p
        name: Space-Efficient 1080p
        reset_unmatched_scores:
          enabled: true
        upgrade:
          allowed: true

    custom_formats:
      # Prefer space-saving HEVC/x265 encodes without overriding TRaSH LQ blocks.
      - trash_ids:
          - 47435ece6b99a0b477caf360e79ba0bb # x265 (HD)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 250
      # Never penalize non-HDR 1080p x265 releases.
      - trash_ids:
          - 9b64dff695c2115facf1b6ea59c9bd07 # x265 (no HDR/DV)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0
"""

_YAML_BLANK_SCALARS: frozenset[str] = frozenset({"", '""', "''", "null", "Null", "NULL", "~"})


def _ensure_safe_config_dir(config_dir: Path) -> None:
    try:
        st = config_dir.lstat()
    except FileNotFoundError:
        config_dir.mkdir(parents=True, exist_ok=True)
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"{config_dir} exists and is not a real directory.")


def _validate_api_key(name: str, value: str) -> str:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in value):
        raise ValueError(f"Invalid {name}: contains whitespace or control characters.")
    return value


def _is_blank_yaml_value(raw: str) -> bool:
    stripped = raw.strip()
    return stripped in _YAML_BLANK_SCALARS or stripped.startswith("#")


def ensure_recyclarr_configs(
    config_dir: Path = Path("recyclarr/config"),
    *,
    gid: int | None = None,
) -> list[str]:
    """Create starter settings.yml and space-efficient recyclarr.yml when absent.

    Refuses symlinks and non-regular files and never overwrites user edits.
    Returns the filenames that were created.
    """
    _ensure_safe_config_dir(config_dir)
    created: list[str] = []

    for filename, content in (
        ("settings.yml", DEFAULT_SETTINGS_YAML),
        ("recyclarr.yml", DEFAULT_RECYCLARR_YAML),
    ):
        target = config_dir / filename
        try:
            st = target.lstat()
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise RuntimeError(f"{target} exists and is not a regular file.")
            continue

        fd, tmp_name = tempfile.mkstemp(prefix=f".{filename}.tmp.", dir=config_dir)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                handle.write(content)
            if gid is not None:
                try:
                    os.chown(tmp_path, -1, gid)
                    os.chmod(tmp_path, 0o640)
                except PermissionError:
                    os.chmod(tmp_path, 0o644)
            else:
                os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, target)
        except Exception:
            if fd != -1:
                os.close(fd)
            tmp_path.unlink(missing_ok=True)
            raise
        created.append(filename)

    return created


def sync_recyclarr_secrets(
    config_dir: Path = Path("recyclarr/config"),
    *,
    radarr_api_key: str = "",
    sonarr_api_key: str = "",
    gid: int | None = None,
) -> list[str]:
    """Backfill only blank/missing *arr API keys in recyclarr/config/secrets.yml.

    Refuses symlinks, non-regular files, and world-readable files, and aborts
    rather than widening permissions if group ownership cannot be applied.
    Returns the list of secret key names that were populated.
    """
    candidates = (
        ("radarr_api_key", _validate_api_key("radarr_api_key", radarr_api_key)),
        ("sonarr_api_key", _validate_api_key("sonarr_api_key", sonarr_api_key)),
    )
    _ensure_safe_config_dir(config_dir)

    secrets_path = config_dir / "secrets.yml"
    try:
        st = secrets_path.lstat()
    except FileNotFoundError:
        st = None

    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"{secrets_path} exists and is not a regular file.")
        file_mode = stat.S_IMODE(st.st_mode)
        if file_mode & 0o004:
            raise PermissionError(
                f"Refusing to write API keys into world-readable {secrets_path} "
                f"(mode {file_mode:04o}); tighten permissions with: "
                f"sudo chgrp mediabox '{secrets_path}' && sudo chmod 640 '{secrets_path}'"
            )
        lines = secrets_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = []

    updated: list[str] = []
    for key, value in candidates:
        if not value:
            continue
        prefix = f"{key}:"
        found_idx: int | None = None
        already_populated = False
        for idx, line in enumerate(lines):
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith(prefix):
                found_idx = idx
                if not _is_blank_yaml_value(stripped[len(prefix) :]):
                    already_populated = True
                    break
        if already_populated:
            continue
        rendered_line = f"{key}: {json.dumps(value)}"
        if found_idx is not None:
            lines[found_idx] = rendered_line
        else:
            lines.append(rendered_line)
        updated.append(key)

    if not updated:
        return []

    # Atomic replace starts at 0600 so secrets are never briefly world-readable;
    # if chown to gid fails, abort instead of falling back to 0644.
    fd, tmp_name = tempfile.mkstemp(prefix=".secrets.yml.tmp.", dir=config_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write("\n".join(lines) + "\n")
        if gid is not None:
            os.chown(tmp_path, -1, gid)
            os.chmod(tmp_path, 0o640)
        else:
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, secrets_path)
    except Exception:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise

    return updated


def run_recyclarr_sync(
    container: str = "recyclarr",
    *,
    timeout: float = 60.0,
) -> tuple[bool, str]:
    """Run `docker exec <container> recyclarr sync` and return (ok, output_or_error)."""
    try:
        proc = subprocess.run(
            ["docker", "exec", container, "recyclarr", "sync"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, str(exc)

    if proc.returncode == 0:
        return True, (proc.stdout or "").strip()
    detail = (proc.stderr or proc.stdout or f"exit status {proc.returncode}").strip()
    return False, detail
