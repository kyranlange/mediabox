"""Unit tests for Phase 2 migration, post-launch config, and permission helpers."""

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

from lib import migrate


class TestRetireLegacyContainers(unittest.TestCase):
    def test_stops_then_removes_present_legacy_containers(self):
        calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(
                    args, 0, stdout="plex\ndelugevpn\nsabnzbdvpn\nouroboros\n", stderr=""
                )
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        retired, errors = migrate.retire_legacy_containers(runner=fake_runner)

        self.assertEqual(errors, [])
        self.assertEqual(retired, ["delugevpn", "sabnzbdvpn", "ouroboros"])
        self.assertEqual(
            calls,
            [
                ["docker", "ps", "-a", "--format", "{{.Names}}"],
                ["docker", "stop", "delugevpn"],
                ["docker", "rm", "delugevpn"],
                ["docker", "stop", "sabnzbdvpn"],
                ["docker", "rm", "sabnzbdvpn"],
                ["docker", "stop", "ouroboros"],
                ["docker", "rm", "ouroboros"],
            ],
        )

    def test_reports_errors_without_aborting_other_containers(self):
        calls: list[list[str]] = []

        def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["docker", "ps"]:
                return subprocess.CompletedProcess(
                    args, 0, stdout="delugevpn\nsabnzbdvpn\n", stderr=""
                )
            if args == ["docker", "stop", "delugevpn"]:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="stop failed")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        retired, errors = migrate.retire_legacy_containers(runner=fake_runner)

        self.assertEqual(retired, ["sabnzbdvpn"])
        self.assertEqual(len(errors), 1)
        self.assertIn("delugevpn", errors[0])
        self.assertNotIn(["docker", "rm", "delugevpn"], calls)

    def test_legacy_containers_includes_ombi(self):
        self.assertIn("ombi", migrate.LEGACY_CONTAINERS)


class TestArchiveLegacyDir(unittest.TestCase):
    def test_moves_directory_and_avoids_nesting_when_dest_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "muximux"
            dest = root / "historical" / "muximux"
            src.mkdir()
            (src / "data.txt").write_text("v1", encoding="utf-8")

            moved = migrate.archive_legacy_dir(src, dest, stamp="2026-12-23_18:00:00")
            self.assertEqual(moved, dest)
            self.assertFalse(src.exists())
            self.assertEqual((dest / "data.txt").read_text(encoding="utf-8"), "v1")

            # Second archive must not nest muximux inside historical/muximux/muximux
            src.mkdir()
            (src / "data.txt").write_text("v2", encoding="utf-8")
            moved2 = migrate.archive_legacy_dir(src, dest, stamp="2026-12-23_18:05:00")
            expected = root / "historical" / "muximux_2026-12-23_18:05:00"
            self.assertEqual(moved2, expected)
            self.assertFalse((dest / "muximux").exists())
            self.assertEqual((expected / "data.txt").read_text(encoding="utf-8"), "v2")

            self.assertIsNone(migrate.archive_legacy_dir(root / "missing", dest))


