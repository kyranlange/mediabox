"""Unit tests for Phase 1 Python helpers in lib/env.py and lib/system.py."""

import base64
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import env as env_lib
from lib import system as sys_lib


class TestEnvHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dirpath, _, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_read_env_var(self):
        env_file = self.root / "read.env"
        env_file.write_text(
            "# DLDIR=/wrong/comment\n"
            "MY_DLDIR=/wrong/prefix\n"
            "DLDIR_EXTRA=/wrong/suffix\n"
            "DLDIR=/mnt/downloads\n"
            "APP_KEY=base64:AbCdEf123456==\n"
            "PIAPASS='p@ss$w0rd #1'\n"
            'DQVAL="it\'s \\$100 \\"ok\\"\\\\end"\n'
            "EMPTYVAL=\n"
            "VPN_REGION=AU Sydney\n",
            encoding="utf-8",
        )

        self.assertEqual(env_lib.read_env_var(env_file, "DLDIR"), "/mnt/downloads")
        self.assertEqual(env_lib.read_env_var(env_file, "APP_KEY"), "base64:AbCdEf123456==")
        self.assertEqual(env_lib.read_env_var(env_file, "PIAPASS"), "p@ss$w0rd #1")
        self.assertEqual(env_lib.read_env_var(env_file, "DQVAL"), 'it\'s $100 "ok"\\end')
        self.assertEqual(env_lib.read_env_var(env_file, "EMPTYVAL"), "")
        self.assertEqual(env_lib.read_env_var(env_file, "VPN_REGION"), "AU Sydney")
        self.assertIsNone(env_lib.read_env_var(env_file, "NO_SUCH_KEY"))
        self.assertIsNone(env_lib.read_env_var(self.root / "missing.env", "DLDIR"))

    def test_format_env_line_and_roundtrip(self):
        self.assertEqual(
            env_lib.format_env_line("IP_ADDRESS", "192.168.1.10"), "IP_ADDRESS=192.168.1.10"
        )
        self.assertEqual(
            env_lib.format_env_line("APP_KEY", "base64:AbCdEf=="), "APP_KEY=base64:AbCdEf=="
        )
        self.assertEqual(env_lib.format_env_line("VPN_REGION", "AU Sydney"), "VPN_REGION=AU Sydney")
        self.assertEqual(env_lib.format_env_line("EMPTY", ""), "EMPTY=")
        self.assertEqual(env_lib.format_env_line("PIAPASS", "pa$s #1"), "PIAPASS='pa$s #1'")
        self.assertEqual(
            env_lib.format_env_line("PIAPASS", 'it\'s $100 "ok"\\x'),
            'PIAPASS="it\'s \\$100 \\"ok\\"\\\\x"',
        )
        # Trailing/embedded backslashes use double quotes to avoid single-quote escape traps
        self.assertEqual(env_lib.format_env_line("BACKSLASH", "abc\\"), 'BACKSLASH="abc\\\\"')
        self.assertEqual(env_lib.format_env_line("DBL_BS", "abc\\\\"), 'DBL_BS="abc\\\\\\\\"')
        with self.assertRaises(ValueError):
            env_lib.format_env_line("BAD", "line1\nline2")

        rt_file = self.root / "roundtrip.env"
        samples = [
            "simple123",
            "base64:AbCd+Ef/123==",
            "AU Sydney",
            "pa$sword#comment",
            " leading and trailing ",
            'quote"and\\slash`tick',
            'it\'s $100 "quoted"\\path #hash',
            "abc\\",
            "abc\\\\",
            "a'b\\",
            "a'\\$b",
        ]
        for idx, sample in enumerate(samples):
            rt_file.write_text(env_lib.format_env_line(f"K_{idx}", sample) + "\n", encoding="utf-8")
            self.assertEqual(env_lib.read_env_var(rt_file, f"K_{idx}"), sample)

    def test_write_env_lines_enforces_0600_even_on_existing_0644_file(self):
        # WUD runs as root inside its container, so ./.env:ro stays readable at mode 0600.
        env_file = self.root / "loose.env"
        env_file.write_text("PIAPASS=secret\n", encoding="utf-8")
        os.chmod(env_file, 0o644)

        env_lib.set_env_var(env_file, "VPN_REGION", "AU Sydney")
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

    def test_set_and_remove_env_var(self):
        env_file = self.root / "case.env"
        env_file.write_text(
            "PIAUNAME=p1234567\nPIAPASS=a=b/c&d\nVPN_REMOTE=sydney.privacy.network\n",
            encoding="utf-8",
        )
        os.chmod(env_file, 0o600)

        env_lib.set_env_var(env_file, "VPN_REGION", "AU Sydney")
        self.assertEqual(env_lib.read_env_var(env_file, "VPN_REGION"), "AU Sydney")
        self.assertEqual(env_lib.read_env_var(env_file, "PIAPASS"), "a=b/c&d")
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        env_lib.set_env_var(env_file, "VPN_REGION", "Switzerland,Netherlands")
        lines = env_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(1 for ln in lines if ln.startswith("VPN_REGION=")), 1)
        self.assertEqual(env_lib.read_env_var(env_file, "VPN_REGION"), "Switzerland,Netherlands")

        env_lib.set_env_var(env_file, "SPECIAL", r"x\y&z|w/v")
        self.assertEqual(env_lib.read_env_var(env_file, "SPECIAL"), r"x\y&z|w/v")

        env_lib.remove_env_var(env_file, "VPN_REMOTE")
        self.assertIsNone(env_lib.read_env_var(env_file, "VPN_REMOTE"))
        self.assertEqual(env_lib.read_env_var(env_file, "PIAUNAME"), "p1234567")

        ro_dir = self.root / "ro"
        ro_dir.mkdir()
        ro_env = ro_dir / ".env"
        ro_env.write_text("VPN_REGION=AU Sydney\n", encoding="utf-8")
        os.chmod(ro_dir, 0o500)
        try:
            with self.assertRaises(OSError):
                env_lib.set_env_var(ro_env, "VPN_REGION", "Switzerland")
            self.assertEqual(ro_env.read_text(encoding="utf-8"), "VPN_REGION=AU Sydney\n")
        finally:
            os.chmod(ro_dir, 0o700)

    def test_collect_extra_env_lines(self):
        env_file = self.root / "extra.env"
        env_file.write_text(
            "# Comment line\n"
            "LOCALUSER=mediabox\n"
            "PWD=/opt/mediabox\n"
            "PMSTAG=public\n"
            "IP_ADDRESS=192.168.1.10\n"
            "VPN_REMOTE=sydney.privacy.network\n"
            "APP_KEY=base64:KeepMe123==\n"
            "COMPOSE_FILE=docker-compose.yml:docker-compose.vaapi.yml\n"
            "PHOTODIR=/mnt/photos\n"
            "IMMICH_EXTERNAL_PHOTODIR=/mnt/external-photos\n"
            "MEDIAROOT=/mnt/media\n"
            "IMMICH_VERSION=v4.1.0\n"
            "IMMICH_CONFIG_FFMPEG_ACCEL=disabled\n"
            "LOG_LEVEL=debug\n"
            "CUSTOM_SETTING=foo=bar\n"
            "\n"
            "PIAUNAME=p12345\n",
            encoding="utf-8",
        )

        extras = env_lib.collect_extra_env_lines(env_file)
        self.assertEqual(
            extras,
            [
                "IMMICH_VERSION=v4.1.0",
                "IMMICH_CONFIG_FFMPEG_ACCEL=disabled",
                "LOG_LEVEL=debug",
                "CUSTOM_SETTING=foo=bar",
            ],
        )

    def test_generate_app_key_format_and_uniqueness(self):
        first = env_lib.generate_app_key()
        second = env_lib.generate_app_key()
        self.assertNotEqual(first, second)
        for key in (first, second):
            self.assertTrue(key.startswith("base64:"))
            raw = base64.b64decode(key.removeprefix("base64:"), validate=True)
            self.assertEqual(len(raw), 32)

    def test_ensure_wud_env(self):
        wdir = self.root / "wud"
        env_lib.ensure_wud_env(wdir)

        wud_env = wdir / ".env"
        self.assertTrue(wud_env.is_file())
        self.assertTrue((wdir / "store").is_dir())
        self.assertEqual(stat.S_IMODE(wud_env.stat().st_mode), 0o600)

        kv = dict(line.split("=", 1) for line in wud_env.read_text(encoding="utf-8").splitlines())
        self.assertEqual(kv["WUD_AUTH_ADMIN_USER"], "admin")
        self.assertEqual(len(kv["WUD_AUTH_ADMIN_PASSWORD"]), 64)
        self.assertEqual(len(kv["WUD_AUTH_SESSION_SECRET"]), 64)
        self.assertNotEqual(kv["WUD_AUTH_ADMIN_PASSWORD"], kv["WUD_AUTH_SESSION_SECRET"])

        before = wud_env.read_text(encoding="utf-8")
        os.chmod(wud_env, 0o644)
        env_lib.ensure_wud_env(wdir)
        self.assertEqual(wud_env.read_text(encoding="utf-8"), before)
        self.assertEqual(stat.S_IMODE(wud_env.stat().st_mode), 0o600)

        bad_dir = self.root / "wud_bad"
        (bad_dir / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_wud_env(bad_dir)

    def test_ensure_immich_env(self):
        idir = self.root / "immich"
        env_lib.ensure_immich_env(idir)

        immich_env = idir / ".env"
        self.assertTrue(immich_env.is_file())
        for sub in ("cache", "model-cache", "postgres"):
            self.assertTrue((idir / sub).is_dir())
        self.assertEqual(stat.S_IMODE(immich_env.stat().st_mode), 0o600)

        kv = dict(
            line.split("=", 1)
            for line in immich_env.read_text(encoding="utf-8").splitlines()
            if "=" in line and not line.startswith("#")
        )
        self.assertEqual(kv["DB_USERNAME"], "postgres")
        self.assertEqual(kv["POSTGRES_USER"], "postgres")
        self.assertEqual(kv["DB_DATABASE_NAME"], "immich")
        self.assertEqual(kv["POSTGRES_DB"], "immich")
        self.assertEqual(len(kv["DB_PASSWORD"]), 64)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in kv["DB_PASSWORD"]))
        self.assertEqual(kv["POSTGRES_PASSWORD"], kv["DB_PASSWORD"])

        # Re-running preserves existing DB password and restores mode 0600.
        before = immich_env.read_text(encoding="utf-8")
        os.chmod(immich_env, 0o644)
        env_lib.ensure_immich_env(idir)
        self.assertEqual(immich_env.read_text(encoding="utf-8"), before)
        self.assertEqual(stat.S_IMODE(immich_env.stat().st_mode), 0o600)

        # Rejects non-regular files (directories and symlinks).
        bad_dir = self.root / "immich_bad"
        (bad_dir / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_immich_env(bad_dir)

        link_dir = self.root / "immich_link"
        link_dir.mkdir()
        target = self.root / "outside.env"
        target.write_text("KEEP=1\n", encoding="utf-8")
        (link_dir / ".env").symlink_to(target)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_immich_env(link_dir)
        self.assertEqual(target.read_text(encoding="utf-8"), "KEEP=1\n")

    def test_ensure_beszel_env_and_sync_agent_key(self):
        bdir = self.root / "beszel"
        env_lib.ensure_beszel_env(bdir)

        beszel_env = bdir / ".env"
        self.assertTrue(beszel_env.is_file())
        for sub in ("data", "socket", "agent"):
            self.assertTrue((bdir / sub).is_dir())
        self.assertEqual(stat.S_IMODE(beszel_env.stat().st_mode), 0o600)
        self.assertEqual(env_lib.read_env_var(beszel_env, "KEY"), "")

        # Rejects symlinks and non-regular files for beszel/.env.
        bad_dir = self.root / "beszel_bad"
        (bad_dir / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_beszel_env(bad_dir)

        link_dir = self.root / "beszel_link"
        link_dir.mkdir()
        outside = self.root / "outside_beszel.env"
        outside.write_text("KEEP=1\n", encoding="utf-8")
        (link_dir / ".env").symlink_to(outside)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_beszel_env(link_dir)
        self.assertEqual(outside.read_text(encoding="utf-8"), "KEEP=1\n")

        # sync_beszel_agent_key returns False before pubkey exists.
        self.assertFalse(env_lib.sync_beszel_agent_key(bdir))

        # Rejects symlinked or invalid pubkey files.
        pub_path = bdir / "data" / "id_ed25519.pub"
        fake_pub = self.root / "fake.pub"
        fake_pub.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey\n", encoding="utf-8")
        pub_path.symlink_to(fake_pub)
        with self.assertRaises(RuntimeError):
            env_lib.sync_beszel_agent_key(bdir)
        pub_path.unlink()

        pub_path.write_text("not-an-ssh-key\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            env_lib.sync_beszel_agent_key(bdir)

        # Populates blank KEY= from valid id_ed25519.pub with mode 0600, preserving existing KEY.
        sample_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHubKey beszel"
        pub_path.write_text(f"{sample_key}\n", encoding="utf-8")
        self.assertTrue(env_lib.sync_beszel_agent_key(bdir))
        self.assertEqual(env_lib.read_env_var(beszel_env, "KEY"), sample_key)
        self.assertEqual(stat.S_IMODE(beszel_env.stat().st_mode), 0o600)

        # Second call does not overwrite an already populated KEY.
        pub_path.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtherKey\n", encoding="utf-8")
        self.assertFalse(env_lib.sync_beszel_agent_key(bdir))
        self.assertEqual(env_lib.read_env_var(beszel_env, "KEY"), sample_key)

    def test_sync_beszel_agent_key_accepts_derived_public_key(self):
        bdir = self.root / "beszel_derived"
        env_lib.ensure_beszel_env(bdir)
        public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHubKey"

        self.assertTrue(env_lib.sync_beszel_agent_key(bdir, public_key=public_key))
        self.assertEqual(env_lib.read_env_var(bdir / ".env", "KEY"), public_key)
        self.assertEqual(stat.S_IMODE((bdir / ".env").stat().st_mode), 0o600)

    def test_ensure_recyclarr_env_creates_chmod_600_api_key_and_preserves_existing(self):
        rdir = self.root / "recyclarr"
        created = env_lib.ensure_recyclarr_env(rdir)
        self.assertTrue(created)

        env_file = rdir / ".env"
        self.assertTrue(env_file.is_file())
        self.assertTrue((rdir / "config").is_dir())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        api_key = env_lib.read_env_var(env_file, "RECYCLARR_API_KEY") or ""
        self.assertGreaterEqual(len(api_key), 32)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in api_key))

        # Second call preserves existing key without rotating it.
        self.assertFalse(env_lib.ensure_recyclarr_env(rdir))
        self.assertEqual(env_lib.read_env_var(env_file, "RECYCLARR_API_KEY"), api_key)

        # Blank key gets backfilled and mode restored to 0600.
        env_lib.set_env_var(env_file, "RECYCLARR_API_KEY", "")
        os.chmod(env_file, 0o644)
        self.assertFalse(env_lib.ensure_recyclarr_env(rdir))
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        new_key = env_lib.read_env_var(env_file, "RECYCLARR_API_KEY") or ""
        self.assertGreaterEqual(len(new_key), 32)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in new_key))

        # Short (<32 chars) or whitespace-containing keys are rotated to a valid 32+ char hex key.
        for bad_key in ("too-short-key", "a" * 20 + " " + "b" * 20):
            with self.subTest(bad_key=bad_key):
                env_lib.set_env_var(env_file, "RECYCLARR_API_KEY", bad_key)
                os.chmod(env_file, 0o644)
                self.assertFalse(env_lib.ensure_recyclarr_env(rdir))
                self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
                rotated = env_lib.read_env_var(env_file, "RECYCLARR_API_KEY") or ""
                self.assertGreaterEqual(len(rotated), 32)
                self.assertTrue(all(ch in "0123456789abcdef" for ch in rotated))

        # A valid 32-char custom key is preserved unchanged.
        valid_custom = "0123456789abcdef0123456789abcdef"  # gitleaks:allow
        env_lib.set_env_var(env_file, "RECYCLARR_API_KEY", valid_custom)
        self.assertFalse(env_lib.ensure_recyclarr_env(rdir))
        self.assertEqual(env_lib.read_env_var(env_file, "RECYCLARR_API_KEY"), valid_custom)

        # Symlinked .env must raise RuntimeError without modifying target.
        link_dir = self.root / "recyclarr_link"
        link_dir.mkdir()
        outside = self.root / "outside_recyclarr.env"
        outside.write_text("KEEP=1\n", encoding="utf-8")
        (link_dir / ".env").symlink_to(outside)
        with self.assertRaises(RuntimeError):
            env_lib.ensure_recyclarr_env(link_dir)
        self.assertEqual(outside.read_text(encoding="utf-8"), "KEEP=1\n")


