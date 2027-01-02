"""Unit tests for mediabox.py and change_vpn.py entrypoint orchestration."""

import base64
import errno
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import change_vpn
import mediabox
from lib import discovery
from lib import notify as notify_lib


class TestMediaboxHelpers(unittest.TestCase):
    def test_prompt_deluge_credentials_rejects_blank_and_colon(self):
        inputs = iter(["", "bad:user", "mediabox"])
        passwords = iter(["", "pa:ss", "goodpass"])
        err = io.StringIO()

        with (
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _prompt="": next(passwords)),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            user, passwd = mediabox._prompt_deluge_credentials()

        self.assertEqual((user, passwd), ("mediabox", "goodpass"))
        self.assertIn("cannot be empty", err.getvalue())
        self.assertIn("':'", err.getvalue())

    def test_prompt_media_directories_defaults_to_existing_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            existing = {
                "DLDIR": str(base / "dl"),
                "TVDIR": str(base / "tv"),
                "MISCDIR": str(base / "misc"),
                "MOVIEDIR": str(base / "movies"),
                "MUSICDIR": str(base / "music"),
                "BOOKDIR": str(base / "books"),
                "PODCASTDIR": str(base / "podcasts"),
                "PHOTODIR": "",
            }
            for path_str in existing.values():
                if path_str:
                    Path(path_str).mkdir()
            new_movies = str(base / "movies-new")
            new_immich = str(base / "immich-data")
            # Press Enter for all existing dirs except MOVIEDIR; enter a typo under an
            # unwritable root parent for PHOTODIR first, then accept re-entry with a valid path,
            # and press Enter to skip optional IMMICH_EXTERNAL_PHOTODIR, MEDIAROOT, and
            # BACKREST_REPOS_DIR.
            inputs = iter(
                [
                    "",
                    "",
                    "",
                    new_movies,
                    "",
                    "",
                    "",
                    "/nonexistent-src-typo/Immich",
                    new_immich,
                    "",
                    "",
                    "",
                ]
            )
            prompts: list[str] = []
            err = io.StringIO()

            def fake_input(prompt: str = "") -> str:
                prompts.append(prompt)
                return next(inputs)

            with (
                mock.patch("builtins.input", side_effect=fake_input),
                mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True) as reenter_prompt,
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_directories(existing=existing)

            self.assertEqual(
                result,
                {
                    "DLDIR": str(base / "dl"),
                    "TVDIR": str(base / "tv"),
                    "MISCDIR": str(base / "misc"),
                    "MOVIEDIR": new_movies,
                    "MUSICDIR": str(base / "music"),
                    "BOOKDIR": str(base / "books"),
                    "PODCASTDIR": str(base / "podcasts"),
                    "PHOTODIR": new_immich,
                    "IMMICH_EXTERNAL_PHOTODIR": "",
                    "MEDIAROOT": "",
                    "BACKREST_REPOS_DIR": "",
                },
            )
            self.assertIn(f"[{base / 'dl'}]", prompts[0])
            self.assertIn(f"[{base / 'tv'}]", prompts[1])
            self.assertNotIn("[]", prompts[7])
            self.assertIn("Immich", prompts[7])
            self.assertIn("photo", prompts[7].lower())
            self.assertIn("data", prompts[7].lower())
            reenter_prompt.assert_called_once()
            self.assertIn("/nonexistent-src-typo/Immich", err.getvalue())

    def test_prompt_media_dir_path_expands_tilde_and_rejects_relative_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            target = fake_home / "immich-data"
            target.mkdir()
            dangling_link = fake_home / "dangling-dir"
            dangling_link.symlink_to(fake_home / "nowhere")
            colon_dir = fake_home / "bad:colon"
            colon_dir.mkdir()
            inputs = iter(["relative_vol", str(dangling_link), str(colon_dir), "~/immich-data/"])
            err = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"HOME": str(fake_home)}),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_dir_path("Dir: ")
            self.assertEqual(result, str(target))
            err_text = err.getvalue().lower()
            self.assertIn("relative", err_text)
            self.assertIn("symlink", err_text)
            self.assertIn("':'", err_text)

            # Selected browse output sanitizes terminal escape sequences before printing.
            escape_dir = fake_home / "bad\x1b[31mfolder"
            escape_dir.mkdir()
            out_esc = io.StringIO()
            with (
                mock.patch("builtins.input", return_value="?"),
                mock.patch("mediabox.sys_lib.browse_directory", return_value=escape_dir),
                mock.patch("sys.stdout", out_esc),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                mediabox._prompt_media_dir_path("Dir: ")
            self.assertNotIn("\x1b", out_esc.getvalue())

    def test_directory_prompts_support_interactive_browse_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            movies = base / "Movies"
            movies.mkdir()
            immich_data = base / "Immich"
            old_photos = base / "OldPhotos"
            old_photos.mkdir()

            existing = {
                "DLDIR": str(movies),
                "TVDIR": str(movies),
                "MISCDIR": str(movies),
                "MOVIEDIR": str(movies),
                "MUSICDIR": str(movies),
                "BOOKDIR": str(movies),
                "PODCASTDIR": str(movies),
                "PHOTODIR": "",
            }
            # Keep first 7 dirs via Enter; type '?' at PHOTODIR to open browser; skip optional dirs.
            inputs = iter(["", "", "", "", "", "", "", "?", "", "", ""])
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("mediabox.sys_lib.browse_directory", return_value=immich_data) as browse,
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                result = mediabox._prompt_media_directories(existing=existing)

            self.assertEqual(result["PHOTODIR"], str(immich_data))
            browse.assert_called_once_with(base, allow_new=True)

            # Typing '?' at the Immich photo import prompt opens browser with allow_new=False.
            with (
                mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
                mock.patch("builtins.input", return_value="?"),
                mock.patch(
                    "mediabox.sys_lib.browse_directory", return_value=old_photos
                ) as browse_import,
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                chosen = mediabox._prompt_immich_import_source(str(immich_data), caller_cwd=base)

            self.assertEqual(chosen, old_photos.resolve())
            browse_import.assert_called_once_with(base, allow_new=False)

    def test_sync_homepage_configs_catches_oserror_and_runtime_error(self):
        err = io.StringIO()
        with (
            mock.patch(
                "mediabox.homepage_lib.sync_homepage_file",
                side_effect=[
                    FileNotFoundError("git not found"),
                    RuntimeError("symlink rejected"),
                    "unchanged",
                    "unchanged",
                ],
            ),
            mock.patch("sys.stderr", err),
        ):
            mediabox._sync_homepage_configs("192.168.1.10", "nas01", 1000, 1000)

        output = err.getvalue()
        self.assertIn("git not found", output)
        self.assertIn("symlink rejected", output)

    def test_configure_post_launch_prints_deluge_remediation_on_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text("{}", encoding="utf-8")
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            err = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.migrate.patch_deluge_core_conf",
                        side_effect=PermissionError("permission denied"),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10", "mediabox", "secret", True, 112, 113
                    )
            finally:
                os.chdir(orig)

        self.assertEqual(rc, 0)
        self.assertIn("sudo -u mediabox python3", err.getvalue())
        self.assertIn("listen_interface", err.getvalue())

    def test_configure_post_launch_patches_tautulli_and_recreates_homepage_for_plex_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "tautulli").mkdir()
            tautulli_cfg = root / "tautulli" / "config.ini"
            tautulli_cfg.write_text(
                '[PMS]\npms_ip = "192.168.1.10"\npms_port = 32400\npms_ssl = 0\n'
                'pms_url = "http://192.168.1.10:32400"\n',
                encoding="utf-8",
            )
            (root / "homepage").mkdir()
            hp_env = root / "homepage" / ".env"
            hp_env.write_text("HOMEPAGE_VAR_PLEX_URL=http://192.168.1.10:32400\n", encoding="utf-8")

            plex_direct = "https://192-168-1-10.0123456789abcdef0123456789abcdef.plex.direct:32400"
            compose_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=(plex_direct, True),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10",
                        "mediabox",
                        "secret",
                        True,
                        112,
                        113,
                        plex_url="http://192.168.1.10:32400",
                        plex_is_https=False,
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            self.assertIn(
                f"HOMEPAGE_VAR_PLEX_URL={plex_direct}", hp_env.read_text(encoding="utf-8")
            )
            self.assertIn(
                ["docker", "compose", "up", "-d", "--force-recreate", "homepage"],
                compose_calls,
            )
            tautulli_text = tautulli_cfg.read_text(encoding="utf-8")
            self.assertIn("pms_ssl = 1", tautulli_text)
            self.assertIn(f'pms_url = "{plex_direct}"', tautulli_text)

    def test_configure_post_launch_discovers_api_keys_updates_homepage_and_kometa_without_leaking(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "radarr").mkdir()
            (root / "radarr" / "config.xml").write_text(
                "<Config><ApiKey>radarr_secret_xyz</ApiKey></Config>", encoding="utf-8"
            )
            (root / "sabnzbdvpn" / "config").mkdir(parents=True)
            (root / "sabnzbdvpn" / "config" / "sabnzbd.ini").write_text(
                "[misc]\napi_key = sab_secret_xyz\n", encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            (root / "plex-meta-manager").mkdir()
            kometa_cfg = root / "plex-meta-manager" / "config.yml"
            kometa_cfg.write_text(
                "radarr:\n  url: http://192.168.1.10:7878\n  token: \n",
                encoding="utf-8",
            )
            os.chmod(kometa_cfg, 0o640)

            compose_calls: list[list[str]] = []
            service_calls: list[tuple[str, str]] = []
            out = io.StringIO()
            err = io.StringIO()

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch(
                        "mediabox._docker_service_cmd",
                        side_effect=lambda action, container: service_calls.append(
                            (action, container)
                        ),
                    ),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "lib.speedtest.create_read_results_token",
                        side_effect=[
                            "speedtest_direct_secret",
                            "speedtest_vpn_secret",
                        ],
                    ) as create_speedtest_token,
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10", "mediabox", "secret", False, 112, 113
                    )
                    second_rc = mediabox._configure_post_launch(
                        "192.168.1.10", "mediabox", "secret", True, 112, 113
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            self.assertEqual(second_rc, 0)
            self.assertEqual(create_speedtest_token.call_count, 2)
            hp_text = (root / "homepage" / ".env").read_text(encoding="utf-8")
            self.assertIn("HOMEPAGE_VAR_RADARR_API_KEY=radarr_secret_xyz", hp_text)
            self.assertIn("HOMEPAGE_VAR_SABNZBD_API_KEY=sab_secret_xyz", hp_text)
            self.assertIn("HOMEPAGE_VAR_SPEEDTEST_API_KEY=speedtest_direct_secret", hp_text)
            self.assertIn("HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY=speedtest_vpn_secret", hp_text)
            self.assertEqual(
                create_speedtest_token.call_args_list,
                [
                    mock.call("speedtest-tracker", 112, 113),
                    mock.call("speedtest-tracker-vpn", 112, 113),
                ],
            )
            self.assertIn('  token: "radarr_secret_xyz"', kometa_cfg.read_text(encoding="utf-8"))
            # Recreates homepage once and restarts kometa
            self.assertEqual(
                compose_calls.count(
                    ["docker", "compose", "up", "-d", "--force-recreate", "homepage"]
                ),
                1,
            )
            self.assertIn(("restart", "kometa"), service_calls)
            # Never prints secret key values to stdout or stderr
            combined = out.getvalue() + err.getvalue()
            self.assertNotIn("radarr_secret_xyz", combined)
            self.assertNotIn("sab_secret_xyz", combined)
            self.assertNotIn("speedtest_direct_secret", combined)
            self.assertNotIn("speedtest_vpn_secret", combined)
            self.assertIn("HOMEPAGE_VAR_RADARR_API_KEY", out.getvalue())

    def test_configure_post_launch_provisions_immich_admin_and_homepage_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")

            compose_calls: list[list[str]] = []
            out = io.StringIO()
            err = io.StringIO()
            inputs = iter(["admin@example.com", "Admin", ""])
            passwords = iter(["immich-pw-123", "immich-pw-123"])

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        return_value={"isInitialized": False},
                    ),
                    mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
                    mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                    mock.patch(
                        "mediabox.getpass.getpass", side_effect=lambda _prompt="": next(passwords)
                    ),
                    mock.patch("mediabox.immich_lib.sign_up_admin") as sign_up,
                    mock.patch(
                        "mediabox.immich_lib.login_and_create_homepage_api_key",
                        return_value="immich-hp-secret-key",
                    ) as create_key,
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10", "mediabox", "secret", False, 112, 113
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            sign_up.assert_called_once_with(
                "http://192.168.1.10:2283", "admin@example.com", "immich-pw-123", "Admin"
            )
            create_key.assert_called_once_with(
                "http://192.168.1.10:2283",
                "admin@example.com",
                "immich-pw-123",
                storage_label=None,
                replace_storage_label=True,
            )
            hp_text = (root / "homepage" / ".env").read_text(encoding="utf-8")
            self.assertIn("HOMEPAGE_VAR_IMMICH_API_KEY=immich-hp-secret-key", hp_text)
            self.assertEqual(
                compose_calls.count(
                    ["docker", "compose", "up", "-d", "--force-recreate", "homepage"]
                ),
                1,
            )
            combined = out.getvalue() + err.getvalue()
            self.assertNotIn("immich-pw-123", combined)
            self.assertNotIn("immich-hp-secret-key", combined)

    def test_configure_post_launch_offers_optional_photo_import_reusing_admin_creds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            existing_photos = root / "old-archive"
            existing_photos.mkdir()

            inputs = iter(["admin@example.com", "Admin", "", str(existing_photos)])
            passwords = iter(["immich-pw-123", "immich-pw-123"])
            yes_no = iter([True, True])

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        return_value={"isInitialized": False},
                    ),
                    mock.patch("mediabox.sys_lib.prompt_yes_no", side_effect=yes_no),
                    mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                    mock.patch(
                        "mediabox.getpass.getpass", side_effect=lambda _prompt="": next(passwords)
                    ),
                    mock.patch("mediabox.immich_lib.sign_up_admin"),
                    mock.patch(
                        "mediabox.immich_lib.login_and_create_homepage_api_key",
                        return_value="immich-hp-secret-key",
                    ),
                    mock.patch("mediabox.immich_lib.import_directory_via_cli") as import_cli,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10",
                        "mediabox",
                        "secret",
                        False,
                        112,
                        113,
                        photo_dir=str(root / "immich-managed"),
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            import_cli.assert_called_once_with(
                "http://192.168.1.10:2283",
                "admin@example.com",
                "immich-pw-123",
                existing_photos,
                uid=os.getuid(),
                gid=os.getgid(),
                photo_dir=root / "immich-managed",
                external_photo_dir=None,
                repo_root=root,
                cli_version="latest",
                resolve_storage_label=mock.ANY,
            )

    def test_configure_post_launch_skips_immich_provisioning_when_key_already_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-configured-key"}
            )

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        side_effect=AssertionError("must not poll Immich when key is set"),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.10", "mediabox", "secret", True, 112, 113
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)

    def test_docker_compose_enables_immich_vaapi_defaults(self):
        repo_root = Path(__file__).resolve().parent.parent
        base_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        immich_server_block = base_text.split("    immich-server:\n", 1)[1].split(
            "    # ----------------------------------------\n    # JACKETT", 1
        )[0]
        self.assertNotIn("/dev/dri", immich_server_block)
        self.assertNotIn("group_add:", immich_server_block)

        vaapi_path = repo_root / "docker-compose.vaapi.yml"
        self.assertTrue(vaapi_path.is_file(), "docker-compose.vaapi.yml missing")
        vaapi_text = vaapi_path.read_text(encoding="utf-8")
        self.assertIn("/dev/dri:/dev/dri", vaapi_text)
        self.assertIn("${RENDERGRP}", vaapi_text)
        self.assertIn("${VIDEOGRP}", vaapi_text)
        self.assertIn("IMMICH_CONFIG_FFMPEG_ACCEL=${IMMICH_CONFIG_FFMPEG_ACCEL:-vaapi}", vaapi_text)
        self.assertIn(
            "IMMICH_CONFIG_FFMPEG_ACCEL_DECODE=${IMMICH_CONFIG_FFMPEG_ACCEL_DECODE:-true}",
            vaapi_text,
        )

    def test_docker_compose_sets_immich_yyyy_mm_storage_template(self):
        base_text = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        immich_server_block = base_text.split("    immich-server:\n", 1)[1].split(
            "    # ----------------------------------------\n    # JACKETT", 1
        )[0]
        self.assertIn(
            "IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED=${IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED:-true}",
            immich_server_block,
        )
        self.assertIn(
            "IMMICH_CONFIG_STORAGE_TEMPLATE_TEMPLATE={{y}}/{{MM}}/{{filename}}",
            immich_server_block,
        )

    def test_resolve_compose_file_enables_vaapi_only_when_dri_and_groups_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty_dri = root / "dri-empty"
            empty_dri.mkdir()
            card_only_dri = root / "dri-card-only"
            card_only_dri.mkdir()
            (card_only_dri / "card0").write_text("", encoding="utf-8")
            render_dri = root / "dri-render"
            render_dri.mkdir()
            (render_dri / "renderD128").write_text("", encoding="utf-8")
            missing_dri = root / "no-dri"
            override_missing = root / "no-override.yml"
            override_present = root / "docker-compose.override.yml"
            override_present.write_text("services: {}\n", encoding="utf-8")

            # Empty /dev/dri or card0-only hosts must NOT enable VAAPI and must omit COMPOSE_FILE.
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    109, 44, dri_path=empty_dri, override_path=override_missing
                )
            )
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    109, 44, dri_path=card_only_dri, override_path=override_missing
                )
            )
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    None, 44, dri_path=render_dri, override_path=override_missing
                )
            )
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    109, None, dri_path=render_dri, override_path=override_missing
                )
            )
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    109, 44, dri_path=missing_dri, override_path=override_missing
                )
            )

            # Host with renderD* + groups enables VAAPI (and preserves docker-compose.override.yml).
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109, 44, dri_path=render_dri, override_path=override_missing
                ),
                "docker-compose.yml:docker-compose.vaapi.yml",
            )
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109, 44, dri_path=render_dri, override_path=override_present
                ),
                "docker-compose.yml:docker-compose.vaapi.yml:docker-compose.override.yml",
            )

            # Preserves custom COMPOSE_FILE or explicit opt-out on GPU hosts.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file="docker-compose.yml:docker-compose.custom.yml",
                    dri_path=render_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml:docker-compose.custom.yml",
            )
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file="docker-compose.yml",
                    dri_path=render_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml",
            )

            # On headless hosts, strips only docker-compose.vaapi.yml while keeping custom files.
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file="docker-compose.yml:docker-compose.vaapi.yml",
                    dri_path=missing_dri,
                    override_path=override_missing,
                )
            )
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file=(
                        "docker-compose.yml:docker-compose.vaapi.yml:docker-compose.custom.yml"
                    ),
                    dri_path=missing_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml:docker-compose.custom.yml",
            )

    def test_safe_mkdir_and_warn_container_permissions_handle_non_permission_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dangling = root / "broken-photos"
            dangling.symlink_to(root / "nonexistent-target")
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                mediabox._safe_mkdir(dangling)
            self.assertIn("Warning:", err.getvalue())

            err2 = io.StringIO()
            orig = Path.cwd()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(
                        Path,
                        "is_dir",
                        side_effect=OSError(errno.ESTALE, "Stale file handle"),
                    ),
                    mock.patch("sys.stderr", err2),
                ):
                    mediabox._warn_container_permissions(112, 113, "/tmp/books", "/mnt/stale")
            finally:
                os.chdir(orig)
            self.assertIn("Warning:", err2.getvalue())

    def test_agents_setup_commands_include_vaapi_compose_file(self):
        agents_text = (Path(__file__).resolve().parent.parent / "AGENTS.md").read_text(
            encoding="utf-8"
        )
        setup_section = agents_text.split("## Setup", 1)[1]
        self.assertIn('"docker-compose.vaapi.yml"', setup_section)
        self.assertIn("-f docker-compose.yml -f docker-compose.vaapi.yml", setup_section)

    def test_configure_post_launch_persists_keys_and_recreates_homepage_on_immich_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}),
                encoding="utf-8",
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.10:8191"}),
                encoding="utf-8",
            )
            (root / "radarr").mkdir()
            (root / "radarr" / "config.xml").write_text(
                "<Config><ApiKey>radarr_keep_on_cancel</ApiKey></Config>", encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")

            compose_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                # Ctrl-C during optional Immich prompt preserves Radarr/Speedtest keys & recreates homepage
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "lib.speedtest.create_read_results_token",
                        side_effect=["st_tok_1", "st_tok_2"],
                    ),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        return_value={"isInitialized": False},
                    ),
                    mock.patch("mediabox.sys_lib.prompt_yes_no", side_effect=KeyboardInterrupt),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    try:
                        rc = mediabox._configure_post_launch(
                            "192.168.1.10", "mediabox", "secret", False, 112, 113
                        )
                    except KeyboardInterrupt:
                        self.fail("KeyboardInterrupt escaped _configure_post_launch")

                self.assertEqual(rc, 0)
                hp_text = (root / "homepage" / ".env").read_text(encoding="utf-8")
                self.assertIn("HOMEPAGE_VAR_RADARR_API_KEY=radarr_keep_on_cancel", hp_text)
                self.assertIn("HOMEPAGE_VAR_SPEEDTEST_API_KEY=st_tok_1", hp_text)
                self.assertEqual(
                    compose_calls.count(
                        ["docker", "compose", "up", "-d", "--force-recreate", "homepage"]
                    ),
                    1,
                )

                # Ctrl-C during Immich readiness poll also preserves keys & recreates homepage
                compose_calls.clear()
                (root / "sonarr").mkdir()
                (root / "sonarr" / "config.xml").write_text(
                    "<Config><ApiKey>sonarr_keep_on_poll_cancel</ApiKey></Config>",
                    encoding="utf-8",
                )
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch("mediabox._docker_service_cmd"),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.10:32400", False),
                    ),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        side_effect=KeyboardInterrupt,
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    try:
                        rc2 = mediabox._configure_post_launch(
                            "192.168.1.10", "mediabox", "secret", False, 112, 113
                        )
                    except KeyboardInterrupt:
                        self.fail("KeyboardInterrupt escaped wait_for_immich_ready")

                self.assertEqual(rc2, 0)
                self.assertEqual(
                    compose_calls.count(
                        ["docker", "compose", "up", "-d", "--force-recreate", "homepage"]
                    ),
                    1,
                )

                # Pressing Enter on uninitialized Immich password prompt cancels cleanly (no infinite loop)
                inputs = iter(["admin@example.com", "Admin"])
                with (
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch(
                        "mediabox.immich_lib.wait_for_immich_ready",
                        return_value={"isInitialized": False},
                    ),
                    mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
                    mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                    mock.patch("mediabox.getpass.getpass", side_effect=[""]),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    self.assertIsNone(mediabox._provision_immich_homepage_key("192.168.1.10"))
            finally:
                os.chdir(orig)


class TestMediaboxMainOrchestration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_cwd = Path.cwd()
        self.enterContext(mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0))
        self.enterContext(mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 0.0))
        (self.root / "prep").mkdir()
        for name in ("services.yaml", "settings.yaml", "docker.yaml", "bookmarks.yaml"):
            (self.root / "prep" / name).write_text("title: thishost locip\n", encoding="utf-8")
        (self.root / "plex-meta-manager").mkdir()
        (self.root / "plex-meta-manager" / "config.yml.template").write_text(
            "plex:\n  url: http://locip:32400\n  token: \n",
            encoding="utf-8",
        )
        # Seed pre-existing Dozzle login so existing orchestration tests skip the prompt.
        dozzle_dir = self.root / "dozzle"
        dozzle_dir.mkdir()
        dozzle_users = dozzle_dir / "users.yml"
        dozzle_users.write_text("users:\n  admin:\n    password: x\n", encoding="utf-8")
        os.chmod(dozzle_users, 0o640)

    def tearDown(self):
        os.chdir(self.orig_cwd)
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def _seed_existing_env(self) -> Path:
        env_path = self.root / ".env"
        env_path.write_text(
            "LOCALUSER=mediabox\n"
            "PWD=/opt/mediabox\n"
            "DLDIR=/tmp/dl\n"
            "TVDIR=/tmp/tv\n"
            "MISCDIR=/tmp/misc\n"
            "MOVIEDIR=/tmp/movies\n"
            "MUSICDIR=/tmp/music\n"
            "BOOKDIR=/tmp/books\n"
            "PODCASTDIR=/tmp/podcasts\n"
            "PHOTODIR=/tmp/photos\n"
            "PIAUNAME=p1234567\n"
            "PIAPASS=secretpass\n"
            "PMSTAG=public\n"
            "PMSTOKEN=\n"
            "VPN_REGION=AU Sydney\n"
            "CPDAEMONUN=mediabox\n"
            "CPDAEMONPASS=daemonpass\n"
            "APP_KEY=base64:keepme==\n",
            encoding="utf-8",
        )
        os.chmod(env_path, 0o644)
        return env_path

    def test_upgrade_orders_stop_backup_env_retire_up_and_secures_env_and_backup(self):
        env_path = self._seed_existing_env()
        # Seed pre-existing post-launch config files so wait_for_file returns immediately
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps(
                {"allow_remote": False, "listen_interface": "10.0.0.5", "move_completed": False}
            ),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": None}),
            encoding="utf-8",
        )

        docker_calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            docker_calls.append(args)
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="delugevpn\n", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[True, False, False, False, False],
            ),
            mock.patch("builtins.input", return_value=""),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard") as configure_wireguard,
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 0)
        configure_wireguard.assert_called_once_with(
            Path("gluetun"), "p1234567", "secretpass", "AU Sydney"
        )
        # Verify stop happens before retire and up happens after retire
        stop_idx = docker_calls.index(["docker", "compose", "stop"])
        retire_stop_idx = docker_calls.index(["docker", "stop", "delugevpn"])
        up_idx = docker_calls.index(["docker", "compose", "up", "-d", "--remove-orphans"])
        self.assertLess(stop_idx, retire_stop_idx)
        self.assertLess(retire_stop_idx, up_idx)

        # Verify .env preserves APP_KEY verbatim and drops deprecated legacy keys
        env_text = env_path.read_text(encoding="utf-8")
        self.assertIn("APP_KEY=base64:keepme==\n", env_text)
        for dropped in ("LOCALUSER=", "PWD=", "PMSTAG="):
            self.assertNotIn(dropped, env_text)

        # Verify .env and its backup are restricted to owner read/write (0600)
        self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)
        backups = list((self.root / "historical" / "env_files").glob("*.env"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)

        # Verify Kometa config is created group-readable (0640) for the mediabox group
        kometa_cfg = self.root / "plex-meta-manager" / "config.yml"
        self.assertTrue(kometa_cfg.is_file())
        self.assertEqual(stat.S_IMODE(kometa_cfg.stat().st_mode), 0o640)

    def test_fresh_install_generates_app_key_and_omits_deprecated_keys(self):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": False, "listen_interface": "", "move_completed": False}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": None}),
            encoding="utf-8",
        )

        # Inputs: PIA username, Plex claim token, 11 empty media dirs (incl. external photo,
        # unified media root, and Backrest repos dir), Deluge user, Enter to launch
        inputs = iter(
            ["p1234567", "claim-abc123", "", "", "", "", "", "", "", "", "", "", "", "mediabox", ""]
        )
        passwords = iter(["piapass", "delugepass"])

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch("mediabox.sys_lib.prompt_yes_no", side_effect=[False, False]),
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _prompt="": next(passwords)),
            mock.patch("mediabox.vpn_lib.select_vpn_region", return_value="AU Sydney"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard") as configure_wireguard,
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 0)
        configure_wireguard.assert_called_once_with(
            Path("gluetun"), "p1234567", "piapass", "AU Sydney"
        )
        env_path = self.root / ".env"
        env_text = env_path.read_text(encoding="utf-8")
        for dropped in ("LOCALUSER=", "PWD=", "PMSTAG="):
            self.assertNotIn(dropped, env_text)
        self.assertIn("PMSTOKEN=claim-abc123\n", env_text)
        self.assertIn(f"PHOTODIR={self.root / 'content' / 'photos'}\n", env_text)
        self.assertTrue((self.root / "content" / "photos").is_dir())
        immich_env = self.root / "immich" / ".env"
        self.assertTrue(immich_env.is_file())
        self.assertEqual(stat.S_IMODE(immich_env.stat().st_mode), 0o600)
        for sub in ("cache", "model-cache", "postgres"):
            self.assertTrue((self.root / "immich" / sub).is_dir())

        app_key = mediabox.env_lib.read_env_var(env_path, "APP_KEY")
        self.assertIsNotNone(app_key)
        assert app_key is not None
        self.assertTrue(app_key.startswith("base64:"))
        self.assertEqual(len(base64.b64decode(app_key.removeprefix("base64:"), validate=True)), 32)

    def test_abort_after_stop_prints_recovery_command(self):
        self._seed_existing_env()
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[True, False, False, False, False],
            ),
            mock.patch("builtins.input", side_effect=KeyboardInterrupt),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
            self.assertRaises(KeyboardInterrupt),
        ):
            mediabox.main()

        self.assertIn("docker compose up -d --remove-orphans", err.getvalue())

    def test_upgrade_fails_before_stopping_containers_when_backup_dir_unwritable(self):
        # Simulates legacy mediabox-owned historical/env_files/ blocking .env backup.
        self._seed_existing_env()
        backup_dir = self.root / "historical" / "env_files"
        backup_dir.mkdir(parents=True)
        os.chmod(backup_dir, 0o555)

        docker_calls: list[list[str]] = []
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            docker_calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[True, False, False, False, False],
            ),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 1)
        self.assertNotIn(["docker", "compose", "stop"], docker_calls)
        self.assertIn("historical/env_files", err.getvalue())
        self.assertIn("sudo chown", err.getvalue())

    def test_upgrade_forces_region_selection_when_existing_region_invalid_for_wireguard(self):
        env_path = self._seed_existing_env()
        env_path.write_text(
            env_path.read_text(encoding="utf-8").replace(
                "VPN_REGION=AU Sydney\n",
                "VPN_REGION=Switzerland,Netherlands\n",
            ),
            encoding="utf-8",
        )
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )

        out = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch("mediabox.sys_lib.prompt_yes_no", side_effect=[True, False, False, False]),
            mock.patch(
                "mediabox.vpn_lib.select_vpn_region", return_value="Switzerland"
            ) as select_region,
            mock.patch("builtins.input", return_value=""),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard") as configure_wireguard,
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 0)
        select_region.assert_called_once_with()
        configure_wireguard.assert_called_once_with(
            Path("gluetun"), "p1234567", "secretpass", "Switzerland"
        )
        self.assertIn("single", out.getvalue().lower())
        self.assertEqual(mediabox.env_lib.read_env_var(env_path, "VPN_REGION"), "Switzerland")

    def test_upgrade_aborts_before_stopping_containers_when_wireguard_provisioning_fails(self):
        self._seed_existing_env()
        docker_calls: list[list[str]] = []
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            docker_calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[True, False, False, False, False],
            ),
            mock.patch(
                "mediabox.vpn_lib.configure_pia_wireguard",
                side_effect=RuntimeError("PIA authentication failed"),
            ),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 1)
        self.assertNotIn(["docker", "compose", "stop"], docker_calls)
        self.assertIn("PIA authentication failed", err.getvalue())

    def test_main_import_immich_flag_imports_without_stopping_stack(self):
        env_path = self._seed_existing_env()
        env_path.write_text(
            env_path.read_text(encoding="utf-8") + "IP_ADDRESS=192.168.1.50\n",
            encoding="utf-8",
        )
        source_dir = self.root / "existing-photos"
        source_dir.mkdir()
        docker_calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            docker_calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        # Invoking --import-immich . from an outside cwd resolves against caller cwd, not REPO_ROOT.
        os.chdir(source_dir)
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": True},
            ),
            mock.patch("builtins.input", return_value="admin@example.com"),
            mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
            mock.patch("mediabox.immich_lib.import_directory_via_cli") as import_cli,
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main(["--import-immich", "."])

        self.assertEqual(rc, 0)
        self.assertNotIn(["docker", "compose", "stop"], docker_calls)
        import_cli.assert_called_once_with(
            "http://192.168.1.50:2283",
            "admin@example.com",
            "admin-pw",
            source_dir.resolve(),
            uid=os.getuid(),
            gid=os.getgid(),
            photo_dir=Path("/tmp/photos"),
            external_photo_dir=None,
            repo_root=self.root,
            cli_version="latest",
            resolve_storage_label=mock.ANY,
        )

    def test_main_import_immich_rejects_stale_env_address_before_connecting(self):
        env_path = self._seed_existing_env()
        env_path.write_text(
            env_path.read_text(encoding="utf-8") + "IP_ADDRESS=192.168.1.50\n",
            encoding="utf-8",
        )
        ready = mock.Mock(return_value={"isInitialized": True})
        err = io.StringIO()

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.51", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.immich_lib.wait_for_immich_ready", ready),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox.main(["--import-immich", "."])

        self.assertEqual(rc, 1)
        ready.assert_not_called()
        self.assertIn("IP_ADDRESS in .env", err.getvalue())
        self.assertIn("192.168.1.51", err.getvalue())

    def test_main_import_immich_error_paths_and_interactive_prompt(self):
        # Missing .env -> exit 1
        err = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("sys.stderr", err),
        ):
            self.assertEqual(mediabox.main(["--import-immich", "/tmp"]), 1)

        # Missing PHOTODIR in .env -> exit 1 (never silently skips overlap check)
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
        err2 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("sys.stderr", err2),
        ):
            self.assertEqual(mediabox.main(["--import-immich", "/tmp"]), 1)
        self.assertIn("PHOTODIR", err2.getvalue())

        # Malformed IP_ADDRESS -> clean error and exit 1 (no uncaught ValueError)
        env_path.write_text("IP_ADDRESS=bad host\nPHOTODIR=/tmp/photos\n", encoding="utf-8")
        err3 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("sys.stderr", err3),
        ):
            self.assertEqual(mediabox.main(["--import-immich", "/tmp"]), 1)
        self.assertIn("IP_ADDRESS", err3.getvalue())

        # Interactive --import-immich (no PATH) prompts for path and returns 1 on import failure
        env_path.write_text("IP_ADDRESS=192.168.1.50\nPHOTODIR=/tmp/photos\n", encoding="utf-8")
        src = self.root / "interactive-photos"
        src.mkdir()
        inputs = iter([str(src), "admin@example.com"])
        err4 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": True},
            ),
            mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
            mock.patch(
                "mediabox.immich_lib.import_directory_via_cli",
                side_effect=RuntimeError("upload failed"),
            ),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err4),
        ):
            self.assertEqual(mediabox.main(["--import-immich"]), 1)
        self.assertIn("upload failed", err4.getvalue())

    def test_docs_cover_immich_storage_template_lock_and_cli_exception(self):
        repo_root = Path(__file__).resolve().parent.parent
        arch_text = (repo_root / "architecture.md").read_text(encoding="utf-8")
        self.assertIn("IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED=false", arch_text)
        self.assertIn("Storage Template Migration", arch_text)
        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("architecture.md", readme_text)
        agents_text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("IMMICH_CONFIG_STORAGE_TEMPLATE_", agents_text)
        self.assertIn("immich-cli", agents_text)

    def test_provision_immich_admin_prompts_for_optional_storage_label(self):
        inputs = iter(["admin@example.com", "Admin", "bad/label", "kyran"])
        passwords = iter(["immich-pw-123", "immich-pw-123"])
        err = io.StringIO()
        with (
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": False},
            ),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _prompt="": next(passwords)),
            mock.patch("mediabox.immich_lib.sign_up_admin") as sign_up,
            mock.patch(
                "mediabox.immich_lib.login_and_create_homepage_api_key",
                return_value="hp-key-lbl",
            ) as create_key,
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            key = mediabox._provision_immich_homepage_key("192.168.1.50")

        self.assertEqual(key, "hp-key-lbl")
        sign_up.assert_called_once_with(
            "http://192.168.1.50:2283", "admin@example.com", "immich-pw-123", "Admin"
        )
        create_key.assert_called_once_with(
            "http://192.168.1.50:2283",
            "admin@example.com",
            "immich-pw-123",
            storage_label="kyran",
            replace_storage_label=True,
        )
        self.assertIn("bad/label", err.getvalue())

    def test_main_setup_integrates_immich_import_and_storage_label_on_upgrade(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            media_root = Path(media_tmp)
            photo_dir = media_root / "immich-managed"
            photo_dir.mkdir()
            source_dir = media_root / "existing-photos"
            source_dir.mkdir()
            env_path = self._seed_existing_env()
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n", f"PHOTODIR={photo_dir}\n"
                ),
                encoding="utf-8",
            )
            (self.root / "delugevpn" / "config").mkdir(parents=True)
            (self.root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
                encoding="utf-8",
            )
            (self.root / "jackett" / "Jackett").mkdir(parents=True)
            (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
                encoding="utf-8",
            )
            # Homepage Immich API key is ALREADY populated (typical existing NAS upgrade).
            (self.root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                self.root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-set-key"}
            )

            # Upfront: first path overlaps PHOTODIR (rejected before stop), second path is valid,
            # Enter to launch containers; post-launch: Immich email + storage label.
            inputs = iter([str(photo_dir), str(source_dir), "", "admin@example.com", "kyran"])
            captured_kwargs: dict[str, object] = {}

            def fake_import(*args, **kwargs):
                captured_kwargs.update(kwargs)
                resolver = kwargs.get("resolve_storage_label")
                self.assertIsNotNone(resolver)
                assert callable(resolver)
                chosen = resolver(None, True)
                captured_kwargs["resolved_label"] = chosen
                return chosen

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["docker", "ps", "-a"]:
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            out = io.StringIO()
            err = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                # dirs ok=True, change PIA=False, change VPN=False, Kometa tokens=False, import=True
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[True, False, False, False, True],
                ),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
                mock.patch(
                    "mediabox.plex_lib.discover_plex_url",
                    return_value=("http://192.168.1.50:32400", False),
                ),
                mock.patch(
                    "mediabox.immich_lib.wait_for_immich_ready",
                    return_value={"isInitialized": True},
                ),
                mock.patch(
                    "mediabox.immich_lib.import_directory_via_cli",
                    side_effect=fake_import,
                ) as import_cli,
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", err),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 0)
            self.assertIn("overlaps", err.getvalue().lower())
            import_cli.assert_called_once()
            self.assertEqual(import_cli.call_args.args[3], source_dir.resolve())
            self.assertEqual(captured_kwargs["resolved_label"], "kyran")
            self.assertIn(f"{photo_dir}/library/kyran/YYYY/MM/", out.getvalue())

    def test_post_launch_import_edge_cases_quotes_fallback_no_dup_warning_and_propagates_sigterm(
        self,
    ):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        mediabox.homepage_lib.fill_homepage_env_keys(
            self.root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-set-key"}
        )

        spaced_source = self.root / "Family Photos"
        spaced_source.mkdir()

        os.chdir(self.root)
        # Cancelling wait_for_immich_ready must not fall through to the timeout warning.
        err_cancel = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                side_effect=KeyboardInterrupt,
            ),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err_cancel),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                import_source=spaced_source,
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc, 0)
        self.assertIn("Skipping Immich photo import", err_cancel.getvalue())
        self.assertNotIn("did not respond in time", err_cancel.getvalue())

        # Timeout fallback must shell-quote paths with spaces without colliding outer quotes.
        err_timeout = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.immich_lib.wait_for_immich_ready", return_value=None),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err_timeout),
        ):
            mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                import_source=spaced_source,
                prompt_import_if_unset=False,
            )
        self.assertIn(f"./mediabox.sh --import-immich '{spaced_source}'", err_timeout.getvalue())
        self.assertNotIn("'./mediabox.sh --import-immich", err_timeout.getvalue())

        # SIGTERM during import raises SystemExit(143), which must propagate rather than return 0.
        with (
            mock.patch("builtins.input", return_value="admin@example.com"),
            mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
            mock.patch(
                "mediabox.immich_lib.import_directory_via_cli",
                side_effect=SystemExit(143),
            ),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
            self.assertRaises(SystemExit) as exit_ctx,
        ):
            mediabox._prompt_immich_photo_import(
                "192.168.1.50",
                photo_dir=str(self.root / "immich-managed"),
                source_path=str(spaced_source),
                fatal_on_error=False,
            )
        self.assertEqual(exit_ctx.exception.code, 143)

    def test_readme_documents_upfront_immich_import_prompt_and_existing_admin_signin(self):
        readme_text = (Path(__file__).resolve().parent.parent / "README.md").read_text(
            encoding="utf-8"
        )
        setup_prompts = readme_text.split("### Setup prompts", 1)[1].split("### ", 1)[0]
        self.assertIn("Immich", setup_prompts)
        self.assertIn("existing admin", readme_text)

    def test_upgrade_reprompts_directories_immediately_before_pia_questions(self):
        self._seed_existing_env()
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )

        events: list[str] = []
        # dirs ok=False, change PIA=False, change VPN=False, Kometa tokens=False, import=False
        answers = iter([False, False, False, False, False])

        def track_yes_no(prompt: str, default: bool = False) -> bool:
            events.append(f"yes_no:{prompt}")
            return next(answers)

        def track_prompt_dirs(existing: dict[str, str] | None = None) -> dict[str, str]:
            events.append("prompt_media_directories")
            updated = dict(existing or {})
            updated["PHOTODIR"] = str(self.root / "immich-data-new")
            return updated

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        out = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch("mediabox.sys_lib.prompt_yes_no", side_effect=track_yes_no),
            mock.patch(
                "mediabox._prompt_media_directories", side_effect=track_prompt_dirs
            ) as prompt_dirs,
            mock.patch("builtins.input", return_value=""),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 0)
        self.assertIn("PHOTO DATA (Immich):", out.getvalue())
        prompt_dirs.assert_called_once()
        dirs_prompt_idx = events.index("prompt_media_directories")
        pia_prompt_idx = next(i for i, e in enumerate(events) if "PIA Credentials" in e)
        self.assertLess(dirs_prompt_idx, pia_prompt_idx)

    def test_handle_immich_photodir_change_moves_existing_or_initializes_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pg_dir = root / "immich" / "postgres"
            pg_dir.mkdir(parents=True)
            (pg_dir / "PG_VERSION").write_text("17\n", encoding="utf-8")

            # Case 1: old PHOTODIR still has Immich folders -> moves them automatically and creates markers.
            old_dir = root / "old-photos"
            new_dir = root / "immich-data"
            old_dir.mkdir()
            new_dir.mkdir()
            for name in ("backups", "encoded-video", "library", "profile", "thumbs", "upload"):
                sub = old_dir / name
                sub.mkdir()
                (sub / ".immich").write_text("", encoding="utf-8")

            with (
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                mediabox._handle_immich_photodir_change(
                    str(old_dir),
                    str(new_dir),
                    postgres_dir=pg_dir,
                    puid=os.getuid(),
                    pgid=os.getgid(),
                )
            self.assertTrue(mediabox.migrate.has_immich_storage_markers(new_dir))
            self.assertFalse((old_dir / "encoded-video").exists())

            # Case 2: old Immich folders already deleted -> creates missing folders & markers automatically.
            empty_old = root / "deleted-old"
            empty_new = root / "empty-new"
            empty_old.mkdir()
            empty_new.mkdir()
            with (
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                mediabox._handle_immich_photodir_change(
                    str(empty_old),
                    str(empty_new),
                    postgres_dir=pg_dir,
                    puid=os.getuid(),
                    pgid=os.getgid(),
                )
            self.assertTrue(mediabox.migrate.has_immich_storage_markers(empty_new))

            # Case 3: unchanged PHOTODIR missing markers -> never touches markers (anti-unmount guard).
            unmounted = root / "unmounted-drive"
            unmounted.mkdir()
            mediabox._handle_immich_photodir_change(
                str(unmounted),
                str(unmounted),
                postgres_dir=pg_dir,
                puid=os.getuid(),
                pgid=os.getgid(),
            )
            self.assertFalse(mediabox.migrate.has_immich_storage_markers(unmounted))

            # Case 4: unsearchable 0700 postgres_dir (as created by upstream postgres initdb
            # under UID 999) still counts as initialized when PHOTODIR changes.
            locked_pg = root / "locked-pg"
            locked_pg.mkdir()
            (locked_pg / "PG_VERSION").write_text("19\n", encoding="utf-8")
            os.chmod(locked_pg, 0o000)
            locked_old = root / "locked-old"
            locked_new = root / "locked-new"
            locked_old.mkdir()
            locked_new.mkdir()
            try:
                with (
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    mediabox._handle_immich_photodir_change(
                        str(locked_old),
                        str(locked_new),
                        postgres_dir=locked_pg,
                        puid=os.getuid(),
                        pgid=os.getgid(),
                    )
            finally:
                os.chmod(locked_pg, 0o700)
            self.assertTrue(mediabox.migrate.has_immich_storage_markers(locked_new))

            # Case 5: symlinked new_photo_dir (even dangling) is rejected rather than dereferenced.
            dangling_new = root / "dangling-immich"
            victim_target = root / "victim-target"
            dangling_new.symlink_to(victim_target)
            err_sym = io.StringIO()
            with (
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err_sym),
            ):
                ok_sym = mediabox._handle_immich_photodir_change(
                    str(empty_old),
                    str(dangling_new),
                    postgres_dir=pg_dir,
                    puid=os.getuid(),
                    pgid=os.getgid(),
                )
            self.assertFalse(ok_sym)
            self.assertFalse(victim_target.exists())

    def test_upgrade_aborts_before_overwriting_env_when_photodir_migration_fails(self):
        env_path = self._seed_existing_env()
        original_env = env_path.read_text(encoding="utf-8")
        pg_dir = self.root / "immich" / "postgres"
        pg_dir.mkdir(parents=True)
        (pg_dir / "PG_VERSION").write_text("19\n", encoding="utf-8")
        docker_calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            docker_calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[False, False, False, False, False],
            ),
            mock.patch(
                "mediabox._prompt_media_directories",
                return_value={
                    "DLDIR": "/tmp/dl",
                    "TVDIR": "/tmp/tv",
                    "MISCDIR": "/tmp/misc",
                    "MOVIEDIR": "/tmp/movies",
                    "MUSICDIR": "/tmp/music",
                    "BOOKDIR": "/tmp/books",
                    "PODCASTDIR": "/tmp/podcasts",
                    "PHOTODIR": str(self.root / "new-immich-data"),
                },
            ),
            mock.patch(
                "mediabox.migrate.migrate_immich_storage_folders",
                side_effect=RuntimeError("different filesystems"),
            ),
            mock.patch("builtins.input", return_value=""),
            mock.patch("mediabox._configure_post_launch", return_value=0),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 1)
        # .env keeps previous PHOTODIR and containers are not started against unmigrated storage.
        self.assertEqual(env_path.read_text(encoding="utf-8"), original_env)
        self.assertNotIn(["docker", "compose", "up", "-d", "--remove-orphans"], docker_calls)

    def test_configure_post_launch_skips_second_immich_timeout_poll_for_import(self):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        import_src = self.root / "archive"
        import_src.mkdir()
        err = io.StringIO()
        os.chdir(self.root)
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value=None,
            ) as wait_ready,
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                False,
                112,
                113,
                photo_dir="/tmp/immich-data",
                import_source=import_src,
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc, 0)
        wait_ready.assert_called_once()
        self.assertIn("--import-immich", err.getvalue())

    def test_upgrade_prompts_for_missing_photodir_and_preserves_immich_env(self):
        env_path = self._seed_existing_env()
        env_path.write_text(
            env_path.read_text(encoding="utf-8").replace("PHOTODIR=/tmp/photos\n", ""),
            encoding="utf-8",
        )
        immich_dir = self.root / "immich"
        immich_dir.mkdir()
        immich_env = immich_dir / ".env"
        original_immich_env = (
            "DB_USERNAME=postgres\n"
            "DB_DATABASE_NAME=immich\n"
            "DB_PASSWORD=keepexistingdbpass\n"
            "POSTGRES_USER=postgres\n"
            "POSTGRES_DB=immich\n"
            "POSTGRES_PASSWORD=keepexistingdbpass\n"
        )
        immich_env.write_text(original_immich_env, encoding="utf-8")
        os.chmod(immich_env, 0o644)

        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )

        # Inputs: missing PHOTODIR prompt, Enter to launch containers
        custom_photos = str(self.root / "my-photos")
        inputs = iter([custom_photos, ""])

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["docker", "ps", "-a"]:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch("mediabox.os.geteuid", return_value=1000),
            mock.patch("mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())),
            mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
            mock.patch(
                "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                return_value=("192.168.1.50", "192.168.1.0/24"),
            ),
            mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=[True, False, False, False, False],
            ),
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
            mock.patch("mediabox.subprocess.run", side_effect=fake_run),
            mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox.main()

        self.assertEqual(rc, 0)
        self.assertEqual(mediabox.env_lib.read_env_var(env_path, "PHOTODIR"), custom_photos)
        self.assertTrue((self.root / "my-photos").is_dir())
        self.assertEqual(immich_env.read_text(encoding="utf-8"), original_immich_env)
        self.assertEqual(stat.S_IMODE(immich_env.stat().st_mode), 0o600)

    def test_warn_container_permissions_checks_immich_directories(self):
        err = io.StringIO()
        (self.root / "photos").mkdir()
        (self.root / "immich" / "cache").mkdir(parents=True)
        (self.root / "immich" / "model-cache").mkdir(parents=True)
        os.chdir(self.root)
        with (
            mock.patch("mediabox.migrate.check_dir_writable_by_ids", return_value=False),
            mock.patch("sys.stderr", err),
        ):
            mediabox._warn_container_permissions(112, 113, "/tmp/books", str(self.root / "photos"))

        output = err.getvalue()
        self.assertIn("immich-server", output)
        self.assertIn("immich-machine-learning", output)
        self.assertIn(str(self.root / "photos"), output)
        self.assertIn("immich/cache", output)
        self.assertIn("immich/model-cache", output)

    def test_docker_compose_immich_external_overlay_mounts_rw(self):
        repo_root = Path(__file__).resolve().parent.parent
        base_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        immich_server_block = base_text.split("    immich-server:\n", 1)[1].split(
            "    # ----------------------------------------\n    # JACKETT", 1
        )[0]
        self.assertNotIn("/external-photos", immich_server_block)

        ext_path = repo_root / "docker-compose.immich-external.yml"
        self.assertTrue(ext_path.is_file(), "docker-compose.immich-external.yml missing")
        ext_text = ext_path.read_text(encoding="utf-8")
        self.assertIn("${IMMICH_EXTERNAL_PHOTODIR}:/external-photos:rw", ext_text)

    def test_resolve_compose_file_manages_immich_external_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            render_dri = root / "dri-render"
            render_dri.mkdir()
            (render_dri / "renderD128").write_text("", encoding="utf-8")
            missing_dri = root / "no-dri"
            override_missing = root / "no-override.yml"
            override_present = root / "docker-compose.override.yml"
            override_present.write_text("services: {}\n", encoding="utf-8")

            # Headless host with external photo dir enables only immich-external overlay.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    None,
                    None,
                    external_photo_dir="/mnt/ext-photos",
                    dri_path=missing_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml:docker-compose.immich-external.yml",
            )
            # GPU host with external photo dir and override.yml keeps override last.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    external_photo_dir="/mnt/ext-photos",
                    dri_path=render_dri,
                    override_path=override_present,
                ),
                "docker-compose.yml:docker-compose.vaapi.yml:"
                "docker-compose.immich-external.yml:docker-compose.override.yml",
            )
            # Adding external photo dir to an existing COMPOSE_FILE inserts before override.yml.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file="docker-compose.yml:docker-compose.override.yml",
                    external_photo_dir="/mnt/ext-photos",
                    dri_path=render_dri,
                    override_path=override_present,
                ),
                "docker-compose.yml:docker-compose.immich-external.yml:docker-compose.override.yml",
            )
            # Creating docker-compose.override.yml after COMPOSE_FILE is already set appends it last.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    None,
                    None,
                    existing_compose_file="docker-compose.yml:docker-compose.immich-external.yml",
                    external_photo_dir="/mnt/ext-photos",
                    dri_path=missing_dri,
                    override_path=override_present,
                ),
                "docker-compose.yml:docker-compose.immich-external.yml:docker-compose.override.yml",
            )
            # Clearing external photo dir strips docker-compose.immich-external.yml cleanly.
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    None,
                    None,
                    existing_compose_file="docker-compose.yml:docker-compose.immich-external.yml",
                    external_photo_dir="",
                    dri_path=missing_dri,
                    override_path=override_missing,
                )
            )
            # Clearing external photo dir on GPU host preserves VAAPI overlay.
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file=(
                        "docker-compose.yml:docker-compose.vaapi.yml:"
                        "docker-compose.immich-external.yml"
                    ),
                    external_photo_dir="",
                    dri_path=render_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml:docker-compose.vaapi.yml",
            )

    def test_prompt_media_directories_handles_external_photo_dir_validation_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            photo_dir = base / "immich-data"
            photo_dir.mkdir()
            ext_dir = base / "archive"
            ext_dir.mkdir()
            link_dir = base / "link-archive"
            link_dir.symlink_to(ext_dir)
            existing = {
                "DLDIR": str(base),
                "TVDIR": str(base),
                "MISCDIR": str(base),
                "MOVIEDIR": str(base),
                "MUSICDIR": str(base),
                "BOOKDIR": str(base),
                "PODCASTDIR": str(base),
                "PHOTODIR": str(photo_dir),
                "IMMICH_EXTERNAL_PHOTODIR": "",
            }
            # Keep first 8 dirs; reject overlap with PHOTODIR, symlink, nonexistent, then accept ext_dir.
            inputs = iter(
                [
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    str(photo_dir),
                    str(link_dir),
                    str(base / "missing"),
                    str(ext_dir),
                    "",
                    "",
                ]
            )
            err = io.StringIO()
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(result["IMMICH_EXTERNAL_PHOTODIR"], str(ext_dir.resolve()))
            self.assertIn("overlaps", err.getvalue().lower())
            self.assertIn("symlink", err.getvalue().lower())

            # Typing 'none' clears a previously configured IMMICH_EXTERNAL_PHOTODIR.
            existing["IMMICH_EXTERNAL_PHOTODIR"] = str(ext_dir)
            clear_inputs = iter(["", "", "", "", "", "", "", "", "none", "", ""])
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(clear_inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                cleared = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(cleared["IMMICH_EXTERNAL_PHOTODIR"], "")

    def test_warn_container_permissions_checks_external_photo_dir(self):
        err = io.StringIO()
        (self.root / "photos").mkdir()
        ext_dir = self.root / "external-photos"
        ext_dir.mkdir()
        (self.root / "immich" / "cache").mkdir(parents=True)
        (self.root / "immich" / "model-cache").mkdir(parents=True)
        os.chdir(self.root)
        with (
            mock.patch("mediabox.migrate.check_dir_writable_by_ids", return_value=False),
            mock.patch("sys.stderr", err),
        ):
            mediabox._warn_container_permissions(
                112,
                113,
                "/tmp/books",
                str(self.root / "photos"),
                external_photo_dir=str(ext_dir),
            )
        output = err.getvalue()
        self.assertIn(str(ext_dir), output)
        self.assertIn("external", output.lower())
        self.assertIn("chmod g+s", output)

    def test_main_setup_configures_external_photo_library_and_registers_via_api(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            media_root = Path(media_tmp)
            photo_dir = media_root / "immich-managed"
            photo_dir.mkdir()
            ext_dir = media_root / "existing-archive"
            ext_dir.mkdir()

            env_path = self._seed_existing_env()
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n", f"PHOTODIR={photo_dir}\n"
                ),
                encoding="utf-8",
            )
            (self.root / "delugevpn" / "config").mkdir(parents=True)
            (self.root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
                encoding="utf-8",
            )
            (self.root / "jackett" / "Jackett").mkdir(parents=True)
            (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
                encoding="utf-8",
            )
            (self.root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                self.root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-set-key"}
            )

            # Change dirs -> keep first 8 via Enter, set ext_dir for 9th, skip MEDIAROOT &
            # BACKREST_REPOS_DIR; Enter to launch; post-launch: enter Immich admin email to
            # register newly added external library.
            inputs = iter(
                ["", "", "", "", "", "", "", "", str(ext_dir), "", "", "", "admin@example.com"]
            )

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["docker", "ps", "-a"]:
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            out = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=None),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                # dirs ok=False, change PIA=False, change VPN=False, Kometa=False,
                # import=False, register external library=True
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[False, False, False, False, False, True],
                ),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
                mock.patch(
                    "mediabox.plex_lib.discover_plex_url",
                    return_value=("http://192.168.1.50:32400", False),
                ),
                mock.patch(
                    "mediabox.immich_lib.wait_for_immich_ready",
                    return_value={"isInitialized": True},
                ),
                mock.patch(
                    "mediabox.immich_lib.ensure_external_library",
                    return_value=("lib-99", True),
                ) as ensure_ext,
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 0)
            self.assertEqual(
                mediabox.env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_PHOTODIR"),
                str(ext_dir.resolve()),
            )
            self.assertEqual(
                mediabox.env_lib.read_env_var(env_path, "COMPOSE_FILE"),
                "docker-compose.yml:docker-compose.immich-external.yml",
            )
            ensure_ext.assert_called_once_with(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "admin-pw",
                exclusion_patterns=mediabox.immich_lib.DEFAULT_EXTERNAL_EXCLUSION_PATTERNS,
            )

    def test_upgrade_aborts_before_stop_when_external_photo_dir_overlaps_photodir(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            media_root = Path(media_tmp)
            photo_dir = media_root / "immich-managed"
            photo_dir.mkdir()
            env_path = self._seed_existing_env()
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n",
                    f"PHOTODIR={photo_dir}\nIMMICH_EXTERNAL_PHOTODIR={photo_dir}\n",
                ),
                encoding="utf-8",
            )
            docker_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                docker_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            err = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                # Keep dirs (invalid overlap already in .env), change PIA=False, change VPN=False,
                # Kometa=False, import=False
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[True, False, False, False, False],
                ),
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("mediabox._configure_post_launch", return_value=0),
                mock.patch("builtins.input", return_value=""),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 1)
            self.assertNotIn(["docker", "compose", "stop"], docker_calls)
            self.assertIn("overlaps", err.getvalue().lower())

    def test_upgrade_validates_mediaroot_enables_overlay_and_notices_legacy_completed(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            base = Path(media_tmp).resolve()
            dl_dir = base / "dl"
            (dl_dir / "completed").mkdir(parents=True)
            photo_dir = base / "immich-managed"
            photo_dir.mkdir()
            valid_media_root = base / "unified"
            env_path = self._seed_existing_env()

            # Invalid MEDIAROOT overlapping PHOTODIR aborts before stopping containers.
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n",
                    f"PHOTODIR={photo_dir}\nMEDIAROOT={photo_dir}\n",
                ),
                encoding="utf-8",
            )
            docker_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                docker_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            err = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=None),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[True, False, False, False, False],
                ),
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("mediabox._configure_post_launch", return_value=0),
                mock.patch("builtins.input", return_value=""),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 1)
            self.assertNotIn(["docker", "compose", "stop"], docker_calls)
            self.assertIn("mediaroot", err.getvalue().lower())

            # Valid MEDIAROOT writes unified overlay into COMPOSE_FILE and prints a non-destructive
            # notice when DLDIR/completed exists.
            env_path.write_text(
                self._seed_existing_env()
                .read_text(encoding="utf-8")
                .replace("DLDIR=/tmp/dl\n", f"DLDIR={dl_dir}\n")
                .replace(
                    "PHOTODIR=/tmp/photos\n",
                    f"PHOTODIR={photo_dir}\nMEDIAROOT={valid_media_root}\n",
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=None),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[True, False, False, False, False],
                ),
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("mediabox._configure_post_launch", return_value=0),
                mock.patch("builtins.input", return_value=""),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                rc2 = mediabox.main()

            self.assertEqual(rc2, 0)
            self.assertEqual(
                mediabox.env_lib.read_env_var(env_path, "MEDIAROOT"),
                str(valid_media_root),
            )
            self.assertEqual(
                mediabox.env_lib.read_env_var(env_path, "COMPOSE_FILE"),
                "docker-compose.yml:docker-compose.unified-media.yml",
            )
            self.assertTrue((dl_dir / "completed").is_dir())
            self.assertTrue((dl_dir / "complete" / "books").is_dir())
            self.assertIn("completed", out.getvalue())

    def test_configure_post_launch_reuses_creds_for_external_library_and_skips_unchanged_prompt(
        self,
    ):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        os.chdir(self.root)

        # Case 1: Fresh provisioning populates immich_creds -> auto-registers external library
        # without re-prompting for email/password.
        inputs = iter(["admin@example.com", "Admin", "kyran"])
        passwords = iter(["immich-pw-123", "immich-pw-123"])
        out = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": False},
            ),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch("mediabox.immich_lib.sign_up_admin"),
            mock.patch(
                "mediabox.immich_lib.login_and_create_homepage_api_key",
                return_value="hp-key-1",
            ),
            mock.patch(
                "mediabox.immich_lib.ensure_external_library",
                return_value=("lib-fresh", True),
            ) as ensure_ext,
            mock.patch(
                "mediabox.subprocess.run",
                return_value=subprocess.CompletedProcess(["docker"], 0, stdout="", stderr=""),
            ),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                False,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(self.root / "ext-photos"),
                previous_external_photo_dir="",
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc, 0)
        ensure_ext.assert_called_once_with(
            "http://192.168.1.50:2283",
            "admin@example.com",
            "immich-pw-123",
            exclusion_patterns=None,
        )

        # Case 2: Subsequent upgrade with HOMEPAGE_VAR_IMMICH_API_KEY already set and
        # unchanged external_photo_dir (even with trailing slash in old .env) does NOT prompt.
        out2 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=AssertionError("should not prompt on unchanged upgrade"),
            ),
            mock.patch("mediabox.immich_lib.ensure_external_library") as ensure_ext2,
            mock.patch("sys.stdout", out2),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc2 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(self.root / "ext-photos"),
                previous_external_photo_dir=f"{self.root / 'ext-photos'}/",
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc2, 0)
        ensure_ext2.assert_not_called()
        self.assertIn("/external-photos", out2.getvalue())

    def test_external_library_auth_failure_ctrl_c_and_lifecycle_transitions(self):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        mediabox.homepage_lib.fill_homepage_env_keys(
            self.root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-set-key"}
        )
        import_src = self.root / "import-batch"
        import_src.mkdir()
        os.chdir(self.root)

        # Case 1: Failed auth during external library registration must NOT cache rejected
        # credentials for a subsequent photo import.
        inputs = iter(["admin@example.com", "good-admin@example.com"])
        passwords = iter(["wrong-pw", "right-pw"])
        err1 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": True},
            ),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch(
                "mediabox.immich_lib.ensure_external_library",
                side_effect=RuntimeError("Immich login failed (HTTP 401)."),
            ),
            mock.patch(
                "mediabox.immich_lib.import_directory_via_cli",
                return_value="kyran",
            ) as import_cli,
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err1),
        ):
            rc1 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(self.root / "ext-new"),
                previous_external_photo_dir="",
                import_source=import_src,
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc1, 0)
        import_cli.assert_called_once()
        self.assertEqual(import_cli.call_args.args[1], "good-admin@example.com")
        self.assertEqual(import_cli.call_args.args[2], "right-pw")

        # Case 2: Ctrl-C during ensure_external_library skips cleanly and returns 0.
        err2 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.immich_lib.wait_for_immich_ready",
                return_value={"isInitialized": True},
            ),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", return_value="admin@example.com"),
            mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
            mock.patch(
                "mediabox.immich_lib.ensure_external_library",
                side_effect=KeyboardInterrupt,
            ),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err2),
        ):
            rc2 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(self.root / "ext-new"),
                previous_external_photo_dir="",
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc2, 0)
        self.assertIn("Skipping Immich external library registration", err2.getvalue())

        # Case 3: Repointing X -> Y warns about offline assets and does not prompt to register.
        out3 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=AssertionError("should not prompt on repoint"),
            ),
            mock.patch("mediabox.immich_lib.ensure_external_library") as ensure_repoint,
            mock.patch("sys.stdout", out3),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc3 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(self.root / "ext-b"),
                previous_external_photo_dir=str(self.root / "ext-a"),
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc3, 0)
        ensure_repoint.assert_not_called()
        self.assertIn("offline", out3.getvalue().lower())
        self.assertIn("External Libraries", out3.getvalue())
        self.assertIn("/data/photos", out3.getvalue())

        # Case 4: Disabling X -> "" prints a notice to remove the orphaned library in Immich UI
        # and notes Syncthing's /data/photos mount was removed.
        out4 = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.immich_lib.ensure_external_library") as ensure_disable,
            mock.patch("sys.stdout", out4),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc4 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir="",
                previous_external_photo_dir=str(self.root / "ext-a"),
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc4, 0)
        ensure_disable.assert_not_called()
        self.assertIn("disabled", out4.getvalue().lower())
        self.assertIn("External Libraries", out4.getvalue())
        self.assertIn("/external-photos", out4.getvalue())
        self.assertIn("/data/photos", out4.getvalue())
        self.assertNotIn("offline", out4.getvalue().lower())

    def test_readme_external_library_compose_and_overlap_docs(self):
        repo_root = Path(__file__).resolve().parent.parent
        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        arch_text = (repo_root / "architecture.md").read_text(encoding="utf-8")
        self.assertNotIn(
            "On hosts without a render node, `mediabox.py` omits `COMPOSE_FILE`",
            readme_text + arch_text,
        )
        setup_section = readme_text.split("Setup prompts", 1)[1].split("Day One", 1)[0]
        self.assertIn("external photo library", setup_section.lower())
        import_section = arch_text.split("### Importing Existing Photos", 1)[1].split("\n### ", 1)[
            0
        ]
        self.assertIn("IMMICH_EXTERNAL_PHOTODIR", import_section)
        ext_section = arch_text.split("### External Photo Library", 1)[1].split("\n### ", 1)[0]
        self.assertIn("COMPOSE_FILE", ext_section)

    def test_main_setup_passes_custom_immich_external_exclusions_from_env(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            media_root = Path(media_tmp)
            photo_dir = media_root / "immich-managed"
            photo_dir.mkdir()
            ext_dir = media_root / "existing-archive"
            ext_dir.mkdir()

            env_path = self._seed_existing_env()
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n",
                    f"PHOTODIR={photo_dir}\n"
                    "IMMICH_EXTERNAL_EXCLUSIONS=**/.private/**,**/drafts/**\n",
                ),
                encoding="utf-8",
            )
            (self.root / "delugevpn" / "config").mkdir(parents=True)
            (self.root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": "", "move_completed": True}),
                encoding="utf-8",
            )
            (self.root / "jackett" / "Jackett").mkdir(parents=True)
            (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
                encoding="utf-8",
            )
            (self.root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                self.root / "homepage", {"HOMEPAGE_VAR_IMMICH_API_KEY": "already-set-key"}
            )

            inputs = iter(
                ["", "", "", "", "", "", "", "", str(ext_dir), "", "", "", "admin@example.com"]
            )

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                if args[:3] == ["docker", "ps", "-a"]:
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=None),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[False, False, False, False, False, True],
                ),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("mediabox.getpass.getpass", return_value="admin-pw"),
                mock.patch(
                    "mediabox.plex_lib.discover_plex_url",
                    return_value=("http://192.168.1.50:32400", False),
                ),
                mock.patch(
                    "mediabox.immich_lib.wait_for_immich_ready",
                    return_value={"isInitialized": True},
                ),
                mock.patch(
                    "mediabox.immich_lib.ensure_external_library",
                    return_value=("lib-custom", True),
                ) as ensure_ext,
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("lib.migrate.subprocess.run", side_effect=fake_run),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 0)
            self.assertEqual(
                mediabox.env_lib.read_env_var(env_path, "IMMICH_EXTERNAL_EXCLUSIONS"),
                "**/.private/**,**/drafts/**",
            )
            ensure_ext.assert_called_once_with(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "admin-pw",
                exclusion_patterns=("**/.private/**", "**/drafts/**"),
            )

    def test_syncthing_compose_overlay_gitignore_and_permissions(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        speedtest_vpn_idx = compose_text.index("    speedtest-vpn:\n")
        syncthing_idx = compose_text.index("    syncthing:\n")
        tautulli_idx = compose_text.index("    tautulli:\n")
        self.assertLess(speedtest_vpn_idx, syncthing_idx)
        self.assertLess(syncthing_idx, tautulli_idx)

        st_block = compose_text[syncthing_idx:tautulli_idx]
        self.assertIn("image: syncthing/syncthing:latest", st_block)
        self.assertIn('user: "${PUID}:${PGID}"', st_block)
        self.assertIn("no-new-privileges:true", st_block)
        self.assertIn("'${IP_ADDRESS}:8384:8384'", st_block)
        self.assertIn("'${IP_ADDRESS}:22000:22000/tcp'", st_block)
        self.assertIn("'${IP_ADDRESS}:22000:22000/udp'", st_block)
        self.assertNotIn(":21027:", st_block)
        self.assertIn("'./syncthing:/var/syncthing'", st_block)
        self.assertIn("'${PHOTODIR}/library:/data/immich-library:ro'", st_block)

        ext_text = (repo_root / "docker-compose.immich-external.yml").read_text(encoding="utf-8")
        self.assertIn("syncthing:", ext_text)
        self.assertIn("'${IMMICH_EXTERNAL_PHOTODIR}:/data/photos:rw'", ext_text)

        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("syncthing", gitignore_lines)
        self.assertIn("syncthing/config", mediabox.SERVICE_DIRS)

        # _resolve_media_directories creates PHOTODIR/library so Docker never creates it as root.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            photo_dir = base / "immich-data"
            resolved = mediabox._resolve_media_directories(
                {
                    "DLDIR": str(base / "dl"),
                    "TVDIR": str(base / "tv"),
                    "MISCDIR": str(base / "misc"),
                    "MOVIEDIR": str(base / "movies"),
                    "MUSICDIR": str(base / "music"),
                    "BOOKDIR": str(base / "books"),
                    "PODCASTDIR": str(base / "podcasts"),
                    "PHOTODIR": str(photo_dir),
                }
            )
            self.assertTrue((Path(resolved["PHOTODIR"]) / "library").is_dir())

        # _warn_container_permissions checks syncthing/config and PHOTODIR/library.
        err = io.StringIO()
        (self.root / "photos" / "library").mkdir(parents=True)
        (self.root / "syncthing" / "config").mkdir(parents=True)
        (self.root / "immich" / "cache").mkdir(parents=True)
        (self.root / "immich" / "model-cache").mkdir(parents=True)
        os.chdir(self.root)
        with (
            mock.patch("mediabox.migrate.check_dir_writable_by_ids", return_value=False),
            mock.patch("sys.stderr", err),
        ):
            mediabox._warn_container_permissions(112, 113, "/tmp/books", str(self.root / "photos"))
        output = err.getvalue()
        self.assertIn("syncthing", output)
        self.assertIn("syncthing/config", output)
        self.assertIn(str(self.root / "photos" / "library"), output)

    def test_configure_post_launch_provisions_syncthing_gui_auth_once_without_leaking(self):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        mediabox.homepage_lib.fill_homepage_env_keys(
            self.root / "homepage",
            {
                "HOMEPAGE_VAR_IMMICH_API_KEY": "already-set",
                "HOMEPAGE_VAR_SYNCTHING_API_KEY": "st-key-secret",
            },
        )
        os.chdir(self.root)

        # Case 1: Unconfigured Syncthing GUI prompts for username + confirmed password.
        passwords = iter(["mismatch-1", "mismatch-2", "syncthing-pw-99", "syncthing-pw-99"])
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "lib.syncthing.wait_for_gui_config",
                return_value={"enabled": True, "user": "", "password": ""},
            ),
            mock.patch("lib.syncthing.ensure_folder", return_value=False),
            mock.patch("lib.syncthing.find_folder_by_path", return_value=None),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", return_value="kyran"),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch("lib.syncthing.set_gui_credentials") as set_creds,
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                False,
                112,
                113,
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc, 0)
        set_creds.assert_called_once_with(
            "http://192.168.1.50:8384",
            "st-key-secret",
            "kyran",
            "syncthing-pw-99",
        )
        combined = out.getvalue() + err.getvalue()
        self.assertNotIn("syncthing-pw-99", combined)
        self.assertNotIn("st-key-secret", combined)

        # Case 2: Already-configured Syncthing GUI skips prompting silently.
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "lib.syncthing.wait_for_gui_config",
                return_value={"enabled": True, "user": "kyran", "password": "$2a$10$hash"},
            ),
            mock.patch("lib.syncthing.ensure_folder", return_value=False),
            mock.patch("lib.syncthing.find_folder_by_path", return_value=None),
            mock.patch(
                "mediabox.sys_lib.prompt_yes_no",
                side_effect=AssertionError("should not prompt when auth already set"),
            ),
            mock.patch("lib.syncthing.set_gui_credentials") as set_creds2,
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc2 = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                True,
                112,
                113,
                prompt_import_if_unset=False,
            )
        self.assertEqual(rc2, 0)
        set_creds2.assert_not_called()

    def test_syncthing_config_tightens_world_bits_handles_duplicate_env_and_warns_when_missing(
        self,
    ):
        # f6: syncthing/config strips world bits (0o007) even when already group-writable (2775).
        os.chdir(self.root)
        photo_dir = self.root / "photos"
        (photo_dir / "library").mkdir(parents=True)
        (self.root / "immich" / "cache").mkdir(parents=True)
        (self.root / "immich" / "model-cache").mkdir(parents=True)
        st_cfg = self.root / "syncthing" / "config"
        st_cfg.mkdir(parents=True)
        os.chmod(st_cfg, 0o2775)
        mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
        self.assertEqual(stat.S_IMODE(st_cfg.stat().st_mode) & 0o007, 0)

        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        (self.root / "homepage" / ".env").write_text(
            "HOMEPAGE_VAR_IMMICH_API_KEY=already-set\n"
            "HOMEPAGE_VAR_SYNCTHING_API_KEY=\n"
            "HOMEPAGE_VAR_SYNCTHING_API_KEY=hand-edited-st-key\n",
            encoding="utf-8",
        )

        # c1: duplicate blank + non-empty HOMEPAGE_VAR_SYNCTHING_API_KEY still uses hand-edited key.
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "lib.syncthing.wait_for_gui_config",
                return_value={"enabled": True, "user": "kyran", "password": "$2a$10$hash"},
            ) as wait_gui,
            mock.patch("lib.syncthing.ensure_folder", return_value=False),
            mock.patch("lib.syncthing.find_folder_by_path", return_value=None),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50", "mediabox", "secret", True, 112, 113, prompt_import_if_unset=False
            )
        self.assertEqual(rc, 0)
        wait_gui.assert_called_once_with(
            "http://192.168.1.50:8384", "hand-edited-st-key", timeout=5.0
        )

        # f1: missing Syncthing API key prints a clear warning pointing to Settings -> GUI.
        (self.root / "homepage" / ".env").write_text(
            "HOMEPAGE_VAR_IMMICH_API_KEY=already-set\nHOMEPAGE_VAR_SYNCTHING_API_KEY=\n",
            encoding="utf-8",
        )
        err_missing = io.StringIO()
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "lib.discovery.discover_service_api_keys",
                return_value=discovery.DiscoveryResult(keys={}, warnings=[]),
            ),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err_missing),
        ):
            rc2 = mediabox._configure_post_launch(
                "192.168.1.50", "mediabox", "secret", True, 112, 113, prompt_import_if_unset=False
            )
        self.assertEqual(rc2, 0)
        self.assertIn("8384", err_missing.getvalue())
        self.assertIn("Settings -> GUI", err_missing.getvalue())

    def test_upgrade_preflights_empty_unchanged_photodir_before_stop(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            media_root = Path(media_tmp)
            empty_mount = media_root / "unmounted-photodir"
            empty_mount.mkdir()
            env_path = self._seed_existing_env()
            env_path.write_text(
                env_path.read_text(encoding="utf-8").replace(
                    "PHOTODIR=/tmp/photos\n", f"PHOTODIR={empty_mount}\n"
                ),
                encoding="utf-8",
            )
            pg_dir = self.root / "immich" / "postgres"
            pg_dir.mkdir(parents=True)
            (pg_dir / "PG_VERSION").write_text("19\n", encoding="utf-8")

            docker_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                docker_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            err = io.StringIO()
            with (
                mock.patch.object(mediabox, "REPO_ROOT", self.root),
                mock.patch("mediabox.os.geteuid", return_value=1000),
                mock.patch(
                    "mediabox.sys_lib.get_user_ids", return_value=(os.getuid(), os.getgid())
                ),
                mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
                mock.patch(
                    "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                    return_value=("192.168.1.50", "192.168.1.0/24"),
                ),
                mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                # dirs ok=True, PIA=False, VPN=False, Kometa=False, import=False,
                # continue on empty PHOTODIR=False
                mock.patch(
                    "mediabox.sys_lib.prompt_yes_no",
                    side_effect=[True, False, False, False, False, False],
                ),
                mock.patch("mediabox.vpn_lib.configure_pia_wireguard"),
                mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                mock.patch("mediabox._configure_post_launch", return_value=0),
                mock.patch("builtins.input", return_value=""),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                rc = mediabox.main()

            self.assertEqual(rc, 1)
            self.assertNotIn(["docker", "compose", "stop"], docker_calls)
            self.assertEqual(list(empty_mount.iterdir()), [])
            self.assertIn("unmounted", err.getvalue().lower())

            # PermissionError on a valid 0700 mediabox-owned PHOTODIR must NOT abort.
            with mock.patch("mediabox.os.scandir", side_effect=PermissionError("denied")):
                self.assertTrue(
                    mediabox._check_unchanged_immich_photodir_mounted(
                        str(empty_mount), str(empty_mount), postgres_dir=pg_dir
                    )
                )

    def test_docs_cover_syncthing_coupling_bridge_addresses_and_architecture_md(self):
        repo_root = Path(__file__).resolve().parent.parent
        agents_text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("architecture.md", agents_text)
        self.assertIn("/data/immich-library:ro", agents_text)
        self.assertIn("/data/photos:rw", agents_text)

        arch_text = (repo_root / "architecture.md").read_text(encoding="utf-8")
        st_arch = arch_text.split("## Syncthing", 1)[1]
        self.assertIn("does not forward LAN UDP broadcasts", st_arch)
        self.assertIn("2770", st_arch)
        self.assertIn("tcp://<IP_ADDRESS>:22000", st_arch)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        setup_section = readme_text.split("### Setup prompts", 1)[1].split("### ", 1)[0]
        self.assertIn("syncthing", setup_section.lower())

    def test_configure_post_launch_provisions_syncthing_folders_before_gui_auth_and_seeds_stignore(
        self,
    ):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        mediabox.homepage_lib.fill_homepage_env_keys(
            self.root / "homepage",
            {
                "HOMEPAGE_VAR_IMMICH_API_KEY": "already-set",
                "HOMEPAGE_VAR_SYNCTHING_API_KEY": "st-key-auto",
            },
        )
        ext_photos = self.root / "ext-photos"
        ext_photos.mkdir()
        os.chdir(self.root)

        events: list[str] = []
        folder_calls: list[dict[str, object]] = []

        def fake_ensure_folder(*args, **kwargs):
            events.append(f"folder:{kwargs['folder_id']}")
            folder_calls.append(dict(kwargs))
            return True

        def fake_set_creds(*args, **kwargs):
            events.append("set_gui_credentials")

        out = io.StringIO()
        passwords = iter(["st-pw-1", "st-pw-1"])
        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch(
                "lib.syncthing.wait_for_gui_config",
                return_value={"enabled": True, "user": "", "password": ""},
            ),
            mock.patch(
                "lib.syncthing.ensure_folder",
                side_effect=fake_ensure_folder,
            ),
            mock.patch(
                "lib.syncthing.get_system_status",
                return_value={
                    "myID": "CS7GN2D-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"
                },
            ),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("builtins.input", return_value="kyran"),
            mock.patch("mediabox.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch("lib.syncthing.set_gui_credentials", side_effect=fake_set_creds),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                False,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(ext_photos),
                previous_external_photo_dir=str(ext_photos),
                prompt_import_if_unset=False,
            )

        self.assertEqual(rc, 0)
        self.assertTrue((ext_photos / ".stignore").is_file())
        self.assertEqual(
            events,
            ["folder:immich-library", "folder:external-photos", "set_gui_credentials"],
        )
        self.assertEqual(folder_calls[0]["path"], "/data/immich-library")
        self.assertEqual(folder_calls[0]["folder_type"], "sendonly")
        self.assertEqual(folder_calls[0]["marker_name"], ".immich")
        self.assertEqual(folder_calls[1]["path"], "/data/photos")
        self.assertEqual(folder_calls[1]["folder_type"], "sendreceive")
        self.assertEqual(folder_calls[1]["staggered_max_age_days"], 90)
        self.assertIn("CS7GN2D-AAAAAAA", out.getvalue())

    def test_syncthing_provisioning_gates_photos_on_stignore_warns_nondefault_id_and_orders_after_immich(
        self,
    ):
        (self.root / "delugevpn" / "config").mkdir(parents=True)
        (self.root / "delugevpn" / "config" / "core.conf").write_text(
            json.dumps({"allow_remote": True, "listen_interface": ""}),
            encoding="utf-8",
        )
        (self.root / "jackett" / "Jackett").mkdir(parents=True)
        (self.root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
            json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}),
            encoding="utf-8",
        )
        (self.root / "homepage").mkdir()
        mediabox.homepage_lib.ensure_homepage_env(self.root / "homepage")
        mediabox.homepage_lib.fill_homepage_env_keys(
            self.root / "homepage",
            {"HOMEPAGE_VAR_SYNCTHING_API_KEY": "st-key-auto"},
        )
        ext_photos = self.root / "ext-photos"
        ext_photos.mkdir()
        os.chdir(self.root)

        # f2: if ensure_stignore raises, external-photos MUST NOT be registered.
        # c1: existing folder with non-default ID prints notice with --immich-folder-id.
        # f12: Syncthing provisioning runs AFTER Immich readiness check on fresh install.
        events: list[str] = []
        folder_ids_registered: list[str] = []
        out = io.StringIO()
        err = io.StringIO()

        def fake_immich_ready(*_args, **_kwargs):
            events.append("immich_ready")
            return {"isInitialized": True}

        def fake_ensure_folder(*_args, **kwargs):
            events.append(f"st_folder:{kwargs['folder_id']}")
            folder_ids_registered.append(str(kwargs["folder_id"]))
            return False

        with (
            mock.patch.object(mediabox, "REPO_ROOT", self.root),
            mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
            mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 5.0),
            mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 5.0),
            mock.patch("mediabox._docker_service_cmd"),
            mock.patch(
                "mediabox.plex_lib.discover_plex_url",
                return_value=("http://192.168.1.50:32400", False),
            ),
            mock.patch("mediabox.immich_lib.wait_for_immich_ready", side_effect=fake_immich_ready),
            mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=False),
            mock.patch(
                "lib.syncthing.wait_for_gui_config",
                return_value={"enabled": True, "user": "kyran", "password": "$2a$10$hash"},
            ),
            mock.patch(
                "lib.syncthing.ensure_stignore",
                side_effect=RuntimeError("Refusing symlink .stignore"),
            ),
            mock.patch("lib.syncthing.ensure_folder", side_effect=fake_ensure_folder),
            mock.patch(
                "lib.syncthing.find_folder_by_path",
                return_value={"id": "rand1-23456", "path": "/data/immich-library"},
            ),
            mock.patch("sys.stdout", out),
            mock.patch("sys.stderr", err),
        ):
            rc = mediabox._configure_post_launch(
                "192.168.1.50",
                "mediabox",
                "secret",
                False,
                112,
                113,
                photo_dir=str(self.root / "immich-managed"),
                external_photo_dir=str(ext_photos),
                previous_external_photo_dir=str(ext_photos),
                prompt_import_if_unset=False,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(folder_ids_registered, ["immich-library"])
        self.assertLess(events.index("immich_ready"), events.index("st_folder:immich-library"))
        combined = out.getvalue() + err.getvalue()
        self.assertIn("rand1-23456", combined)
        self.assertIn("--immich-folder-id", combined)


class TestChangeVpnMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.orig_cwd = Path.cwd()
        self.enterContext(mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0))
        self.enterContext(mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 0.0))

    def tearDown(self):
        os.chdir(self.orig_cwd)
        self.tmp.cleanup()

    def test_rejects_root_and_missing_prerequisites(self):
        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=0),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(change_vpn.main(), 1)

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(change_vpn.main(), 1)

    def test_provisions_wireguard_for_selected_region_before_recreate(self):
        env_path = self.root / ".env"
        env_path.write_text(
            "PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n",
            encoding="utf-8",
        )
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")

        events: list[str] = []
        calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:4] == ["docker", "compose", "up", "-d"]:
                events.append("recreate")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch("change_vpn.vpn_lib.select_vpn_region", return_value="Switzerland"),
            mock.patch.object(
                change_vpn.vpn_lib,
                "configure_pia_wireguard",
                side_effect=lambda *args: events.append("provision"),
            ) as provision,
        ):
            rc = change_vpn.main()

        self.assertEqual(rc, 0)
        provision.assert_called_once_with(Path("gluetun"), "p1234567", "secretpass", "Switzerland")
        self.assertEqual(events, ["provision", "recreate"])

    def test_returns_zero_on_cancelled_region_selection(self):
        (self.root / ".env").write_text(
            "PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n",
            encoding="utf-8",
        )
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")

        calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch("change_vpn.vpn_lib.select_vpn_region", return_value=None),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
            mock.patch("sys.stdout", io.StringIO()),
        ):
            rc = change_vpn.main()

        self.assertEqual(rc, 0)
        provision.assert_not_called()
        self.assertEqual(calls, [["docker", "compose", "version"]])

    def test_fails_when_pia_credentials_missing_from_env(self):
        env_path = self.root / ".env"
        env_path.write_text("VPN_REGION=AU Sydney\n", encoding="utf-8")
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")

        calls: list[list[str]] = []
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch("change_vpn.vpn_lib.select_vpn_region", return_value="Switzerland"),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
            mock.patch("sys.stderr", err),
        ):
            rc = change_vpn.main()

        self.assertEqual(rc, 1)
        provision.assert_not_called()
        self.assertEqual(calls, [["docker", "compose", "version"]])
        self.assertIn("PIA credentials are missing", err.getvalue())
        self.assertEqual(env_path.read_text(encoding="utf-8"), "VPN_REGION=AU Sydney\n")

    def test_fails_without_modifying_env_when_wireguard_provisioning_fails(self):
        env_path = self.root / ".env"
        original_env = (
            "PIAUNAME=p1234567\nPIAPASS=secretpass\n"
            "VPN_REGION=AU Sydney\nVPN_REMOTE=old.privacy.network\n"
        )
        env_path.write_text(original_env, encoding="utf-8")
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")

        calls: list[list[str]] = []
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch("change_vpn.vpn_lib.select_vpn_region", return_value="Switzerland"),
            mock.patch.object(
                change_vpn.vpn_lib,
                "configure_pia_wireguard",
                side_effect=RuntimeError("endpoint unreachable"),
            ),
            mock.patch("sys.stderr", err),
        ):
            rc = change_vpn.main()

        self.assertEqual(rc, 1)
        self.assertEqual(calls, [["docker", "compose", "version"]])
        self.assertIn("endpoint unreachable", err.getvalue())
        self.assertEqual(env_path.read_text(encoding="utf-8"), original_env)

    def test_updates_env_removes_vpn_remote_and_recreates_vpn_services(self):
        env_path = self.root / ".env"
        env_path.write_text(
            "PIAUNAME=p1234567\nPIAPASS=secretpass\n"
            "VPN_REGION=AU Sydney\nVPN_REMOTE=old.privacy.network\n",
            encoding="utf-8",
        )
        os.chmod(env_path, 0o644)
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")

        calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch("change_vpn.vpn_lib.select_vpn_region", return_value="Switzerland"),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard"),
        ):
            rc = change_vpn.main()

        self.assertEqual(rc, 0)
        self.assertEqual(
            calls[-1],
            [
                "docker",
                "compose",
                "up",
                "-d",
                "--force-recreate",
                "gluetun",
                "deluge",
                "sabnzbd",
                "speedtest-vpn",
            ],
        )
        content = env_path.read_text(encoding="utf-8")
        self.assertIn("VPN_REGION=Switzerland", content)
        self.assertNotIn("VPN_REMOTE=", content)
        self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)

    def _seed_change_vpn_state(self, env_text: str) -> Path:
        env_path = self.root / ".env"
        env_path.write_text(env_text, encoding="utf-8")
        for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("ok\n", encoding="utf-8")
        return env_path

    def test_refresh_mode_reprovisions_current_region_without_prompting(self):
        env_path = self._seed_change_vpn_state(
            "PIAUNAME=p1234567\nPIAPASS=secretpass\n"
            "VPN_REGION=AU Sydney\nVPN_REMOTE=old.privacy.network\n"
        )
        calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch(
                "change_vpn.vpn_lib.select_vpn_region",
                side_effect=AssertionError("must not prompt in --refresh mode"),
            ),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
            mock.patch("sys.stdout", io.StringIO()),
        ):
            rc = change_vpn.main(["--refresh"])

        self.assertEqual(rc, 0)
        provision.assert_called_once_with(Path("gluetun"), "p1234567", "secretpass", "AU Sydney")
        self.assertEqual(
            calls[-1],
            [
                "docker",
                "compose",
                "up",
                "-d",
                "--force-recreate",
                "gluetun",
                "deluge",
                "sabnzbd",
                "speedtest-vpn",
            ],
        )
        self.assertNotIn("VPN_REMOTE=", env_path.read_text(encoding="utf-8"))

    def test_refresh_mode_fails_on_missing_or_invalid_vpn_region(self):
        for env_text in (
            "PIAUNAME=p1234567\nPIAPASS=secretpass\n",
            "PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=Switzerland,Netherlands\n",
        ):
            self._seed_change_vpn_state(env_text)
            calls: list[list[str]] = []
            err = io.StringIO()

            def fake_run(
                args: list[str], _calls: list[list[str]] = calls, **_kwargs
            ) -> subprocess.CompletedProcess[str]:
                _calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with (
                mock.patch.object(change_vpn, "REPO_ROOT", self.root),
                mock.patch("change_vpn.os.geteuid", return_value=1000),
                mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
                mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
                mock.patch("sys.stderr", err),
            ):
                rc = change_vpn.main(["--refresh"])

            self.assertEqual(rc, 1)
            provision.assert_not_called()
            self.assertEqual(calls, [["docker", "compose", "version"]])
            self.assertIn("VPN_REGION", err.getvalue())

    def test_if_unhealthy_skips_when_gluetun_healthy_starting_or_stopped(self):
        self._seed_change_vpn_state("PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n")
        cases = [
            subprocess.CompletedProcess(["docker"], 0, stdout="running:healthy\n", stderr=""),
            subprocess.CompletedProcess(["docker"], 0, stdout="running:starting\n", stderr=""),
            subprocess.CompletedProcess(["docker"], 0, stdout="exited:unhealthy\n", stderr=""),
            subprocess.CompletedProcess(
                ["docker"], 1, stdout="", stderr="Error: No such object: gluetun\n"
            ),
        ]
        for inspect_result in cases:
            calls: list[list[str]] = []

            def fake_run(
                args: list[str],
                _res=inspect_result,
                _calls: list[list[str]] = calls,
                **_kwargs,
            ) -> subprocess.CompletedProcess[str]:
                _calls.append(args)
                if args[:2] == ["docker", "inspect"]:
                    return _res
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with (
                mock.patch.object(change_vpn, "REPO_ROOT", self.root),
                mock.patch("change_vpn.os.geteuid", return_value=1000),
                mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
                mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
                mock.patch("sys.stdout", io.StringIO()),
            ):
                rc = change_vpn.main(["--if-unhealthy"])

            self.assertEqual(rc, 0)
            provision.assert_not_called()
            self.assertFalse(any(c[:3] == ["docker", "compose", "up"] for c in calls))

    def test_if_unhealthy_refreshes_when_gluetun_running_unhealthy(self):
        self._seed_change_vpn_state("PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n")
        calls: list[list[str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(args, 0, stdout="running:unhealthy\n", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
            mock.patch("sys.stdout", io.StringIO()),
        ):
            rc = change_vpn.main(["--if-unhealthy"])

        self.assertEqual(rc, 0)
        provision.assert_called_once_with(Path("gluetun"), "p1234567", "secretpass", "AU Sydney")
        self.assertEqual(
            calls[-1],
            [
                "docker",
                "compose",
                "up",
                "-d",
                "--force-recreate",
                "gluetun",
                "deluge",
                "sabnzbd",
                "speedtest-vpn",
            ],
        )

    def test_if_unhealthy_returns_error_on_docker_daemon_failure(self):
        self._seed_change_vpn_state("PIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n")
        err = io.StringIO()

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="Cannot connect to the Docker daemon\n"
                )
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            mock.patch.object(change_vpn, "REPO_ROOT", self.root),
            mock.patch("change_vpn.os.geteuid", return_value=1000),
            mock.patch("change_vpn.subprocess.run", side_effect=fake_run),
            mock.patch.object(change_vpn.vpn_lib, "configure_pia_wireguard") as provision,
            mock.patch("sys.stderr", err),
        ):
            rc = change_vpn.main(["--if-unhealthy"])

        self.assertEqual(rc, 1)
        provision.assert_not_called()
        self.assertIn("Docker daemon", err.getvalue())


