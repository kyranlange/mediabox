"""Unit tests for Phase 3 Homepage env management and 3-way template merging."""

import os
import re
import stat
import tempfile
import unittest
from pathlib import Path

from lib import homepage


class TestEnsureHomepageEnv(unittest.TestCase):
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

    def test_creates_chmod_600_starter_env_with_all_widget_vars(self):
        hdir = self.root / "homepage"
        created = homepage.ensure_homepage_env(hdir)

        env_file = hdir / ".env"
        self.assertTrue(created)
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        text = env_file.read_text(encoding="utf-8")
        for key in homepage.HOMEPAGE_VAR_KEYS:
            self.assertIn(f"{key}=", text)
        self.assertIn("HOMEPAGE_VAR_DELUGE_PASSWORD", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_SONARR_API_KEY", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_WUD_API_KEY", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_PLEX_TOKEN", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_PLEX_URL", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_IMMICH_API_KEY", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_BESZEL_USERNAME", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_BESZEL_PASSWORD", homepage.HOMEPAGE_VAR_KEYS)
        self.assertIn("HOMEPAGE_VAR_UPTIME_KUMA_SLUG", homepage.HOMEPAGE_VAR_KEYS)

    def test_prep_services_placeholders_match_homepage_var_keys(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        referenced = set(re.findall(r"\{\{(HOMEPAGE_VAR_[A-Z0-9_]+)\}\}", text))
        self.assertEqual(referenced, set(homepage.HOMEPAGE_VAR_KEYS))

    def test_wud_service_card_uses_valid_icon_and_api_key_widget(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - WUD:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "WUD service card missing from prep/services.yaml")
        assert match is not None
        wud_block = match.group(1)
        self.assertIn('icon: "whats-up-docker.png"', wud_block)
        self.assertIn("type: whatsupdocker", wud_block)
        self.assertIn("url: http://locip:3000", wud_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_WUD_API_KEY}}"', wud_block)

    def test_speedtest_widgets_use_v2_api_tokens(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")

        for name, token in (
            ("Speedtest", "HOMEPAGE_VAR_SPEEDTEST_API_KEY"),
            ("Speedtest (VPN)", "HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY"),
        ):
            with self.subTest(widget=name):
                match = re.search(
                    rf"(?ms)^    - {re.escape(name)}:\n(.*?)(?=^    - |\Z)",
                    text,
                )
                self.assertIsNotNone(match, f"{name} service card missing from prep/services.yaml")
                assert match is not None
                self.assertIn("type: speedtest", match.group(1))
                self.assertIn("version: 2", match.group(1))
                self.assertIn(f'key: "{{{{{token}}}}}"', match.group(1))
                self.assertIn(token, homepage.HOMEPAGE_VAR_KEYS)

    def test_immich_service_card_uses_v2_widget_and_api_key(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - Immich:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Immich service card missing from prep/services.yaml")
        assert match is not None
        immich_block = match.group(1)
        self.assertIn('icon: "immich.png"', immich_block)
        self.assertIn("href: http://locip:2283", immich_block)
        self.assertIn("container: immich-server", immich_block)
        self.assertIn("type: immich", immich_block)
        self.assertIn("url: http://locip:2283", immich_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_IMMICH_API_KEY}}"', immich_block)
        self.assertIn("version: 2", immich_block)

    def test_syncthing_service_card_uses_widget_and_api_key(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - Syncthing:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Syncthing service card missing from prep/services.yaml")
        assert match is not None
        st_block = match.group(1)
        self.assertIn('icon: "syncthing.png"', st_block)
        self.assertIn('href: "http://locip:8384"', st_block)
        self.assertIn("container: syncthing", st_block)
        self.assertIn("type: syncthing", st_block)
        self.assertIn("url: http://locip:8384", st_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_SYNCTHING_API_KEY}}"', st_block)
        self.assertIn("HOMEPAGE_VAR_SYNCTHING_API_KEY", homepage.HOMEPAGE_VAR_KEYS)

    def test_prowlarr_service_card_uses_widget_and_api_key(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - Prowlarr:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Prowlarr service card missing from prep/services.yaml")
        assert match is not None
        prowlarr_block = match.group(1)
        self.assertIn('icon: "prowlarr.png"', prowlarr_block)
        self.assertIn("href: http://locip:9696", prowlarr_block)
        self.assertIn("ping: http://locip:9696", prowlarr_block)
        self.assertIn("container: prowlarr", prowlarr_block)
        self.assertIn("type: prowlarr", prowlarr_block)
        self.assertIn("url: http://locip:9696", prowlarr_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_PROWLARR_API_KEY}}"', prowlarr_block)
        self.assertIn("HOMEPAGE_VAR_PROWLARR_API_KEY", homepage.HOMEPAGE_VAR_KEYS)

    def test_seerr_service_card_replaces_ombi_with_seerr_widget_and_api_key(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        self.assertNotIn("    - Ombi:", text)
        self.assertNotIn("HOMEPAGE_VAR_OMBI_API_KEY", homepage.HOMEPAGE_VAR_KEYS)

        match = re.search(r"(?ms)^    - Seerr:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Seerr service card missing from prep/services.yaml")
        assert match is not None
        seerr_block = match.group(1)
        self.assertIn('icon: "seerr.png"', seerr_block)
        self.assertIn('href: "http://locip:5055"', seerr_block)
        self.assertIn('ping: "http://locip:5055"', seerr_block)
        self.assertIn("container: seerr", seerr_block)
        self.assertIn("type: seerr", seerr_block)
        self.assertIn("url: http://locip:5055", seerr_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_SEERR_API_KEY}}"', seerr_block)
        self.assertIn("HOMEPAGE_VAR_SEERR_API_KEY", homepage.HOMEPAGE_VAR_KEYS)

    def test_bazarr_service_card_uses_widget_and_api_key(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - Bazarr:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Bazarr service card missing from prep/services.yaml")
        assert match is not None
        bazarr_block = match.group(1)
        self.assertIn('icon: "bazarr.png"', bazarr_block)
        self.assertIn('href: "http://locip:6767"', bazarr_block)
        self.assertIn('ping: "http://locip:6767"', bazarr_block)
        self.assertIn("container: bazarr", bazarr_block)
        self.assertIn("type: bazarr", bazarr_block)
        self.assertIn("url: http://locip:6767", bazarr_block)
        self.assertIn('key: "{{HOMEPAGE_VAR_BAZARR_API_KEY}}"', bazarr_block)
        self.assertIn("HOMEPAGE_VAR_BAZARR_API_KEY", homepage.HOMEPAGE_VAR_KEYS)

    def test_cleanuparr_service_card_present(self):
        services_yaml = Path(__file__).resolve().parent.parent / "prep" / "services.yaml"
        text = services_yaml.read_text(encoding="utf-8")
        match = re.search(r"(?ms)^    - Cleanuparr:\n(.*?)(?=^    - |\Z)", text)
        self.assertIsNotNone(match, "Cleanuparr service card missing from prep/services.yaml")
        assert match is not None
        cleanuparr_block = match.group(1)
        self.assertIn('icon: "cleanuparr.png"', cleanuparr_block)
        self.assertIn('href: "http://locip:11011"', cleanuparr_block)
        self.assertIn('ping: "http://locip:11011/health"', cleanuparr_block)
        self.assertIn("container: cleanuparr", cleanuparr_block)

    def test_prep_docker_yaml_uses_internal_dockerproxy_service_name(self):
        docker_yaml = Path(__file__).resolve().parent.parent / "prep" / "docker.yaml"
        text = docker_yaml.read_text(encoding="utf-8")
        self.assertIn("host: dockerproxy", text)
        self.assertIn("port: 2375", text)
        self.assertNotIn("host: locip", text)

    def test_set_homepage_plex_url_updates_defaults_but_preserves_custom_url(self):
        hdir = self.root / "homepage"
        homepage.ensure_homepage_env(hdir)
        env_file = hdir / ".env"

        # Empty value gets populated with default HTTP URL
        self.assertTrue(
            homepage.set_homepage_plex_url(hdir, "http://192.168.1.50:32400", "192.168.1.50")
        )
        self.assertIn(
            "HOMEPAGE_VAR_PLEX_URL=http://192.168.1.50:32400", env_file.read_text(encoding="utf-8")
        )

        # Default HTTP URL upgrades cleanly to detected plex.direct HTTPS URL
        plex_direct = "https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400"
        self.assertTrue(homepage.set_homepage_plex_url(hdir, plex_direct, "192.168.1.50"))
        self.assertIn(f"HOMEPAGE_VAR_PLEX_URL={plex_direct}", env_file.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        # Same URL is a no-op
        self.assertFalse(homepage.set_homepage_plex_url(hdir, plex_direct, "192.168.1.50"))

        # Custom reverse-proxy URL set by the user is preserved untouched
        text = env_file.read_text(encoding="utf-8").replace(
            f"HOMEPAGE_VAR_PLEX_URL={plex_direct}",
            "HOMEPAGE_VAR_PLEX_URL=https://plex.example.com",
        )
        env_file.write_text(text, encoding="utf-8")
        self.assertFalse(homepage.set_homepage_plex_url(hdir, plex_direct, "192.168.1.50"))
        self.assertIn(
            "HOMEPAGE_VAR_PLEX_URL=https://plex.example.com", env_file.read_text(encoding="utf-8")
        )

    def test_preserves_existing_values_appends_missing_keys_and_restores_mode(self):
        hdir = self.root / "homepage"
        hdir.mkdir()
        env_file = hdir / ".env"
        env_file.write_text(
            "HOMEPAGE_VAR_SONARR_API_KEY=real-sonarr-secret\n"
            "HOMEPAGE_VAR_DELUGE_PASSWORD='pa$s #1'\n",
            encoding="utf-8",
        )
        os.chmod(env_file, 0o644)

        created = homepage.ensure_homepage_env(hdir)

        self.assertFalse(created)
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        text = env_file.read_text(encoding="utf-8")
        self.assertIn("HOMEPAGE_VAR_SONARR_API_KEY=real-sonarr-secret", text)
        self.assertIn("HOMEPAGE_VAR_DELUGE_PASSWORD='pa$s #1'", text)
        for key in homepage.HOMEPAGE_VAR_KEYS:
            self.assertIn(f"{key}=", text)

        # Running again is a no-op with no duplicated keys
        homepage.ensure_homepage_env(hdir)
        lines = env_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            sum(1 for ln in lines if ln.startswith("HOMEPAGE_VAR_SONARR_API_KEY=")),
            1,
        )

    def test_fill_homepage_env_keys_fills_only_empty_and_preserves_existing(self):
        hdir = self.root / "homepage"
        homepage.ensure_homepage_env(hdir)
        env_file = hdir / ".env"
        # Pre-populate one key so we can verify it is never overwritten
        text = env_file.read_text(encoding="utf-8").replace(
            "HOMEPAGE_VAR_SONARR_API_KEY=",
            "HOMEPAGE_VAR_SONARR_API_KEY=existing-sonarr-key",
        )
        env_file.write_text(text, encoding="utf-8")

        updated = homepage.fill_homepage_env_keys(
            hdir,
            {
                "HOMEPAGE_VAR_RADARR_API_KEY": "new-radarr-key",
                "HOMEPAGE_VAR_SONARR_API_KEY": "should-not-overwrite",
                "HOMEPAGE_VAR_SABNZBD_API_KEY": "sab$key #1",
            },
        )
        self.assertEqual(
            updated,
            ["HOMEPAGE_VAR_RADARR_API_KEY", "HOMEPAGE_VAR_SABNZBD_API_KEY"],
        )
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        result_text = env_file.read_text(encoding="utf-8")
        self.assertIn("HOMEPAGE_VAR_SONARR_API_KEY=existing-sonarr-key", result_text)
        self.assertIn("HOMEPAGE_VAR_RADARR_API_KEY=new-radarr-key", result_text)
        self.assertIn("HOMEPAGE_VAR_SABNZBD_API_KEY='sab$key #1'", result_text)

        # Second call with same keys is a no-op
        self.assertEqual(
            homepage.fill_homepage_env_keys(
                hdir,
                {
                    "HOMEPAGE_VAR_RADARR_API_KEY": "other-radarr-key",
                    "HOMEPAGE_VAR_SABNZBD_API_KEY": "other-sab-key",
                },
            ),
            [],
        )

    def test_duplicate_keys_preserve_non_empty_value(self):
        hdir = self.root / "homepage"
        hdir.mkdir()
        env_file = hdir / ".env"
        env_file.write_text(
            "HOMEPAGE_VAR_RADARR_API_KEY=\n"
            "HOMEPAGE_VAR_RADARR_API_KEY=user-hand-edited-key\n"
            "HOMEPAGE_VAR_SONARR_API_KEY=\n",
            encoding="utf-8",
        )
        os.chmod(env_file, 0o600)

        empty = homepage.find_empty_homepage_vars(
            hdir, ("HOMEPAGE_VAR_RADARR_API_KEY", "HOMEPAGE_VAR_SONARR_API_KEY")
        )
        self.assertEqual(empty, {"HOMEPAGE_VAR_SONARR_API_KEY"})

        updated = homepage.fill_homepage_env_keys(
            hdir,
            {
                "HOMEPAGE_VAR_RADARR_API_KEY": "discovered-radarr",
                "HOMEPAGE_VAR_SONARR_API_KEY": "discovered-sonarr",
            },
        )
        self.assertEqual(updated, ["HOMEPAGE_VAR_SONARR_API_KEY"])
        text = env_file.read_text(encoding="utf-8")
        self.assertIn("HOMEPAGE_VAR_RADARR_API_KEY=user-hand-edited-key", text)
        self.assertNotIn("discovered-radarr", text)
        self.assertIn("HOMEPAGE_VAR_SONARR_API_KEY=discovered-sonarr", text)

    def test_rejects_non_regular_target(self):
        hdir_dir = self.root / "bad_dir"
        (hdir_dir / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            homepage.ensure_homepage_env(hdir_dir)

        hdir_link = self.root / "bad_link"
        hdir_link.mkdir()
        external = self.root / "external.txt"
        external.write_text("keep\n", encoding="utf-8")
        (hdir_link / ".env").symlink_to(external)
        with self.assertRaises(RuntimeError):
            homepage.ensure_homepage_env(hdir_link)
        self.assertEqual(external.read_text(encoding="utf-8"), "keep\n")


class TestRenderAndSyncHomepage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.prep = self.root / "prep"
        self.target_dir = self.root / "homepage"
        self.base_dir = self.target_dir / ".base"
        self.prep.mkdir()
        self.target_dir.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_render_replaces_placeholders_literally(self):
        tmpl = "title: thishost Media Box\nhref: http://locip:8080\nhost: locip\n"
        rendered = homepage.render_homepage_template(tmpl, "192.168.1.50", "media$box\\1")
        self.assertEqual(
            rendered,
            "title: media$box\\1 Media Box\nhref: http://192.168.1.50:8080\nhost: 192.168.1.50\n",
        )

    def test_fresh_install_creates_target_and_base(self):
        tmpl = self.prep / "settings.yaml"
        target = self.target_dir / "settings.yaml"
        base = self.base_dir / "settings.yaml"
        tmpl.write_text("title: thishost Media Box\n", encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")

        self.assertEqual(status, "created")
        self.assertEqual(target.read_text(encoding="utf-8"), "title: nas01 Media Box\n")
        self.assertEqual(base.read_text(encoding="utf-8"), "title: nas01 Media Box\n")
        self.assertFalse((self.target_dir / "settings.yaml.new").exists())

    def test_unchanged_template_preserves_user_edits(self):
        tmpl = self.prep / "bookmarks.yaml"
        target = self.target_dir / "bookmarks.yaml"
        base = self.base_dir / "bookmarks.yaml"
        tmpl.write_text("- Social:\n    - Reddit: https://reddit.com\n", encoding="utf-8")

        self.assertEqual(
            homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01"),
            "created",
        )
        # User customizes bookmarks
        custom = "- Social:\n    - Reddit: https://reddit.com\n    - MySite: https://example.com\n"
        target.write_text(custom, encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status, "unchanged")
        self.assertEqual(target.read_text(encoding="utf-8"), custom)
        self.assertFalse((self.target_dir / "bookmarks.yaml.new").exists())

    def test_clean_three_way_merge_combines_upstream_and_user_edits(self):
        tmpl = self.prep / "services.yaml"
        target = self.target_dir / "services.yaml"
        base = self.base_dir / "services.yaml"

        v1 = (
            "- Downloading:\n"
            "    - Deluge:\n"
            "        href: http://locip:8112\n"
            "\n"
            "- Monitoring:\n"
            "    - Glances:\n"
            "        href: http://locip:61208\n"
        )
        tmpl.write_text(v1, encoding="utf-8")
        self.assertEqual(
            homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01"),
            "created",
        )

        # User edits Monitoring section
        user_v1 = target.read_text(encoding="utf-8").replace(
            "    - Glances:\n        href: http://192.168.1.10:61208\n",
            "    - Glances:\n        href: http://192.168.1.10:61208\n        description: Custom Monitor\n",
        )
        target.write_text(user_v1, encoding="utf-8")

        # Upstream adds Gluetun to Downloading section
        v2 = (
            "- Downloading:\n"
            "    - Gluetun:\n"
            "        description: VPN Gateway\n"
            "    - Deluge:\n"
            "        href: http://locip:8112\n"
            "\n"
            "- Monitoring:\n"
            "    - Glances:\n"
            "        href: http://locip:61208\n"
        )
        tmpl.write_text(v2, encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status, "merged")
        merged = target.read_text(encoding="utf-8")
        self.assertIn("- Gluetun:", merged)
        self.assertIn("description: Custom Monitor", merged)
        self.assertNotIn("<<<<<<<", merged)
        self.assertFalse((self.target_dir / "services.yaml.new").exists())
        self.assertEqual(
            base.read_text(encoding="utf-8"),
            homepage.render_homepage_template(v2, "192.168.1.10", "nas01"),
        )

    def test_merge_conflict_leaves_live_file_untouched_and_writes_new(self):
        tmpl = self.prep / "settings.yaml"
        target = self.target_dir / "settings.yaml"
        base = self.base_dir / "settings.yaml"

        tmpl.write_text("title: thishost Media Box\ntarget: _blank\n", encoding="utf-8")
        homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        original_base = base.read_text(encoding="utf-8")

        # Both user and upstream change the same line differently
        user_edit = "title: My Custom Dashboard\ntarget: _blank\n"
        target.write_text(user_edit, encoding="utf-8")
        tmpl.write_text("title: thishost Mediabox v2\ntarget: _blank\n", encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status, "conflict")
        self.assertEqual(target.read_text(encoding="utf-8"), user_edit)
        self.assertNotIn("<<<<<<<", target.read_text(encoding="utf-8"))
        new_file = self.target_dir / "settings.yaml.new"
        self.assertTrue(new_file.is_file())
        self.assertEqual(
            new_file.read_text(encoding="utf-8"),
            "title: nas01 Mediabox v2\ntarget: _blank\n",
        )
        self.assertEqual(base.read_text(encoding="utf-8"), original_base)

    def test_first_upgrade_without_base_defers_and_seeds_base_for_future_merge(self):
        tmpl = self.prep / "services.yaml"
        target = self.target_dir / "services.yaml"
        base = self.base_dir / "services.yaml"

        existing_live = (
            "- Downloading:\n"
            "    - Deluge:\n"
            "        key: secret-key\n"
            "\n"
            "- Monitoring:\n"
            "    - Glances:\n"
            "        description: System\n"
        )
        v1 = (
            "- Downloading:\n"
            "    - Deluge:\n"
            "        key: '{{HOMEPAGE_VAR_DELUGE_PASSWORD}}'\n"
            "\n"
            "- Monitoring:\n"
            "    - Glances:\n"
            "        description: System\n"
        )
        target.write_text(existing_live, encoding="utf-8")
        tmpl.write_text(v1, encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status, "deferred")
        self.assertEqual(target.read_text(encoding="utf-8"), existing_live)
        self.assertTrue(base.is_file())
        self.assertEqual(base.read_text(encoding="utf-8"), v1)
        new_file = self.target_dir / "services.yaml.new"
        self.assertTrue(new_file.is_file())
        self.assertEqual(new_file.read_text(encoding="utf-8"), v1)

        # Next upstream addition merges cleanly via 3-way merge using the seeded base
        v2 = (
            "- Downloading:\n"
            "    - Deluge:\n"
            "        key: '{{HOMEPAGE_VAR_DELUGE_PASSWORD}}'\n"
            "\n"
            "- Monitoring:\n"
            "    - Glances:\n"
            "        description: System\n"
            "\n"
            "- Utilities:\n"
            "    - WUD:\n"
            "        href: http://locip:3000\n"
        )
        tmpl.write_text(v2, encoding="utf-8")
        status2 = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status2, "merged")
        merged = target.read_text(encoding="utf-8")
        self.assertIn("key: secret-key", merged)
        self.assertIn("href: http://192.168.1.10:3000", merged)

    def test_merge_file_error_exit_raises_instead_of_conflict(self):
        tmpl = self.prep / "services.yaml"
        target = self.target_dir / "services.yaml"
        base = self.base_dir / "services.yaml"

        tmpl.write_text("title: v1\n", encoding="utf-8")
        homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        # NUL bytes make git merge-file exit 255 ("Cannot merge binary files")
        target.write_bytes(b"title: custom\x00binary\n")
        tmpl.write_text("title: v2\n", encoding="utf-8")

        with self.assertRaises(RuntimeError) as ctx:
            homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertIn("git merge-file", str(ctx.exception))

    def test_rejects_symlinks_for_target_base_and_new_paths(self):
        tmpl = self.prep / "services.yaml"
        tmpl.write_text("title: v1\n", encoding="utf-8")

        victim = self.root / "victim.txt"
        victim.write_text("do-not-touch\n", encoding="utf-8")

        # Symlink at target_path (fresh or with base)
        target_link = self.target_dir / "services.yaml"
        target_link.symlink_to(victim)
        base = self.base_dir / "services.yaml"
        with self.assertRaises(RuntimeError):
            homepage.sync_homepage_file(tmpl, target_link, base, "192.168.1.10", "nas01")
        self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch\n")
        target_link.unlink()

        # Symlink at base_path
        self.base_dir.mkdir(parents=True, exist_ok=True)
        base.symlink_to(victim)
        with self.assertRaises(RuntimeError):
            homepage.sync_homepage_file(tmpl, target_link, base, "192.168.1.10", "nas01")
        self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch\n")
        base.unlink()

        # Symlink at .new path during deferred/conflict write
        target_link.write_text("title: user\n", encoding="utf-8")
        new_link = self.target_dir / "services.yaml.new"
        new_link.symlink_to(victim)
        with self.assertRaises(RuntimeError):
            homepage.sync_homepage_file(tmpl, target_link, base, "192.168.1.10", "nas01")
        self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch\n")

    def test_existing_target_matching_rendered_initializes_base_and_cleans_new(self):
        tmpl = self.prep / "docker.yaml"
        target = self.target_dir / "docker.yaml"
        base = self.base_dir / "docker.yaml"
        stale_new = self.target_dir / "docker.yaml.new"

        tmpl.write_text("my-docker:\n  host: locip\n", encoding="utf-8")
        target.write_text("my-docker:\n  host: 192.168.1.10\n", encoding="utf-8")
        stale_new.write_text("stale\n", encoding="utf-8")

        status = homepage.sync_homepage_file(tmpl, target, base, "192.168.1.10", "nas01")
        self.assertEqual(status, "unchanged")
        self.assertEqual(base.read_text(encoding="utf-8"), "my-docker:\n  host: 192.168.1.10\n")
        self.assertFalse(stale_new.exists())


if __name__ == "__main__":
    unittest.main()