class TestDelugeMigration(unittest.TestCase):
    def _parse_concatenated_json(self, text: str) -> list[dict]:
        decoder = json.JSONDecoder()
        objs: list[dict] = []
        idx = 0
        length = len(text)
        while idx < length:
            while idx < length and text[idx].isspace():
                idx += 1
            if idx >= length:
                break
            obj, idx = decoder.raw_decode(text, idx)
            objs.append(obj)
        return objs

    def test_patches_deluge_two_object_core_conf_on_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            core_conf = Path(tmp) / "core.conf"
            header = {"file": 1, "format": 1}
            body = {
                "allow_remote": False,
                "listen_interface": "10.37.112.14",
                "move_completed": False,
                "move_completed_path": "/data/completed",
                "max_active_limit": 8,
            }
            core_conf.write_text(
                json.dumps(header, indent=4) + json.dumps(body, indent=4),
                encoding="utf-8",
            )

            result = migrate.patch_deluge_core_conf(core_conf, is_upgrade=True)

            self.assertTrue(result["cleared_listen_interface"])
            objs = self._parse_concatenated_json(core_conf.read_text(encoding="utf-8"))
            self.assertEqual(len(objs), 2)
            self.assertEqual(objs[0], header)
            self.assertTrue(objs[1]["allow_remote"])
            self.assertEqual(objs[1]["listen_interface"], "")
            # Upgrade must preserve user's existing move_completed and move_completed_path
            self.assertFalse(objs[1]["move_completed"])
            self.assertEqual(objs[1]["move_completed_path"], "/data/completed")
            self.assertEqual(objs[1]["max_active_limit"], 8)

    def test_patches_fresh_install_and_preserves_tun0(self):
        with tempfile.TemporaryDirectory() as tmp:
            core_conf = Path(tmp) / "core.conf"
            core_conf.write_text(
                json.dumps(
                    {
                        "allow_remote": False,
                        "listen_interface": "tun0",
                        "move_completed": False,
                        "move_completed_path": "/data/completed",
                    },
                    indent=4,
                ),
                encoding="utf-8",
            )

            result = migrate.patch_deluge_core_conf(core_conf, is_upgrade=False)

            self.assertFalse(result["cleared_listen_interface"])
            objs = self._parse_concatenated_json(core_conf.read_text(encoding="utf-8"))
            self.assertEqual(len(objs), 1)
            self.assertTrue(objs[0]["allow_remote"])
            self.assertEqual(objs[0]["listen_interface"], "tun0")
            self.assertTrue(objs[0]["move_completed"])
            self.assertEqual(objs[0]["move_completed_path"], "/data/complete")

            # Fresh install with unified_media=True defaults move_completed_path to /data/torrents
            # and also catches upstream /home/nobody/Completed & /home/nobody/Downloads defaults.
            unified_conf = Path(tmp) / "unified.conf"
            unified_conf.write_text(
                json.dumps(
                    {
                        "allow_remote": False,
                        "move_completed": False,
                        "move_completed_path": "/home/nobody/Completed",
                    }
                ),
                encoding="utf-8",
            )
            migrate.patch_deluge_core_conf(unified_conf, is_upgrade=False, unified_media=True)
            unified_objs = self._parse_concatenated_json(unified_conf.read_text(encoding="utf-8"))
            self.assertEqual(unified_objs[0]["move_completed_path"], "/data/torrents")

            # Custom move_completed_path on fresh install is preserved.
            custom_conf = Path(tmp) / "custom.conf"
            custom_conf.write_text(
                json.dumps(
                    {
                        "allow_remote": False,
                        "move_completed": False,
                        "move_completed_path": "/data/torrents",
                    }
                ),
                encoding="utf-8",
            )
            migrate.patch_deluge_core_conf(custom_conf, is_upgrade=False)
            custom_objs = self._parse_concatenated_json(custom_conf.read_text(encoding="utf-8"))
            self.assertEqual(custom_objs[0]["move_completed_path"], "/data/torrents")

    def test_ensure_deluge_auth_entry_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth_file = Path(tmp) / "auth"
            auth_file.write_text("localclient:abcdef:10\nadmin2:other:10", encoding="utf-8")

            added = migrate.ensure_deluge_auth_entry(auth_file, "admin", "secret")
            self.assertTrue(added)
            lines = auth_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines, ["localclient:abcdef:10", "admin2:other:10", "admin:secret:10"])

            # Running again must not duplicate admin
            added_again = migrate.ensure_deluge_auth_entry(auth_file, "admin", "secret")
            self.assertFalse(added_again)
            self.assertEqual(
                auth_file.read_text(encoding="utf-8").splitlines(),
                ["localclient:abcdef:10", "admin2:other:10", "admin:secret:10"],
            )

    def test_ensure_deluge_auth_entry_rejects_blank_colon_and_newlines(self):
        # Deluge's auth file parser expects 2 or 3 ':'-separated fields per line.
        with tempfile.TemporaryDirectory() as tmp:
            auth_file = Path(tmp) / "auth"
            auth_file.write_text("localclient:abcdef:10\n", encoding="utf-8")

            bad_cases = [
                ("", "secret"),
                ("   ", "secret"),
                ("admin", ""),
                ("admin:bad", "secret"),
                ("admin", "pa:ss"),
                ("admin\nbad", "secret"),
                ("admin", "pa\nss"),
                ("admin", "pa\rss"),
            ]
            for user, passwd in bad_cases:
                with self.assertRaises(
                    ValueError, msg=f"Expected rejection for ({user!r}, {passwd!r})"
                ):
                    migrate.ensure_deluge_auth_entry(auth_file, user, passwd)
            self.assertEqual(auth_file.read_text(encoding="utf-8"), "localclient:abcdef:10\n")

    def test_find_stale_openvpn_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(migrate.find_stale_openvpn_files(root), [])

            ovpn_a = root / "delugevpn" / "config" / "openvpn"
            ovpn_b = root / "sabnzbdvpn" / "config" / "openvpn"
            ovpn_a.mkdir(parents=True)
            ovpn_b.mkdir(parents=True)
            (ovpn_a / "credentials.conf").write_text("user\npass\n", encoding="utf-8")
            (ovpn_a / "au_sydney.ovpn").write_text("remote ...\n", encoding="utf-8")
            (ovpn_b / "credentials.conf").write_text("user\npass\n", encoding="utf-8")
            (ovpn_b / "readme.txt").write_text("ignore\n", encoding="utf-8")

            found = migrate.find_stale_openvpn_files(root)
            rel = sorted(str(p.relative_to(root)) for p in found)
            self.assertEqual(
                rel,
                [
                    "delugevpn/config/openvpn/au_sydney.ovpn",
                    "delugevpn/config/openvpn/credentials.conf",
                    "sabnzbdvpn/config/openvpn/credentials.conf",
                ],
            )