class TestPhase1SecurityHardening(unittest.TestCase):
    def _service_block(self, compose_text: str, service_name: str) -> str:
        marker = f"\n    {service_name}:\n"
        self.assertIn(marker, compose_text, f"Service '{service_name}' missing from compose file")
        after = compose_text.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def _network_block(self, compose_text: str, network_name: str) -> str:
        networks_section = compose_text.split("\nnetworks:\n", 1)[1]
        marker = f"    {network_name}:\n"
        self.assertIn(marker, networks_section, f"Network '{network_name}' missing")
        after = networks_section.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_dockerproxy_isolated_on_internal_network_and_glances_uses_proxy(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        proxy_block = self._service_block(compose_text, "dockerproxy")
        self.assertNotIn("ports:", proxy_block)
        self.assertNotIn("network_mode:", proxy_block)
        self.assertIn("        networks:\n            - dockerproxy", proxy_block)
        self.assertIn("CONTAINERS=1", proxy_block)
        self.assertIn("INFO=1", proxy_block)
        self.assertIn("VERSION=1", proxy_block)
        self.assertIn("POST=0", proxy_block)
        self.assertIn("no-new-privileges:true", proxy_block)

        homepage_block = self._service_block(compose_text, "homepage")
        self.assertNotIn("network_mode:", homepage_block)
        self.assertIn("- mediabox", homepage_block)
        self.assertIn("- dockerproxy", homepage_block)

        glances_block = self._service_block(compose_text, "glances")
        self.assertNotIn("network_mode:", glances_block)
        self.assertNotIn("/var/run/docker.sock", glances_block)
        self.assertIn("DOCKER_HOST=tcp://dockerproxy:2375", glances_block)
        self.assertIn("- mediabox", glances_block)
        self.assertIn("- dockerproxy", glances_block)

        proxy_net_block = self._network_block(compose_text, "dockerproxy")
        self.assertIn("internal: true", proxy_net_block)

    def test_syncthing_excluded_from_wud_and_gluetun_firewall_uses_container_port_80(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        syncthing_block = self._service_block(compose_text, "syncthing")
        self.assertIn("wud.watch=true", syncthing_block)
        self.assertIn("wud.trigger.exclude=dockercompose.local", syncthing_block)

        gluetun_block = self._service_block(compose_text, "gluetun")
        self.assertIn("FIREWALL_INPUT_PORTS=8112,8118,58846,8080,8090,80", gluetun_block)
        self.assertNotIn("FIREWALL_INPUT_PORTS=8112,8118,58846,8080,8090,8766", gluetun_block)

    def test_non_s6_services_set_non_root_and_no_new_privileges(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        abs_block = self._service_block(compose_text, "audiobookshelf")
        self.assertIn('user: "${PUID}:${PGID}"', abs_block)
        self.assertIn("no-new-privileges:true", abs_block)
        self.assertIn("- PORT=13378", abs_block)
        self.assertIn("${IP_ADDRESS}:13378:13378", abs_block)

        for service in ("metube", "kometa", "flaresolverr"):
            with self.subTest(service=service):
                block = self._service_block(compose_text, service)
                self.assertIn("no-new-privileges:true", block)

    def test_warn_container_permissions_detects_legacy_unwritable_audiobookshelf_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            abs_dir = root / "audiobookshelf"
            (abs_dir / "metadata").mkdir(parents=True)
            db_file = abs_dir / "absdatabase.sqlite"
            db_file.write_text("sqlite", encoding="utf-8")
            books_dir = root / "books"
            (books_dir / "Audio Books").mkdir(parents=True)
            podcast_dir = root / "pod's casts"
            podcast_dir.mkdir()
            photo_dir = root / "photos"
            photo_dir.mkdir()

            st = abs_dir.stat()
            os.chmod(abs_dir, 0o775)
            os.chmod(abs_dir / "metadata", 0o775)
            os.chmod(db_file, 0o644)
            os.chmod(books_dir / "Audio Books", 0o775)
            os.chmod(podcast_dir, 0o755)
            os.chmod(photo_dir, 0o775)

            err = io.StringIO()
            os.chdir(root)
            try:
                with mock.patch("sys.stderr", err):
                    mediabox._warn_container_permissions(
                        st.st_uid + 1,
                        st.st_gid,
                        str(books_dir),
                        str(photo_dir),
                        podcast_dir=str(podcast_dir),
                    )
            finally:
                os.chdir(orig)

            output = err.getvalue()
            self.assertIn("audiobookshelf", output)
            self.assertIn(f"sudo chown -R {st.st_uid + 1}:{st.st_gid} audiobookshelf", output)
            # Single quotes in PODCASTDIR must be shell-escaped via shlex.quote.
            self.assertIn("pod'\"'\"'s casts", output)

            # Truncated tree scan emits a warning rather than silently assuming writability.
            err_trunc = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch(
                        "mediabox.migrate.check_tree_writable_by_ids",
                        return_value=(True, True),
                    ),
                    mock.patch("sys.stderr", err_trunc),
                ):
                    mediabox._warn_container_permissions(
                        st.st_uid + 1,
                        st.st_gid,
                        str(books_dir),
                        str(photo_dir),
                    )
            finally:
                os.chdir(orig)
            self.assertIn("audiobookshelf", err_trunc.getvalue())
            self.assertIn("entries", err_trunc.getvalue().lower())

    def test_ci_enables_ruff_security_rules_and_gitleaks_secret_scan(self):
        repo_root = Path(__file__).resolve().parent.parent
        ruff_text = (repo_root / "ruff.toml").read_text(encoding="utf-8")
        self.assertIn('"S"', ruff_text)

        # Dagger's Ci.tests excludes .dagger/ from its source mount; verify when running on host.
        ci_path = repo_root / ".dagger" / "modules" / "ci" / "src" / "ci" / "__init__.py"
        if ci_path.is_file():
            ci_text = ci_path.read_text(encoding="utf-8")
            self.assertIn("ghcr.io/gitleaks/gitleaks", ci_text)
            self.assertIn("@check\n    @function\n    async def secret_scan", ci_text)
            self.assertIn("secret_scan_source", ci_text)


class TestPhase2StorageAndHardlinks(unittest.TestCase):
    def test_resolve_media_directories_creates_complete_and_preserves_existing_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            dl_dir = base / "downloads"
            legacy_completed = dl_dir / "completed"
            legacy_completed.mkdir(parents=True)
            legacy_file = legacy_completed / "existing.mkv"
            legacy_file.write_text("keep", encoding="utf-8")
            media_root = base / "data"

            resolved = mediabox._resolve_media_directories(
                {
                    "DLDIR": str(dl_dir),
                    "TVDIR": str(base / "tv"),
                    "MISCDIR": str(base / "misc"),
                    "MOVIEDIR": str(base / "movies"),
                    "MUSICDIR": str(base / "music"),
                    "BOOKDIR": str(base / "books"),
                    "PODCASTDIR": str(base / "podcasts"),
                    "PHOTODIR": str(base / "photos"),
                    "IMMICH_EXTERNAL_PHOTODIR": "",
                    "MEDIAROOT": str(media_root),
                }
            )
            self.assertTrue((Path(resolved["DLDIR"]) / "complete").is_dir())
            self.assertTrue((Path(resolved["DLDIR"]) / "complete" / "books").is_dir())
            self.assertTrue((Path(resolved["DLDIR"]) / "incomplete").is_dir())
            # Pre-existing completed/ and its files must be preserved untouched.
            self.assertTrue(legacy_file.is_file())

            # Fresh DLDIR must not create a legacy completed/ directory.
            fresh_dl = base / "fresh-dl"
            mediabox._resolve_media_directories(
                {
                    "DLDIR": str(fresh_dl),
                    "TVDIR": str(base / "tv"),
                    "MISCDIR": str(base / "misc"),
                    "MOVIEDIR": str(base / "movies"),
                    "MUSICDIR": str(base / "music"),
                    "BOOKDIR": str(base / "books"),
                    "PODCASTDIR": str(base / "podcasts"),
                    "PHOTODIR": str(base / "photos"),
                    "IMMICH_EXTERNAL_PHOTODIR": "",
                    "MEDIAROOT": "",
                }
            )
            self.assertTrue((fresh_dl / "complete").is_dir())
            self.assertTrue((fresh_dl / "complete" / "books").is_dir())
            self.assertTrue((fresh_dl / "incomplete").is_dir())
            self.assertFalse((fresh_dl / "completed").exists())

            # Unified MEDIAROOT creates TRaSH Guides subfolders.
            for sub in (
                "torrents",
                "usenet/complete",
                "usenet/incomplete",
                "media/movies",
                "media/tv",
                "media/music",
                "media/books",
            ):
                with self.subTest(subdir=sub):
                    self.assertTrue((media_root / sub).is_dir())

    def _service_block(self, compose_text: str, service_name: str) -> str:
        marker = f"\n    {service_name}:\n"
        self.assertIn(marker, compose_text, f"Service '{service_name}' missing from compose file")
        after = compose_text.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_docker_compose_unified_media_overlay_mounts_mediaroot_at_data(self):
        repo_root = Path(__file__).resolve().parent.parent
        overlay_path = repo_root / "docker-compose.unified-media.yml"
        self.assertTrue(overlay_path.is_file(), "docker-compose.unified-media.yml missing")
        overlay_text = overlay_path.read_text(encoding="utf-8")

        for service in (
            "deluge",
            "jackett",
            "lazylibrarian",
            "lidarr",
            "plex",
            "radarr",
            "sabnzbd",
            "sonarr",
        ):
            with self.subTest(service=service):
                block = self._service_block(overlay_text, service)
                self.assertIn("${MEDIAROOT}:/data", block)

        for excluded in ("immich-server", "syncthing", "audiobookshelf"):
            self.assertNotIn(f"\n    {excluded}:\n", overlay_text)

    def test_resolve_compose_file_manages_unified_media_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_dri = root / "no-dri"
            render_dri = root / "dri-render"
            render_dri.mkdir()
            (render_dri / "renderD128").write_text("", encoding="utf-8")
            override_missing = root / "no-override.yml"
            override_present = root / "docker-compose.override.yml"
            override_present.write_text("services: {}\n", encoding="utf-8")

            self.assertEqual(
                mediabox._resolve_compose_file(
                    None,
                    None,
                    media_root="/mnt/data",
                    dri_path=missing_dri,
                    override_path=override_missing,
                ),
                "docker-compose.yml:docker-compose.unified-media.yml",
            )
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    external_photo_dir="/mnt/photos",
                    media_root="/mnt/data",
                    dri_path=render_dri,
                    override_path=override_present,
                ),
                "docker-compose.yml:docker-compose.vaapi.yml:"
                "docker-compose.immich-external.yml:"
                "docker-compose.unified-media.yml:docker-compose.override.yml",
            )
            self.assertIsNone(
                mediabox._resolve_compose_file(
                    None,
                    None,
                    existing_compose_file="docker-compose.yml:docker-compose.unified-media.yml",
                    media_root="",
                    dri_path=missing_dri,
                    override_path=override_missing,
                )
            )
            self.assertEqual(
                mediabox._resolve_compose_file(
                    109,
                    44,
                    existing_compose_file=(
                        "docker-compose.yml:docker-compose.vaapi.yml:"
                        "docker-compose.unified-media.yml:docker-compose.override.yml"
                    ),
                    media_root="",
                    dri_path=render_dri,
                    override_path=override_present,
                ),
                "docker-compose.yml:docker-compose.vaapi.yml:docker-compose.override.yml",
            )

    def test_warn_container_permissions_checks_download_complete_and_mediaroot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            dl_dir = root / "dl"
            (dl_dir / "complete" / "books").mkdir(parents=True)
            (dl_dir / "incomplete").mkdir(parents=True)
            media_root = root / "media-root"
            media_root.mkdir()
            books_dir = root / "books"
            (books_dir / "Audio Books").mkdir(parents=True)
            photo_dir = root / "photos"
            photo_dir.mkdir()
            err = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch("mediabox.migrate.check_dir_writable_by_ids", return_value=False),
                    mock.patch("sys.stderr", err),
                ):
                    mediabox._warn_container_permissions(
                        112,
                        113,
                        str(books_dir),
                        str(photo_dir),
                        dl_dir=str(dl_dir),
                        media_root=str(media_root),
                    )
            finally:
                os.chdir(orig)
            output = err.getvalue()
            self.assertIn(str(dl_dir / "complete"), output)
            self.assertIn(str(dl_dir / "complete" / "books"), output)
            self.assertIn(str(media_root), output)

    def test_prompt_media_directories_handles_mediaroot_validation_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            photo_dir = base / "immich-data"
            photo_dir.mkdir()
            media_root = base / "unified-data"
            link_dir = base / "link-data"
            link_dir.symlink_to(photo_dir)
            existing = {
                "DLDIR": str(base / "dl"),
                "TVDIR": str(base / "tv"),
                "MISCDIR": str(base / "misc"),
                "MOVIEDIR": str(base / "movies"),
                "MUSICDIR": str(base / "music"),
                "BOOKDIR": str(base / "books"),
                "PODCASTDIR": str(base / "podcasts"),
                "PHOTODIR": str(photo_dir),
                "IMMICH_EXTERNAL_PHOTODIR": "",
                "MEDIAROOT": "",
            }
            # Keep first 9 dirs; reject overlap with PHOTODIR, symlink, and '/', then accept media_root.
            inputs = iter(
                [
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    str(photo_dir),
                    str(link_dir),
                    "/",
                    str(media_root),
                    "",
                ]
            )
            err = io.StringIO()
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(result["MEDIAROOT"], str(media_root))
            self.assertIn("overlaps", err.getvalue().lower())

            # Typing 'none' clears a previously configured MEDIAROOT.
            existing["MEDIAROOT"] = str(media_root)
            clear_inputs = iter(["", "", "", "", "", "", "", "", "", "none", ""])
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(clear_inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                cleared = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(cleared["MEDIAROOT"], "")

    def test_ci_and_agents_validate_unified_media_overlay(self):
        repo_root = Path(__file__).resolve().parent.parent
        agents_text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
        setup_section = agents_text.split("## Setup", 1)[1]
        self.assertIn('"docker-compose.unified-media.yml"', setup_section)
        self.assertIn("-f docker-compose.unified-media.yml", setup_section)

        ci_path = repo_root / ".dagger" / "modules" / "ci" / "src" / "ci" / "__init__.py"
        if ci_path.is_file():
            ci_text = ci_path.read_text(encoding="utf-8")
            self.assertIn("docker-compose.unified-media.yml", ci_text)
            self.assertIn("MEDIAROOT=", ci_text)


class TestPhase2ComposeHygiene(unittest.TestCase):
    def _parse_services(self, compose_text: str) -> list[tuple[str, str]]:
        """Return ordered (service_name, block_text) pairs for active services."""
        services_body = compose_text.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
        services: list[tuple[str, str]] = []
        current_name: str | None = None
        current_lines: list[str] = []
        for line in services_body.splitlines():
            if (
                line.startswith("    ")
                and not line.startswith("        ")
                and not line.lstrip().startswith("#")
                and line.rstrip().endswith(":")
            ):
                if current_name is not None:
                    services.append((current_name, "\n".join(current_lines)))
                current_name = line.strip()[:-1]
                current_lines = []
            elif current_name is not None:
                current_lines.append(line)
        if current_name is not None:
            services.append((current_name, "\n".join(current_lines)))
        return services

    def test_vaapi_overlay_passes_dri_and_gpu_groups_to_plex(self):
        repo_root = Path(__file__).resolve().parent.parent
        base_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        base_services = dict(self._parse_services(base_text))
        self.assertNotIn("/dev/dri", base_services["plex"])
        self.assertNotIn("group_add:", base_services["plex"])

        vaapi_text = (repo_root / "docker-compose.vaapi.yml").read_text(encoding="utf-8")
        self.assertIn("\n    plex:\n", vaapi_text)
        plex_vaapi_block = vaapi_text.split("\n    plex:\n", 1)[1]
        self.assertIn("/dev/dri:/dev/dri", plex_vaapi_block)
        self.assertIn("${RENDERGRP}", plex_vaapi_block)
        self.assertIn("${VIDEOGRP}", plex_vaapi_block)

    def test_compose_defines_log_rotation_anchor_and_memory_limit_knobs(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        self.assertIn("x-logging: &default-logging", compose_text)
        self.assertIn("driver: json-file", compose_text)
        self.assertIn('max-size: "10m"', compose_text)
        self.assertIn('max-file: "3"', compose_text)

        services = self._parse_services(compose_text)
        self.assertGreater(len(services), 20)
        for name, block in services:
            with self.subTest(service=name):
                self.assertIn("logging: *default-logging", block)

        service_map = dict(services)
        self.assertIn(
            "mem_limit: ${IMMICH_ML_MEM_LIMIT:-0}", service_map["immich-machine-learning"]
        )
        self.assertIn("mem_limit: ${PLEX_MEM_LIMIT:-0}", service_map["plex"])

    def test_bridge_services_use_named_mediabox_network(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        networks_section = compose_text.split("\nnetworks:\n", 1)[1]
        self.assertIn("\n    mediabox:\n", f"\n{networks_section}")

        services = dict(self._parse_services(compose_text))
        for name, block in services.items():
            with self.subTest(service=name):
                self.assertNotIn('network_mode: "bridge"', block)
                self.assertNotIn("- default", block)

        self.assertIn('network_mode: "host"', services["plex"])
        for vpn_client in ("deluge", "sabnzbd", "speedtest-vpn"):
            self.assertIn('network_mode: "service:gluetun"', services[vpn_client])
        self.assertIn("        networks:\n            - dockerproxy", services["dockerproxy"])
        self.assertNotIn("- mediabox", services["dockerproxy"])

        for immich_svc in (
            "immich-machine-learning",
            "immich-postgres",
            "immich-redis",
            "immich-server",
        ):
            self.assertIn("- immich", services[immich_svc])
            self.assertNotIn("- mediabox", services[immich_svc])

        for dual_net_svc in ("dozzle", "glances", "homepage"):
            self.assertIn("- mediabox", services[dual_net_svc])
            self.assertIn("- dockerproxy", services[dual_net_svc])

        mediabox_only = set(services) - {
            "plex",
            "deluge",
            "sabnzbd",
            "speedtest-vpn",
            "dockerproxy",
            "beszel-agent",
            "immich-machine-learning",
            "immich-postgres",
            "immich-redis",
            "immich-server",
            "dozzle",
            "glances",
            "homepage",
        }
        for name in sorted(mediabox_only):
            with self.subTest(mediabox_service=name):
                self.assertIn("- mediabox", services[name])
                self.assertNotIn("network_mode:", services[name])

    def test_images_timezones_alphabetical_order_and_obsolete_prep_assets(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        services = self._parse_services(compose_text)
        names = [name for name, _ in services]
        self.assertEqual(names, sorted(names), "docker-compose.yml services are not alphabetical")

        for name, block in services:
            with self.subTest(service=name):
                image_lines = [
                    line.strip() for line in block.splitlines() if line.strip().startswith("image:")
                ]
                self.assertEqual(len(image_lines), 1)
                image = image_lines[0].split("image:", 1)[1].strip()
                self.assertFalse(
                    image.startswith("linuxserver/"),
                    f"{name} should use lscr.io/linuxserver/... instead of {image}",
                )
                self.assertIn(":", image, f"{name} image '{image}' must specify an explicit tag")
                self.assertTrue(
                    "TZ=${TZ}" in block or "TZ: ${TZ}" in block,
                    f"{name} must set TZ=${{TZ}}",
                )
                self.assertIn("/etc/localtime:/etc/localtime:ro", block)

        self.assertIn("image: kometateam/kometa:latest", dict(services)["kometa"])
        for lsio in (
            "jackett",
            "lazylibrarian",
            "lidarr",
            "radarr",
            "sonarr",
            "speedtest",
            "speedtest-vpn",
        ):
            self.assertIn("image: lscr.io/linuxserver/", dict(services)[lsio])

        # Obsolete Homer/Muximux welcome page and 21 retired icons removed; active & planned kept.
        self.assertFalse((repo_root / "prep" / "mediaboxconfig.html").exists())
        icons_dir = repo_root / "prep" / "icons"
        for removed in (
            "adminer.png",
            "couchpotato.png",
            "duplicati.png",
            "emby.png",
            "favicon-16x16.png",
            "favicon-32x32.png",
            "filebrowser.png",
            "headphones.png",
            "icon-any.png",
            "icon-any.svg",
            "icon-maskable.png",
            "librespeed.png",
            "minio.png",
            "nzbget.png",
            "nzbhydra.png",
            "ombi.png",
            "overseerr.png",
            "requestrr.png",
            "sickchill.png",
            "tdarr.png",
            "tubesync.png",
            "youtubedl.png",
        ):
            self.assertFalse(
                (icons_dir / removed).exists(), f"Obsolete icon {removed} still exists"
            )
        for kept in (
            "kometa-quickstart.webp",
            "deluge.png",
            "dozzle.png",
            "glances.png",
            "jackett.png",
            "jellyfin.png",
            "lidarr.png",
            "plex.png",
            "portainer.png",
            "prowlarr.png",
            "radarr.png",
            "sabnzbd.png",
            "sonarr.png",
            "tautulli.png",
        ):
            self.assertTrue((icons_dir / kept).is_file(), f"Expected icon {kept} missing")

    def test_phase2_review_fixes_external_overlap_subdir_perms_deluge_and_docs(self):
        repo_root = Path(__file__).resolve().parent.parent

        # architecture.md and overlay document deluge/sabnzbd /data replacement & overmounts.
        arch_text = (repo_root / "architecture.md").read_text(encoding="utf-8")
        self.assertIn("replaces", arch_text.lower())
        self.assertNotIn("allowing gradual migration", arch_text)
        overlay_text = (repo_root / "docker-compose.unified-media.yml").read_text(encoding="utf-8")
        self.assertIn("replaces", overlay_text.lower())

        # _prompt_media_directories rejects MEDIAROOT overlapping IMMICH_EXTERNAL_PHOTODIR.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            photo_dir = base / "immich-data"
            photo_dir.mkdir()
            ext_dir = base / "external-photos"
            ext_dir.mkdir()
            good_root = base / "unified-data"
            existing = {
                "DLDIR": str(base / "dl"),
                "TVDIR": str(base / "tv"),
                "MISCDIR": str(base / "misc"),
                "MOVIEDIR": str(base / "movies"),
                "MUSICDIR": str(base / "music"),
                "BOOKDIR": str(base / "books"),
                "PODCASTDIR": str(base / "podcasts"),
                "PHOTODIR": str(photo_dir),
                "IMMICH_EXTERNAL_PHOTODIR": str(ext_dir),
                "MEDIAROOT": "",
            }
            inputs = iter(["", "", "", "", "", "", "", "", "", str(ext_dir), str(good_root), ""])
            err = io.StringIO()
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(result["MEDIAROOT"], str(good_root))
            self.assertIn("overlaps", err.getvalue().lower())

            # _warn_container_permissions catches unwritable UNIFIED_MEDIA_SUBDIRS and
            # intermediate parents (usenet, media) even when top-level MEDIAROOT is writable.
            media_root = base / "writable-root"
            for sub in mediabox.migrate.UNIFIED_MEDIA_SUBDIRS:
                (media_root / sub).mkdir(parents=True, exist_ok=True)
            os.chmod(media_root, 0o777)
            for rel in ("usenet", "media", *mediabox.migrate.UNIFIED_MEDIA_SUBDIRS):
                os.chmod(media_root / rel, 0o755)
            books_dir = base / "books"
            (books_dir / "Audio Books").mkdir(parents=True, exist_ok=True)
            os.chmod(books_dir / "Audio Books", 0o777)
            os.chmod(photo_dir, 0o777)
            err_perms = io.StringIO()
            orig = Path.cwd()
            os.chdir(base)
            try:
                with mock.patch("sys.stderr", err_perms):
                    mediabox._warn_container_permissions(
                        os.getuid() + 1,
                        os.getgid() + 1,
                        str(books_dir),
                        str(photo_dir),
                        media_root=str(media_root),
                    )
            finally:
                os.chdir(orig)
            perm_output = err_perms.getvalue()
            self.assertIn(str(media_root / "torrents"), perm_output)
            self.assertIn(str(media_root / "usenet"), perm_output)
            self.assertIn(str(media_root / "media"), perm_output)

        # AGENTS.md documents new per-service Compose invariants and Plex VAAPI.
        agents_text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("logging: *default-logging", agents_text)
        self.assertIn("networks: [mediabox]", agents_text)
        self.assertIn("lscr.io/linuxserver/", agents_text)
        self.assertIn("immich-server` and `plex`", agents_text)


class TestPhase3MonitoringAndLogs(unittest.TestCase):
    def _service_block(self, compose_text: str, service_name: str) -> str:
        marker = f"\n    {service_name}:\n"
        self.assertIn(marker, compose_text, f"Service '{service_name}' missing from compose file")
        after = compose_text.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_netdata_retired_and_beszel_dozzle_hardened_via_dockerproxy(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        # Netdata is retired from Compose, prep/services.yaml, and icons, and in LEGACY_CONTAINERS.
        self.assertNotIn("\n    netdata:\n", compose_text)
        self.assertIn("netdata", mediabox.migrate.LEGACY_CONTAINERS)
        self.assertFalse((repo_root / "prep" / "icons" / "netdata.png").exists())

        # dockerproxy exposes read-only EVENTS and PING for Dozzle and Beszel Agent.
        proxy_block = self._service_block(compose_text, "dockerproxy")
        self.assertIn("EVENTS=1", proxy_block)
        self.assertIn("PING=1", proxy_block)
        self.assertIn("POST=0", proxy_block)

        # Beszel hub: non-root, no-new-privileges, LAN-bound port 8091:8090, mediabox network.
        beszel_block = self._service_block(compose_text, "beszel")
        self.assertIn("image: henrygd/beszel:latest", beszel_block)
        self.assertIn('user: "${PUID}:${PGID}"', beszel_block)
        self.assertIn("no-new-privileges:true", beszel_block)
        self.assertIn("'${IP_ADDRESS}:8091:8090'", beszel_block)
        self.assertIn("'./beszel/data:/beszel_data'", beszel_block)
        self.assertIn("'./beszel/socket:/beszel_socket'", beszel_block)
        self.assertNotIn("/var/run/docker.sock", beszel_block)

        # Beszel agent: non-root, no-new-privileges, internal dockerproxy only, no docker.sock,
        # no beszel/data mount (keeps private key isolated), Unix socket + beszel/.env.
        agent_block = self._service_block(compose_text, "beszel-agent")
        self.assertIn("image: henrygd/beszel-agent:latest", agent_block)
        self.assertIn('user: "${PUID}:${PGID}"', agent_block)
        self.assertIn("no-new-privileges:true", agent_block)
        self.assertIn("        networks:\n            - dockerproxy", agent_block)
        self.assertNotIn("- mediabox", agent_block)
        self.assertNotIn("ports:", agent_block)
        self.assertNotIn("/var/run/docker.sock", agent_block)
        self.assertNotIn("./beszel/data", agent_block)
        self.assertIn("DOCKER_HOST=tcp://dockerproxy:2375", agent_block)
        self.assertIn("LISTEN=/beszel_socket/beszel.sock", agent_block)
        self.assertIn("'./beszel/.env'", agent_block)

        # Dozzle: non-root, no-new-privileges, LAN-bound port 8888:8080, dockerproxy + mediabox.
        dozzle_block = self._service_block(compose_text, "dozzle")
        self.assertIn("image: amir20/dozzle:latest", dozzle_block)
        self.assertIn('user: "${PUID}:${PGID}"', dozzle_block)
        self.assertIn("no-new-privileges:true", dozzle_block)
        self.assertIn("'${IP_ADDRESS}:8888:8080'", dozzle_block)
        self.assertIn("DOCKER_HOST=tcp://dockerproxy:2375", dozzle_block)
        self.assertIn("DOZZLE_NO_ANALYTICS=true", dozzle_block)
        self.assertNotIn("/var/run/docker.sock", dozzle_block)

        # Five-file service sync: SERVICE_DIRS, .gitignore, prep/services.yaml, README.md, CI.
        for rel in ("beszel/agent", "beszel/data", "beszel/socket", "dozzle"):
            self.assertIn(rel, mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("beszel", gitignore_lines)
        self.assertIn("dozzle", gitignore_lines)
        services_yaml = (repo_root / "prep" / "services.yaml").read_text(encoding="utf-8")
        self.assertNotIn("container: netdata", services_yaml)
        self.assertIn("container: beszel", services_yaml)
        self.assertIn("type: beszel", services_yaml)
        self.assertIn("{{HOMEPAGE_VAR_BESZEL_USERNAME}}", services_yaml)
        self.assertIn("{{HOMEPAGE_VAR_BESZEL_PASSWORD}}", services_yaml)
        self.assertIn("container: dozzle", services_yaml)
        self.assertIn("http://locip:8091", services_yaml)
        self.assertIn("http://locip:8888", services_yaml)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("Beszel", readme_text)
        self.assertIn("Dozzle", readme_text)
        self.assertNotIn("[NetData", readme_text)

        ci_path = repo_root / ".dagger" / "modules" / "ci" / "src" / "ci" / "__init__.py"
        if ci_path.is_file():
            self.assertIn("beszel/.env", ci_path.read_text(encoding="utf-8"))

    def test_post_launch_derives_beszel_pubkey_and_recreates_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.env_lib.ensure_beszel_env(root / "beszel")
            (root / "beszel" / "data" / "id_ed25519").write_text(
                "synthetic-private-key", encoding="utf-8"
            )
            pubkey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBeszelHubKey"

            compose_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 5.0),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch.object(
                        mediabox.provision_lib,
                        "derive_beszel_public_key_from_container",
                        return_value=pubkey,
                    ) as derive_key,
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            derive_key.assert_called_once_with()
            self.assertEqual(mediabox.env_lib.read_env_var(root / "beszel" / ".env", "KEY"), pubkey)
            self.assertIn(
                ["docker", "compose", "up", "-d", "--force-recreate", "beszel-agent"],
                compose_calls,
            )


class TestPhase3AlertingAndUptime(unittest.TestCase):
    def _service_block(self, compose_text: str, service_name: str) -> str:
        marker = f"\n    {service_name}:\n"
        self.assertIn(marker, compose_text, f"Service '{service_name}' missing from compose file")
        after = compose_text.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_ntfy_and_uptime_kuma_services_hardened_and_synced_across_five_files(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        # ntfy: non-root, no-new-privileges, deny-all auth, LAN-bound port 2586:8080, mediabox net.
        ntfy_block = self._service_block(compose_text, "ntfy")
        self.assertIn("image: binwiederhier/ntfy:latest", ntfy_block)
        self.assertIn('user: "${PUID}:${PGID}"', ntfy_block)
        self.assertIn("no-new-privileges:true", ntfy_block)
        self.assertIn("'${IP_ADDRESS}:2586:8080'", ntfy_block)
        self.assertIn("NTFY_LISTEN_HTTP=:8080", ntfy_block)
        self.assertIn("NTFY_AUTH_FILE=/var/lib/ntfy/user.db", ntfy_block)
        self.assertIn("NTFY_AUTH_DEFAULT_ACCESS=deny-all", ntfy_block)
        self.assertIn("NTFY_ENABLE_LOGIN=true", ntfy_block)
        self.assertIn("'./ntfy/data:/var/lib/ntfy'", ntfy_block)
        self.assertIn("'./ntfy/cache:/var/cache/ntfy'", ntfy_block)
        self.assertNotIn("/var/run/docker.sock", ntfy_block)

        # uptime-kuma: rootless v2, non-root PUID:PGID, no-new-privileges, LAN port 3001:3001.
        kuma_block = self._service_block(compose_text, "uptime-kuma")
        self.assertIn("image: louislam/uptime-kuma:2-rootless", kuma_block)
        self.assertIn('user: "${PUID}:${PGID}"', kuma_block)
        self.assertIn("no-new-privileges:true", kuma_block)
        self.assertIn("'${IP_ADDRESS}:3001:3001'", kuma_block)
        self.assertIn("'./uptime-kuma:/app/data'", kuma_block)
        self.assertNotIn("/var/run/docker.sock", kuma_block)
        self.assertNotIn("- dockerproxy", kuma_block)

        # Five-file service sync: SERVICE_DIRS, .gitignore, prep/services.yaml, README.md, docs.
        for rel in ("ntfy/cache", "ntfy/data", "uptime-kuma"):
            self.assertIn(rel, mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("ntfy", gitignore_lines)
        self.assertIn("uptime-kuma", gitignore_lines)

        services_yaml = (repo_root / "prep" / "services.yaml").read_text(encoding="utf-8")
        self.assertIn("container: ntfy", services_yaml)
        self.assertIn("http://locip:2586", services_yaml)
        self.assertIn("container: uptime-kuma", services_yaml)
        self.assertIn("http://locip:3001", services_yaml)
        self.assertIn("type: uptimekuma", services_yaml)
        self.assertIn("{{HOMEPAGE_VAR_UPTIME_KUMA_SLUG}}", services_yaml)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("ntfy", readme_text)
        self.assertIn("Uptime Kuma", readme_text)
        self.assertIn("ntfy://:", readme_text)

    def test_post_launch_provisions_ntfy_token_and_wires_wud_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.env_lib.ensure_wud_env(root / "wud")
            mediabox.env_lib.ensure_ntfy_env(root / "ntfy")
            (root / "ntfy" / "data" / "user.db").write_text("sqlite", encoding="utf-8")

            compose_calls: list[list[str]] = []

            def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                compose_calls.append(args)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch.object(notify_lib, "wait_for_ntfy_ready", return_value=True),
                    mock.patch.object(
                        notify_lib,
                        "provision_ntfy_auth",
                        return_value=("mediabox", "tk_provisioned999"),
                    ) as provision,
                    mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=False),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            provision.assert_called_once_with(Path("ntfy"))
            self.assertEqual(
                mediabox.env_lib.read_env_var(
                    root / "wud" / ".env", "WUD_TRIGGER_NTFY_LOCAL_TOPIC"
                ),
                "mediabox",
            )
            self.assertEqual(
                mediabox.env_lib.read_env_var(
                    root / "wud" / ".env", "WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN"
                ),
                "tk_provisioned999",
            )
            self.assertIn(
                ["docker", "compose", "up", "-d", "--force-recreate", "wud"],
                compose_calls,
            )

    def test_change_vpn_if_unhealthy_sends_ntfy_alert_only_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / ".env").write_text(
                "IP_ADDRESS=192.168.1.50\nPIAUNAME=p1234567\nPIAPASS=secretpass\nVPN_REGION=AU Sydney\n",
                encoding="utf-8",
            )
            for rel in ("gluetun/.env", "gluetun/deluge.env", "gluetun/auth/config.toml"):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("ok\n", encoding="utf-8")

            def fake_run_unhealthy(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                if args[:2] == ["docker", "inspect"]:
                    return subprocess.CompletedProcess(
                        args, 0, stdout="running:unhealthy\n", stderr=""
                    )
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            os.chdir(root)
            try:
                with (
                    mock.patch.object(change_vpn, "REPO_ROOT", root),
                    mock.patch("change_vpn.os.geteuid", return_value=1000),
                    mock.patch("change_vpn.subprocess.run", side_effect=fake_run_unhealthy),
                    mock.patch.object(
                        change_vpn.vpn_lib,
                        "configure_pia_wireguard",
                        side_effect=RuntimeError("PIA API timeout"),
                    ),
                    mock.patch.object(change_vpn.notify_lib, "send_ntfy_alert") as send_alert,
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = change_vpn.main(["--if-unhealthy"])
                self.assertEqual(rc, 1)
                send_alert.assert_called_once()
                title, message = send_alert.call_args.args[:2]
                self.assertIn("Gluetun", title)
                self.assertIn("PIA API timeout", message)
                self.assertNotIn("secretpass", message)

                # Healthy check exits 0 and does not send an alert.
                def fake_run_healthy(
                    args: list[str], **_kwargs
                ) -> subprocess.CompletedProcess[str]:
                    if args[:2] == ["docker", "inspect"]:
                        return subprocess.CompletedProcess(
                            args, 0, stdout="running:healthy\n", stderr=""
                        )
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

                with (
                    mock.patch.object(change_vpn, "REPO_ROOT", root),
                    mock.patch("change_vpn.os.geteuid", return_value=1000),
                    mock.patch("change_vpn.subprocess.run", side_effect=fake_run_healthy),
                    mock.patch.object(change_vpn.notify_lib, "send_ntfy_alert") as send_alert,
                    mock.patch("sys.stdout", io.StringIO()),
                ):
                    rc_ok = change_vpn.main(["--if-unhealthy"])
                self.assertEqual(rc_ok, 0)
                send_alert.assert_not_called()
            finally:
                os.chdir(orig)


class TestPhase3Backrest(unittest.TestCase):
    def _service_block(self, compose_text: str, service_name: str) -> str:
        marker = f"\n    {service_name}:\n"
        self.assertIn(marker, compose_text, f"Service '{service_name}' missing from compose file")
        after = compose_text.split(marker, 1)[1]
        lines: list[str] = []
        for line in after.splitlines():
            if line and not line.startswith("        ") and not line.startswith("    #"):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_backrest_service_overlay_hardening_and_five_file_sync(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

        block = self._service_block(compose_text, "backrest")
        self.assertIn("image: garethgeorge/backrest:latest", block)
        self.assertIn('user: "${PUID}:${PGID}"', block)
        self.assertIn("no-new-privileges:true", block)
        self.assertIn("wud.watch=true", block)
        self.assertIn("wud.trigger.exclude=dockercompose.local", block)
        self.assertIn("BACKREST_PORT=0.0.0.0:9898", block)
        self.assertIn("BACKREST_DATA=/data", block)
        self.assertIn("BACKREST_CONFIG=/config/config.json", block)
        self.assertIn("XDG_CACHE_HOME=/cache", block)
        self.assertIn("'${IP_ADDRESS}:9898:9898'", block)
        self.assertIn("'./backrest/data:/data'", block)
        self.assertIn("'./backrest/config:/config'", block)
        self.assertIn("'./backrest/cache:/cache'", block)
        self.assertIn("'${PHOTODIR}/backups:/userdata/immich-backups:ro'", block)
        self.assertNotIn("/var/run/docker.sock", block)
        self.assertNotIn("- dockerproxy", block)

        overlay_path = repo_root / "docker-compose.backrest-repos.yml"
        self.assertTrue(overlay_path.is_file(), "docker-compose.backrest-repos.yml missing")
        overlay_text = overlay_path.read_text(encoding="utf-8")
        self.assertIn("${BACKREST_REPOS_DIR}:/repos:rw", overlay_text)

        self.assertIn("BACKREST_REPOS_DIR", mediabox.env_lib.MANAGED_ENV_KEYS)
        for rel in ("backrest/cache", "backrest/config", "backrest/data"):
            self.assertIn(rel, mediabox.SERVICE_DIRS)

        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("backrest", gitignore_lines)

        services_yaml = (repo_root / "prep" / "services.yaml").read_text(encoding="utf-8")
        self.assertIn("container: backrest", services_yaml)
        self.assertIn("http://locip:9898", services_yaml)

        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        self.assertIn("Backrest", readme_text)
        self.assertIn("9898", readme_text)

        agents_text = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
        setup_section = agents_text.split("## Setup", 1)[1]
        self.assertIn('"docker-compose.backrest-repos.yml"', setup_section)
        self.assertIn("-f docker-compose.backrest-repos.yml", setup_section)

        ci_path = repo_root / ".dagger" / "modules" / "ci" / "src" / "ci" / "__init__.py"
        if ci_path.is_file():
            ci_text = ci_path.read_text(encoding="utf-8")
            self.assertIn("docker-compose.backrest-repos.yml", ci_text)
            self.assertIn("BACKREST_REPOS_DIR=", ci_text)

    def test_resolve_compose_file_toggles_backrest_overlay_and_keeps_override_last(self):
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "docker-compose.override.yml"
            override.write_text("services: {}\n", encoding="utf-8")

            enabled = mediabox._resolve_compose_file(
                None,
                None,
                backrest_repos_dir="/mnt/nas/restic-repos",
                override_path=override,
                dri_path=Path(tmp) / "no-dri",
            )
            self.assertEqual(
                enabled,
                "docker-compose.yml:docker-compose.backrest-repos.yml:docker-compose.override.yml",
            )

            disabled = mediabox._resolve_compose_file(
                None,
                None,
                existing_compose_file=(
                    "docker-compose.yml:docker-compose.backrest-repos.yml:"
                    "docker-compose.custom.yml:docker-compose.override.yml"
                ),
                backrest_repos_dir="",
                override_path=override,
                dri_path=Path(tmp) / "no-dri",
            )
            self.assertEqual(
                disabled,
                "docker-compose.yml:docker-compose.custom.yml:docker-compose.override.yml",
            )

    def test_prompt_media_directories_handles_backrest_repos_validation_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            photo_dir = base / "immich-data"
            photo_dir.mkdir()
            repos_dir = base / "restic-repos"
            repos_dir.mkdir()
            link_dir = base / "repos-link"
            link_dir.symlink_to(repos_dir)
            existing = {
                "DLDIR": str(base / "dl"),
                "TVDIR": str(base / "tv"),
                "MISCDIR": str(base / "misc"),
                "MOVIEDIR": str(base / "movies"),
                "MUSICDIR": str(base / "music"),
                "BOOKDIR": str(base / "books"),
                "PODCASTDIR": str(base / "podcasts"),
                "PHOTODIR": str(photo_dir),
                "IMMICH_EXTERNAL_PHOTODIR": "",
                "MEDIAROOT": "",
                "BACKREST_REPOS_DIR": "",
            }
            # Keep first 10 dirs; reject overlap with PHOTODIR and symlink, then accept repos_dir.
            inputs = iter(
                [
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    str(photo_dir),
                    str(link_dir),
                    str(repos_dir),
                ]
            )
            err = io.StringIO()
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err),
            ):
                result = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(result["BACKREST_REPOS_DIR"], str(repos_dir))
            self.assertIn("overlaps", err.getvalue().lower())

            # Typing 'none' clears a previously configured BACKREST_REPOS_DIR.
            existing["BACKREST_REPOS_DIR"] = str(repos_dir)
            clear_inputs = iter(["", "", "", "", "", "", "", "", "", "", "none"])
            with (
                mock.patch("builtins.input", side_effect=lambda _p="": next(clear_inputs)),
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                cleared = mediabox._prompt_media_directories(existing=existing)
            self.assertEqual(cleared["BACKREST_REPOS_DIR"], "")

    def test_backrest_permissions_tighten_private_dirs_and_warn_on_unwritable_repos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            photo_dir = root / "photos"
            photo_dir.mkdir()
            books_dir = root / "books"
            (books_dir / "Audio Books").mkdir(parents=True)
            repos_dir = root / "restic-repos"
            repos_dir.mkdir()
            os.chmod(repos_dir, 0o755)
            for rel in ("backrest/cache", "backrest/config", "backrest/data"):
                p = root / rel
                p.mkdir(parents=True)
                os.chmod(p, 0o777)

            os.chdir(root)
            try:
                mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
                self.assertEqual(
                    stat.S_IMODE((root / "backrest" / "cache").stat().st_mode) & 0o007, 0
                )
                self.assertEqual(
                    stat.S_IMODE((root / "backrest" / "config").stat().st_mode) & 0o007, 0
                )
                self.assertEqual(
                    stat.S_IMODE((root / "backrest" / "data").stat().st_mode) & 0o007, 0
                )
                self.assertTrue((photo_dir / "backups").is_dir())

                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    mediabox._warn_container_permissions(
                        os.getuid() + 1,
                        os.getgid() + 1,
                        str(books_dir),
                        str(photo_dir),
                        backrest_repos_dir=str(repos_dir),
                    )
                self.assertIn(str(repos_dir), err.getvalue())
                self.assertIn("backrest", err.getvalue().lower())
            finally:
                os.chdir(orig)


class TestPhase3ReviewFixes(unittest.TestCase):
    def test_unchanged_backrest_repos_dir_unmounted_prompts_before_stop_and_skips_mkdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            missing_dir = base / "nas-unmounted"
            empty_dir = base / "nas-empty"
            empty_dir.mkdir()
            populated_dir = base / "nas-mounted"
            populated_dir.mkdir()
            (populated_dir / "config").write_text("restic", encoding="utf-8")

            # Missing unchanged BACKREST_REPOS_DIR warns, prompts default=False, and returns False.
            err_missing = io.StringIO()
            with (
                mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=False) as prompt,
                mock.patch("sys.stderr", err_missing),
            ):
                self.assertFalse(
                    mediabox._check_unchanged_backrest_repos_mounted(
                        str(missing_dir), str(missing_dir)
                    )
                )
            prompt.assert_called_once()
            self.assertEqual(prompt.call_args.kwargs.get("default"), False)
            self.assertIn(str(missing_dir), err_missing.getvalue())

            # Empty unchanged BACKREST_REPOS_DIR warns, prompts default=False, and returns False.
            err_empty = io.StringIO()
            with (
                mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=False) as prompt,
                mock.patch("sys.stderr", err_empty),
            ):
                self.assertFalse(
                    mediabox._check_unchanged_backrest_repos_mounted(str(empty_dir), str(empty_dir))
                )
            prompt.assert_called_once()
            self.assertEqual(prompt.call_args.kwargs.get("default"), False)
            self.assertIn(str(empty_dir), err_empty.getvalue())

            # Populated unchanged BACKREST_REPOS_DIR returns True without prompting.
            with mock.patch("mediabox.sys_lib.prompt_yes_no") as prompt:
                self.assertTrue(
                    mediabox._check_unchanged_backrest_repos_mounted(
                        str(populated_dir), str(populated_dir)
                    )
                )
            prompt.assert_not_called()

            # _resolve_media_directories skips creating missing unchanged BACKREST_REPOS_DIR.
            dirs = {
                "DLDIR": str(base / "dl"),
                "TVDIR": str(base / "tv"),
                "MISCDIR": str(base / "misc"),
                "MOVIEDIR": str(base / "movies"),
                "MUSICDIR": str(base / "music"),
                "BOOKDIR": str(base / "books"),
                "PODCASTDIR": str(base / "podcasts"),
                "PHOTODIR": str(base / "photos"),
                "IMMICH_EXTERNAL_PHOTODIR": "",
                "MEDIAROOT": "",
                "BACKREST_REPOS_DIR": str(missing_dir),
            }
            mediabox._resolve_media_directories(dirs, skip_backrest_mkdir=True)
            self.assertFalse(missing_dir.exists())

    def test_prepare_permissions_strips_world_bits_on_cache_and_socket_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            photo_dir = root / "photos"
            photo_dir.mkdir()
            targets = (
                root / "ntfy" / "cache",
                root / "backrest" / "cache",
                root / "beszel" / "socket",
            )
            for path in targets:
                path.mkdir(parents=True)
                os.chmod(path, 0o777)

            os.chdir(root)
            try:
                mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
                for path in targets:
                    with self.subTest(path=str(path.relative_to(root))):
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o007, 0)
            finally:
                os.chdir(orig)

    def test_post_launch_warns_on_beszel_and_ntfy_wait_timeouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.env_lib.ensure_beszel_env(root / "beszel")
            mediabox.env_lib.ensure_ntfy_env(root / "ntfy")

            def fake_wait(path: Path, **_kwargs) -> bool:
                return path.name in ("core.conf", "ServerConfig.json")

            err = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 1.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 1.0),
                    mock.patch.object(mediabox.vpn_lib, "wait_for_file", side_effect=fake_wait),
                    mock.patch.object(notify_lib, "wait_for_ntfy_ready", return_value=False),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            stderr = err.getvalue()
            self.assertIn("id_ed25519", stderr)
            self.assertIn("beszel-agent", stderr)
            self.assertIn("/v1/health", stderr)
            self.assertIn("ntfy", stderr)

    def test_docs_and_compose_comments_list_backrest_exclusion_and_dockerproxy_clients(self):
        repo_root = Path(__file__).resolve().parent.parent
        readme_text = (repo_root / "README.md").read_text(encoding="utf-8")
        wud_section = readme_text.split("### WUD", 1)[1].split("### ", 1)[0]
        self.assertIn("backrest", wud_section)

        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        networks_section = compose_text.split("\nnetworks:\n", 1)[1]
        proxy_comment = networks_section.split("    dockerproxy:\n", 1)[0]
        self.assertIn("Beszel Agent", proxy_comment)
        self.assertIn("Dozzle", proxy_comment)


class TestPhase3GuidedAlertingAndBackrest(unittest.TestCase):
    def test_post_launch_polls_ntfy_health_wires_servarr_and_prints_guided_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                root / "homepage",
                {
                    "HOMEPAGE_VAR_SONARR_API_KEY": "sonarr-key",
                    "HOMEPAGE_VAR_RADARR_API_KEY": "radarr-key",
                },
            )
            mediabox.env_lib.ensure_wud_env(root / "wud")
            mediabox.env_lib.ensure_ntfy_env(root / "ntfy")
            admin_pw = mediabox.env_lib.read_env_var(root / "ntfy" / ".env", "NTFY_ADMIN_PASSWORD")
            assert admin_pw is not None

            restic_repos = root / "restic-repos"
            laptop_repo = restic_repos / "laptop"
            (laptop_repo / "data").mkdir(parents=True)
            (laptop_repo / "keys").mkdir()
            (laptop_repo / "config").write_text("cfg", encoding="utf-8")

            out = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch.object(
                        notify_lib, "wait_for_ntfy_ready", return_value=True
                    ) as wait_ready,
                    mock.patch.object(
                        notify_lib,
                        "provision_ntfy_auth",
                        return_value=("mediabox", "tk_pub999"),
                    ),
                    mock.patch.object(
                        notify_lib,
                        "ensure_servarr_ntfy_notification",
                        return_value=True,
                    ) as wire_servarr,
                    mock.patch.object(
                        notify_lib, "send_ntfy_alert", return_value=True
                    ) as send_test,
                    mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=True),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50",
                        "mediabox",
                        "secret",
                        True,
                        os.getuid(),
                        os.getgid(),
                        backrest_repos_dir=str(restic_repos),
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            wait_ready.assert_called_once_with("http://192.168.1.50:2586", timeout=5.0)
            self.assertEqual(wire_servarr.call_count, 2)
            wired_targets = {(call.args[0], call.args[1]) for call in wire_servarr.call_args_list}
            self.assertEqual(
                wired_targets,
                {
                    ("http://192.168.1.50:8989", "sonarr-key"),
                    ("http://192.168.1.50:7878", "radarr-key"),
                },
            )
            send_test.assert_called_once()
            stdout = out.getvalue()
            for expected in (
                "http://192.168.1.50:2586",
                "ntfy/.env",
                "tailscale serve",
                "NTFY_UPSTREAM_BASE_URL",
                "change_vpn.sh --if-unhealthy",
                "/repos/laptop",
            ):
                self.assertIn(expected, stdout)
            self.assertNotIn("tk_pub999", stdout)
            self.assertNotIn(admin_pw, stdout)


class TestPhase4ProwlarrSideBySide(unittest.TestCase):
    def test_compose_gitignore_and_service_dirs_include_prowlarr_alongside_jackett(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("\n    jackett:\n", compose_text)
        self.assertIn("\n    prowlarr:\n", compose_text)

        portainer_idx = compose_text.index("\n    portainer:\n")
        prowlarr_idx = compose_text.index("\n    prowlarr:\n")
        radarr_idx = compose_text.index("\n    radarr:\n")
        self.assertLess(portainer_idx, prowlarr_idx)
        self.assertLess(prowlarr_idx, radarr_idx)

        block = compose_text[prowlarr_idx:radarr_idx]
        for expected in (
            "image: lscr.io/linuxserver/prowlarr:latest",
            "container_name: prowlarr",
            "logging: *default-logging",
            "- mediabox",
            "'${IP_ADDRESS}:9696:9696'",
            "PUID=${PUID}",
            "PGID=${PGID}",
            "TZ=${TZ}",
            "'./prowlarr:/config'",
            "'/etc/localtime:/etc/localtime:ro'",
        ):
            self.assertIn(expected, block)

        self.assertIn("prowlarr", mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("jackett", gitignore_lines)
        self.assertIn("prowlarr", gitignore_lines)

    def test_post_launch_wires_prowlarr_ntfy_and_prints_jackett_migration_checklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett" / "Indexers").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett" / "Indexers" / "1337x.json").write_text(
                "{}", encoding="utf-8"
            )
            (root / "jackett" / "Jackett" / "Indexers" / "torrentleech.json").write_text(
                json.dumps({"cookie": "SECRET_COOKIE_DO_NOT_PRINT"}), encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                root / "homepage",
                {"HOMEPAGE_VAR_PROWLARR_API_KEY": "prowlarr-key"},
            )
            mediabox.env_lib.ensure_wud_env(root / "wud")
            mediabox.env_lib.ensure_ntfy_env(root / "ntfy")

            out = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 5.0),
                    mock.patch.object(notify_lib, "wait_for_ntfy_ready", return_value=True),
                    mock.patch.object(
                        notify_lib,
                        "provision_ntfy_auth",
                        return_value=("mediabox", "tk_pub999"),
                    ),
                    mock.patch.object(
                        notify_lib,
                        "ensure_servarr_ntfy_notification",
                        return_value=True,
                    ) as wire_servarr,
                    mock.patch("lib.provision.provision_bazarr_defaults"),
                    mock.patch("lib.provision.provision_prowlarr_integrations"),
                    mock.patch("mediabox.sys_lib.prompt_yes_no", return_value=False),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            wire_servarr.assert_called_once()
            call = wire_servarr.call_args
            self.assertEqual(call.args[:2], ("http://192.168.1.50:9696", "prowlarr-key"))
            self.assertEqual(call.kwargs.get("api_version"), "v1")

            stdout = out.getvalue()
            for expected in (
                "1337x",
                "torrentleech",
                "http://192.168.1.50:9696",
                "http://192.168.1.50:9117",
                "http://flaresolverr:8191",
                "http://sonarr:8989",
                "http://radarr:7878",
                "http://lidarr:8686",
            ):
                self.assertIn(expected, stdout)
            self.assertNotIn("SECRET_COOKIE_DO_NOT_PRINT", stdout)

            # Without Jackett Indexers directory, checklist header is omitted.
            import shutil

            shutil.rmtree(root / "jackett" / "Jackett" / "Indexers")
            out_no_idx = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                    ),
                    mock.patch("sys.stdout", out_no_idx),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc2 = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc2, 0)
            self.assertNotIn("Jackett -> Prowlarr", out_no_idx.getvalue())


