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

# Recyclarr v9 built-in scheduler (daily at 04:00; never triggers a library search)
# and local Custom Format providers for soft size / WEB-DL preference scoring.
server:
  schedule:
    enabled: true
    cron: "0 4 * * *"

resource_providers:
  - name: mediabox-radarr-cfs
    type: custom-formats
    path: /config/custom-formats/radarr
    service: radarr
  - name: mediabox-sonarr-cfs
    type: custom-formats
    path: /config/custom-formats/sonarr
    service: sonarr
"""

# Local Custom Formats loaded by resource_providers in settings.yml so large files
# are ranked lower as fallbacks rather than hard-rejected by quality size caps.
DEFAULT_CUSTOM_FORMATS: tuple[tuple[str, str], ...] = (
    (
        "custom-formats/radarr/compact-size.json",
        """\
{
  "trash_id": "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31",
  "name": "Compact Size (<= 6 GB)",
  "includeCustomFormatWhenRenaming": false,
  "specifications": [
    {
      "name": "Size <= 6 GB",
      "implementation": "SizeSpecification",
      "negate": false,
      "required": true,
      "fields": {
        "min": 0,
        "max": 6
      }
    }
  ]
}
""",
    ),
    (
        "custom-formats/radarr/medium-size.json",
        """\
{
  "trash_id": "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32",
  "name": "Medium Size (6-10 GB)",
  "includeCustomFormatWhenRenaming": false,
  "specifications": [
    {
      "name": "Size 6-10 GB",
      "implementation": "SizeSpecification",
      "negate": false,
      "required": true,
      "fields": {
        "min": 6,
        "max": 10
      }
    }
  ]
}
""",
    ),
    (
        "custom-formats/sonarr/web-dl.json",
        """\
{
  "trash_id": "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33",
  "name": "WEB-DL",
  "includeCustomFormatWhenRenaming": false,
  "specifications": [
    {
      "name": "WEBDL",
      "implementation": "SourceSpecification",
      "negate": false,
      "required": true,
      "fields": {
        "value": 3
      }
    }
  ]
}
""",
    ),
)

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

    # Lower min floors so compact x265 encodes are accepted; leave max unlimited
    # so larger files act as lower-scored fallbacks instead of being hard-rejected.
    quality_definition:
      type: movie
      preferred_ratio: 0.0
      qualities:
        - name: Bluray-1080p
          min: 10
          preferred: 10
          max: unlimited
        - name: WEBDL-1080p
          min: 10
          preferred: 10
          max: unlimited
        - name: WEBRip-1080p
          min: 10
          preferred: 10
          max: unlimited

    quality_profiles:
      - trash_id: d1d67249d3890e49bc12e275d989a7e9 # HD Bluray + WEB
        name: Space-Efficient 1080p
        reset_unmatched_scores:
          enabled: true
        upgrade:
          allowed: true
          until_quality: 1080p
        # Merge 1080p Bluray and WEB so x265 (HD) competes across sources; omit 720p.
        qualities:
          - name: 1080p
            qualities:
              - Bluray-1080p
              - WEBDL-1080p
              - WEBRip-1080p

    custom_formats:
      # Prefer HEVC/x265 over x264 while keeping -10000 LQ (Release Title)/AV1/DV blocks intact.
      - trash_ids:
          - dc98083864ea246d05a42df0d05f81cc # x265 (HD)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 2500
      # Soft size preference brackets (local resource_providers CFs in settings.yml).
      - trash_ids:
          - 7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31 # Compact Size (<= 6 GB)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 1000
      - trash_ids:
          - 7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32 # Medium Size (6-10 GB)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 500
      # Scale down TRaSH x264 tiers so they act as tie-breakers below size preferences.
      - trash_ids:
          - c20f169ef63c5f40c2def54abaf4438e # WEB Tier 01
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 300
      - trash_ids:
          - 403816d65392c79236dcb6dd591aeda4 # WEB Tier 02
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 250
      - trash_ids:
          - af94e0fe497124d1f9ce732069ec8c3b # WEB Tier 03
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 200
      - trash_ids:
          - ed27ebfef2f323e964fb1f61391bcb35 # HD Bluray Tier 01
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 150
      - trash_ids:
          - c20c8647f2746a1f4c4262b0fbbeeeae # HD Bluray Tier 02
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 100
      - trash_ids:
          - 5608c71bcebba0a5e666223bae8c9227 # HD Bluray Tier 03
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 50
      # Never penalize non-HDR 1080p x265 releases.
      - trash_ids:
          - 839bea857ed2c0a8e084f3cbdbd65ecb # x265 (no HDR/DV)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0
      # Unblock compact x265 groups (Tigole, PSA, RARBG, YTS); LQ (Release Title), 3D,
      # BR-DISK, Extras, Upscaled, and AV1 remain blocked at -10000.
      - trash_ids:
          - 90a6f9a284dff5103f6346090e6280c8 # LQ
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0
      # Block Dolby Vision Profile 5 without HDR10 fallback (purple/green on non-DV screens).
      - trash_ids:
          - 923b6abef9b17f937fab56cfcf89e1f1 # DV (w/o HDR fallback)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: -10000

sonarr:
  series:
    base_url: http://sonarr:8989
    api_key: !secret sonarr_api_key
    delete_old_custom_formats: true

    # Lower min floors so compact x265 encodes are accepted; leave max unlimited
    # so larger files act as lower-scored fallbacks instead of being hard-rejected.
    quality_definition:
      type: series
      preferred_ratio: 0.0
      qualities:
        - name: Bluray-1080p
          min: 8
          preferred: 8
          max: unlimited
        - name: WEBDL-1080p
          min: 5
          preferred: 5
          max: unlimited
        - name: WEBRip-1080p
          min: 5
          preferred: 5
          max: unlimited
        - name: HDTV-1080p
          min: 5
          preferred: 5
          max: unlimited

    quality_profiles:
      - trash_id: 72dae194fc92bf828f32cde7744e51a1 # WEB-1080p
        name: Space-Efficient 1080p
        reset_unmatched_scores:
          enabled: true
        upgrade:
          allowed: true
          until_quality: 1080p
        # Merge 1080p Bluray and WEB so x265 (HD) competes across sources; keep HDTV-1080p fallback.
        qualities:
          - name: 1080p
            qualities:
              - Bluray-1080p
              - WEBDL-1080p
              - WEBRip-1080p
          - name: HDTV-1080p

    custom_formats:
      # Prefer HEVC/x265 over x264 while keeping -10000 LQ (Release Title)/AV1/DV blocks intact.
      - trash_ids:
          - 47435ece6b99a0b477caf360e79ba0bb # x265 (HD)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 2500
      # Prefer WEB-DL over larger Bluray x264 without penalizing season packs via SizeSpecification.
      - trash_ids:
          - 7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33 # WEB-DL
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 800
      # Scale down TRaSH WEB tiers so they act as tie-breakers below x265 and WEB-DL.
      - trash_ids:
          - e6258996055b9fbab7e9cb2f75819294 # WEB Tier 01
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 300
      - trash_ids:
          - 58790d4e2fdcd9733aa7ae68ba2bb503 # WEB Tier 02
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 250
      - trash_ids:
          - d84935abd3f8556dcd51d4f27e22d0a6 # WEB Tier 03
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 200
      # Never penalize non-HDR 1080p x265 releases.
      - trash_ids:
          - 9b64dff695c2115facf1b6ea59c9bd07 # x265 (no HDR/DV)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0
      # Unblock TRaSH LQ release groups; LQ (Release Title), BR-DISK, Extras, Upscaled,
      # and AV1 remain blocked at -10000.
      - trash_ids:
          - 9c11cd3f07101cdba90a2d81cf0e56b4 # LQ
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: 0
      # Block Dolby Vision Profile 5 without HDR10 fallback (purple/green on non-DV screens).
      - trash_ids:
          - 9b27ab6498ec0f31a3353992e19434ca # DV (w/o HDR fallback)
        assign_scores_to:
          - name: Space-Efficient 1080p
            score: -10000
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


def _ensure_safe_subdir(base_dir: Path, rel_parent: Path, *, gid: int | None) -> Path:
    cur = base_dir
    for part in rel_parent.parts:
        cur = cur / part
        try:
            st = cur.lstat()
        except FileNotFoundError:
            cur.mkdir()
            if gid is not None:
                try:
                    os.chown(cur, -1, gid)
                    # Setgid group-writable so operator and mediabox share ownership.
                    os.chmod(cur, 0o2770)  # noqa: S103
                except PermissionError:
                    # Match 0o644 file fallback so non-secret CFs stay readable by mediabox.
                    os.chmod(cur, 0o755)  # noqa: S103
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(f"{cur} exists and is not a real directory.")
    return cur


def ensure_recyclarr_configs(
    config_dir: Path = Path("recyclarr/config"),
    *,
    gid: int | None = None,
) -> list[str]:
    """Create starter settings.yml, recyclarr.yml, and local custom-formats/ JSONs when absent.

    Refuses symlinks and non-regular files and never overwrites user edits.
    Returns the relative paths that were created.
    """
    _ensure_safe_config_dir(config_dir)
    created: list[str] = []

    for filename, content in (
        ("settings.yml", DEFAULT_SETTINGS_YAML),
        ("recyclarr.yml", DEFAULT_RECYCLARR_YAML),
        *DEFAULT_CUSTOM_FORMATS,
    ):
        rel = Path(filename)
        parent = (
            _ensure_safe_subdir(config_dir, rel.parent, gid=gid)
            if rel.parent != Path(".")
            else config_dir
        )
        target = parent / rel.name
        try:
            st = target.lstat()
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise RuntimeError(f"{target} exists and is not a regular file.")
            continue

        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.tmp.", dir=target.parent)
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
