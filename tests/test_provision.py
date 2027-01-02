"""Unit tests for lib.provision API key sync, Homepage, and migration guidance."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import discovery
from lib import env as env_lib
from lib import homepage as homepage_lib
from lib import provision as provision_lib
from lib import prowlarr as prowlarr_lib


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

    def test_derive_beszel_public_key_from_container(self) -> None:
        private_key = b"synthetic-private-key"
        archive_bytes = io.BytesIO()
        with tarfile.open(fileobj=archive_bytes, mode="w") as archive:
            member = tarfile.TarInfo("id_ed25519")
            member.size = len(private_key)
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(private_key))

        public_key = b"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHubKey"
        docker_cp = subprocess.CompletedProcess(
            ["docker", "cp"], 0, stdout=archive_bytes.getvalue(), stderr=b""
        )
        ssh_keygen = subprocess.CompletedProcess(
            ["ssh-keygen"], 0, stdout=public_key + b"\n", stderr=b""
        )
        with mock.patch("lib.provision.subprocess.run", side_effect=[docker_cp, ssh_keygen]) as run:
            result = provision_lib.derive_beszel_public_key_from_container()

        self.assertEqual(result, public_key.decode("ascii"))
        self.assertEqual(
            run.call_args_list[0].args[0],
            ["docker", "cp", "beszel:/beszel_data/id_ed25519", "-"],
        )
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["ssh-keygen", "-y", "-f", "/dev/stdin"],
        )
        self.assertEqual(run.call_args_list[1].kwargs["input"], private_key)

    def test_derive_beszel_public_key_rejects_invalid_archive(self) -> None:
        result = subprocess.CompletedProcess(
            ["docker", "cp"], 0, stdout=b"not a tar archive", stderr=b""
        )
        with (
            mock.patch("lib.provision.subprocess.run", return_value=result),
            self.assertRaisesRegex(RuntimeError, "private key archive"),
        ):
            provision_lib.derive_beszel_public_key_from_container()

    def test_provision_beszel_agent_key_persists_public_key_and_recreates_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                beszel_dir = Path("beszel")
                env_lib.ensure_beszel_env(beszel_dir)
                public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestHubKey"
                completed = subprocess.CompletedProcess(
                    ["docker", "compose"], 0, stdout="", stderr=""
                )
                stdout = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.vpn_lib.wait_for_file", return_value=True
                    ) as wait_for_key,
                    mock.patch(
                        "lib.provision.derive_beszel_public_key_from_container",
                        return_value=public_key,
                    ),
                    mock.patch("lib.provision.subprocess.run", return_value=completed) as run,
                    mock.patch("sys.stdout", stdout),
                ):
                    provision_lib.provision_beszel_agent_key(
                        beszel_dir=beszel_dir,
                        wait_timeout=3.0,
                    )

                self.assertEqual(
                    env_lib.read_env_var(beszel_dir / ".env", "KEY"),
                    public_key,
                )
                self.assertEqual(
                    wait_for_key.call_args.args[0],
                    beszel_dir / "data" / "id_ed25519",
                )
                self.assertEqual(
                    run.call_args.args[0],
                    ["docker", "compose", "up", "-d", "--force-recreate", "beszel-agent"],
                )
                self.assertIn("Auto-populated Beszel agent public key", stdout.getvalue())
            finally:
                os.chdir(prev_cwd)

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
            "http://lazylibrarian:5299",
        ):
            self.assertIn(expected, printed)

    def test_provision_bazarr_defaults_uses_discovered_or_env_keys_and_warns_nonfatally(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_SONARR_API_KEY=sn-env\nHOMEPAGE_VAR_RADARR_API_KEY=rd-env\n",
                    encoding="utf-8",
                )
                out = io.StringIO()
                err = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.bazarr_lib.ensure_bazarr_defaults",
                        return_value=["Sonarr", "Radarr", "English subtitle profile"],
                    ) as mock_ensure,
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    provision_lib.provision_bazarr_defaults("192.0.2.10", {"bazarr": "bz-key"})
                mock_ensure.assert_called_once_with(
                    "http://192.0.2.10:6767",
                    "bz-key",
                    sonarr_api_key="sn-env",
                    radarr_api_key="rd-env",
                )
                self.assertIn("Bazarr", out.getvalue())
                self.assertEqual(err.getvalue(), "")

                err_fail = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.bazarr_lib.ensure_bazarr_defaults",
                        side_effect=RuntimeError("unreachable"),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_fail),
                ):
                    provision_lib.provision_bazarr_defaults("192.0.2.10", {"bazarr": "bz-key"})
                self.assertIn("Warning", err_fail.getvalue())
            finally:
                os.chdir(prev_cwd)

    def test_provision_prowlarr_integrations_wires_proxies_apps_and_optin_indexers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_PROWLARR_API_KEY=pr-env\n"
                    "HOMEPAGE_VAR_RADARR_API_KEY=rd-env\n"
                    "HOMEPAGE_VAR_LIDARR_API_KEY=ld-env\n",
                    encoding="utf-8",
                )
                gluetun_dir = Path("gluetun")
                gluetun_dir.mkdir()
                (gluetun_dir / ".env").write_text(
                    "HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=top-secret-vpn-pw\n",
                    encoding="utf-8",
                )
                os.chmod(gluetun_dir / ".env", 0o600)
                env_path = Path(".env")
                env_path.write_text(
                    "PROWLARR_INDEXERS=sample_one, sample_two\nPROWLARR_INDEXER_TAG=vpn\n",
                    encoding="utf-8",
                )
                out = io.StringIO()
                err = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=True,
                    ) as mock_fs,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_vpn_http_proxy",
                        return_value=True,
                    ) as mock_vpn,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application",
                        return_value=True,
                    ) as mock_app,
                    mock.patch(
                        "lib.provision.prowlarr_lib.get_prowlarr_tag_id",
                        return_value=5,
                    ) as mock_tag,
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_proxy_for_tag",
                        return_value=True,
                    ) as mock_proxy_check,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=(["sample_one"], ["sample_two not found"]),
                    ) as mock_idx,
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {"sonarr": "sn-direct"},
                        env_path=env_path,
                    )

                mock_fs.assert_called_once_with("http://192.0.2.10:9696", "pr-env")
                mock_vpn.assert_called_once_with(
                    "http://192.0.2.10:9696",
                    "pr-env",
                    username="mediabox",
                    password="top-secret-vpn-pw",  # gitleaks:allow
                )
                self.assertEqual(mock_app.call_count, 3)
                mock_tag.assert_called_once_with("http://192.0.2.10:9696", "pr-env", "vpn")
                mock_proxy_check.assert_called_once_with("http://192.0.2.10:9696", "pr-env", 5)
                mock_idx.assert_called_once_with(
                    "http://192.0.2.10:9696",
                    "pr-env",
                    ("sample_one", "sample_two"),
                    tag_ids=(5,),
                )
                combined = out.getvalue() + err.getvalue()
                self.assertNotIn("top-secret-vpn-pw", combined)
                self.assertIn("sample_two not found", err.getvalue())
            finally:
                os.chdir(prev_cwd)

    def test_provision_prowlarr_integrations_fails_closed_sanitizes_tag_uses_last_env_and_short_circuits(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_PROWLARR_API_KEY=pr-env\nHOMEPAGE_VAR_SONARR_API_KEY=sn-env\n",
                    encoding="utf-8",
                )
                env_path = Path(".env")

                # 1. Invalid tag with ANSI escape fails closed and sanitizes stderr.
                env_path.write_text(
                    "PROWLARR_INDEXERS=sample_one\nPROWLARR_INDEXER_TAG=vpn\x1b[31m!\n",
                    encoding="utf-8",
                )
                err_esc = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.get_prowlarr_tag_id",
                        side_effect=ValueError("invalid tag"),
                    ),
                    mock.patch("lib.provision.prowlarr_lib.ensure_prowlarr_indexers") as idx_esc,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_esc),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path
                    )
                idx_esc.assert_not_called()
                self.assertNotIn("\x1b", err_esc.getvalue())

                # 2. Missing backing proxy for PROWLARR_INDEXER_TAG fails closed (no seeding).
                env_path.write_text(
                    "PROWLARR_INDEXERS=sample_one\n"
                    "PROWLARR_INDEXER_TAG=\n"
                    "PROWLARR_INDEXER_TAG=vpn\n",
                    encoding="utf-8",
                )
                err_noproxy = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.get_prowlarr_tag_id",
                        return_value=5,
                    ) as tag_last,
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_proxy_for_tag",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers"
                    ) as idx_noproxy,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_noproxy),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path
                    )
                tag_last.assert_called_once_with("http://192.0.2.10:9696", "pr-env", "vpn")
                idx_noproxy.assert_not_called()
                self.assertIn("Warning", err_noproxy.getvalue())

                # 3. Transport failure on first call short-circuits remaining Prowlarr calls.
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        side_effect=prowlarr_lib.ProwlarrTransportError("timed out"),
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials"
                    ) as vpn_creds_mock,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                    ) as app_mock,
                    mock.patch("lib.provision.prowlarr_lib.ensure_prowlarr_indexers") as idx_short,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path
                    )
                vpn_creds_mock.assert_not_called()
                app_mock.assert_not_called()
                idx_short.assert_not_called()
            finally:
                os.chdir(prev_cwd)

    def test_provision_prowlarr_integrations_enables_and_connects_lazylibrarian(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_PROWLARR_API_KEY=pr-env\n",
                    encoding="utf-8",
                )
                env_path = Path(".env")
                env_path.write_text("PROWLARR_INDEXERS=sample_one\n", encoding="utf-8")
                ll_dir = Path("lazylibrarian")
                ll_dir.mkdir()
                ll_cfg = ll_dir / "config.ini"

                # Case 1: Fresh config.ini is enabled while stopped, waited on, and registered.
                ll_cfg.write_text("[API]\napi_enabled = False\napi_key =\n", encoding="utf-8")
                docker_calls: list[tuple[str, str]] = []
                registered_keys: list[str] = []

                def docker_ok(action: str, container: str) -> bool:
                    docker_calls.append((action, container))
                    return True

                def record_app(
                    base_url: str,
                    api_key: str,
                    impl: str,
                    *,
                    app_url: str,
                    app_api_key: str,
                ) -> bool:
                    self.assertEqual(base_url, "http://192.0.2.10:9696")
                    self.assertEqual(api_key, "pr-env")
                    self.assertEqual(impl, "LazyLibrarian")
                    self.assertEqual(app_url, "http://lazylibrarian:5299")
                    registered_keys.append(app_api_key)
                    return True

                out = io.StringIO()
                err = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.lazylibrarian_lib.wait_for_lazylibrarian_ready",
                        return_value=True,
                    ) as ll_wait,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application",
                        side_effect=record_app,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=([], []),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=docker_ok,
                    )

                self.assertEqual(
                    docker_calls,
                    [("stop", "lazylibrarian"), ("start", "lazylibrarian")],
                )
                self.assertEqual(len(registered_keys), 1)
                generated_key = registered_keys[0]
                self.assertRegex(generated_key, r"^[0-9a-f]{32}$")
                patched_text = ll_cfg.read_text(encoding="utf-8")
                self.assertIn("api_enabled = True", patched_text)
                self.assertIn(f"api_key = {generated_key}", patched_text)
                ll_wait.assert_called_once_with(
                    "http://192.0.2.10:5299", generated_key, timeout=5.0
                )
                self.assertNotIn(generated_key, out.getvalue() + err.getvalue())

                # Case 2: Already registered in Prowlarr skips stop, patch, and readiness wait.
                fresh_text = "[API]\napi_enabled = False\napi_key =\n"
                ll_cfg.write_text(fresh_text, encoding="utf-8")
                docker_calls.clear()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.lazylibrarian_lib.wait_for_lazylibrarian_ready"
                    ) as ll_wait_skip,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                    ) as app_skip,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=([], []),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=docker_ok,
                    )
                self.assertEqual(docker_calls, [])
                self.assertEqual(ll_cfg.read_text(encoding="utf-8"), fresh_text)
                ll_wait_skip.assert_not_called()
                app_skip.assert_not_called()

                # Case 3: User-disabled API (False + existing key) is left untouched.
                disabled_text = "[API]\napi_enabled = False\napi_key = userkeptkey\n"
                ll_cfg.write_text(disabled_text, encoding="utf-8")
                docker_calls.clear()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                    ) as app_disabled,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=([], []),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=docker_ok,
                    )
                self.assertEqual(docker_calls, [])
                self.assertEqual(ll_cfg.read_text(encoding="utf-8"), disabled_text)
                app_disabled.assert_not_called()

                # Case 4: Failing to stop lazylibrarian warns and leaves config.ini untouched.
                ll_cfg.write_text(fresh_text, encoding="utf-8")
                stop_err = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                    ) as app_stop_fail,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=([], []),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", stop_err),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=lambda _action, _container: False,
                    )
                self.assertIn("Warning", stop_err.getvalue())
                self.assertEqual(ll_cfg.read_text(encoding="utf-8"), fresh_text)
                app_stop_fail.assert_not_called()

                # Case 5: Transport error on has_prowlarr_application short-circuits remaining steps.
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        side_effect=prowlarr_lib.ProwlarrTransportError("timed out"),
                    ),
                    mock.patch("lib.provision.prowlarr_lib.ensure_prowlarr_indexers") as idx_short,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=docker_ok,
                    )
                idx_short.assert_not_called()
            finally:
                os.chdir(prev_cwd)

    def test_provision_prowlarr_integrations_review_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                hp_dir = Path("homepage")
                hp_dir.mkdir()
                (hp_dir / ".env").write_text(
                    "HOMEPAGE_VAR_PROWLARR_API_KEY=pr-env\n",
                    encoding="utf-8",
                )
                env_path = Path(".env")
                env_path.write_text("", encoding="utf-8")

                # Mode 0000 lazylibrarian/ reaches has_prowlarr_application and container fallback.
                ll_dir = Path("lazylibrarian")
                ll_dir.mkdir()
                (ll_dir / "config.ini").write_text(
                    "[API]\napi_enabled = True\napi_key = fromcontainer\n",
                    encoding="utf-8",
                )
                os.chmod(ll_dir, 0o000)
                try:
                    with (
                        mock.patch(
                            "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                            return_value=True,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                            return_value=False,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                            return_value=None,
                        ),
                        mock.patch("lib.provision.vpn_lib.wait_for_file") as wait_file_mock,
                        mock.patch(
                            "lib.provision.prowlarr_lib.has_prowlarr_application",
                            return_value=False,
                        ) as has_app_mock,
                        mock.patch(
                            "lib.provision.discovery._read_container_config",
                            return_value=(
                                "[API]\napi_enabled = True\napi_key = fromcontainer\n",
                                None,
                            ),
                        ) as read_container_mock,
                        mock.patch(
                            "lib.provision.lazylibrarian_lib.wait_for_lazylibrarian_ready",
                            return_value=True,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.ensure_prowlarr_application",
                            return_value=True,
                        ) as ensure_app_mock,
                        mock.patch("sys.stdout", io.StringIO()),
                        mock.patch("sys.stderr", io.StringIO()),
                    ):
                        provision_lib.provision_prowlarr_integrations(
                            "192.0.2.10",
                            {},
                            env_path=env_path,
                            ready_timeout=5.0,
                            puid=1000,
                            pgid=1000,
                        )
                    wait_file_mock.assert_not_called()
                    has_app_mock.assert_called_once()
                    read_container_mock.assert_called_once()
                    ensure_app_mock.assert_called_once_with(
                        "http://192.0.2.10:9696",
                        "pr-env",
                        "LazyLibrarian",
                        app_url="http://lazylibrarian:5299",
                        app_api_key="fromcontainer",
                    )

                    # Container-read error stderr is sanitized (no raw ANSI ESC).
                    err_esc = io.StringIO()
                    with (
                        mock.patch(
                            "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                            return_value=True,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                            return_value=False,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                            return_value=None,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.has_prowlarr_application",
                            return_value=False,
                        ),
                        mock.patch(
                            "lib.provision.discovery._read_container_config",
                            return_value=(None, "boom\x1b[31mred"),
                        ),
                        mock.patch("sys.stdout", io.StringIO()),
                        mock.patch("sys.stderr", err_esc),
                    ):
                        provision_lib.provision_prowlarr_integrations(
                            "192.0.2.10",
                            {},
                            env_path=env_path,
                            ready_timeout=5.0,
                            puid=1000,
                            pgid=1000,
                        )
                    self.assertNotIn("\x1b", err_esc.getvalue())

                    # User-disabled API read via container fallback stays silent.
                    err_dis = io.StringIO()
                    with (
                        mock.patch(
                            "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                            return_value=True,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                            return_value=False,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                            return_value=None,
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.has_prowlarr_application",
                            return_value=False,
                        ),
                        mock.patch(
                            "lib.provision.discovery._read_container_config",
                            return_value=(
                                "[API]\napi_enabled = False\napi_key = userkey\n",
                                None,
                            ),
                        ),
                        mock.patch(
                            "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                        ) as app_dis_mock,
                        mock.patch("sys.stdout", io.StringIO()),
                        mock.patch("sys.stderr", err_dis),
                    ):
                        provision_lib.provision_prowlarr_integrations(
                            "192.0.2.10",
                            {},
                            env_path=env_path,
                            ready_timeout=5.0,
                            puid=1000,
                            pgid=1000,
                        )
                    self.assertNotIn("Warning", err_dis.getvalue())
                    app_dis_mock.assert_not_called()
                finally:
                    os.chmod(ll_dir, 0o700)

                # Regular file at lazylibrarian path skips cleanly.
                non_dir_ll = Path("ll_file")
                non_dir_ll.write_text("not a dir", encoding="utf-8")
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application"
                    ) as has_nondir_mock,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        lazylibrarian_dir=non_dir_ll,
                        ready_timeout=5.0,
                    )
                has_nondir_mock.assert_not_called()

                # Failed docker start skips wait_for_lazylibrarian_ready and registration.
                (ll_dir / "config.ini").write_text(
                    "[API]\napi_enabled = False\napi_key =\n",
                    encoding="utf-8",
                )
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.wait_for_prowlarr_ready",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.lazylibrarian_lib.wait_for_lazylibrarian_ready"
                    ) as ll_wait_fail,
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_application"
                    ) as app_start_fail,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10",
                        {},
                        env_path=env_path,
                        ready_timeout=5.0,
                        docker_service_cmd_fn=lambda action, _c: action != "start",
                    )
                ll_wait_fail.assert_not_called()
                app_start_fail.assert_not_called()

                # Missing PROWLARR_INDEXER_TAG skips seeding without creating an orphan tag.
                env_path.write_text(
                    "PROWLARR_INDEXERS=sample_one\nPROWLARR_INDEXER_TAG=vpn\n",
                    encoding="utf-8",
                )
                err_notag = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.get_prowlarr_tag_id",
                        return_value=None,
                    ) as get_tag_mock,
                    mock.patch("lib.provision.prowlarr_lib.ensure_prowlarr_tag") as ensure_tag_mock,
                    mock.patch("lib.provision.prowlarr_lib.ensure_prowlarr_indexers") as idx_notag,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_notag),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path
                    )
                get_tag_mock.assert_called_once_with("http://192.0.2.10:9696", "pr-env", "vpn")
                ensure_tag_mock.assert_not_called()
                idx_notag.assert_not_called()
                self.assertIn("Warning", err_notag.getvalue())

                # Symlink loop at lazylibrarian path warns and continues to indexers.
                loop_dir = Path("ll_loop")
                loop_dir.symlink_to(loop_dir)
                env_path.write_text("PROWLARR_INDEXERS=sample_one\n", encoding="utf-8")
                err_loop = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        return_value=([], []),
                    ) as idx_loop,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_loop),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path, lazylibrarian_dir=loop_dir
                    )
                idx_loop.assert_called_once()
                self.assertIn("Warning", err_loop.getvalue())

                # ProwlarrTransportError from ensure_prowlarr_indexers reports partial results.
                env_path.write_text("PROWLARR_INDEXERS=sample_one\n", encoding="utf-8")
                out_tx = io.StringIO()
                err_tx = io.StringIO()
                with (
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_flaresolverr_proxy",
                        return_value=False,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.read_gluetun_http_proxy_credentials",
                        return_value=None,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.has_prowlarr_application",
                        return_value=True,
                    ),
                    mock.patch(
                        "lib.provision.prowlarr_lib.ensure_prowlarr_indexers",
                        side_effect=prowlarr_lib.ProwlarrTransportError(
                            "timed out", added=["sample_one"], warnings=["warn_one"]
                        ),
                    ),
                    mock.patch("sys.stdout", out_tx),
                    mock.patch("sys.stderr", err_tx),
                ):
                    provision_lib.provision_prowlarr_integrations(
                        "192.0.2.10", {}, env_path=env_path
                    )
                self.assertIn("sample_one", out_tx.getvalue())
                self.assertIn("warn_one", err_tx.getvalue())
                self.assertIn("Warning", err_tx.getvalue())
                self.assertIn("timed out", err_tx.getvalue())
            finally:
                os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
