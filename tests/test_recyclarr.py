"""Unit tests for lib/recyclarr.py declarative space-efficient config and sync helpers."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import recyclarr


class TestRecyclarrHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()

    def tearDown(self):
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_ensure_recyclarr_configs_writes_space_efficient_x265_defaults_without_overwriting(
        self,
    ):
        cfg_dir = self.root / "recyclarr" / "config"
        created = recyclarr.ensure_recyclarr_configs(cfg_dir, gid=os.getgid())

        self.assertEqual(created, ["settings.yml", "recyclarr.yml"])
        settings_path = cfg_dir / "settings.yml"
        recyclarr_path = cfg_dir / "recyclarr.yml"
        self.assertTrue(settings_path.is_file())
        self.assertTrue(recyclarr_path.is_file())
        self.assertEqual(stat.S_IMODE(settings_path.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(recyclarr_path.stat().st_mode), 0o640)

        settings_text = settings_path.read_text(encoding="utf-8")
        for expected in ("server:", "schedule:", "enabled: true", "cron:"):
            self.assertIn(expected, settings_text)

        cfg_text = recyclarr_path.read_text(encoding="utf-8")
        for expected in (
            "http://radarr:7878",
            "!secret radarr_api_key",
            "http://sonarr:8989",
            "!secret sonarr_api_key",
            "preferred_ratio: 0.0",
            "d1d67249d3890e49bc12e275d989a7e9",
            "72dae194fc92bf828f32cde7744e51a1",
            "name: Space-Efficient 1080p",
            "dc98083864ea246d05a42df0d05f81cc",
            "839bea857ed2c0a8e084f3cbdbd65ecb",
            "47435ece6b99a0b477caf360e79ba0bb",
            "9b64dff695c2115facf1b6ea59c9bd07",
            "score: 250",
            "upgrade:",
            "allowed: true",
        ):
            self.assertIn(expected, cfg_text)
        self.assertNotIn("90a3370d2d30cbaf08d9c23b856a12c8", cfg_text)

        # User edits must be preserved on subsequent runs.
        recyclarr_path.write_text("# custom\n", encoding="utf-8")
        self.assertEqual(recyclarr.ensure_recyclarr_configs(cfg_dir, gid=os.getgid()), [])
        self.assertEqual(recyclarr_path.read_text(encoding="utf-8"), "# custom\n")

        # Symlinked config directory or file must raise RuntimeError.
        link_dir = self.root / "link-cfg"
        link_dir.symlink_to(cfg_dir)
        with self.assertRaises(RuntimeError):
            recyclarr.ensure_recyclarr_configs(link_dir, gid=os.getgid())

        victim = self.root / "victim.yml"
        victim.write_text("keep\n", encoding="utf-8")
        sym_cfg_dir = self.root / "sym-cfg"
        sym_cfg_dir.mkdir()
        (sym_cfg_dir / "recyclarr.yml").symlink_to(victim)
        with self.assertRaises(RuntimeError):
            recyclarr.ensure_recyclarr_configs(sym_cfg_dir, gid=os.getgid())
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep\n")

    def test_sync_recyclarr_secrets_backfills_blank_keys_protects_perms_and_preserves_existing(
        self,
    ):
        cfg_dir = self.root / "recyclarr" / "config"
        secrets_path = cfg_dir / "secrets.yml"

        updated = recyclarr.sync_recyclarr_secrets(
            cfg_dir,
            radarr_api_key="radarr-tok-1",
            sonarr_api_key="sonarr-tok-2",
            gid=os.getgid(),
        )
        self.assertEqual(updated, ["radarr_api_key", "sonarr_api_key"])
        self.assertEqual(stat.S_IMODE(secrets_path.stat().st_mode), 0o640)
        text = secrets_path.read_text(encoding="utf-8")
        self.assertIn('radarr_api_key: "radarr-tok-1"', text)
        self.assertIn('sonarr_api_key: "sonarr-tok-2"', text)

        # Second call never overwrites existing populated values.
        self.assertEqual(
            recyclarr.sync_recyclarr_secrets(
                cfg_dir,
                radarr_api_key="new-radarr",
                sonarr_api_key="new-sonarr",
                gid=os.getgid(),
            ),
            [],
        )
        text2 = secrets_path.read_text(encoding="utf-8")
        self.assertIn('radarr_api_key: "radarr-tok-1"', text2)
        self.assertIn('sonarr_api_key: "sonarr-tok-2"', text2)

        # Partial backfill fills only blank keys.
        secrets_path.write_text('radarr_api_key: "keep"\nsonarr_api_key: ""\n', encoding="utf-8")
        os.chmod(secrets_path, 0o640)
        self.assertEqual(
            recyclarr.sync_recyclarr_secrets(
                cfg_dir,
                radarr_api_key="ignore-me",
                sonarr_api_key="fill-me",
                gid=os.getgid(),
            ),
            ["sonarr_api_key"],
        )
        text3 = secrets_path.read_text(encoding="utf-8")
        self.assertIn('radarr_api_key: "keep"', text3)
        self.assertIn('sonarr_api_key: "fill-me"', text3)

        # World-readable secrets.yml must raise PermissionError without writing.
        secrets_path.write_text('radarr_api_key: ""\n', encoding="utf-8")
        os.chmod(secrets_path, 0o644)
        with self.assertRaises(PermissionError):
            recyclarr.sync_recyclarr_secrets(
                cfg_dir,
                radarr_api_key="secret-must-not-write",
                sonarr_api_key="",
                gid=os.getgid(),
            )
        self.assertNotIn("secret-must-not-write", secrets_path.read_text(encoding="utf-8"))

        # Symlink secrets.yml must raise RuntimeError.
        victim = self.root / "victim-secrets.yml"
        victim.write_text("keep\n", encoding="utf-8")
        secrets_path.unlink()
        secrets_path.symlink_to(victim)
        with self.assertRaises(RuntimeError):
            recyclarr.sync_recyclarr_secrets(
                cfg_dir,
                radarr_api_key="radarr-tok-1",
                sonarr_api_key="",
                gid=os.getgid(),
            )
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep\n")

        # Control chars / whitespace rejected with ValueError.
        secrets_path.unlink()
        for bad in ("has space", "bad\nline", "bad\rline"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                recyclarr.sync_recyclarr_secrets(
                    cfg_dir, radarr_api_key=bad, sonarr_api_key="", gid=os.getgid()
                )

    def test_run_recyclarr_sync_invokes_docker_exec_and_handles_failures(self):
        with mock.patch(
            "lib.recyclarr.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout="ok", stderr=""),
        ) as run_mock:
            ok, detail = recyclarr.run_recyclarr_sync()
        self.assertTrue(ok)
        self.assertEqual(detail, "ok")
        self.assertEqual(
            run_mock.call_args.args[0],
            ["docker", "exec", "recyclarr", "recyclarr", "sync"],
        )

        with mock.patch(
            "lib.recyclarr.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="sync boom"),
        ):
            ok2, detail2 = recyclarr.run_recyclarr_sync()
        self.assertFalse(ok2)
        self.assertIn("sync boom", detail2)

        for exc in (subprocess.TimeoutExpired(["docker"], 60), OSError("docker missing")):
            with (
                self.subTest(exc=type(exc).__name__),
                mock.patch("lib.recyclarr.subprocess.run", side_effect=exc),
            ):
                ok3, detail3 = recyclarr.run_recyclarr_sync()
                self.assertFalse(ok3)
                self.assertTrue(detail3)


if __name__ == "__main__":
    unittest.main()
