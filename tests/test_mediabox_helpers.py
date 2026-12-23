"""Unit tests for Phase 1 Python helpers in lib/env.py and lib/system.py."""

import os
import stat
import tempfile
import unittest
from pathlib import Path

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
            "\n".join(
                [
                    "# DLDIR=/wrong/comment",
                    "MY_DLDIR=/wrong/prefix",
                    "DLDIR_EXTRA=/wrong/suffix",
                    "DLDIR=/mnt/downloads",
                    "APP_KEY=base64:AbCdEf123456==",
                    "PIAPASS='p@ss$w0rd #1'",
                    'DQVAL="it\'s \\$100 \\"ok\\"\\\\end"',
                    "EMPTYVAL=",
                    "VPN_REGION=AU Sydney",
                ]
            )
            + "\n",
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
        self.assertEqual(env_lib.format_env_line("IP_ADDRESS", "192.168.1.10"), "IP_ADDRESS=192.168.1.10")
        self.assertEqual(env_lib.format_env_line("APP_KEY", "base64:AbCdEf=="), "APP_KEY=base64:AbCdEf==")
        self.assertEqual(env_lib.format_env_line("VPN_REGION", "AU Sydney"), "VPN_REGION=AU Sydney")
        self.assertEqual(env_lib.format_env_line("EMPTY", ""), "EMPTY=")
        self.assertEqual(env_lib.format_env_line("PIAPASS", "pa$s #1"), "PIAPASS='pa$s #1'")
        self.assertEqual(
            env_lib.format_env_line("PIAPASS", 'it\'s $100 "ok"\\x'),
            'PIAPASS="it\'s \\$100 \\"ok\\"\\\\x"',
        )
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
        ]
        for idx, sample in enumerate(samples):
            rt_file.write_text(env_lib.format_env_line(f"K_{idx}", sample) + "\n", encoding="utf-8")
            self.assertEqual(env_lib.read_env_var(rt_file, f"K_{idx}"), sample)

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
            "\n".join(
                [
                    "# Comment line",
                    "LOCALUSER=mediabox",
                    "IP_ADDRESS=192.168.1.10",
                    "VPN_REMOTE=sydney.privacy.network",
                    "APP_KEY=base64:KeepMe123==",
                    "LOG_LEVEL=debug",
                    "CUSTOM_SETTING=foo=bar",
                    "",
                    "PIAUNAME=p12345",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        extras = env_lib.collect_extra_env_lines(env_file)
        self.assertEqual(
            extras,
            [
                "APP_KEY=base64:KeepMe123==",
                "LOG_LEVEL=debug",
                "CUSTOM_SETTING=foo=bar",
            ],
        )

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


if __name__ == "__main__":
    unittest.main()