class TestPhase4SeerrReplacesOmbi(unittest.TestCase):
    def test_compose_gitignore_and_service_dirs_replace_ombi_with_seerr(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("\n    ombi:\n", compose_text)
        self.assertIn("\n    seerr:\n", compose_text)

        sabnzbd_idx = compose_text.index("\n    sabnzbd:\n")
        seerr_idx = compose_text.index("\n    seerr:\n")
        sonarr_idx = compose_text.index("\n    sonarr:\n")
        self.assertLess(sabnzbd_idx, seerr_idx)
        self.assertLess(seerr_idx, sonarr_idx)

        block = compose_text[seerr_idx:sonarr_idx]
        for expected in (
            "image: ghcr.io/seerr-team/seerr:latest",
            "container_name: seerr",
            "init: true",
            "logging: *default-logging",
            "- mediabox",
            'user: "${PUID}:${PGID}"',
            "no-new-privileges:true",
            "'${IP_ADDRESS}:5055:5055'",
            "TZ=${TZ}",
            "'./seerr/config:/app/config'",
            "'/etc/localtime:/etc/localtime:ro'",
            "http://127.0.0.1:5055/api/v1/settings/public",
        ):
            self.assertIn(expected, block)

        self.assertIn("seerr/config", mediabox.SERVICE_DIRS)
        self.assertNotIn("ombi", mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("ombi", gitignore_lines)
        self.assertIn("seerr", gitignore_lines)

    def test_prepare_permissions_tightens_seerr_config_to_2770(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            seerr_cfg = root / "seerr" / "config"
            seerr_cfg.mkdir(parents=True)
            os.chmod(seerr_cfg, 0o755)
            photo_dir = root / "photos"
            photo_dir.mkdir()
            os.chdir(root)
            try:
                mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
                self.assertEqual(stat.S_IMODE(seerr_cfg.stat().st_mode) & 0o007, 0)
            finally:
                os.chdir(orig)


class TestPhase4Bazarr(unittest.TestCase):
    def test_compose_unified_media_gitignore_and_service_dirs_include_bazarr(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("\n    bazarr:\n", compose_text)

        backrest_idx = compose_text.index("\n    backrest:\n")
        bazarr_idx = compose_text.index("\n    bazarr:\n")
        beszel_idx = compose_text.index("\n    beszel:\n")
        self.assertLess(backrest_idx, bazarr_idx)
        self.assertLess(bazarr_idx, beszel_idx)

        block = compose_text[bazarr_idx:beszel_idx]
        for expected in (
            "image: lscr.io/linuxserver/bazarr:latest",
            "container_name: bazarr",
            "logging: *default-logging",
            "- mediabox",
            "'${IP_ADDRESS}:6767:6767'",
            "PUID=${PUID}",
            "PGID=${PGID}",
            "TZ=${TZ}",
            "'./bazarr:/config'",
            "'${MOVIEDIR}:/movies'",
            "'${TVDIR}:/tv'",
            "'/etc/localtime:/etc/localtime:ro'",
        ):
            self.assertIn(expected, block)

        unified_text = (repo_root / "docker-compose.unified-media.yml").read_text(encoding="utf-8")
        bazarr_unified = unified_text.split("    bazarr:\n", 1)[1].split("\n\n    ", 1)[0]
        self.assertIn("'${MEDIAROOT}:/data'", bazarr_unified)

        self.assertIn("bazarr", mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("bazarr", gitignore_lines)


class TestPhase4Cleanuparr(unittest.TestCase):
    def test_compose_gitignore_and_service_dirs_include_cleanuparr(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("\n    cleanuparr:\n", compose_text)

        beszel_agent_idx = compose_text.index("\n    beszel-agent:\n")
        cleanuparr_idx = compose_text.index("\n    cleanuparr:\n")
        deluge_idx = compose_text.index("\n    deluge:\n")
        self.assertLess(beszel_agent_idx, cleanuparr_idx)
        self.assertLess(cleanuparr_idx, deluge_idx)

        block = compose_text[cleanuparr_idx:deluge_idx]
        for expected in (
            "image: ghcr.io/cleanuparr/cleanuparr:latest",
            "container_name: cleanuparr",
            "logging: *default-logging",
            "- mediabox",
            "'${IP_ADDRESS}:11011:11011'",
            "PORT=11011",
            "PUID=${PUID}",
            "PGID=${PGID}",
            "TZ=${TZ}",
            "'./cleanuparr:/config'",
            "'/etc/localtime:/etc/localtime:ro'",
            "http://127.0.0.1:11011/health",
        ):
            self.assertIn(expected, block)

        self.assertIn("cleanuparr", mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("cleanuparr", gitignore_lines)

    def test_prepare_permissions_tightens_cleanuparr_dir_to_2770(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            cleanuparr_dir = root / "cleanuparr"
            cleanuparr_dir.mkdir()
            os.chmod(cleanuparr_dir, 0o755)
            photo_dir = root / "photos"
            photo_dir.mkdir()
            os.chdir(root)
            try:
                mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
                self.assertEqual(stat.S_IMODE(cleanuparr_dir.stat().st_mode) & 0o007, 0)
            finally:
                os.chdir(orig)


class TestPhase4Recyclarr(unittest.TestCase):
    def test_compose_gitignore_ci_and_service_dirs_include_recyclarr(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("\n    recyclarr:\n", compose_text)

        radarr_idx = compose_text.index("\n    radarr:\n")
        recyclarr_idx = compose_text.index("\n    recyclarr:\n")
        sabnzbd_idx = compose_text.index("\n    sabnzbd:\n")
        self.assertLess(radarr_idx, recyclarr_idx)
        self.assertLess(recyclarr_idx, sabnzbd_idx)

        block = compose_text[recyclarr_idx:sabnzbd_idx]
        for expected in (
            "image: ghcr.io/recyclarr/recyclarr:9",
            "container_name: recyclarr",
            "logging: *default-logging",
            "- mediabox",
            'user: "${PUID}:${PGID}"',
            "no-new-privileges:true",
            "'./recyclarr/.env'",
            "TZ=${TZ}",
            "'./recyclarr/config:/config'",
            "'/etc/localtime:/etc/localtime:ro'",
        ):
            self.assertIn(expected, block)
        self.assertNotIn("ports:", block)

        self.assertIn("recyclarr/config", mediabox.SERVICE_DIRS)
        gitignore_lines = (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("recyclarr", gitignore_lines)

        ci_path = repo_root / ".dagger" / "modules" / "ci" / "src" / "ci" / "__init__.py"
        if ci_path.is_file():
            self.assertIn("recyclarr/.env", ci_path.read_text(encoding="utf-8"))

    def test_prepare_permissions_tightens_recyclarr_config_to_2770(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            recyclarr_cfg = root / "recyclarr" / "config"
            recyclarr_cfg.mkdir(parents=True)
            os.chmod(recyclarr_cfg, 0o755)
            photo_dir = root / "photos"
            photo_dir.mkdir()
            os.chdir(root)
            try:
                mediabox._prepare_immich_permissions(os.getuid(), os.getgid(), str(photo_dir))
                self.assertEqual(stat.S_IMODE(recyclarr_cfg.stat().st_mode) & 0o007, 0)
            finally:
                os.chdir(orig)

    def test_post_launch_syncs_recyclarr_secrets_and_triggers_initial_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / "delugevpn" / "config").mkdir(parents=True)
            (root / "delugevpn" / "config" / "core.conf").write_text(
                json.dumps({"allow_remote": True, "listen_interface": ""}), encoding="utf-8"
            )
            (root / "jackett" / "Jackett").mkdir(parents=True)
            (root / "jackett" / "Jackett" / "ServerConfig.json").write_text(
                json.dumps({"FlareSolverrUrl": "http://192.168.1.50:8191"}), encoding="utf-8"
            )
            (root / "recyclarr" / "config").mkdir(parents=True)
            (root / "recyclarr" / "config" / "recyclarr.yml").write_text(
                "# recyclarr\n", encoding="utf-8"
            )
            (root / "homepage").mkdir()
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            mediabox.homepage_lib.fill_homepage_env_keys(
                root / "homepage",
                {
                    "HOMEPAGE_VAR_RADARR_API_KEY": "radarr-secret",
                    "HOMEPAGE_VAR_SONARR_API_KEY": "sonarr-secret",
                },
            )

            out = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "BESZEL_KEY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "IMMICH_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "SYNCTHING_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(mediabox, "NTFY_READY_WAIT_TIMEOUT", 0.0),
                    mock.patch.object(
                        mediabox.homepage_lib, "find_empty_homepage_vars", return_value=[]
                    ),
                    mock.patch.object(
                        mediabox.migrate, "find_empty_kometa_sections", return_value=set()
                    ),
                    mock.patch.object(
                        mediabox.plex_lib,
                        "discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                    ),
                    mock.patch.object(
                        mediabox.recyclarr_lib,
                        "run_recyclarr_sync",
                        return_value=(True, ""),
                    ) as sync_mock,
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox._configure_post_launch(
                        "192.168.1.50", "mediabox", "secret", True, os.getuid(), os.getgid()
                    )
            finally:
                os.chdir(orig)

            self.assertEqual(rc, 0)
            sync_mock.assert_called_once()
            secrets_path = root / "recyclarr" / "config" / "secrets.yml"
            self.assertTrue(secrets_path.is_file())
            self.assertEqual(stat.S_IMODE(secrets_path.stat().st_mode), 0o640)
            secrets_text = secrets_path.read_text(encoding="utf-8")
            self.assertIn("radarr-secret", secrets_text)
            self.assertIn("sonarr-secret", secrets_text)
            stdout = out.getvalue()
            self.assertIn("Space-Efficient 1080p", stdout)
            self.assertIn("recyclarr sync --preview", stdout)
            self.assertNotIn("radarr-secret", stdout)
            self.assertNotIn("sonarr-secret", stdout)


class TestPhase5Doctor(unittest.TestCase):
    def test_parse_args_accepts_doctor_and_main_runs_read_only_without_stopping_stack(self):
        parsed = mediabox._parse_args(["--doctor"])
        self.assertTrue(parsed.doctor)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            env_file = root / ".env"
            env_file.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("mediabox.subprocess.run") as run_mock,
                    mock.patch.object(
                        mediabox.doctor_lib,
                        "run_doctor",
                        return_value=[mediabox.doctor_lib.CheckResult("Secrets", "PASS", "ok")],
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc_ok = mediabox.main(["--doctor"])
                self.assertEqual(rc_ok, 0)
                run_mock.assert_not_called()
                self.assertEqual(env_file.read_text(encoding="utf-8"), "IP_ADDRESS=192.168.1.50\n")

                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(
                        mediabox.doctor_lib,
                        "run_doctor",
                        return_value=[
                            mediabox.doctor_lib.CheckResult("Secrets", "FAIL", "mode 644", "chmod")
                        ],
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc_fail = mediabox.main(["--doctor"])
                self.assertEqual(rc_fail, 1)

                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc_conflict = mediabox.main(["--doctor", "--import-immich", str(root)])
                self.assertEqual(rc_conflict, 1)
            finally:
                os.chdir(orig)


class TestPhase5Subcommands(unittest.TestCase):
    def test_parse_args_supports_sync_homepage_and_discover_keys_and_rejects_combinations(self):
        self.assertTrue(mediabox._parse_args(["--sync-homepage"]).sync_homepage)
        self.assertTrue(mediabox._parse_args(["--discover-keys"]).discover_keys)

        for combo in (
            ["--doctor", "--sync-homepage"],
            ["--doctor", "--discover-keys"],
            ["--sync-homepage", "--discover-keys"],
            ["--sync-homepage", "--import-immich", "/tmp/photos"],
            ["--discover-keys", "--import-immich", "/tmp/photos"],
        ):
            with (
                self.subTest(combo=combo),
                mock.patch("mediabox.subprocess.run") as run_mock,
                mock.patch("sys.stderr", io.StringIO()) as err,
            ):
                rc = mediabox.main(combo)
                self.assertEqual(rc, 1)
                self.assertTrue(err.getvalue().strip())
                run_mock.assert_not_called()

    def test_sync_homepage_renders_templates_and_restarts_only_homepage_without_stopping_stack(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / "prep").mkdir()
            for fname in mediabox.homepage_lib.HOMEPAGE_TEMPLATE_FILES:
                (root / "prep" / fname).write_text(
                    "host: locip\nname: thishost\n", encoding="utf-8"
                )

            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("sys.stderr", io.StringIO()) as err_missing,
                ):
                    self.assertEqual(mediabox.main(["--sync-homepage"]), 1)
                    self.assertIn(".env", err_missing.getvalue())

                env_file = root / ".env"
                env_file.write_text("IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n", encoding="utf-8")
                docker_cmds: list[tuple[str, str]] = []
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch(
                        "mediabox._docker_service_cmd",
                        side_effect=lambda action, name: docker_cmds.append((action, name)) or True,
                    ),
                    mock.patch("mediabox.subprocess.run") as run_mock,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox.main(["--sync-homepage"])

                self.assertEqual(rc, 0)
                self.assertIn(
                    "host: 192.168.1.50",
                    (root / "homepage/services.yaml").read_text(encoding="utf-8"),
                )
                self.assertEqual(stat.S_IMODE((root / "homepage/.env").stat().st_mode), 0o600)
                self.assertEqual(
                    env_file.read_text(encoding="utf-8"),
                    "IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n",
                )
                self.assertEqual(docker_cmds, [("restart", "homepage")])
                run_mock.assert_not_called()
            finally:
                os.chdir(orig)

    def test_sync_homepage_returns_nonzero_and_skips_restart_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / ".env").write_text(
                "IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n", encoding="utf-8"
            )
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox._sync_homepage_configs", return_value=False),
                    mock.patch("mediabox._docker_service_cmd") as cmd_mock,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    self.assertEqual(mediabox.main(["--sync-homepage"]), 1)
                    cmd_mock.assert_not_called()

                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox._sync_homepage_configs", return_value=True),
                    mock.patch("mediabox._docker_service_cmd", return_value=False),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    self.assertEqual(mediabox.main(["--sync-homepage"]), 1)
            finally:
                os.chdir(orig)

    def test_doctor_and_sync_homepage_fail_when_mediabox_user_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / ".env").write_text(
                "IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n", encoding="utf-8"
            )
            os.chmod(root / ".env", 0o600)
            os.chdir(root)
            try:
                out = io.StringIO()
                err = io.StringIO()
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        side_effect=KeyError("mediabox"),
                    ),
                    mock.patch(
                        "lib.doctor._default_runner",
                        return_value=subprocess.CompletedProcess(
                            ["docker"], 0, stdout="", stderr=""
                        ),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    rc_doc = mediabox.main(["--doctor"])
                self.assertEqual(rc_doc, 1)
                self.assertIn("[FAIL]", out.getvalue())
                self.assertIn("adduser", out.getvalue())
                self.assertNotIn("[PASS] Mounts", out.getvalue())

                err_sync = io.StringIO()
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        side_effect=KeyError("mediabox"),
                    ),
                    mock.patch("sys.stderr", err_sync),
                ):
                    rc_sync = mediabox.main(["--sync-homepage"])
                self.assertEqual(rc_sync, 1)
                self.assertIn("adduser", err_sync.getvalue())
            finally:
                os.chdir(orig)

    def test_discover_keys_requires_regular_env_file_and_does_not_create_homepage_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            os.chdir(root)
            try:
                err_missing = io.StringIO()
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("sys.stderr", err_missing),
                ):
                    rc_missing = mediabox.main(["--discover-keys"])
                self.assertEqual(rc_missing, 1)
                self.assertIn(".env", err_missing.getvalue())
                self.assertFalse((root / "homepage").exists())

                target = root / "real.env"
                target.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
                (root / ".env").symlink_to(target)
                err_sym = io.StringIO()
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("sys.stderr", err_sym),
                ):
                    rc_sym = mediabox.main(["--discover-keys"])
                self.assertEqual(rc_sym, 1)
                self.assertFalse((root / "homepage").exists())
            finally:
                os.chdir(orig)

    def test_discover_keys_backfills_homepage_kometa_and_recyclarr_without_stopping_stack_or_leaking(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / ".env").write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
            mediabox.homepage_lib.ensure_homepage_env(root / "homepage")
            for svc, key in (
                ("radarr", "radarr_secret_1"),
                ("sonarr", "sonarr_secret_2"),
                ("prowlarr", "prowlarr_secret_3"),
            ):
                (root / svc).mkdir(parents=True)
                (root / svc / "config.xml").write_text(
                    f"<Config><ApiKey>{key}</ApiKey></Config>\n", encoding="utf-8"
                )
            kometa_cfg = root / "plex-meta-manager/config.yml"
            kometa_cfg.parent.mkdir(parents=True)
            kometa_cfg.write_text("radarr:\n  token: \n", encoding="utf-8")
            os.chmod(kometa_cfg, 0o640)
            (root / "recyclarr/config").mkdir(parents=True)
            (root / "recyclarr/config/recyclarr.yml").write_text("# cfg\n", encoding="utf-8")

            compose_calls: list[list[str]] = []
            docker_cmds: list[tuple[str, str]] = []
            out = io.StringIO()
            err = io.StringIO()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch.object(mediabox, "API_DISCOVERY_WAIT_TIMEOUT", 0.0),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch(
                        "lib.speedtest.create_read_results_token",
                        side_effect=RuntimeError("skip"),
                    ),
                    mock.patch(
                        "mediabox._docker_service_cmd",
                        side_effect=lambda action, name: docker_cmds.append((action, name)) or True,
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        side_effect=lambda args, **_kw: (
                            compose_calls.append(list(args))
                            or subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                        ),
                    ),
                    mock.patch("sys.stdout", out),
                    mock.patch("sys.stderr", err),
                ):
                    rc = mediabox.main(["--discover-keys"])

                self.assertEqual(rc, 0)
                hp_env = root / "homepage/.env"
                self.assertEqual(
                    mediabox.env_lib.read_env_var(hp_env, "HOMEPAGE_VAR_RADARR_API_KEY"),
                    "radarr_secret_1",
                )
                self.assertEqual(
                    mediabox.env_lib.read_env_var(hp_env, "HOMEPAGE_VAR_SONARR_API_KEY"),
                    "sonarr_secret_2",
                )
                self.assertEqual(
                    mediabox.env_lib.read_env_var(hp_env, "HOMEPAGE_VAR_PROWLARR_API_KEY"),
                    "prowlarr_secret_3",
                )
                self.assertIn("radarr_secret_1", kometa_cfg.read_text(encoding="utf-8"))
                secrets_path = root / "recyclarr/config/secrets.yml"
                self.assertTrue(secrets_path.is_file())
                self.assertEqual(stat.S_IMODE(secrets_path.stat().st_mode), 0o640)
                secrets_text = secrets_path.read_text(encoding="utf-8")
                self.assertIn("radarr_secret_1", secrets_text)
                self.assertIn("sonarr_secret_2", secrets_text)
                self.assertIn(
                    ["docker", "compose", "up", "-d", "--force-recreate", "homepage"],
                    compose_calls,
                )
                self.assertNotIn(["docker", "compose", "stop"], compose_calls)
                combined = out.getvalue() + err.getvalue()
                for secret in ("radarr_secret_1", "sonarr_secret_2", "prowlarr_secret_3"):
                    self.assertNotIn(secret, combined)
            finally:
                os.chdir(orig)


class TestPhase1DozzleAuth(unittest.TestCase):
    @staticmethod
    def _service_block(compose_text: str, service_name: str) -> str:
        lines: list[str] = []
        in_service = False
        target_header = f"    {service_name}:"
        for line in compose_text.splitlines():
            if not in_service:
                if line == target_header:
                    in_service = True
                    lines.append(line)
                continue
            if line.startswith("    ") and not line.startswith("     ") and line.endswith(":"):
                break
            if line and not line.startswith(" "):
                break
            lines.append(line)
        return "\n".join(lines)

    def test_compose_and_homepage_enable_dozzle_simple_auth_ttl_and_healthcheck(self):
        repo_root = Path(__file__).resolve().parent.parent
        compose_text = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        dozzle_block = self._service_block(compose_text, "dozzle")
        self.assertIn("DOZZLE_AUTH_PROVIDER=simple", dozzle_block)
        self.assertIn("DOZZLE_AUTH_TTL=168h", dozzle_block)
        self.assertIn("healthcheck:", dozzle_block)
        self.assertIn('["CMD", "/dozzle", "healthcheck"]', dozzle_block)

        services_yaml = (repo_root / "prep" / "services.yaml").read_text(encoding="utf-8")
        self.assertIn('ping: "http://locip:8888/healthcheck"', services_yaml)

    def test_parse_args_and_main_set_dozzle_login_subcommand(self):
        self.assertTrue(mediabox._parse_args(["--set-dozzle-login"]).set_dozzle_login)

        for combo in (
            ["--set-dozzle-login", "--doctor"],
            ["--set-dozzle-login", "--sync-homepage"],
            ["--set-dozzle-login", "--discover-keys"],
            ["--set-dozzle-login", "--import-immich", "/tmp/photos"],
        ):
            with (
                self.subTest(combo=combo),
                mock.patch("mediabox.subprocess.run") as run_mock,
                mock.patch("sys.stderr", io.StringIO()) as err,
            ):
                rc = mediabox.main(combo)
                self.assertEqual(rc, 1)
                self.assertTrue(err.getvalue().strip())
                run_mock.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            os.chdir(root)
            try:
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("sys.stderr", io.StringIO()) as err_missing,
                ):
                    self.assertEqual(mediabox.main(["--set-dozzle-login"]), 1)
                    self.assertIn(".env", err_missing.getvalue())

                (root / ".env").write_text(
                    "IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n", encoding="utf-8"
                )
                dozzle_dir = root / "dozzle"
                dozzle_dir.mkdir()
                os.chmod(dozzle_dir, 0o777)

                calls: list[list[str]] = []
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch(
                        "mediabox.prompts_lib.prompt_dozzle_credentials",
                        return_value=("admin", "pw"),
                    ),
                    mock.patch.object(
                        mediabox.dozzle_lib,
                        "provision_dozzle_users",
                        return_value=dozzle_dir / "users.yml",
                    ) as prov_mock,
                    mock.patch(
                        "mediabox.subprocess.run",
                        side_effect=lambda args, **_kw: (
                            calls.append(list(args))
                            or subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                        ),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc = mediabox.main(["--set-dozzle-login"])

                self.assertEqual(rc, 0)
                prov_mock.assert_called_once()
                self.assertTrue(prov_mock.call_args.kwargs.get("overwrite"))
                self.assertEqual(stat.S_IMODE(dozzle_dir.stat().st_mode) & 0o007, 0)
                self.assertEqual(
                    calls,
                    [["docker", "compose", "up", "-d", "--force-recreate", "dozzle"]],
                )

                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch(
                        "mediabox.prompts_lib.prompt_dozzle_credentials",
                        return_value=("admin", "pw"),
                    ),
                    mock.patch.object(
                        mediabox.dozzle_lib,
                        "provision_dozzle_users",
                        return_value=dozzle_dir / "users.yml",
                    ),
                    mock.patch(
                        "mediabox.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="boom"),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    self.assertEqual(mediabox.main(["--set-dozzle-login"]), 1)
            finally:
                os.chdir(orig)

    def test_main_prompts_and_provisions_dozzle_before_stop_when_missing_and_skips_when_present(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / "prep").mkdir()
            for name in mediabox.homepage_lib.HOMEPAGE_TEMPLATE_FILES:
                (root / "prep" / name).write_text("title: thishost locip\n", encoding="utf-8")
            (root / "plex-meta-manager").mkdir()
            (root / "plex-meta-manager" / "config.yml").write_text("plex: {}\n", encoding="utf-8")
            (root / ".env").write_text(
                "DLDIR=/tmp/dl\n"
                "TVDIR=/tmp/tv\n"
                "MISCDIR=/tmp/misc\n"
                "MOVIEDIR=/tmp/movies\n"
                "MUSICDIR=/tmp/music\n"
                "BOOKDIR=/tmp/books\n"
                "PODCASTDIR=/tmp/podcasts\n"
                "PHOTODIR=/tmp/photos\n"
                "PIAUNAME=p1234567\n"
                "PIAPASS=secretpass\n"
                "VPN_REGION=AU Sydney\n"
                "CPDAEMONUN=mediabox\n"
                "CPDAEMONPASS=daemonpass\n"
                "APP_KEY=base64:keepme==\n",
                encoding="utf-8",
            )
            os.chdir(root)
            try:
                docker_calls: list[list[str]] = []

                def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
                    docker_calls.append(list(args))
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

                # Missing users.yml: provisioning failure aborts BEFORE docker compose stop.
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("mediabox.os.geteuid", return_value=1000),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
                    mock.patch(
                        "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                        return_value=("192.168.1.50", "192.168.1.0/24"),
                    ),
                    mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                    mock.patch(
                        "mediabox.sys_lib.prompt_yes_no",
                        side_effect=[True, False, False, False],
                    ),
                    mock.patch(
                        "mediabox.prompts_lib.prompt_dozzle_credentials",
                        return_value=("admin", "pw"),
                    ) as prompt_mock,
                    mock.patch.object(
                        mediabox.dozzle_lib,
                        "provision_dozzle_users",
                        side_effect=RuntimeError("hash failed"),
                    ),
                    mock.patch("mediabox.vpn_lib.pia_wireguard_config_matches", return_value=True),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc_fail = mediabox.main([])

                self.assertEqual(rc_fail, 1)
                prompt_mock.assert_called_once()
                self.assertNotIn(["docker", "compose", "stop"], docker_calls)

                # Existing users.yml: prompt is skipped completely.
                dozzle_dir = root / "dozzle"
                dozzle_dir.mkdir(exist_ok=True)
                users_yml = dozzle_dir / "users.yml"
                users_yml.write_text("users:\n  admin:\n    password: x\n", encoding="utf-8")
                os.chmod(users_yml, 0o640)
                docker_calls.clear()
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch("mediabox.os.geteuid", return_value=1000),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox.sys_lib.get_group_gid", return_value=999),
                    mock.patch(
                        "mediabox.sys_lib.detect_primary_ipv4_and_cidr",
                        return_value=("192.168.1.50", "192.168.1.0/24"),
                    ),
                    mock.patch("mediabox.sys_lib.detect_timezone", return_value="UTC"),
                    mock.patch(
                        "mediabox.sys_lib.prompt_yes_no",
                        side_effect=[True, False, False, False],
                    ),
                    mock.patch("builtins.input", return_value=""),
                    mock.patch("mediabox.prompts_lib.prompt_dozzle_credentials") as skip_prompt,
                    mock.patch("mediabox.vpn_lib.pia_wireguard_config_matches", return_value=True),
                    mock.patch(
                        "mediabox.plex_lib.discover_plex_url",
                        return_value=("http://192.168.1.50:32400", False),
                    ),
                    mock.patch("mediabox._configure_post_launch", return_value=0),
                    mock.patch("mediabox.subprocess.run", side_effect=fake_run),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()),
                ):
                    rc_ok = mediabox.main([])

                self.assertEqual(rc_ok, 0)
                skip_prompt.assert_not_called()
            finally:
                os.chdir(orig)

    def test_set_dozzle_login_refuses_world_readable_before_prompt_and_invalidates_sessions(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig = Path.cwd()
            (root / ".env").write_text(
                "IP_ADDRESS=192.168.1.50\nHOSTNAME=nas01\n", encoding="utf-8"
            )
            dozzle_dir = root / "dozzle"
            dozzle_dir.mkdir()
            users_yml = dozzle_dir / "users.yml"
            users_yml.write_text("users:\n  admin:\n    password: x\n", encoding="utf-8")
            os.chmod(users_yml, 0o644)
            os.chdir(root)
            try:
                # World-readable users.yml must abort before prompting or running docker.
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox.prompts_lib.prompt_dozzle_credentials") as prompt_mock,
                    mock.patch.object(mediabox.dozzle_lib, "provision_dozzle_users") as prov_mock,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()) as err_wide,
                ):
                    rc_wide = mediabox.main(["--set-dozzle-login"])
                self.assertEqual(rc_wide, 1)
                prompt_mock.assert_not_called()
                prov_mock.assert_not_called()
                self.assertIn("0644", err_wide.getvalue())

                # Successful rotation invalidates session_secret and warns if dir mode fix fails.
                os.chmod(users_yml, 0o640)
                os.chmod(dozzle_dir, 0o770)
                session_secret = dozzle_dir / "session_secret"
                session_secret.write_text("stale-jwt-key\n", encoding="utf-8")
                err_warn = io.StringIO()
                calls: list[list[str]] = []
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch(
                        "mediabox.prompts_lib.prompt_dozzle_credentials",
                        return_value=("admin", "pw"),
                    ),
                    mock.patch.object(
                        mediabox.dozzle_lib,
                        "provision_dozzle_users",
                        return_value=users_yml,
                    ),
                    mock.patch.object(
                        mediabox.dozzle_lib,
                        "invalidate_dozzle_sessions",
                        wraps=mediabox.dozzle_lib.invalidate_dozzle_sessions,
                    ) as inv_mock,
                    mock.patch("mediabox.migrate.ensure_dir_group_writable", return_value=False),
                    mock.patch(
                        "mediabox.subprocess.run",
                        side_effect=lambda args, **_kw: (
                            calls.append(list(args))
                            or subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                        ),
                    ),
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", err_warn),
                ):
                    rc_ok = mediabox.main(["--set-dozzle-login"])

                self.assertEqual(rc_ok, 0)
                inv_mock.assert_called_once_with(Path("dozzle"))
                self.assertFalse(session_secret.exists())
                self.assertEqual(
                    calls,
                    [["docker", "compose", "up", "-d", "--force-recreate", "dozzle"]],
                )
                self.assertIn("Warning", err_warn.getvalue())
            finally:
                os.chdir(orig)

        readme_text = (Path(__file__).resolve().parent.parent / "README.md").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "session",
            readme_text.split("--set-dozzle-login", 1)[1].split("\n", 1)[0].lower()
            + readme_text.split("**Dozzle**", 1)[1].split("\n", 1)[0].lower(),
        )
        prowlarr_section = (
            readme_text.split("PROWLARR_INDEXERS", 1)[0].rsplit("\n-", 1)[1]
            + readme_text.split("PROWLARR_INDEXERS", 1)[1].split("\n\n", 1)[0]
        )
        self.assertIn("64", prowlarr_section)
        self.assertIn("case-insensitive", prowlarr_section.lower())
        self.assertIn("letter or digit", prowlarr_section.lower())

    def test_set_dozzle_login_checks_session_secret_before_prompt_and_tightens_via_fchmod(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = Path.cwd()
            os.chdir(root)
            try:
                (root / ".env").write_text("IP_ADDRESS=192.0.2.10\n", encoding="utf-8")
                dozzle_dir = root / "dozzle"
                dozzle_dir.mkdir()
                os.chmod(dozzle_dir, 0o775)
                users_yml = dozzle_dir / "users.yml"
                users_yml.write_text("users:\n  admin:\n    password: x\n", encoding="utf-8")
                os.chmod(users_yml, 0o640)

                # Symlinked session_secret is rejected before prompting or overwriting users.yml.
                outside = root / "outside"
                outside.write_text("keep\n", encoding="utf-8")
                (dozzle_dir / "session_secret").symlink_to(outside)
                with (
                    mock.patch.object(mediabox, "REPO_ROOT", root),
                    mock.patch(
                        "mediabox.sys_lib.get_user_ids",
                        return_value=(os.getuid(), os.getgid()),
                    ),
                    mock.patch("mediabox.prompts_lib.prompt_dozzle_credentials") as prompt_mock,
                    mock.patch.object(mediabox.dozzle_lib, "provision_dozzle_users") as prov_mock,
                    mock.patch("sys.stdout", io.StringIO()),
                    mock.patch("sys.stderr", io.StringIO()) as err_secret,
                ):
                    rc = mediabox.main(["--set-dozzle-login"])
                self.assertEqual(rc, 1)
                prompt_mock.assert_not_called()
                prov_mock.assert_not_called()
                self.assertIn("session_secret", err_secret.getvalue())

                # _tighten_dozzle_dir uses os.fchmod and prints sudo chmod 2770 hint on EPERM.
                err_chmod = io.StringIO()
                with (
                    mock.patch("mediabox.migrate.ensure_dir_group_writable", return_value=True),
                    mock.patch(
                        "mediabox.os.fchmod",
                        side_effect=PermissionError(1, "Operation not permitted"),
                    ) as fchmod_mock,
                    mock.patch("sys.stderr", err_chmod),
                ):
                    mediabox._tighten_dozzle_dir(dozzle_dir, os.getuid(), os.getgid())
                fchmod_mock.assert_called_once()
                self.assertIn("sudo chmod 2770", err_chmod.getvalue())
            finally:
                os.chdir(orig)


if __name__ == "__main__":
    unittest.main()
