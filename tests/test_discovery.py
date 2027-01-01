"""Unit tests for lib/discovery.py local service API key auto-discovery."""

from __future__ import annotations

import io
import os
import subprocess
import sys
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
            '<Preferences MachineIdentifier="abc" PlexOnlineToken="PlexTok_123-XYZ" />\n'  # gitleaks:allow
        )
        self.assertEqual(discovery.parse_plex_token(prefs), "PlexTok_123-XYZ")
        self.assertIsNone(discovery.parse_plex_token('<Preferences MachineIdentifier="abc" />'))
        self.assertIsNone(discovery.parse_plex_token('<Preferences PlexOnlineToken="" />'))
        self.assertIsNone(discovery.parse_plex_token("<Preferences bad"))

    def test_parse_syncthing_api_key(self):
        xml = (
            '<configuration version="37">'
            '<gui enabled="true"><address>0.0.0.0:8384</address>'
            "<apikey>syncthing_api_key_123</apikey></gui>"
            "</configuration>"
        )
        self.assertEqual(discovery.parse_syncthing_api_key(xml), "syncthing_api_key_123")
        self.assertIsNone(
            discovery.parse_syncthing_api_key("<configuration><gui /></configuration>")
        )
        self.assertIsNone(
            discovery.parse_syncthing_api_key(
                "<configuration><gui><apikey>has space</apikey></gui></configuration>"
            )
        )
        self.assertIsNone(discovery.parse_syncthing_api_key("<broken"))

    def test_parse_seerr_api_key(self):
        valid = '{"clientId":"abc","main":{"apiKey":"seerr_key_123","locale":"en"}}'
        self.assertEqual(discovery.parse_seerr_api_key(valid), "seerr_key_123")
        for invalid in (
            '{"main":{}}',
            '{"main":{"apiKey":""}}',
            '{"main":{"apiKey":"bad space"}}',
            '{"main":{"apiKey":123}}',
            '{"main":"not-dict"}',
            "[]",
            "{broken",
        ):
            with self.subTest(payload=invalid):
                self.assertIsNone(discovery.parse_seerr_api_key(invalid))

    def test_parse_bazarr_api_key(self):
        self.assertEqual(
            discovery.parse_bazarr_api_key(
                "general:\n  port: 6767\nauth:\n  apikey: bazarr_key_123\n  type: null\n"
            ),
            "bazarr_key_123",
        )
        self.assertEqual(
            discovery.parse_bazarr_api_key(
                'auth:\n  apikey: "bazarr_quoted_456"\nother:\n  apikey: wrong\n'  # gitleaks:allow
            ),
            "bazarr_quoted_456",
        )
        self.assertEqual(
            discovery.parse_bazarr_api_key("auth:\n  apikey: 'bazarr_single_789'\n"),
            "bazarr_single_789",
        )
        for invalid in (
            "other:\n  apikey: wrong_section\n",
            "auth:\n  apikey: ''\n",
            "auth:\n  apikey: null\n",
            "auth:\n  apikey: ~  # comment\n",
            "auth:\n  apikey: bad space\n",
        ):
            with self.subTest(payload=invalid):
                self.assertIsNone(discovery.parse_bazarr_api_key(invalid))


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
        self._write_file(
            "syncthing/config/config.xml",
            "<configuration><gui><apikey>syncthing_key_7</apikey></gui></configuration>",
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
                "syncthing": "syncthing_key_7",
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

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            exec_calls.append(args)
            if "sabnzbd" in args:
                return subprocess.CompletedProcess(
                    args, 0, stdout=b"[misc]\napi_key = exec_sab_key\n", stderr=b""
                )
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"container not running")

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
                    "sh",
                    "-c",
                    discovery._CONTAINER_CAT_SH,
                    "_",
                    "/config/sabnzbd.ini",
                ],
                [
                    "docker",
                    "exec",
                    "--user",
                    "112:113",
                    "plex",
                    "sh",
                    "-c",
                    discovery._CONTAINER_CAT_SH,
                    "_",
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

        def fake_ps_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(args, 0, stdout=b"radarr\n", stderr=b"")
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")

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
                runner=fake_ps_runner,
            )

        self.assertEqual(res.keys, {"radarr": "delayed_radarr_key"})
        self.assertEqual(attempts["n"], 2)

    def test_docker_exec_non_utf8_returns_warning_without_raising(self):
        sab_path = self._write_file("sabnzbdvpn/config/sabnzbd.ini", "[misc]\n")

        def bad_utf8_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess(args, 0, stdout=b"\xff\xfe\x00invalid", stderr=b"")

        orig_open = os.open

        def deny_target(path: object, flags: int, *rest: object) -> int:
            if Path(os.fsdecode(path)) == sab_path:  # type: ignore[arg-type]
                raise PermissionError(13, "Permission denied", str(path))
            return orig_open(path, flags, *rest)  # type: ignore[arg-type]

        with mock.patch("lib.discovery.os.open", side_effect=deny_target):
            res = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"sabnzbd"},
                wait_timeout=0.0,
                runner=bad_utf8_runner,
            )

        self.assertEqual(res.keys, {})
        self.assertEqual(len(res.warnings), 1)
        self.assertIn("utf-8", res.warnings[0].lower())

    def test_bounded_command_kills_oversized_stream_and_handles_non_utf8(self):
        # Oversized stream must be aborted early without buffering the full output
        rc, out, _err, truncated = discovery._run_bounded_command(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'A' * 2_000_000)"],
            max_bytes=1024,
            timeout=5.0,
        )
        self.assertTrue(truncated)
        self.assertLessEqual(len(out), 1025)
        self.assertNotEqual(rc, 0)

        # Non-UTF-8 bytes returned cleanly as raw bytes (never raising UnicodeDecodeError)
        rc2, out2, _err2, truncated2 = discovery._run_bounded_command(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"],
            max_bytes=1024,
            timeout=5.0,
        )
        self.assertEqual(rc2, 0)
        self.assertFalse(truncated2)
        self.assertEqual(out2, b"\xff\xfe")

    def test_host_is_symlink_permission_error_falls_back_to_container(self):
        exec_calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            exec_calls.append(args)
            return subprocess.CompletedProcess(
                args, 0, stdout=b"<Config><ApiKey>from_0700_dir</ApiKey></Config>", stderr=b""
            )

        with mock.patch("lib.discovery.Path.is_symlink", side_effect=PermissionError("0700 dir")):
            res = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"radarr"},
                wait_timeout=0.0,
                runner=fake_runner,
            )

        self.assertEqual(res.keys, {"radarr": "from_0700_dir"})
        self.assertEqual(len(exec_calls), 1)
        self.assertIn('test -L "$1"', exec_calls[0][7])

    def test_skips_polling_for_stopped_containers_and_prints_wait_notice(self):
        sleep_calls: list[float] = []
        status_buf = io.StringIO()

        def ps_empty_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(args, 0, stdout=b"deluge\n", stderr=b"")
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")

        with mock.patch("lib.discovery.time.sleep", side_effect=sleep_calls.append):
            res = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"radarr"},
                wait_timeout=10.0,
                poll_interval=1.0,
                runner=ps_empty_runner,
                status_stream=status_buf,
            )

        self.assertEqual(res.keys, {})
        self.assertEqual(sleep_calls, [])
        self.assertEqual(status_buf.getvalue(), "")

        # When the container IS running, a one-line wait notice is written before polling
        status_buf2 = io.StringIO()
        radarr_file = self.root / "radarr" / "config.xml"
        radarr_file.parent.mkdir(parents=True)

        def ps_running_runner(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(args, 0, stdout=b"radarr\n", stderr=b"")
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"")

        def create_on_sleep(_interval: float) -> None:
            radarr_file.write_text(
                "<Config><ApiKey>running_radarr_key</ApiKey></Config>", encoding="utf-8"
            )

        clock = iter([0.0, 0.5, 1.0, 1.5])
        with (
            mock.patch("lib.discovery.time.sleep", side_effect=create_on_sleep),
            mock.patch("lib.discovery.time.monotonic", side_effect=lambda: next(clock)),
        ):
            res2 = discovery.discover_service_api_keys(
                self.root,
                puid=112,
                pgid=113,
                needed_services={"radarr"},
                wait_timeout=5.0,
                poll_interval=0.1,
                runner=ps_running_runner,
                status_stream=status_buf2,
            )

        self.assertEqual(res2.keys, {"radarr": "running_radarr_key"})
        self.assertIn("radarr", status_buf2.getvalue().lower())

    def test_container_cat_sh_distinguishes_missing_files_from_dangling_symlinks(self):
        missing = self.root / "missing.xml"
        dangling = self.root / "dangling.xml"
        dangling.symlink_to(self.root / "nowhere.xml")
        regular = self.root / "config.xml"
        regular.write_text("<configuration/>", encoding="utf-8")

        missing_proc = subprocess.run(
            ["sh", "-c", discovery._CONTAINER_CAT_SH, "_", str(missing)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(missing_proc.returncode, 0)
        self.assertIn("no such file", missing_proc.stderr.lower())

        dangling_proc = subprocess.run(
            ["sh", "-c", discovery._CONTAINER_CAT_SH, "_", str(dangling)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(dangling_proc.returncode, 0)
        self.assertNotIn("no such file", dangling_proc.stderr.lower())

        regular_proc = subprocess.run(
            ["sh", "-c", discovery._CONTAINER_CAT_SH, "_", str(regular)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(regular_proc.returncode, 0)
        self.assertEqual(regular_proc.stdout, "<configuration/>")

    def test_discovers_prowlarr_api_key_from_config_xml(self):
        self._write_file("prowlarr/config.xml", "<Config><ApiKey>prowlarr_key_8</ApiKey></Config>")

        sources_by_name = {src.service: src for src in discovery.SERVICE_KEY_SOURCES}
        self.assertIn("prowlarr", sources_by_name)
        prowlarr_src = sources_by_name["prowlarr"]
        self.assertEqual(prowlarr_src.homepage_var, "HOMEPAGE_VAR_PROWLARR_API_KEY")
        self.assertEqual(prowlarr_src.host_relpath, Path("prowlarr/config.xml"))
        self.assertEqual(prowlarr_src.container, "prowlarr")
        self.assertEqual(prowlarr_src.container_path, "/config/config.xml")
        self.assertEqual(prowlarr_src.format, "servarr_xml")

        res = discovery.discover_service_api_keys(
            self.root, puid=112, pgid=113, needed_services={"prowlarr"}, wait_timeout=0.0
        )
        self.assertEqual(res.keys, {"prowlarr": "prowlarr_key_8"})
        self.assertEqual(res.warnings, [])

    def test_discovers_seerr_api_key_from_settings_json(self):
        self._write_file("seerr/config/settings.json", '{"main": {"apiKey": "seerr_key_9"}}')

        sources_by_name = {src.service: src for src in discovery.SERVICE_KEY_SOURCES}
        self.assertIn("seerr", sources_by_name)
        seerr_src = sources_by_name["seerr"]
        self.assertEqual(seerr_src.homepage_var, "HOMEPAGE_VAR_SEERR_API_KEY")
        self.assertEqual(seerr_src.host_relpath, Path("seerr/config/settings.json"))
        self.assertEqual(seerr_src.container, "seerr")
        self.assertEqual(seerr_src.container_path, "/app/config/settings.json")
        self.assertEqual(seerr_src.format, "seerr_json")

        res = discovery.discover_service_api_keys(
            self.root, puid=112, pgid=113, needed_services={"seerr"}, wait_timeout=0.0
        )
        self.assertEqual(res.keys, {"seerr": "seerr_key_9"})
        self.assertEqual(res.warnings, [])

    def test_discovers_bazarr_api_key_from_config_yaml(self):
        self._write_file("bazarr/config/config.yaml", "auth:\n  apikey: bazarr_key_10\n")

        sources_by_name = {src.service: src for src in discovery.SERVICE_KEY_SOURCES}
        self.assertIn("bazarr", sources_by_name)
        bazarr_src = sources_by_name["bazarr"]
        self.assertEqual(bazarr_src.homepage_var, "HOMEPAGE_VAR_BAZARR_API_KEY")
        self.assertEqual(bazarr_src.host_relpath, Path("bazarr/config/config.yaml"))
        self.assertEqual(bazarr_src.container, "bazarr")
        self.assertEqual(bazarr_src.container_path, "/config/config/config.yaml")
        self.assertEqual(bazarr_src.format, "bazarr_yaml")

        res = discovery.discover_service_api_keys(
            self.root, puid=112, pgid=113, needed_services={"bazarr"}, wait_timeout=0.0
        )
        self.assertEqual(res.keys, {"bazarr": "bazarr_key_10"})
        self.assertEqual(res.warnings, [])


if __name__ == "__main__":
    unittest.main()
