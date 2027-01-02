"""Dozzle simple-auth user file validation, generation via container stdin, and storage."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from lib import system as sys_lib

DOZZLE_IMAGE = "amir20/dozzle:latest"
USERS_FILENAME = "users.yml"
ALT_USERS_FILENAME = "users.yaml"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_BCRYPT_HASH_RE = re.compile(r"^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$")


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_dozzle_username(username: str) -> str:
    """Return a stripped Dozzle username, rejecting unsafe or flag-like values."""
    if _has_control_chars(username):
        raise ValueError("Dozzle username cannot contain control characters.")
    cleaned = username.strip()
    if not _USERNAME_RE.fullmatch(cleaned):
        raise ValueError(
            "Dozzle username must be 1-64 characters starting with a letter or digit "
            "(allowed: letters, digits, '.', '_', '-')."
        )
    return cleaned


def validate_dozzle_password(password: str) -> str:
    """Validate a Dozzle password is non-empty, <=72 UTF-8 bytes, and control-char free."""
    if not password or _has_control_chars(password):
        raise ValueError("Dozzle password must be non-empty and contain no control characters.")
    # Go's golang.org/x/crypto/bcrypt rejects inputs longer than 72 bytes.
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Dozzle password cannot exceed 72 UTF-8 bytes (bcrypt limit).")
    return password


def validate_dozzle_display_name(name: str, *, fallback: str) -> str:
    """Return a stripped display name, falling back to username when blank."""
    if _has_control_chars(name):
        raise ValueError("Dozzle display name cannot contain control characters.")
    return name.strip() or fallback


def validate_dozzle_email(email: str) -> str:
    """Return a stripped optional email address free of whitespace, flags, or control chars."""
    if _has_control_chars(email):
        raise ValueError("Dozzle email cannot contain control characters.")
    cleaned = email.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("-") or any(ch.isspace() for ch in cleaned):
        raise ValueError("Dozzle email cannot start with '-' or contain spaces.")
    return cleaned


def _ensure_safe_dozzle_dir(dozzle_dir: Path) -> None:
    try:
        st = dozzle_dir.lstat()
    except FileNotFoundError:
        dozzle_dir.mkdir(parents=True, exist_ok=True)
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"{dozzle_dir} exists and is not a real directory.")


def find_dozzle_users_file(dozzle_dir: Path = Path("dozzle")) -> Path | None:
    """Return the existing regular users.yml or users.yaml path, refusing symlinks."""
    try:
        dir_st = dozzle_dir.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        raise RuntimeError(f"{dozzle_dir} exists and is not a real directory.")

    found: Path | None = None
    for filename in (USERS_FILENAME, ALT_USERS_FILENAME):
        candidate = dozzle_dir / filename
        try:
            st = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise RuntimeError(f"{candidate} exists and is not a regular file.")
        if found is None:
            found = candidate
    return found


def _unquote_yaml_scalar(raw: str) -> str:
    stripped = raw.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        return stripped[1:-1]
    return stripped


def _validate_generated_users_yaml(raw: str, username: str) -> str:
    """Verify Dozzle's generated YAML contains users.<username>.password as a bcrypt hash."""
    in_users = False
    user_indent: int | None = None
    in_target_user = False
    found_bcrypt = False

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_users = stripped == "users:"
            user_indent = None
            in_target_user = False
            continue
        if not in_users:
            continue
        if user_indent is None:
            user_indent = indent
        if indent == user_indent:
            # Handle quoted map keys emitted by Go yaml.v3 (e.g. "true":, 'yes':, "1234":)
            # without matching flow mappings such as "admin: {}".
            in_target_user = (
                stripped.endswith(":") and _unquote_yaml_scalar(stripped[:-1]) == username
            )
            continue
        if in_target_user and indent > user_indent and stripped.startswith("password:"):
            value = _unquote_yaml_scalar(stripped[len("password:") :])
            if _BCRYPT_HASH_RE.fullmatch(value):
                found_bcrypt = True
                break

    if not found_bcrypt:
        raise RuntimeError(
            "Dozzle generate output did not contain a valid bcrypt password hash for "
            f"user '{username}'."
        )
    return raw.rstrip("\n") + "\n"