class TestSystemHelpers(unittest.TestCase):
    def test_calc_cidr_network(self):
        self.assertEqual(sys_lib.calc_cidr_network("192.168.1.45", "24"), "192.168.1.0/24")
        self.assertEqual(sys_lib.calc_cidr_network("172.16.5.10", "16"), "172.16.0.0/16")
        self.assertEqual(sys_lib.calc_cidr_network("10.20.3.200", "23"), "10.20.2.0/23")
        self.assertEqual(sys_lib.calc_cidr_network("192.168.10.200", "25"), "192.168.10.128/25")
        self.assertEqual(sys_lib.calc_cidr_network("10.99.88.77", "8"), "10.0.0.0/8")
        self.assertEqual(sys_lib.calc_cidr_network("192.168.1.45", "32"), "192.168.1.45/32")

        for ip, prefix in (
            ("192.168.1.999", "24"),
            ("fe80::1", "64"),
            ("192.168.1.1", "33"),
            ("192.168.1.1", "abc"),
            ("notanip", "24"),
        ):
            with self.assertRaises(ValueError):
                sys_lib.calc_cidr_network(ip, prefix)
        with self.assertRaises(TypeError):
            sys_lib.calc_cidr_network("192.168.1.1", True)

    def test_detect_timezone(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            lt_au = tdir / "localtime_au"
            lt_au.symlink_to("/usr/share/zoneinfo/Australia/Adelaide")
            self.assertEqual(
                sys_lib.detect_timezone(
                    localtime_path=lt_au,
                    timezone_path=tdir / "missing",
                    timedatectl_output=None,
                ),
                "Australia/Adelaide",
            )

            lt_nested = tdir / "localtime_nested"
            lt_nested.symlink_to("../usr/share/zoneinfo/America/Argentina/Buenos_Aires")
            self.assertEqual(
                sys_lib.detect_timezone(
                    localtime_path=lt_nested,
                    timezone_path=tdir / "missing",
                    timedatectl_output=None,
                ),
                "America/Argentina/Buenos_Aires",
            )

            tz_file = tdir / "timezone"
            tz_file.write_text("UTC \n", encoding="utf-8")
            self.assertEqual(
                sys_lib.detect_timezone(
                    localtime_path=tdir / "missing_lt",
                    timezone_path=tz_file,
                    timedatectl_output=None,
                ),
                "UTC",
            )

            self.assertEqual(
                sys_lib.detect_timezone(
                    localtime_path=tdir / "missing_lt",
                    timezone_path=tdir / "missing_tz",
                    timedatectl_output="Australia/Sydney\n",
                ),
                "Australia/Sydney",
            )

            with self.assertRaises(RuntimeError):
                sys_lib.detect_timezone(
                    localtime_path=tdir / "missing_lt",
                    timezone_path=tdir / "missing_tz",
                    timedatectl_output=None,
                )

    def test_normalize_yes_no(self):
        for truthy in ("y", "Y", "yes", "YES", " y "):
            self.assertTrue(sys_lib.normalize_yes_no(truthy, default=False))
        for falsy in ("n", "N", "no", "NO", " n "):
            self.assertFalse(sys_lib.normalize_yes_no(falsy, default=True))
        self.assertTrue(sys_lib.normalize_yes_no("", default=True))
        self.assertFalse(sys_lib.normalize_yes_no("", default=False))
        with self.assertRaises(ValueError):
            sys_lib.normalize_yes_no("maybe", default=False)

    def test_write_secret_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            secret = tdir / "secret.env"
            sys_lib.write_secret_file(secret, "KEY=val\n")
            self.assertEqual(secret.read_text(encoding="utf-8"), "KEY=val\n")
            self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)

            target = tdir / "real.txt"
            target.write_text("orig\n", encoding="utf-8")
            link = tdir / "link.env"
            link.symlink_to(target)
            with self.assertRaises(RuntimeError):
                sys_lib.write_secret_file(link, "KEY=bad\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "orig\n")

    def test_detect_primary_ipv4_and_cidr(self):
        route_json = json.dumps([{"dev": "ens18", "prefsrc": "172.16.5.10"}])
        addr_json = json.dumps(
            [
                {
                    "ifname": "ens18",
                    "addr_info": [{"family": "inet", "local": "172.16.5.10", "prefixlen": 16}],
                }
            ]
        )
        with mock.patch(
            "lib.system.subprocess.run",
            side_effect=[
                subprocess.CompletedProcess(["ip"], 0, stdout=route_json, stderr=""),
                subprocess.CompletedProcess(["ip"], 0, stdout=addr_json, stderr=""),
            ],
        ):
            self.assertEqual(
                sys_lib.detect_primary_ipv4_and_cidr(),
                ("172.16.5.10", "172.16.0.0/16"),
            )

        # Fallback when default route fails: skips docker0/br-* and picks LAN NIC
        fallback_addr_json = json.dumps(
            [
                {
                    "ifname": "docker0",
                    "addr_info": [{"family": "inet", "local": "172.17.0.1", "prefixlen": 16}],
                },
                {
                    "ifname": "eth0",
                    "addr_info": [{"family": "inet", "local": "192.168.10.200", "prefixlen": 25}],
                },
            ]
        )
        with mock.patch(
            "lib.system.subprocess.run",
            side_effect=[
                subprocess.CompletedProcess(["ip"], 2, stdout="", stderr="unreachable"),
                subprocess.CompletedProcess(["ip"], 0, stdout=fallback_addr_json, stderr=""),
            ],
        ):
            self.assertEqual(
                sys_lib.detect_primary_ipv4_and_cidr(),
                ("192.168.10.200", "192.168.10.128/25"),
            )

        with (
            mock.patch(
                "lib.system.subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess(["ip"], 2, stdout="", stderr=""),
                    subprocess.CompletedProcess(["ip"], 0, stdout="[]", stderr=""),
                ],
            ),
            self.assertRaises(RuntimeError),
        ):
            sys_lib.detect_primary_ipv4_and_cidr()

    def test_prompt_yes_no_and_group_lookup(self):
        out = io.StringIO()
        self.assertTrue(sys_lib.prompt_yes_no("Keep?", True, io.StringIO("\n"), out))
        self.assertFalse(sys_lib.prompt_yes_no("Change?", False, io.StringIO("bad\nn\n"), out))
        self.assertIn("Please answer y or n.", out.getvalue())
        with self.assertRaises(EOFError):
            sys_lib.prompt_yes_no("Change?", False, io.StringIO(""), out)
        self.assertIsNone(sys_lib.get_group_gid("mediabox-nonexistent-group-xyz"))

    def test_browse_directory_navigates_creates_subfolder_and_cancels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            movies = root / "Movies"
            pictures = root / "Pictures"
            photos = pictures / "Photos"
            movies.mkdir()
            photos.mkdir(parents=True)
            (root / ".hidden").mkdir()
            (root / "readme.txt").write_text("hi", encoding="utf-8")

            # Descend into Pictures (2), descend into Photos (1), go up (..),
            # choose new subfolder (n), reject traversal name, enter Immich.
            out = io.StringIO()
            selected = sys_lib.browse_directory(
                root,
                allow_new=True,
                input_stream=io.StringIO("2\n1\n..\nn\n../bad\nImmich\n"),
                output_stream=out,
            )
            self.assertEqual(selected, pictures / "Immich")
            self.assertNotIn(".hidden", out.getvalue())
            self.assertNotIn("readme.txt", out.getvalue())

            # Select existing directory directly with allow_new=False (n is rejected).
            out2 = io.StringIO()
            selected2 = sys_lib.browse_directory(
                pictures,
                allow_new=False,
                input_stream=io.StringIO("n\n1\n0\n"),
                output_stream=out2,
            )
            self.assertEqual(selected2, photos)

            # Cancel with q returns None.
            self.assertIsNone(
                sys_lib.browse_directory(
                    root,
                    input_stream=io.StringIO("q\n"),
                    output_stream=io.StringIO(),
                )
            )

    def test_complete_directory_path_matches_directories_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Pictures").mkdir()
            (root / "Podcasts").mkdir()
            (root / ".hidden").mkdir()
            (root / "PlainFile.txt").write_text("x", encoding="utf-8")

            matches: list[str] = []
            state = 0
            while True:
                item = sys_lib.complete_directory_path(f"{root}/P", state)
                if item is None:
                    break
                matches.append(item)
                state += 1
            self.assertEqual(matches, [f"{root}/Pictures/", f"{root}/Podcasts/"])

            # Hidden directories are only completed when the typed prefix starts with '.'.
            self.assertEqual(
                sys_lib.complete_directory_path(f"{root}/.", 0),
                f"{root}/.hidden/",
            )

            # Bare '~' expands to '~/' and relative prefixes honour base_dir.
            self.assertEqual(sys_lib.complete_directory_path("~", 0), "~/")
            self.assertIsNone(sys_lib.complete_directory_path("~", 1))
            self.assertEqual(
                sys_lib.complete_directory_path("Pi", 0, base_dir=root),
                "Pictures/",
            )

            # Repeated readline state lookups reuse cached scan results rather than rescanning.
            scan_calls = 0
            real_scandir = os.scandir

            def counting_scandir(path):
                nonlocal scan_calls
                scan_calls += 1
                return real_scandir(path)

            with mock.patch("lib.system.os.scandir", side_effect=counting_scandir):
                first = sys_lib.complete_directory_path(f"{root}/P", 0)
                second = sys_lib.complete_directory_path(f"{root}/P", 1)
                third = sys_lib.complete_directory_path(f"{root}/P", 2)
            self.assertEqual(
                (first, second, third), (f"{root}/Pictures/", f"{root}/Podcasts/", None)
            )
            self.assertEqual(scan_calls, 1)

    def test_browse_directory_sanitizes_control_characters_and_rejects_del_in_new_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tricky = root / "bad\x1b[31m\rname"
            tricky.mkdir()
            out = io.StringIO()
            selected = sys_lib.browse_directory(
                root,
                allow_new=True,
                input_stream=io.StringIO("n\nbad\x7fname\nClean\n"),
                output_stream=out,
            )
            self.assertEqual(selected, root / "Clean")
            rendered = out.getvalue()
            self.assertNotIn("\x1b", rendered)
            self.assertNotIn("\r", rendered)
            self.assertEqual(sys_lib.sanitize_terminal_text("a\x1b[31mb\x7fc"), "a?[31mb?c")

            # browse_directory scans subdirectories via os.scandir rather than Path.iterdir.
            with mock.patch.object(
                Path, "iterdir", side_effect=AssertionError("browse_directory should use scandir")
            ):
                self.assertEqual(
                    sys_lib.browse_directory(
                        root,
                        allow_new=False,
                        input_stream=io.StringIO("0\n"),
                        output_stream=io.StringIO(),
                    ),
                    root.resolve(),
                )


if __name__ == "__main__":
    unittest.main()