class TestJackettConfig(unittest.TestCase):
    def test_updates_null_and_existing_flaresolverr_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "ServerConfig.json"
            cfg.write_text(
                json.dumps(
                    {
                        "Port": 9117,
                        "APIKey": "keep-me",
                        "FlareSolverrUrl": None,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            self.assertTrue(migrate.patch_jackett_flaresolverr_url(cfg, "192.168.1.50"))
            data = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(data["FlareSolverrUrl"], "http://192.168.1.50:8191")
            self.assertEqual(data["APIKey"], "keep-me")
            self.assertEqual(data["Port"], 9117)

            # Second run with same IP is a no-op
            self.assertFalse(migrate.patch_jackett_flaresolverr_url(cfg, "192.168.1.50"))

            # Updating to a new IP changes the URL cleanly
            self.assertTrue(migrate.patch_jackett_flaresolverr_url(cfg, "10.0.0.12"))
            data2 = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(data2["FlareSolverrUrl"], "http://10.0.0.12:8191")


class TestContainerDirPermissions(unittest.TestCase):
    def test_check_dir_writable_by_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "metube"
            d.mkdir()
            os.chmod(d, 0o755)
            st = d.stat()

            self.assertTrue(migrate.check_dir_writable_by_ids(d, st.st_uid, st.st_gid))
            # Different uid and gid on 0755 dir is NOT writable
            self.assertFalse(migrate.check_dir_writable_by_ids(d, st.st_uid + 1, st.st_gid + 1))

            # Group-writable 0775 allows matching gid
            os.chmod(d, 0o775)
            self.assertTrue(migrate.check_dir_writable_by_ids(d, st.st_uid + 1, st.st_gid))
            self.assertFalse(migrate.check_dir_writable_by_ids(d, st.st_uid + 1, st.st_gid + 1))

    def test_check_tree_writable_by_ids_detects_nested_unwritable_files_and_skips_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            abs_dir = root / "audiobookshelf"
            meta_dir = abs_dir / "metadata"
            meta_dir.mkdir(parents=True)
            db_file = abs_dir / "absdatabase.sqlite"
            db_file.write_text("sqlite", encoding="utf-8")

            st = abs_dir.stat()
            os.chmod(abs_dir, 0o775)
            os.chmod(meta_dir, 0o775)
            os.chmod(db_file, 0o664)

            # Matching group with group-writable dirs and files passes for container uid.
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid),
                (True, False),
            )

            # Unwritable nested file (e.g. legacy root-owned 0644 SQLite DB) fails even when
            # the top-level directory is writable.
            os.chmod(db_file, 0o644)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid),
                (False, False),
            )

            # Restoring file mode passes again; unwritable nested subdir fails.
            os.chmod(db_file, 0o664)
            os.chmod(meta_dir, 0o755)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid),
                (False, False),
            )
            os.chmod(meta_dir, 0o775)

            # POSIX first-match: owner read-only (0460) and group-none/other-rw (0006) deny access.
            os.chmod(db_file, 0o460)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid, st.st_gid),
                (False, False),
            )
            os.chmod(db_file, 0o006)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid),
                (False, False),
            )
            os.chmod(db_file, 0o664)

            # PermissionError from os.scandir on an already-writable subdir (e.g. mediabox-owned
            # 0700 dir unreadable by the operator) propagates instead of returning False.
            real_scandir = os.scandir

            def deny_meta(path):
                if Path(path) == meta_dir:
                    raise PermissionError("operator cannot list mediabox 0700 dir")
                return real_scandir(path)

            with (
                mock.patch("lib.migrate.os.scandir", side_effect=deny_meta),
                self.assertRaises(PermissionError),
            ):
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid)

            # Truncation at max_entries is surfaced as (True, True) rather than silently passing.
            for idx in range(5):
                extra = meta_dir / f"item-{idx}.json"
                extra.write_text("{}", encoding="utf-8")
                os.chmod(extra, 0o664)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(
                    abs_dir, st.st_uid + 1, st.st_gid, max_entries=3
                ),
                (True, True),
            )

            # Symlinks inside the tree are ignored rather than followed.
            outside = root / "outside-ro"
            outside.write_text("ro", encoding="utf-8")
            os.chmod(outside, 0o444)
            (abs_dir / "link-to-outside").symlink_to(outside)
            self.assertEqual(
                migrate.check_tree_writable_by_ids(abs_dir, st.st_uid + 1, st.st_gid),
                (True, False),
            )