def generate_dozzle_users_yaml(
    username: str,
    password: str,
    *,
    name: str = "",
    email: str = "",
    image: str = DOZZLE_IMAGE,
    timeout: float = 120.0,
) -> str:
    """Generate a bcrypt-hashed Dozzle users.yml via ephemeral container stdin.

    Passes the password only on stdin (never in process argv) so credentials are
    never visible to other local processes or shell history.
    """
    clean_user = validate_dozzle_username(username)
    clean_password = validate_dozzle_password(password)
    clean_name = validate_dozzle_display_name(name, fallback=clean_user)
    clean_email = validate_dozzle_email(email)

    cmd = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network=none",
        image,
        "generate",
        clean_user,
        f"--name={clean_name}",
    ]
    if clean_email:
        cmd.append(f"--email={clean_email}")

    try:
        proc = subprocess.run(
            cmd,
            input=f"{clean_password}\n",
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        safe_exc = str(exc).replace(clean_password, "<redacted>")
        raise RuntimeError(
            f"Failed to run Dozzle credential generator ({sys_lib.sanitize_terminal_text(safe_exc)})."
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit status {proc.returncode}").strip()
        detail = sys_lib.sanitize_terminal_text(detail.replace(clean_password, "<redacted>"))
        raise RuntimeError(f"Dozzle credential generator failed: {detail}")

    return _validate_generated_users_yaml(proc.stdout or "", clean_user)


def check_dozzle_users_file_mode(path: Path) -> None:
    """Refuse symlinks, non-regular files, and Dozzle users files with unsafe permissions."""
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"{path} exists and is not a regular file.")
    file_mode = stat.S_IMODE(st.st_mode)
    if file_mode & 0o027:
        raise PermissionError(
            f"Refusing to overwrite {path} with unsafe permissions (mode {file_mode:04o}); "
            "tighten permissions with: "
            f"sudo chgrp mediabox '{path}' && sudo chmod 640 '{path}'"
        )


def check_dozzle_session_secret_path(dozzle_dir: Path = Path("dozzle")) -> Path | None:
    """Return dozzle/session_secret if it is a regular file, None if absent, else raise."""
    try:
        dir_st = dozzle_dir.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
        raise RuntimeError(f"{dozzle_dir} exists and is not a real directory.")

    secret_path = dozzle_dir / "session_secret"
    try:
        st = secret_path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"{secret_path} exists and is not a regular file.")
    return secret_path


def invalidate_dozzle_sessions(dozzle_dir: Path = Path("dozzle")) -> bool:
    """Remove Dozzle's persisted session_secret so existing JWT cookies are revoked.

    Returns True when a regular session_secret file was removed, False when absent,
    and refuses symlinks or non-regular files.
    """
    secret_path = check_dozzle_session_secret_path(dozzle_dir)
    if secret_path is None:
        return False
    secret_path.unlink()
    return True


def write_dozzle_users_file(
    dozzle_dir: Path,
    content: str,
    *,
    gid: int | None = None,
) -> Path:
    """Atomically write Dozzle users.yml (or existing users.yaml) as mode 0640 group-owned.

    Refuses symlinks, non-regular targets, and files with unsafe permissions, and
    aborts rather than widening permissions if group ownership cannot be applied.
    """
    _ensure_safe_dozzle_dir(dozzle_dir)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(dozzle_dir, dir_flags)
    try:
        dir_mode = stat.S_IMODE(os.fstat(dir_fd).st_mode)
        if dir_mode & 0o007:
            try:
                os.fchmod(dir_fd, dir_mode & ~0o007)
            except PermissionError:
                # Fail closed on world-writable directories; tolerate non-owner EPERM only
                # on read/exec-only world bits (e.g. 2775) so _tighten_dozzle_dir can warn.
                if dir_mode & 0o002:
                    raise
    finally:
        os.close(dir_fd)

    existing = find_dozzle_users_file(dozzle_dir)
    target = existing if existing is not None else dozzle_dir / USERS_FILENAME

    if existing is not None:
        check_dozzle_users_file_mode(existing)

    payload = content if content.endswith("\n") else content + "\n"
    # mkstemp creates the temp file as 0600 so hashes are never briefly world-readable;
    # if chown to gid fails, abort instead of falling back to 0644.
    fd, tmp_name = tempfile.mkstemp(prefix=".users.yml.tmp.", dir=dozzle_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
        if gid is not None:
            os.chown(tmp_path, -1, gid)
            os.chmod(tmp_path, 0o640)
        else:
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        if fd != -1:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise

    return target


def provision_dozzle_users(
    dozzle_dir: Path,
    username: str,
    password: str,
    *,
    name: str = "",
    email: str = "",
    gid: int | None = None,
    overwrite: bool = False,
    image: str = DOZZLE_IMAGE,
) -> Path | None:
    """Create dozzle/users.yml when absent, or replace it when overwrite is True."""
    if not overwrite and find_dozzle_users_file(dozzle_dir) is not None:
        return None
    generated = generate_dozzle_users_yaml(
        username,
        password,
        name=name,
        email=email,
        image=image,
    )
    return write_dozzle_users_file(dozzle_dir, generated, gid=gid)
