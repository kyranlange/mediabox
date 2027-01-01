"""Unit tests for ntfy credential setup, WUD trigger sync, and alert delivery."""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import env as env_lib
from lib import notify as notify_lib


class TestNtfyEnvAndWudSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_ensure_ntfy_env_creates_dirs_and_chmod_600_secret_file(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)

        self.assertTrue((ntfy_dir / "cache").is_dir())
        self.assertTrue((ntfy_dir / "data").is_dir())
        env_file = ntfy_dir / ".env"
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_ADMIN_USER"), "admin")
        password = env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD") or ""
        self.assertGreaterEqual(len(password), 32)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_TOPIC"), "mediabox")
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_TOKEN"), "")

        # Preserves existing credentials and restores mode 0600 on re-run.
        os.chmod(env_file, 0o644)
        env_lib.ensure_ntfy_env(ntfy_dir)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD"), password)
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

    def test_ensure_ntfy_env_rejects_symlink(self):
        ntfy_dir = self.root / "ntfy"
        ntfy_dir.mkdir()
        victim = self.root / "victim.env"
        victim.write_text("KEEP=1\n", encoding="utf-8")
        (ntfy_dir / ".env").symlink_to(victim)

        with self.assertRaises(RuntimeError):
            env_lib.ensure_ntfy_env(ntfy_dir)

    def test_sync_wud_ntfy_trigger_writes_once_and_respects_user_override(self):
        wud_dir = self.root / "wud"
        env_lib.ensure_wud_env(wud_dir)
        wud_env = wud_dir / ".env"

        changed = env_lib.sync_wud_ntfy_trigger(wud_dir, "mediabox", "tk_abc123456789")
        self.assertTrue(changed)
        self.assertEqual(stat.S_IMODE(wud_env.stat().st_mode), 0o600)
        self.assertEqual(
            env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_URL"), "http://ntfy:8080"
        )
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_TOPIC"), "mediabox")
        self.assertEqual(
            env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN"), "tk_abc123456789"
        )
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_AUTO"), "true")
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_MODE"), "batch")
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_ONCE"), "true")

        # Second call does not overwrite existing WUD ntfy config.
        self.assertFalse(env_lib.sync_wud_ntfy_trigger(wud_dir, "other", "tk_new999"))
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_TOPIC"), "mediabox")

        # Explicit user opt-out (WUD_TRIGGER_NTFY_LOCAL_AUTO=false) is also preserved.
        wud_dir2 = self.root / "wud-disabled"
        env_lib.ensure_wud_env(wud_dir2)
        env_lib.set_env_var(wud_dir2 / ".env", "WUD_TRIGGER_NTFY_LOCAL_AUTO", "false")
        self.assertFalse(env_lib.sync_wud_ntfy_trigger(wud_dir2, "mediabox", "tk_abc123456789"))
        self.assertIsNone(env_lib.read_env_var(wud_dir2 / ".env", "WUD_TRIGGER_NTFY_LOCAL_TOPIC"))

    def test_sync_wud_ntfy_trigger_rejects_invalid_inputs(self):
        wud_dir = self.root / "wud"
        env_lib.ensure_wud_env(wud_dir)
        with self.assertRaises(ValueError):
            env_lib.sync_wud_ntfy_trigger(wud_dir, "bad\ntopic", "tk_abc123")
        with self.assertRaises(ValueError):
            env_lib.sync_wud_ntfy_trigger(wud_dir, "mediabox", "tk_abc", ntfy_url="ftp://ntfy:8080")