class TestEnsureKometaConfig(unittest.TestCase):
    def test_copies_template_with_locip_and_optional_tokens_only_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            kdir = Path(tmp) / "plex-meta-manager"
            kdir.mkdir()
            tmpl = kdir / "config.yml.template"
            live = kdir / "config.yml"
            tmpl.write_text(
                "plex:\n"
                "  url: http://locip:32400\n"
                "  token: \n"
                "tmdb:\n"
                "  apikey: \n"
                "tautulli:\n"
                "  url: http://locip:8181\n"
                "  apikey: \n"
                "radarr:\n"
                "  url: http://locip:7878\n"
                "  token: \n"
                "sonarr:\n"
                "  url: http://locip:8989\n"
                "  token: \n",
                encoding="utf-8",
            )

            created = migrate.ensure_kometa_config(
                kdir,
                locip="192.168.1.50",
                plex_url="https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400",
                tokens={
                    "plex": "plex-tok:123",
                    "tmdb": "tmdb-key",
                    "radarr": "radarr-tok",
                    "sonarr": "",
                },
            )
            self.assertTrue(created)
            rendered = live.read_text(encoding="utf-8")
            self.assertIn(
                "url: https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400",
                rendered,
            )
            self.assertIn("url: http://192.168.1.50:8181", rendered)
            self.assertIn("url: http://192.168.1.50:7878", rendered)
            self.assertIn("url: http://192.168.1.50:8989", rendered)
            self.assertIn('token: "plex-tok:123"', rendered)
            self.assertIn('apikey: "tmdb-key"', rendered)
            self.assertIn('token: "radarr-tok"', rendered)
            # Unsupplied tautulli/sonarr stay empty
            self.assertIn("tautulli:\n  url: http://192.168.1.50:8181\n  apikey: \n", rendered)
            self.assertIn("sonarr:\n  url: http://192.168.1.50:8989\n  token: \n", rendered)

            # Existing live config with real tokens must never be overwritten
            live.write_text("plex:\n  token: real-secret-token\n", encoding="utf-8")
            tmpl.write_text("plex:\n  token:\n  timeout: 90\n", encoding="utf-8")

            created_again = migrate.ensure_kometa_config(
                kdir, locip="10.0.0.1", tokens={"plex": "new-tok"}
            )
            self.assertFalse(created_again)
            self.assertEqual(
                live.read_text(encoding="utf-8"),
                "plex:\n  token: real-secret-token\n",
            )

    def test_rejects_non_regular_target_and_missing_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            kdir = Path(tmp) / "missing_tmpl"
            kdir.mkdir()
            with self.assertRaises(RuntimeError):
                migrate.ensure_kometa_config(kdir)

            kdir_bad = Path(tmp) / "bad_target"
            (kdir_bad / "config.yml").mkdir(parents=True)
            (kdir_bad / "config.yml.template").write_text("plex:\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                migrate.ensure_kometa_config(kdir_bad)

    def test_sets_group_0640_and_falls_back_with_warning_on_chgrp_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            kdir = Path(tmp) / "plex-meta-manager"
            kdir.mkdir()
            (kdir / "config.yml.template").write_text("plex:\n  token: \n", encoding="utf-8")
            warn_out = io.StringIO()

            created = migrate.ensure_kometa_config(
                kdir,
                locip="192.168.1.50",
                tokens={"plex": "secret-tok"},
                gid=os.getgid(),
                warning_stream=warn_out,
            )
            self.assertTrue(created)
            live = kdir / "config.yml"
            self.assertEqual(stat.S_IMODE(live.stat().st_mode), 0o640)
            self.assertEqual(live.stat().st_gid, os.getgid())
            self.assertEqual(warn_out.getvalue(), "")

            # Fallback when operator is not yet in the mediabox group
            kdir2 = Path(tmp) / "plex-meta-manager-fallback"
            kdir2.mkdir()
            (kdir2 / "config.yml.template").write_text("plex:\n  token: \n", encoding="utf-8")
            warn_out2 = io.StringIO()
            with mock.patch("lib.migrate.os.chown", side_effect=PermissionError("not in group")):
                created2 = migrate.ensure_kometa_config(
                    kdir2,
                    locip="192.168.1.50",
                    tokens={"plex": "secret-tok"},
                    gid=99999,
                    warning_stream=warn_out2,
                )
            self.assertTrue(created2)
            live2 = kdir2 / "config.yml"
            self.assertEqual(stat.S_IMODE(live2.stat().st_mode), 0o644)
            self.assertIn("usermod -aG mediabox", warn_out2.getvalue())


class TestFillKometaMissingTokens(unittest.TestCase):
    def test_fills_only_blank_sections_and_preserves_existing_tokens_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "config.yml"
            live.write_text(
                "# Header comment\n"
                "plex:\n"
                "  url: http://192.168.1.50:32400\n"
                "  token: existing-plex-token\n"
                "tautulli:\n"
                "  url: http://192.168.1.50:8181\n"
                "  apikey:   # fill me\n"
                "radarr:\n"
                "  url: http://192.168.1.50:7878\n"
                "  token: \n"
                "sonarr:\n"
                "  url: http://192.168.1.50:8989\n"
                '  token: ""\n',
                encoding="utf-8",
            )
            os.chmod(live, 0o640)

            updated = migrate.fill_kometa_missing_tokens(
                live,
                {
                    "plex": "should-not-overwrite",
                    "tautulli": "tautulli-auto-key",
                    "radarr": "radarr-auto-key",
                    "sonarr": "sonarr-auto-key",
                    "lidarr": "ignored-not-in-kometa",
                },
            )
            self.assertEqual(updated, ["tautulli", "radarr", "sonarr"])
            self.assertEqual(stat.S_IMODE(live.stat().st_mode), 0o640)

            text = live.read_text(encoding="utf-8")
            self.assertIn("# Header comment\n", text)
            self.assertIn("  token: existing-plex-token\n", text)
            self.assertIn('  apikey: "tautulli-auto-key"\n', text)
            self.assertIn('  token: "radarr-auto-key"\n', text)
            self.assertIn('  token: "sonarr-auto-key"\n', text)

            # Re-running is a no-op
            self.assertEqual(
                migrate.fill_kometa_missing_tokens(live, {"radarr": "other", "sonarr": "other"}),
                [],
            )

    def test_missing_file_returns_empty_and_symlink_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                migrate.fill_kometa_missing_tokens(root / "missing.yml", {"radarr": "k"}),
                [],
            )
            real = root / "real.yml"
            real.write_text("radarr:\n  token: \n", encoding="utf-8")
            link = root / "config.yml"
            link.symlink_to(real)
            with self.assertRaises(RuntimeError):
                migrate.fill_kometa_missing_tokens(link, {"radarr": "k"})
            self.assertEqual(real.read_text(encoding="utf-8"), "radarr:\n  token: \n")

    def test_refuses_world_readable_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "config.yml"
            original = (
                "plex:\n  token: \ntautulli:\n  apikey: \nradarr:\n  token: \nsonarr:\n  token: \n"
            )
            live.write_text(original, encoding="utf-8")
            os.chmod(live, 0o644)

            with self.assertRaises(PermissionError) as ctx:
                migrate.fill_kometa_missing_tokens(
                    live,
                    {
                        "plex": "plex-tok",
                        "tautulli": "tautulli-tok",
                        "radarr": "radarr-tok",
                        "sonarr": "sonarr-tok",
                    },
                )
            self.assertIn("640", str(ctx.exception))
            self.assertEqual(live.read_text(encoding="utf-8"), original)

    def test_atomic_write_preserves_original_on_write_error_and_chown_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            kdir = Path(tmp)
            live = kdir / "config.yml"
            original = "radarr:\n  url: http://192.168.1.50:7878\n  token: \n"
            live.write_text(original, encoding="utf-8")
            os.chmod(live, 0o640)

            # Simulated disk-full / replace error leaves original untouched with no temp leftovers
            with (
                mock.patch("lib.migrate.os.replace", side_effect=OSError(28, "No space left")),
                self.assertRaises(OSError),
            ):
                migrate.fill_kometa_missing_tokens(live, {"radarr": "new-key"})
            self.assertEqual(live.read_text(encoding="utf-8"), original)
            self.assertEqual(list(kdir.glob(".config.yml.tmp.*")), [])

            # Simulated chown PermissionError aborts cleanly without falling back to 0644
            with (
                mock.patch("lib.migrate.os.chown", side_effect=PermissionError("not in group")),
                self.assertRaises(PermissionError),
            ):
                migrate.fill_kometa_missing_tokens(live, {"radarr": "new-key"})
            self.assertEqual(live.read_text(encoding="utf-8"), original)
            self.assertEqual(stat.S_IMODE(live.stat().st_mode), 0o640)
            self.assertEqual(list(kdir.glob(".config.yml.tmp.*")), [])


