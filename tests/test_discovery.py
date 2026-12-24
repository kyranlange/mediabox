"""Unit tests for lib/discovery.py local service API key auto-discovery."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import discovery


class TestKeyParsers(unittest.TestCase):
    def test_parse_servarr_api_key(self):
        xml = (
            "<Config>\n"
            "  <Port>7878</Port>\n"
            "  <ApiKey>0123456789abcdef0123456789abcdef</ApiKey>\n"
            "</Config>\n"
        )
        self.assertEqual(
            discovery.parse_servarr_api_key(xml),
            "0123456789abcdef0123456789abcdef",
        )
        self.assertIsNone(discovery.parse_servarr_api_key("<Config><ApiKey>  </ApiKey></Config>"))
        self.assertIsNone(discovery.parse_servarr_api_key("<Config></Config>"))
        self.assertIsNone(
            discovery.parse_servarr_api_key("<Config><ApiKey>bad key\nwith space</ApiKey></Config>")
        )
        self.assertIsNone(discovery.parse_servarr_api_key("<Config><Broken"))

    def test_parse_ini_section_value_sabnzbd_and_tautulli(self):
        sab_ini = (
            "__version__ = 19\n"
            "__encoding__ = utf-8\n"
            "[misc]\n"
            "nzb_key = wrongkey111111111111111111111111\n"
            "api_key = sabkey22222222222222222222222222\n"
            "[categories]\n"
            "[[*]]\n"
            "api_key = nestedwrongkey\n"
        )
        self.assertEqual(
            discovery.parse_ini_section_value(sab_ini, "misc", "api_key"),
            "sabkey22222222222222222222222222",
        )

        # Subsection header inside [misc] must not leak into [misc] lookup
        sab_sub = "[misc]\n[[sub]]\napi_key = nestedwrongkey\n"
        self.assertIsNone(discovery.parse_ini_section_value(sab_sub, "misc", "api_key"))

        tautulli_ini = (
            "[General]\n"
            "api_enabled = 1\n"
            'api_key = "tautkey3333333333333333333333333"\n'
            "[PMS]\n"
            'api_key = "wrongsection"\n'
        )
        self.assertEqual(
            discovery.parse_ini_section_value(tautulli_ini, "General", "api_key"),
            "tautkey3333333333333333333333333",
        )
        self.assertIsNone(
            discovery.parse_ini_section_value('[General]\napi_key = ""\n', "General", "api_key")
        )
        self.assertIsNone(
            discovery.parse_ini_section_value(
                '[General]\napi_key = "has space"\n', "General", "api_key"
            )
        )

    def test_parse_plex_token(self):
        prefs = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<Preferences MachineIdentifier="abc" PlexOnlineToken="PlexTok_123-XYZ" />\n'
        )
        self.assertEqual(discovery.parse_plex_token(prefs), "PlexTok_123-XYZ")
        self.assertIsNone(discovery.parse_plex_token('<Preferences MachineIdentifier="abc" />'))
        self.assertIsNone(discovery.parse_plex_token('<Preferences PlexOnlineToken="" />'))
        self.assertIsNone(discovery.parse_plex_token("<Preferences bad"))


class TestDiscoverServiceApiKeys(unittest.TestCase):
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

    def _write_file(self, rel: str, content: str, mode: int = 0o644) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_discovers_all_six_services_from_host_files(self):
        self._write_file("radarr/config.xml", "<Config><ApiKey>radarr_key_1</ApiKey></Config>")
        self._write_file("sonarr/config.xml", "<Config><ApiKey>sonarr_key_2</ApiKey></Config>")
        self._write_file("lidarr/config.xml", "<Config><ApiKey>lidarr_key_3</ApiKey></Config>")
        self._write_file(
            "sabnzbdvpn/config/sabnzbd.ini",
            "__version__ = 19\n[misc]\napi_key = sab_key_4\n",
        )
        self._write_file("tautulli/config.ini", '[General]\napi_key = "tautulli_key_5"\n')
        self._write_file(
            "plex/Library/Application Support/Plex Media Server/Preferences.xml",
            '<Preferences PlexOnlineToken="plex_tok_6" />',
        )

        runner_calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            runner_calls.append(args)
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="unexpected")

        res = discovery.discover_service_api_keys(
            self.root, puid=112, pgid=113, wait_timeout=0.0, runner=fake_runner
        )
        self.assertEqual(
            res.keys,
            {
                "radarr": "radarr_key_1",
                "sonarr": "sonarr_key_2",
                "lidarr": "lidarr_key_3",
                "sabnzbd": "sab_key_4",
                "tautulli": "tautulli_key_5",
                "plex": "plex_tok_6",
            },
        )
        self.assertEqual(res.warnings, [])
        self.assertEqual(runner_calls, [])

    def test_falls_back_to_docker_exec_on_permission_error(self):
        sab_path = self._write_file(
            "sabnzbdvpn/config/sabnzbd.ini",
            "[misc]\napi_key = secret_from_host\n",
            mode=0o000,
        )
        plex_path = self._write_file(
            "plex/Library/Application Support/Plex Media Server/Preferences.xml",
            '<Preferences PlexOnlineToken="secret_plex" />',
            mode=0o000,
        )
        # Ensure we actually hit PermissionError even if running in unusual UIDs
        exec_calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            exec_calls.append(args)
            if "sabnzbd" in args:
                return subprocess.CompletedProcess(
                    args, 0, stdout="[misc]\napi_key = exec_sab_key\n", stderr=""
                )
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="container not running")

        orig_open = os.open

        def deny_target(path: object, flags: int, *rest: object) -> int:
            if Path(os.fsdecode(path)) in (sab_path, plex_path):  # type: ignore[arg-type]
                raise PermissionError(13, "Permission denied", str(path))
            return orig_open(path, flags, *rest)  # type: ignore[arg-type]

        with mock.patch("lib.discovery.os.open", side_effect=deny_target):
            res = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"sabnzbd", "plex"},
                wait_timeout=0.0,
                runner=fake_runner,
            )

        self.assertEqual(res.keys, {"sabnzbd": "exec_sab_key"})
        self.assertEqual(
            exec_calls,
            [
                [
                    "docker",
                    "exec",
                    "--user",
                    "112:113",
                    "sabnzbd",
                    "cat",
                    "--",
                    "/config/sabnzbd.ini",
                ],
                [
                    "docker",
                    "exec",
                    "--user",
                    "112:113",
                    "plex",
                    "cat",
                    "--",
                    "/config/Library/Application Support/Plex Media Server/Preferences.xml",
                ],
            ],
        )
        self.assertEqual(len(res.warnings), 1)
        self.assertIn("plex", res.warnings[0].lower())
        self.assertNotIn("secret_plex", res.warnings[0])

    def test_rejects_symlinks_without_docker_exec_fallback(self):
        outside = self._write_file("outside.xml", "<Config><ApiKey>stolen_key</ApiKey></Config>")
        radarr_dir = self.root / "radarr"
        radarr_dir.mkdir(parents=True)
        (radarr_dir / "config.xml").symlink_to(outside)

        exec_calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            exec_calls.append(args)
            return subprocess.CompletedProcess(
                args, 0, stdout="<Config><ApiKey>exec_key</ApiKey></Config>", stderr=""
            )

        res = discovery.discover_service_api_keys(
            self.root,
            puid=112,
            pgid=113,
            needed_services={"radarr"},
            wait_timeout=0.0,
            runner=fake_runner,
        )
        self.assertEqual(res.keys, {})
        self.assertEqual(exec_calls, [])
        self.assertEqual(len(res.warnings), 1)
        self.assertIn("radarr", res.warnings[0].lower())

    def test_needed_services_skips_unneeded_and_polls_until_ready(self):
        self._write_file("sonarr/config.xml", "<Config><ApiKey>should_not_read</ApiKey></Config>")
        radarr_file = self.root / "radarr" / "config.xml"
        radarr_file.parent.mkdir(parents=True)

        attempts = {"n": 0}

        def fake_sleep(_interval: float) -> None:
            attempts["n"] += 1
            if attempts["n"] == 2:
                radarr_file.write_text(
                    "<Config><ApiKey>delayed_radarr_key</ApiKey></Config>", encoding="utf-8"
                )

        clock = iter([0.0, 0.5, 1.0, 1.5, 2.0])
        with (
            mock.patch("lib.discovery.time.sleep", side_effect=fake_sleep),
            mock.patch("lib.discovery.time.monotonic", side_effect=lambda: next(clock)),
        ):
            res = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"radarr"},
                wait_timeout=5.0,
                poll_interval=0.1,
            )

        self.assertEqual(res.keys, {"radarr": "delayed_radarr_key"})
        self.assertEqual(attempts["n"], 2)


if __name__ == "__main__":
    unittest.main()