class TestNtfyProvisionAndAlert(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_provision_ntfy_auth_uses_env_file_not_argv_and_persists_token(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_file = ntfy_dir / ".env"
        password = env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD") or ""

        seen_calls: list[list[str]] = []
        captured_env_file_content: list[str] = []
        captured_env_file_mode: list[int] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            seen_calls.append(args)
            if "user" in args:
                # Password must never appear in CLI arguments (visible in ps).
                self.assertNotIn(password, " ".join(args))
                idx = args.index("--env-file")
                tmp_env = Path(args[idx + 1])
                captured_env_file_content.append(tmp_env.read_text(encoding="utf-8"))
                captured_env_file_mode.append(stat.S_IMODE(tmp_env.stat().st_mode))
                return subprocess.CompletedProcess(
                    args, 0, stdout="user admin added with role admin\n", stderr=""
                )
            if "token" in args:
                return subprocess.CompletedProcess(
                    args,
                    0,
                    stdout="token tk_0123456789abcdef0123456789abcdef created for user admin, never expires.\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch("lib.notify.subprocess.run", side_effect=fake_run):
            result = notify_lib.provision_ntfy_auth(ntfy_dir)

        self.assertEqual(result, ("mediabox", "tk_0123456789abcdef0123456789abcdef"))
        self.assertEqual(len(seen_calls), 2)
        self.assertEqual(captured_env_file_content, [f"NTFY_PASSWORD={password}\n"])
        self.assertEqual(captured_env_file_mode, [0o600])
        self.assertEqual(
            env_lib.read_env_var(env_file, "NTFY_TOKEN"), "tk_0123456789abcdef0123456789abcdef"
        )
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        # Subsequent call returns existing token without executing docker.
        with mock.patch("lib.notify.subprocess.run") as no_docker:
            again = notify_lib.provision_ntfy_auth(ntfy_dir)
        self.assertEqual(again, ("mediabox", "tk_0123456789abcdef0123456789abcdef"))
        no_docker.assert_not_called()

    def test_provision_ntfy_auth_tolerates_existing_user(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if "user" in args:
                return subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="user admin already exists\n"
                )
            return subprocess.CompletedProcess(
                args, 0, stdout="token tk_reuseduser123456 created for user admin\n", stderr=""
            )

        with mock.patch("lib.notify.subprocess.run", side_effect=fake_run):
            result = notify_lib.provision_ntfy_auth(ntfy_dir)
        self.assertEqual(result, ("mediabox", "tk_reuseduser123456"))

    def test_send_ntfy_alert_posts_bearer_auth_and_skips_when_unconfigured(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")

        # Missing ntfy/.env returns False without touching network.
        with mock.patch("lib.notify.urllib.request.urlopen") as urlopen:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            urlopen.assert_not_called()

        # Blank NTFY_TOKEN returns False without touching network.
        env_lib.ensure_ntfy_env(ntfy_dir)
        with mock.patch("lib.notify.urllib.request.urlopen") as urlopen:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            urlopen.assert_not_called()

        # Configured token posts to http://<IP_ADDRESS>:2586/<topic> with Bearer auth.
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_validtoken12345")
        captured: dict[str, object] = {}

        class _FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_urlopen(req, timeout=10.0):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["headers"] = dict(req.header_items())
            captured["data"] = req.data
            captured["timeout"] = timeout
            return _FakeResp()

        with mock.patch("lib.notify.urllib.request.urlopen", side_effect=fake_urlopen):
            ok = notify_lib.send_ntfy_alert(
                "Gluetun refresh failed",
                "WireGuard refresh failed for AU Sydney",
                ntfy_dir=ntfy_dir,
                env_path=env_path,
                priority="high",
                tags="warning,lock",
            )

        self.assertTrue(ok)
        self.assertEqual(captured["url"], "http://192.168.1.50:2586/mediabox")
        self.assertEqual(captured["method"], "POST")
        headers = {k.lower(): v for k, v in captured["headers"].items()}  # type: ignore[union-attr]
        self.assertEqual(headers["authorization"], "Bearer tk_validtoken12345")
        self.assertEqual(headers["title"], "Gluetun refresh failed")
        self.assertEqual(headers["priority"], "high")
        self.assertEqual(headers["tags"], "warning,lock")
        self.assertEqual(captured["data"], b"WireGuard refresh failed for AU Sydney")

    def test_send_ntfy_alert_returns_false_on_network_error_or_invalid_scheme(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_validtoken12345")

        with mock.patch(
            "lib.notify.urllib.request.urlopen", side_effect=OSError("connection refused")
        ):
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )

        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_URL", "file:///etc/passwd")
        with mock.patch("lib.notify.urllib.request.urlopen") as urlopen:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