class TestEnsureDirGroupWritable(unittest.TestCase):
    def test_sets_group_and_setgid_ignores_symlinks_and_handles_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "cache"
            target.mkdir()
            os.chmod(target, 0o755)
            my_uid = os.getuid()
            my_gid = os.getgid()

            # Already writable by owner uid -> True with no chown needed
            self.assertTrue(migrate.ensure_dir_group_writable(target, my_uid, my_gid))

            # Different container uid, same group -> adds setgid + group rwx (0o2775)
            self.assertTrue(migrate.ensure_dir_group_writable(target, my_uid + 999, my_gid))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o2775)
            self.assertTrue(migrate.check_dir_writable_by_ids(target, my_uid + 999, my_gid))

            # PermissionError on chown returns False without widening mode
            denied = root / "denied"
            denied.mkdir()
            os.chmod(denied, 0o755)
            with mock.patch("lib.migrate.os.chown", side_effect=PermissionError("not in group")):
                self.assertFalse(
                    migrate.ensure_dir_group_writable(denied, my_uid + 999, my_gid + 999)
                )
            self.assertEqual(stat.S_IMODE(denied.stat().st_mode), 0o755)

            # Non-POSIX / read-only filesystem OSError (e.g. EOPNOTSUPP) returns False cleanly
            with mock.patch(
                "lib.migrate.os.chown",
                side_effect=OSError(errno.EOPNOTSUPP, "Operation not supported"),
            ):
                self.assertFalse(
                    migrate.ensure_dir_group_writable(denied, my_uid + 999, my_gid + 999)
                )
            self.assertEqual(stat.S_IMODE(denied.stat().st_mode), 0o755)

            # Symlinks are never modified
            link = root / "link"
            link.symlink_to(denied)
            self.assertFalse(migrate.ensure_dir_group_writable(link, my_uid + 999, my_gid))


