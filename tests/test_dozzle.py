"""Unit tests for lib.dozzle authentication generation and users.yml storage."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import dozzle as dozzle_lib

_FAKE_BCRYPT = "$2a$11$" + "a" * 53
_FAKE_USERS_YAML = (
    "users:\n"
    "  admin:\n"
    "    email: \n"
    "    name: admin\n"
    f"    password: {_FAKE_BCRYPT}\n"
    "    filter: \n"
    "    roles: []\n"
)


class TestDozzleValidation(unittest.TestCase):
    """Tests for Dozzle username and password validation helpers."""

    def test_validate_dozzle_username_accepts_safe_and_rejects_invalid(self) -> None:
        for raw, expected in (
            ("admin", "admin"),
            ("kyran.lange", "kyran.lange"),
            ("ops_1-a", "ops_1-a"),
            ("  admin  ", "admin"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(dozzle_lib.validate_dozzle_username(raw), expected)

        for bad in (
            "",
            "   ",
            "-admin",
            "--help",
            "user name",
            "admin:pass",
            "admin\n",
            "a" * 65,
            "admin\x00",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dozzle_lib.validate_dozzle_username(bad)

    def test_validate_dozzle_password_accepts_nonempty_and_rejects_control_chars(self) -> None:
        self.assertEqual(
            dozzle_lib.validate_dozzle_password("s3cr3t! pass@123"),  # gitleaks:allow
            "s3cr3t! pass@123",
        )
        self.assertEqual(
            dozzle_lib.validate_dozzle_password("a" * 72),  # gitleaks:allow
            "a" * 72,
        )
        for bad in ("", "pw\n", "pw\r", "pw\x00", "pw\x1b", "a" * 73, "é" * 37):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dozzle_lib.validate_dozzle_password(bad)


class TestDozzleUsersGeneration(unittest.TestCase):
    """Tests for generating and safely writing dozzle/users.yml."""

    def test_generate_dozzle_users_yaml_pipes_stdin_never_argv_and_validates_bcrypt(self) -> None:
        secret_pw = "test-dozzle-pw"  # gitleaks:allow
        with mock.patch(
            "lib.dozzle.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=_FAKE_USERS_YAML, stderr=""),
        ) as run_mock:
            out = dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw)

        self.assertEqual(out, _FAKE_USERS_YAML)
        cmd = run_mock.call_args.args[0]
        self.assertEqual(
            cmd,
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--network=none",
                "amir20/dozzle:latest",
                "generate",
                "admin",
                "--name=admin",
            ],
        )
        self.assertEqual(run_mock.call_args.kwargs["input"], f"{secret_pw}\n")
        self.assertNotIn(secret_pw, " ".join(cmd))

        # Quoted YAML map keys emitted by Go yaml.v3 for numeric/boolean usernames must be accepted.
        for user_key, yaml_key in (("1234", '"1234"'), ("true", '"true"'), ("yes", "'yes'")):
            quoted_yaml = f"users:\n  {yaml_key}:\n    password: {_FAKE_BCRYPT}\n"
            with mock.patch(
                "lib.dozzle.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, stdout=quoted_yaml, stderr=""),
            ):
                self.assertEqual(
                    dozzle_lib.generate_dozzle_users_yaml(user_key, secret_pw), quoted_yaml
                )

        # Flow mapping must not match as a user block header.
        with (
            mock.patch(
                "lib.dozzle.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [],
                    0,
                    stdout=f"users:\n  admin: {{}}\n    password: {_FAKE_BCRYPT}\n",
                    stderr="",
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw)

        with mock.patch(
            "lib.dozzle.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=_FAKE_USERS_YAML, stderr=""),
        ) as run_email:
            dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw, email="admin@example.com")
        self.assertIn("--email=admin@example.com", run_email.call_args.args[0])

        # Non-zero exit must raise RuntimeError without leaking the password.
        with (
            mock.patch(
                "lib.dozzle.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 1, stdout="", stderr=f"bad {secret_pw}"
                ),
            ),
            self.assertRaises(RuntimeError) as err_ctx,
        ):
            dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw)
        self.assertNotIn(secret_pw, str(err_ctx.exception))

        # Output without a bcrypt hash must raise RuntimeError.
        with (
            mock.patch(
                "lib.dozzle.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 0, stdout="users:\n  admin:\n", stderr=""
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw)

        # Timeout must raise RuntimeError.
        with (
            mock.patch(
                "lib.dozzle.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["docker"], 30.0),
            ),
            self.assertRaises(RuntimeError),
        ):
            dozzle_lib.generate_dozzle_users_yaml("admin", secret_pw)

    def test_find_dozzle_users_file_detects_yml_or_yaml_and_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dozzle_dir = base / "dozzle"
            self.assertIsNone(dozzle_lib.find_dozzle_users_file(dozzle_dir))

            dozzle_dir.mkdir()
            self.assertIsNone(dozzle_lib.find_dozzle_users_file(dozzle_dir))

            yaml_file = dozzle_dir / "users.yaml"
            yaml_file.write_text(_FAKE_USERS_YAML, encoding="utf-8")
            self.assertEqual(dozzle_lib.find_dozzle_users_file(dozzle_dir), yaml_file)

            yml_file = dozzle_dir / "users.yml"
            yml_file.write_text(_FAKE_USERS_YAML, encoding="utf-8")
            self.assertEqual(dozzle_lib.find_dozzle_users_file(dozzle_dir), yml_file)

            # Symlinked users.yml must be refused.
            yml_file.unlink()
            outside = base / "outside.yml"
            outside.write_text(_FAKE_USERS_YAML, encoding="utf-8")
            yml_file.symlink_to(outside)
            with self.assertRaises(RuntimeError):
                dozzle_lib.find_dozzle_users_file(dozzle_dir)
            yml_file.unlink()

            # Directory named users.yaml must be refused.
            yaml_file.unlink()
            yaml_file.mkdir()
            with self.assertRaises(RuntimeError):
                dozzle_lib.find_dozzle_users_file(dozzle_dir)
            yaml_file.rmdir()

            # Symlinked dozzle directory must be refused.
            sym_dir = base / "dozzle-link"
            sym_dir.symlink_to(dozzle_dir, target_is_directory=True)
            with self.assertRaises(RuntimeError):
                dozzle_lib.find_dozzle_users_file(sym_dir)

    def test_write_dozzle_users_file_enforces_0640_group_and_aborts_on_chown_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dozzle_dir = base / "dozzle"
            gid = os.getgid()

            target = dozzle_lib.write_dozzle_users_file(dozzle_dir, _FAKE_USERS_YAML, gid=gid)
            self.assertEqual(target, dozzle_dir / "users.yml")
            self.assertEqual(target.read_text(encoding="utf-8"), _FAKE_USERS_YAML)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            self.assertEqual(stat.S_IMODE(dozzle_dir.stat().st_mode) & 0o007, 0)

            # chown failure must abort rather than widening permissions to 0644.
            dozzle_dir_fail = base / "dozzle-chown-fail"
            with (
                mock.patch("lib.dozzle.os.chown", side_effect=PermissionError("no grp")),
                self.assertRaises(PermissionError),
            ):
                dozzle_lib.write_dozzle_users_file(dozzle_dir_fail, _FAKE_USERS_YAML, gid=gid)
            self.assertFalse((dozzle_dir_fail / "users.yml").exists())
            self.assertEqual(list(dozzle_dir_fail.glob(".users*")), [])

            # Existing world-readable users.yml must be refused.
            os.chmod(target, 0o644)
            with self.assertRaises(PermissionError):
                dozzle_lib.write_dozzle_users_file(dozzle_dir, _FAKE_USERS_YAML, gid=gid)

            # Symlink target must be refused.
            target.unlink()
            outside = base / "outside.yml"
            outside.write_text("old\n", encoding="utf-8")
            target.symlink_to(outside)
            with self.assertRaises(RuntimeError):
                dozzle_lib.write_dozzle_users_file(dozzle_dir, _FAKE_USERS_YAML, gid=gid)
            target.unlink()

            # Pre-existing users.yaml (0640) is updated in place instead of creating users.yml.
            yaml_target = dozzle_dir / "users.yaml"
            yaml_target.write_text("old: true\n", encoding="utf-8")
            os.chmod(yaml_target, 0o640)
            written = dozzle_lib.write_dozzle_users_file(dozzle_dir, _FAKE_USERS_YAML, gid=gid)
            self.assertEqual(written, yaml_target)
            self.assertFalse((dozzle_dir / "users.yml").exists())
            self.assertEqual(stat.S_IMODE(yaml_target.stat().st_mode), 0o640)

    def test_provision_dozzle_users_is_idempotent_unless_overwrite_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dozzle_dir = Path(tmp) / "dozzle"
            dozzle_dir.mkdir()
            existing = dozzle_dir / "users.yml"
            existing.write_text("existing\n", encoding="utf-8")
            os.chmod(existing, 0o640)

            with mock.patch("lib.dozzle.subprocess.run") as run_mock:
                result = dozzle_lib.provision_dozzle_users(
                    dozzle_dir,
                    "admin",
                    "test-pw",  # gitleaks:allow
                    gid=os.getgid(),
                    overwrite=False,
                )
            self.assertIsNone(result)
            run_mock.assert_not_called()
            self.assertEqual(existing.read_text(encoding="utf-8"), "existing\n")

            with mock.patch(
                "lib.dozzle.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, stdout=_FAKE_USERS_YAML, stderr=""),
            ) as run_mock:
                updated = dozzle_lib.provision_dozzle_users(
                    dozzle_dir,
                    "admin",
                    "new-pw",  # gitleaks:allow
                    gid=os.getgid(),
                    overwrite=True,
                )
            self.assertEqual(updated, existing)
            run_mock.assert_called_once()
            self.assertEqual(existing.read_text(encoding="utf-8"), _FAKE_USERS_YAML)
            self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o640)

    def test_invalidate_dozzle_sessions_removes_regular_file_and_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dozzle_dir = base / "dozzle"
            self.assertFalse(dozzle_lib.invalidate_dozzle_sessions(dozzle_dir))

            dozzle_dir.mkdir()
            self.assertFalse(dozzle_lib.invalidate_dozzle_sessions(dozzle_dir))

            secret_file = dozzle_dir / "session_secret"
            secret_file.write_text("old-session-secret\n", encoding="utf-8")
            self.assertTrue(dozzle_lib.invalidate_dozzle_sessions(dozzle_dir))
            self.assertFalse(secret_file.exists())

            outside = base / "outside"
            outside.write_text("keep\n", encoding="utf-8")
            secret_file.symlink_to(outside)
            with self.assertRaises(RuntimeError):
                dozzle_lib.invalidate_dozzle_sessions(dozzle_dir)
            self.assertTrue(outside.exists())
            secret_file.unlink()

            secret_file.mkdir()
            with self.assertRaises(RuntimeError):
                dozzle_lib.invalidate_dozzle_sessions(dozzle_dir)

    def test_review_fixes_unsafe_mode_nonowner_dir_chmod_and_session_secret_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dozzle_dir = base / "dozzle"
            dozzle_dir.mkdir()
            os.chmod(dozzle_dir, 0o775)
            users_yml = dozzle_dir / "users.yml"
            users_yml.write_text(_FAKE_USERS_YAML, encoding="utf-8")

            # check_dozzle_users_file_mode rejects any mode & 0o027 and allows 0640/0600.
            for bad_mode in (0o644, 0o642, 0o641, 0o660):
                os.chmod(users_yml, bad_mode)
                with self.subTest(bad_mode=oct(bad_mode)), self.assertRaises(PermissionError):
                    dozzle_lib.check_dozzle_users_file_mode(users_yml)
            for good_mode in (0o640, 0o600):
                os.chmod(users_yml, good_mode)
                with self.subTest(good_mode=oct(good_mode)):
                    dozzle_lib.check_dozzle_users_file_mode(users_yml)

            # write_dozzle_users_file uses os.fchmod on dozzle_dir and tolerates EPERM on 0775.
            real_chmod = os.chmod
            dir_chmod_calls: list[object] = []

            def guarded_chmod(path: object, mode: int, *args: object, **kw: object) -> None:
                if Path(os.fspath(path)) == dozzle_dir:  # type: ignore[arg-type]
                    dir_chmod_calls.append(path)
                real_chmod(path, mode, *args, **kw)  # type: ignore[arg-type]

            with (
                mock.patch("lib.dozzle.os.chmod", side_effect=guarded_chmod),
                mock.patch(
                    "lib.dozzle.os.fchmod",
                    side_effect=PermissionError(1, "Operation not permitted"),
                ) as fchmod_mock,
            ):
                written = dozzle_lib.write_dozzle_users_file(
                    dozzle_dir, _FAKE_USERS_YAML, gid=os.getgid()
                )
            self.assertEqual(written, users_yml)
            fchmod_mock.assert_called_once()
            self.assertEqual(dir_chmod_calls, [])

            # World-writable directories (0o002) must still fail closed on EPERM.
            os.chmod(dozzle_dir, 0o777)
            with (
                mock.patch(
                    "lib.dozzle.os.fchmod",
                    side_effect=PermissionError(1, "Operation not permitted"),
                ),
                self.assertRaises(PermissionError),
            ):
                dozzle_lib.write_dozzle_users_file(dozzle_dir, _FAKE_USERS_YAML, gid=os.getgid())
            os.chmod(dozzle_dir, 0o775)

            # check_dozzle_session_secret_path allows absent/regular and refuses symlink/dir.
            dozzle_lib.check_dozzle_session_secret_path(dozzle_dir)
            secret = dozzle_dir / "session_secret"
            secret.write_text("abc\n", encoding="utf-8")
            dozzle_lib.check_dozzle_session_secret_path(dozzle_dir)
            secret.unlink()

            outside = base / "outside"
            outside.write_text("keep\n", encoding="utf-8")
            secret.symlink_to(outside)
            with self.assertRaises(RuntimeError):
                dozzle_lib.check_dozzle_session_secret_path(dozzle_dir)
            secret.unlink()

            secret.mkdir()
            with self.assertRaises(RuntimeError):
                dozzle_lib.check_dozzle_session_secret_path(dozzle_dir)


if __name__ == "__main__":
    unittest.main()
