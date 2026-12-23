"""Unit tests for lib/vpn.py (Gluetun credentials, PIA region selection, file waits)."""

import io
import os
import stat
import tempfile
import tomllib
import unittest
from pathlib import Path

from lib import vpn


class TestGluetunEnv(unittest.TestCase):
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

    def _mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_creates_matching_scoped_secrets(self):
        gdir = self.root / "gluetun"
        vpn.ensure_gluetun_env(gdir)

        env_file = gdir / ".env"
        deluge_env = gdir / "deluge.env"
        auth_dir = gdir / "auth"
        auth_toml = auth_dir / "config.toml"

        self.assertTrue(env_file.is_file())
        self.assertTrue(deluge_env.is_file())
        self.assertTrue(auth_toml.is_file())
        self.assertEqual(self._mode(env_file), 0o600)
        self.assertEqual(self._mode(deluge_env), 0o600)
        self.assertEqual(self._mode(auth_dir), 0o700)
        self.assertEqual(self._mode(auth_toml), 0o600)

        env_text = env_file.read_text(encoding="utf-8")
        deluge_text = deluge_env.read_text(encoding="utf-8")
        self.assertNotIn("HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE=", env_text)

        env_map = dict(line.split("=", 1) for line in env_text.splitlines() if "=" in line)
        deluge_map = dict(line.split("=", 1) for line in deluge_text.splitlines() if "=" in line)

        self.assertEqual(env_map["HTTPPROXY_USER"], "mediabox")
        self.assertEqual(len(env_map["HTTPPROXY_PASSWORD"]), 64)
        self.assertEqual(deluge_map["GLUETUN_CONTROL_SERVER_USERNAME"], "gluetun")
        self.assertEqual(len(deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"]), 64)
        self.assertNotEqual(
            env_map["HTTPPROXY_PASSWORD"],
            deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"],
        )

        parsed = tomllib.loads(auth_toml.read_text(encoding="utf-8"))
        roles = parsed.get("roles", [])
        self.assertEqual(len(roles), 1)
        role = roles[0]
        routes = role.get("routes", [])
        self.assertTrue(all(r.startswith("GET ") for r in routes))
        self.assertIn("GET /v1/portforward", routes)
        self.assertIn("GET /v1/openvpn/portforwarded", routes)
        self.assertEqual(role.get("auth"), "basic")
        self.assertEqual(role.get("username"), "gluetun")
        self.assertEqual(role.get("password"), deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"])

    def test_preserves_existing_and_restores_permissions(self):
        gdir = self.root / "gluetun"
        vpn.ensure_gluetun_env(gdir)

        env_file = gdir / ".env"
        deluge_env = gdir / "deluge.env"
        auth_dir = gdir / "auth"
        auth_toml = auth_dir / "config.toml"

        before = (
            env_file.read_text(encoding="utf-8"),
            deluge_env.read_text(encoding="utf-8"),
            auth_toml.read_text(encoding="utf-8"),
        )
        os.chmod(env_file, 0o644)
        os.chmod(deluge_env, 0o644)
        os.chmod(auth_toml, 0o644)
        os.chmod(auth_dir, 0o755)

        vpn.ensure_gluetun_env(gdir)

        after = (
            env_file.read_text(encoding="utf-8"),
            deluge_env.read_text(encoding="utf-8"),
            auth_toml.read_text(encoding="utf-8"),
        )
        self.assertEqual(before, after)
        self.assertEqual(self._mode(env_file), 0o600)
        self.assertEqual(self._mode(deluge_env), 0o600)
        self.assertEqual(self._mode(auth_dir), 0o700)
        self.assertEqual(self._mode(auth_toml), 0o600)

    def test_fails_on_all_partial_states(self):
        cases = [
            [".env"],
            ["deluge.env"],
            ["auth/config.toml"],
            [".env", "deluge.env"],
        ]
        for idx, files in enumerate(cases):
            gdir = self.root / f"partial_{idx}"
            for rel in files:
                target = gdir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("placeholder\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                vpn.ensure_gluetun_env(gdir)

    def test_cleans_up_on_non_regular_target(self):
        # Directory blocking .env
        gdir_a = self.root / "blocked_a"
        (gdir_a / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_a)
        self.assertFalse((gdir_a / "deluge.env").exists())
        self.assertFalse((gdir_a / "auth" / "config.toml").exists())

        # Directory blocking auth/config.toml
        gdir_b = self.root / "blocked_b"
        (gdir_b / "auth" / "config.toml").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_b)
        self.assertFalse((gdir_b / ".env").exists())
        self.assertFalse((gdir_b / "deluge.env").exists())

        # Symlink blocking .env
        gdir_c = self.root / "blocked_c"
        gdir_c.mkdir(parents=True)
        target = self.root / "external.txt"
        target.write_text("keep\n", encoding="utf-8")
        (gdir_c / ".env").symlink_to(target)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_c)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")


class TestSelectVpnRegion(unittest.TestCase):
    def test_pia_pf_regions_match_gluetun_names(self):
        for expected in ("JP Tokyo", "DE Berlin", "DE Frankfurt", "SE Stockholm"):
            self.assertIn(expected, vpn.PIA_PF_REGIONS)
        for invalid in ("Japan", "Germany", "Sweden"):
            self.assertNotIn(invalid, vpn.PIA_PF_REGIONS)

    def test_numbered_and_leading_zero_choices(self):
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("1\n"), io.StringIO()),
            "AU Adelaide",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("08\n"), io.StringIO()),
            "JP Tokyo",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("09\n"), io.StringIO()),
            "CA Toronto",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("010\n"), io.StringIO()),
            "CA Montreal",
        )

    def test_custom_region_and_unsafe_chars_rejected(self):
        self.assertEqual(
            vpn.select_vpn_region(
                io.StringIO("custom\n  Switzerland,Netherlands  \n"),
                io.StringIO(),
            ),
            "Switzerland,Netherlands",
        )
        for bad in ("AU Sydney #comment", "AU $HOME", "'AU Sydney'", '"AU Sydney"', "AU `id`"):
            result = vpn.select_vpn_region(
                io.StringIO(f"custom\n{bad}\nc\n"),
                io.StringIO(),
            )
            self.assertIsNone(result, f"Expected unsafe input {bad!r} to be rejected")

    def test_cancel_and_eof_return_none(self):
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("c\n"), io.StringIO()))
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("C\n"), io.StringIO()))
        self.assertIsNone(vpn.select_vpn_region(io.StringIO(""), io.StringIO()))

    def test_non_ascii_digits_do_not_raise(self):
        # Unicode superscript '²' passes str.isdigit() but fails decimal int(..., 10).
        out = io.StringIO()
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("²\nc\n"), out))
        self.assertIn("'²' is not a valid option.", out.getvalue())


class TestWaitForFile(unittest.TestCase):
    def test_wait_for_file_present_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "present.conf"
            existing.write_text("ok", encoding="utf-8")
            self.assertTrue(vpn.wait_for_file(existing, timeout=1.0, poll_interval=0.05))
            self.assertFalse(
                vpn.wait_for_file(Path(tmp) / "missing.conf", timeout=0.1, poll_interval=0.02)
            )


if __name__ == "__main__":
    unittest.main()