class TestImmichStorageMigration(unittest.TestCase):
    def test_migrate_and_init_immich_storage_folders_and_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_dir = root / "old-photos"
            new_dir = root / "new-immich"
            old_dir.mkdir()
            new_dir.mkdir()
            # Keep an unrelated user folder in old_dir to confirm it is never touched.
            user_album = old_dir / "2024"
            user_album.mkdir()
            (user_album / "pic.jpg").write_text("jpg", encoding="utf-8")

            for name in ("library", "upload", "thumbs"):
                sub = old_dir / name
                sub.mkdir()
                (sub / ".immich").write_text("", encoding="utf-8")
            (old_dir / "upload" / "existing.jpg").write_text("data", encoding="utf-8")

            self.assertFalse(migrate.has_immich_storage_markers(new_dir))
            self.assertEqual(
                migrate.find_immich_system_folders(old_dir),
                ["library", "thumbs", "upload"],
            )

            moved = migrate.migrate_immich_storage_folders(
                old_dir, new_dir, puid=os.getuid(), pgid=os.getgid()
            )
            self.assertEqual(moved, ["library", "thumbs", "upload"])
            self.assertTrue(migrate.has_immich_storage_markers(new_dir))
            self.assertTrue((new_dir / "upload" / "existing.jpg").is_file())
            self.assertFalse((old_dir / "upload").exists())
            # Unrelated user photos in old_dir stay untouched.
            self.assertTrue((user_album / "pic.jpg").is_file())

            # Fresh target can be initialized with empty markers directly.
            fresh_dir = root / "fresh-immich"
            fresh_dir.mkdir()
            self.assertFalse(migrate.has_immich_storage_markers(fresh_dir))
            migrate.init_immich_storage_markers(fresh_dir, puid=os.getuid(), pgid=os.getgid())
            self.assertTrue(migrate.has_immich_storage_markers(fresh_dir))

    def test_immich_storage_helpers_reject_symlinks_and_leave_unmarked_user_dirs_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Dangling .immich symlink must be rejected rather than creating the symlink target.
            sym_photo = root / "sym-photo"
            (sym_photo / "library").mkdir(parents=True)
            victim = root / "operator-secret-target"
            (sym_photo / "library" / ".immich").symlink_to(victim)
            with self.assertRaises(RuntimeError):
                migrate.init_immich_storage_markers(sym_photo, puid=os.getuid(), pgid=os.getgid())
            self.assertFalse(victim.exists())

            # Unmarked user directories named backups/library must not be treated as Immich folders.
            old_dir = root / "user-archive"
            new_dir = root / "immich-managed"
            old_dir.mkdir()
            new_dir.mkdir()
            user_backups = old_dir / "backups"
            user_backups.mkdir()
            (user_backups / "notes.txt").write_text("keep", encoding="utf-8")
            # Symlinked system folder is also ignored by discovery.
            real_ext = root / "ext-target"
            real_ext.mkdir()
            (real_ext / ".immich").write_text("", encoding="utf-8")
            (old_dir / "upload").symlink_to(real_ext)

            self.assertEqual(migrate.find_immich_system_folders(old_dir), [])
            moved = migrate.migrate_immich_storage_folders(
                old_dir, new_dir, puid=os.getuid(), pgid=os.getgid()
            )
            self.assertEqual(moved, [])
            self.assertTrue((user_backups / "notes.txt").is_file())
            self.assertTrue((old_dir / "upload").is_symlink())

    def test_migrate_immich_storage_preflights_overlap_collisions_cross_fs_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_dir = root / "old-immich"
            old_dir.mkdir()
            for name in ("backups", "encoded-video", "library", "profile", "thumbs", "upload"):
                sub = old_dir / name
                sub.mkdir()
                (sub / ".immich").write_text("", encoding="utf-8")
            (old_dir / "library" / "pic.jpg").write_text("img", encoding="utf-8")

            # Nested destination inside an Immich system folder fails before moving any folder
            # and without creating the rejected destination directory.
            nested_dst = old_dir / "library" / "nested"
            with self.assertRaises(RuntimeError):
                migrate.migrate_immich_storage_folders(
                    old_dir, nested_dst, puid=os.getuid(), pgid=os.getgid()
                )
            self.assertTrue((old_dir / "backups" / ".immich").is_file())
            self.assertFalse(nested_dst.exists())

            # Non-empty colliding destination folder aborts before moving anything or stamping markers.
            colliding_dst = root / "colliding-dst"
            (colliding_dst / "library").mkdir(parents=True)
            (colliding_dst / "library" / "existing.jpg").write_text("keep", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                migrate.migrate_immich_storage_folders(
                    old_dir, colliding_dst, puid=os.getuid(), pgid=os.getgid()
                )
            self.assertTrue((old_dir / "backups" / ".immich").is_file())
            self.assertFalse((colliding_dst / "library" / ".immich").exists())

            # Cross-filesystem move refuses automatic copytree+rmtree and leaves source intact.
            cross_dst = root / "cross-dst"
            cross_dst.mkdir()
            orig_stat = Path.stat

            def fake_stat(path_self: Path, *args, **kwargs):
                st = orig_stat(path_self, *args, **kwargs)
                if path_self == cross_dst:
                    return mock.MagicMock(st_dev=st.st_dev + 999, st_mode=st.st_mode)
                return st

            with (
                mock.patch.object(Path, "stat", fake_stat),
                self.assertRaises(RuntimeError) as cross_ctx,
            ):
                migrate.migrate_immich_storage_folders(
                    old_dir, cross_dst, puid=os.getuid(), pgid=os.getgid()
                )
            self.assertIn("filesystem", str(cross_ctx.exception).lower())
            self.assertTrue((old_dir / "backups" / ".immich").is_file())

            # Mid-move OSError rolls back already-renamed folders and preserves pre-existing empty dst.
            rollback_dst = root / "rollback-dst"
            (rollback_dst / "encoded-video").mkdir(parents=True)
            real_rename = os.rename
            rename_count = 0

            def failing_rename(src: str | Path, dst: str | Path) -> None:
                nonlocal rename_count
                rename_count += 1
                if rename_count == 2:
                    raise OSError("simulated mid-move failure")
                real_rename(src, dst)

            with (
                mock.patch("lib.migrate.os.rename", side_effect=failing_rename),
                self.assertRaises(OSError),
            ):
                migrate.migrate_immich_storage_folders(
                    old_dir, rollback_dst, puid=os.getuid(), pgid=os.getgid()
                )
            self.assertTrue((old_dir / "backups" / ".immich").is_file())
            self.assertFalse((rollback_dst / "backups").exists())
            self.assertTrue((rollback_dst / "encoded-video").is_dir())

    def test_migrate_immich_storage_propagates_unreadable_source_nonwritable_dir_and_marker_rollback(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Unsearchable old_dir or subdir raises PermissionError instead of stamping empty markers.
            locked_old = root / "locked-old"
            (locked_old / "library").mkdir(parents=True)
            (locked_old / "library" / ".immich").write_text("", encoding="utf-8")
            locked_new = root / "locked-new"
            os.chmod(locked_old / "library", 0o000)
            try:
                with self.assertRaises(PermissionError):
                    migrate.migrate_immich_storage_folders(
                        locked_old, locked_new, puid=os.getuid(), pgid=os.getgid()
                    )
                self.assertFalse(locked_new.exists())
            finally:
                os.chmod(locked_old / "library", 0o700)

            os.chmod(locked_old, 0o000)
            try:
                with self.assertRaises(PermissionError):
                    migrate.migrate_immich_storage_folders(
                        locked_old, locked_new, puid=os.getuid(), pgid=os.getgid()
                    )
                self.assertFalse(locked_new.exists())
            finally:
                os.chmod(locked_old, 0o700)

            # Non-writable source subdirectory (mode 0555) fails preflight before moving earlier dirs.
            ro_old = root / "ro-old"
            for name in ("backups", "library"):
                (ro_old / name).mkdir(parents=True)
                (ro_old / name / ".immich").write_text("", encoding="utf-8")
            ro_new = root / "ro-new"
            os.chmod(ro_old / "library", 0o555)
            try:
                with self.assertRaises(PermissionError):
                    migrate.migrate_immich_storage_folders(
                        ro_old, ro_new, puid=os.getuid(), pgid=os.getgid()
                    )
                self.assertTrue((ro_old / "backups" / ".immich").is_file())
                self.assertFalse(ro_new.exists())
            finally:
                os.chmod(ro_old / "library", 0o700)

            # Pre-existing symlinked .immich in an unmoved destination folder fails preflight
            # without moving other folders (or rolls back if marker init raises).
            src_partial = root / "src-partial"
            (src_partial / "library").mkdir(parents=True)
            (src_partial / "library" / ".immich").write_text("", encoding="utf-8")
            dst_bad_marker = root / "dst-bad-marker"
            (dst_bad_marker / "backups").mkdir(parents=True)
            (dst_bad_marker / "backups" / ".immich").symlink_to(root / "outside-target")
            with self.assertRaises(RuntimeError):
                migrate.migrate_immich_storage_folders(
                    src_partial, dst_bad_marker, puid=os.getuid(), pgid=os.getgid()
                )
            self.assertTrue((src_partial / "library" / ".immich").is_file())
            self.assertFalse((dst_bad_marker / "library").exists())

    def test_validate_media_root_enforces_safety_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "mediabox"
            repo.mkdir()
            photo_dir = root / "immich-data"
            photo_dir.mkdir()
            valid_existing = root / "media-data"
            valid_existing.mkdir()
            valid_new = root / "new-media-root"
            link_path = root / "media-link"
            link_path.symlink_to(valid_existing)
            regular_file = root / "not-a-dir"
            regular_file.write_text("x", encoding="utf-8")

            self.assertEqual(
                migrate.validate_media_root(valid_existing, repo_root=repo, photo_dir=photo_dir),
                valid_existing,
            )
            self.assertEqual(
                migrate.validate_media_root(valid_new, repo_root=repo, photo_dir=photo_dir),
                valid_new,
            )

            for bad in (
                Path("relative/media"),
                Path("/"),
                link_path,
                regular_file,
                root / "bad:colon",
                root / "bad\nline",
                repo,
                repo / "content",
                root,
                photo_dir,
                photo_dir / "sub",
            ):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    migrate.validate_media_root(bad, repo_root=repo, photo_dir=photo_dir)

            # Ancestor symlinks resolving to paths with ':' or '\n' must be rejected.
            colon_target = root / "disk:1"
            colon_target.mkdir()
            colon_link = root / "mnt-colon"
            colon_link.symlink_to(colon_target)
            with self.assertRaises(ValueError):
                migrate.validate_media_root(
                    colon_link / "media", repo_root=repo, photo_dir=photo_dir
                )

            nl_target = root / "disk\n2"
            nl_target.mkdir()
            nl_link = root / "mnt-nl"
            nl_link.symlink_to(nl_target)
            with self.assertRaises(ValueError):
                migrate.validate_media_root(nl_link / "media", repo_root=repo, photo_dir=photo_dir)

            # Overlap with IMMICH_EXTERNAL_PHOTODIR must be rejected.
            ext_photo_dir = root / "external-photos"
            ext_photo_dir.mkdir()
            for overlap in (ext_photo_dir, ext_photo_dir / "sub"):
                with self.subTest(ext_overlap=overlap), self.assertRaises(ValueError):
                    migrate.validate_media_root(
                        overlap,
                        repo_root=repo,
                        photo_dir=photo_dir,
                        external_photo_dir=ext_photo_dir,
                    )

    def test_validate_backrest_repos_dir_accepts_disjoint_and_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / "mediabox"
            repo.mkdir()
            photo_dir = base / "immich-data"
            photo_dir.mkdir()
            ext_photo_dir = base / "external-photos"
            ext_photo_dir.mkdir()
            media_root = base / "unified-data"
            media_root.mkdir()
            valid_repos = base / "restic-repos"
            valid_repos.mkdir()

            self.assertEqual(
                migrate.validate_backrest_repos_dir(
                    valid_repos,
                    repo_root=repo,
                    photo_dir=photo_dir,
                    external_photo_dir=ext_photo_dir,
                    media_root=media_root,
                ),
                valid_repos,
            )

            symlink_repos = base / "repos-link"
            symlink_repos.symlink_to(valid_repos)
            regular_file = base / "not-a-dir"
            regular_file.write_text("x", encoding="utf-8")

            for bad in (
                Path("relative/repos"),
                Path("/"),
                symlink_repos,
                regular_file,
                Path("/tmp/bad:colon"),
                Path("/tmp/bad\nline"),
                repo,
                repo / "backrest",
                photo_dir,
                photo_dir / "backups",
                ext_photo_dir,
                media_root,
                media_root / "torrents",
            ):
                with self.subTest(bad=str(bad)), self.assertRaises(ValueError):
                    migrate.validate_backrest_repos_dir(
                        bad,
                        repo_root=repo,
                        photo_dir=photo_dir,
                        external_photo_dir=ext_photo_dir,
                        media_root=media_root,
                    )

    def test_find_restic_repos_detects_root_and_child_repos_and_skips_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()

            # Case 1: repo directly at root.
            root_repo = base / "single-repo"
            (root_repo / "data").mkdir(parents=True)
            (root_repo / "keys").mkdir()
            (root_repo / "config").write_text("cfg", encoding="utf-8")
            self.assertEqual(migrate.find_restic_repos(root_repo), ["/repos"])

            # Case 2: parent dir with child repos, non-repo dir, and symlinked repo.
            parent = base / "repos-parent"
            for name in ("laptop-backup", "mediabox-db"):
                sub = parent / name
                (sub / "data").mkdir(parents=True)
                (sub / "keys").mkdir()
                (sub / "config").write_text("cfg", encoding="utf-8")
            (parent / "notes" / "data").mkdir(parents=True)
            (parent / "notes" / "config").write_text("not-a-repo", encoding="utf-8")
            (parent / "link-repo").symlink_to(parent / "laptop-backup")
            self.assertEqual(
                migrate.find_restic_repos(parent),
                ["/repos/laptop-backup", "/repos/mediabox-db"],
            )

            # Case 3: missing dir or regular file.
            self.assertEqual(migrate.find_restic_repos(base / "does-not-exist"), [])
            reg = base / "file.txt"
            reg.write_text("x", encoding="utf-8")
            self.assertEqual(migrate.find_restic_repos(reg), [])


class TestFindJackettIndexers(unittest.TestCase):
    def test_find_jackett_indexers_lists_regular_json_stems_and_skips_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            indexers = base / "jackett" / "Jackett" / "Indexers"
            indexers.mkdir(parents=True)
            (indexers / "torrentleech.json").write_text("{}", encoding="utf-8")
            (indexers / "1337x.json").write_text("{}", encoding="utf-8")
            (indexers / ".hidden.json").write_text("{}", encoding="utf-8")
            (indexers / "1337x.json.bak").write_text("{}", encoding="utf-8")
            (indexers / "notes.txt").write_text("notes", encoding="utf-8")
            (indexers / "subdir.json").mkdir()
            (indexers / "linked.json").symlink_to(indexers / "1337x.json")

            self.assertEqual(
                migrate.find_jackett_indexers(base / "jackett"),
                ["1337x", "torrentleech"],
            )

            # Symlinked Indexers directory must return [].
            jackett2 = base / "jackett2" / "Jackett"
            jackett2.mkdir(parents=True)
            (jackett2 / "Indexers").symlink_to(indexers)
            self.assertEqual(migrate.find_jackett_indexers(base / "jackett2"), [])

            # Missing directory must return [].
            self.assertEqual(migrate.find_jackett_indexers(base / "missing"), [])


if __name__ == "__main__":
    unittest.main()
