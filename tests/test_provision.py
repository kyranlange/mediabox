"""Unit tests for lib.provision API key sync, Homepage, and migration guidance."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import discovery
from lib import homepage as homepage_lib
from lib import provision as provision_lib


class TestProvisionHelpers(unittest.TestCase):
    """Tests for shared post-launch provisioning and guidance helpers."""

    def test_docker_service_cmd_returns_bool_status(self) -> None:
        with mock.patch(
            "lib.provision.docker_quiet",
            return_value=subprocess.CompletedProcess(["docker"], 0, stdout="", stderr=""),
        ):
            self.assertIs(provision_lib.docker_service_cmd("restart", "homepage"), True)

        with (
            mock.patch(
                "lib.provision.docker_quiet",
                return_value=subprocess.CompletedProcess(["docker"], 1, stdout="", stderr=""),
            ),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertIs(provision_lib.docker_service_cmd("restart", "homepage"), False)

    def test_sync_homepage_configs_returns_bool_status(self) -> None:
        with mock.patch(
            "lib.provision.homepage_lib.sync_homepage_file",
            return_value="unchanged",
        ):
            self.assertIs(
                provision_lib.sync_homepage_configs("192.0.2.10", "mediabox", 1000, 1000),
                True,
            )

        for exc in (PermissionError("denied"), OSError("io"), RuntimeError("merge")):
            with (
                self.subTest(exc=type(exc).__name__),
                mock.patch(
                    "lib.provision.homepage_lib.sync_homepage_file",
                    side_effect=exc,
                ),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                self.assertIs(
                    provision_lib.sync_homepage_configs("192.0.2.10", "mediabox", 1000, 1000),
                    False,
                )

    def test_discover_and_sync_api_keys_updates_configs_without_leaking_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                Path("homepage").mkdir()
                Path("plex-meta-manager").mkdir()
                docker_calls: list[tuple[str, str]] = []
                radarr_secret = "synthetic-radarr-val"  # gitleaks:allow
                speedtest_secret = "synthetic-speedtest-val"  # gitleaks:allow
                out = io.StringIO()
                disc_result = discovery.DiscoveryResult(keys={"radarr": radarr_secret}, warnings=[])
                with (
                    mock.patch(
                        "lib.provision.homepage_lib.find_empty_homepage_vars",
                        return_value=[
                            "HOMEPAGE_VAR_RADARR_API_KEY",
                            "HOMEPAGE_VAR_SPEEDTEST_API_KEY",
                        ],
                    ),
                    mock.patch(
                        "lib.provision.speedtest_lib.create_read_results_token",
                        return_value=speedtest_secret,
                    ),
                    mock.patch(
                        "lib.provision.migrate.find_empty_kometa_sections",
                        return_value={"radarr"},
                    ),
                    mock.patch(
                        "lib.provision.discovery.discover_service_api_keys",
                        return_value=disc_result,
                    ) as mock_discover,
                    mock.patch(
                        "lib.provision.migrate.fill_kometa_missing_tokens",
                        return_value=["radarr"],
                    ),
                    mock.patch(
                        "lib.provision.homepage_lib.fill_homepage_env_keys",
                        return_value=[
                            "HOMEPAGE_VAR_RADARR_API_KEY",
                            "HOMEPAGE_VAR_SPEEDTEST_API_KEY",
                        ],
                    ),
                    mock.patch("sys.stdout", out),
                ):
                    result = provision_lib.discover_and_sync_api_keys(
                        Path(tmp),
                        puid=1000,
                        pgid=1000,
                        wait_timeout=5.0,
                        docker_service_cmd_fn=lambda action, name: docker_calls.append(
                            (action, name)
                        ),
                    )

                self.assertEqual(result.discovered_keys, {"radarr": radarr_secret})
                self.assertTrue(result.any_updated)
                self.assertTrue(result.homepage_env_changed)
                self.assertEqual(docker_calls, [("restart", "kometa")])
                mock_discover.assert_called_once()
                self.assertEqual(mock_discover.call_args.kwargs["needed_services"], {"radarr"})
                printed = out.getvalue()
                self.assertNotIn(radarr_secret, printed)
                self.assertNotIn(speedtest_secret, printed)
            finally:
                os.chdir(prev_cwd)

    def test_discover_and_sync_api_keys_skips_when_already_populated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                with (
                    mock.patch(
                        "lib.provision.homepage_lib.find_empty_homepage_vars",
                        return_value=[],
                    ),
                    mock.patch(
                        "lib.provision.migrate.find_empty_kometa_sections",
                        return_value=set(),
                    ),
                    mock.patch("lib.provision.discovery.discover_service_api_keys") as mock_disc,
                    mock.patch(
                        "lib.provision.speedtest_lib.create_read_results_token"
                    ) as mock_speedtest,
                ):
                    result = provision_lib.discover_and_sync_api_keys(
                        Path(tmp),
                        puid=1000,
                        pgid=1000,
                        wait_timeout=5.0,
                        docker_service_cmd_fn=lambda _a, _n: None,
                    )

                self.assertEqual(result.discovered_keys, {})
                self.assertFalse(result.any_updated)
                self.assertFalse(result.homepage_env_changed)
                mock_disc.assert_not_called()
                mock_speedtest.assert_not_called()
            finally:
                os.chdir(prev_cwd)

    def test_sync_recyclarr_from_keys_uses_env_fallback_and_respects_run_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                cfg_dir = Path("recyclarr/config")
                cfg_dir.mkdir(parents=True)
                (cfg_dir / "recyclarr.yml").write_text("radarr: {}\n", encoding="utf-8")
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_SONARR_API_KEY=sonarr-from-env\n", encoding="utf-8"
                )
                with (
                    mock.patch(
                        "lib.provision.recyclarr_lib.sync_recyclarr_secrets",
                        return_value=["radarr_api_key", "sonarr_api_key"],
                    ) as mock_secrets,
                    mock.patch(
                        "lib.provision.recyclarr_lib.run_recyclarr_sync",
                        return_value=(True, "ok"),
                    ) as mock_sync,
                    mock.patch("sys.stdout", io.StringIO()),
                ):
                    updated = provision_lib.sync_recyclarr_from_keys(
                        {"radarr": "radarr-direct"}, pgid=1000, run_initial_sync=False
                    )
                    self.assertTrue(updated)
                    mock_secrets.assert_called_with(
                        cfg_dir,
                        radarr_api_key="radarr-direct",
                        sonarr_api_key="sonarr-from-env",
                        gid=1000,
                    )
                    mock_sync.assert_not_called()

                    updated_sync = provision_lib.sync_recyclarr_from_keys(
                        {"radarr": "radarr-direct"}, pgid=1000, run_initial_sync=True
                    )
                    self.assertTrue(updated_sync)
                    mock_sync.assert_called_once()
            finally:
                os.chdir(prev_cwd)

    def test_sync_homepage_configs_prints_diff_notice_for_conflict_and_deferred(self) -> None:
        statuses = ["created", "conflict", "deferred"] + ["unchanged"] * len(
            homepage_lib.HOMEPAGE_TEMPLATE_FILES
        )
        out = io.StringIO()
        with (
            mock.patch("lib.provision.homepage_lib.sync_homepage_file", side_effect=statuses),
            mock.patch("sys.stdout", out),
        ):
            provision_lib.sync_homepage_configs("192.0.2.10", "mediabox", 1000, 1000)

        printed = out.getvalue()
        self.assertIn("diff -u", printed)
        self.assertIn(homepage_lib.HOMEPAGE_TEMPLATE_FILES[1], printed)
        self.assertIn(homepage_lib.HOMEPAGE_TEMPLATE_FILES[2], printed)

    def test_print_prowlarr_migration_guidance(self) -> None:
        out_empty = io.StringIO()
        with (
            mock.patch("lib.provision.migrate.find_jackett_indexers", return_value=[]),
            mock.patch("sys.stdout", out_empty),
        ):
            provision_lib.print_prowlarr_migration_guidance("192.0.2.10", Path("jackett"))
        self.assertEqual(out_empty.getvalue(), "")

        out_found = io.StringIO()
        with (
            mock.patch(
                "lib.provision.migrate.find_jackett_indexers",
                return_value=["ExampleIndexer"],
            ),
            mock.patch("sys.stdout", out_found),
        ):
            provision_lib.print_prowlarr_migration_guidance("192.0.2.10", Path("jackett"))
        printed = out_found.getvalue()
        for expected in (
            "ExampleIndexer",
            "http://flaresolverr:8191",
            "http://sonarr:8989",
            "http://radarr:7878",
            "http://lidarr:8686",
        ):
            self.assertIn(expected, printed)


if __name__ == "__main__":
    unittest.main()
