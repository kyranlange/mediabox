"""Unit tests for lib/recyclarr.py declarative space-efficient config and sync helpers."""

from __future__ import annotations

import json
import os
import re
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

        expected_files = [
            "settings.yml",
            "recyclarr.yml",
            "custom-formats/radarr/compact-size.json",
            "custom-formats/radarr/medium-size.json",
            "custom-formats/sonarr/web-dl.json",
        ]
        self.assertEqual(created, expected_files)
        settings_path = cfg_dir / "settings.yml"
        recyclarr_path = cfg_dir / "recyclarr.yml"
        self.assertTrue(settings_path.is_file())
        self.assertTrue(recyclarr_path.is_file())
        self.assertEqual(stat.S_IMODE(settings_path.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(recyclarr_path.stat().st_mode), 0o640)

        settings_text = settings_path.read_text(encoding="utf-8")
        for expected in (
            "server:",
            "schedule:",
            "enabled: true",
            "cron:",
            "resource_providers:",
            "mediabox-radarr-cfs",
            "/config/custom-formats/radarr",
            "mediabox-sonarr-cfs",
            "/config/custom-formats/sonarr",
            "type: custom-formats",
        ):
            self.assertIn(expected, settings_text)

        expected_cfs = (
            (
                "custom-formats/radarr/compact-size.json",
                "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31",
                "SizeSpecification",
                {"min": 0, "max": 6},
            ),
            (
                "custom-formats/radarr/medium-size.json",
                "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32",
                "SizeSpecification",
                {"min": 6, "max": 10},
            ),
            (
                "custom-formats/sonarr/web-dl.json",
                "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33",
                "SourceSpecification",
                {"value": 3},
            ),
        )
        for rel_path, exp_trash_id, exp_impl, exp_fields in expected_cfs:
            cf_path = cfg_dir / rel_path
            with self.subTest(cf=rel_path):
                self.assertTrue(cf_path.is_file(), f"Missing {rel_path}")
                self.assertEqual(stat.S_IMODE(cf_path.stat().st_mode), 0o640)
                data = json.loads(cf_path.read_text(encoding="utf-8"))
                self.assertEqual(data.get("trash_id"), exp_trash_id)
                self.assertRegex(data["trash_id"], r"^[0-9a-f]{32}$")
                specs = data.get("specifications")
                self.assertIsInstance(specs, list)
                self.assertEqual(len(specs), 1)
                spec = specs[0]
                self.assertEqual(spec.get("implementation"), exp_impl)
                self.assertEqual(spec.get("fields"), exp_fields)
                self.assertIs(spec.get("required"), True)
                self.assertIs(spec.get("negate"), False)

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
            "score: 2500",
            "upgrade:",
            "allowed: true",
        ):
            self.assertIn(expected, cfg_text)
        self.assertNotIn("90a3370d2d30cbaf08d9c23b856a12c8", cfg_text)

        parts = cfg_text.split("\nsonarr:\n", maxsplit=1)
        self.assertEqual(len(parts), 2, "Expected both radarr and sonarr sections")
        radarr_cfg, sonarr_cfg = parts

        radarr_scores: dict[str, int] = {}
        sonarr_scores: dict[str, int] = {}
        for service, section, bucket, trash_id, expected_score in (
            ("radarr", radarr_cfg, radarr_scores, "dc98083864ea246d05a42df0d05f81cc", 2500),
            ("radarr", radarr_cfg, radarr_scores, "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31", 1000),
            ("radarr", radarr_cfg, radarr_scores, "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32", 500),
            ("radarr", radarr_cfg, radarr_scores, "c20f169ef63c5f40c2def54abaf4438e", 300),
            ("radarr", radarr_cfg, radarr_scores, "403816d65392c79236dcb6dd591aeda4", 250),
            ("radarr", radarr_cfg, radarr_scores, "af94e0fe497124d1f9ce732069ec8c3b", 200),
            ("radarr", radarr_cfg, radarr_scores, "ed27ebfef2f323e964fb1f61391bcb35", 150),
            ("radarr", radarr_cfg, radarr_scores, "c20c8647f2746a1f4c4262b0fbbeeeae", 100),
            ("radarr", radarr_cfg, radarr_scores, "5608c71bcebba0a5e666223bae8c9227", 50),
            ("radarr", radarr_cfg, radarr_scores, "839bea857ed2c0a8e084f3cbdbd65ecb", 0),
            ("radarr", radarr_cfg, radarr_scores, "90a6f9a284dff5103f6346090e6280c8", 0),
            ("radarr", radarr_cfg, radarr_scores, "923b6abef9b17f937fab56cfcf89e1f1", -10000),
            ("sonarr", sonarr_cfg, sonarr_scores, "47435ece6b99a0b477caf360e79ba0bb", 2500),
            ("sonarr", sonarr_cfg, sonarr_scores, "7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33", 800),
            ("sonarr", sonarr_cfg, sonarr_scores, "e6258996055b9fbab7e9cb2f75819294", 300),
            ("sonarr", sonarr_cfg, sonarr_scores, "58790d4e2fdcd9733aa7ae68ba2bb503", 250),
            ("sonarr", sonarr_cfg, sonarr_scores, "d84935abd3f8556dcd51d4f27e22d0a6", 200),
            ("sonarr", sonarr_cfg, sonarr_scores, "9b64dff695c2115facf1b6ea59c9bd07", 0),
            ("sonarr", sonarr_cfg, sonarr_scores, "9c11cd3f07101cdba90a2d81cf0e56b4", 0),
            ("sonarr", sonarr_cfg, sonarr_scores, "9b27ab6498ec0f31a3353992e19434ca", -10000),
        ):
            match = re.search(
                rf"- {re.escape(trash_id)}[^\n]*\n"
                r"\s+assign_scores_to:\n"
                r"\s+- name: Space-Efficient 1080p\n"
                r"\s+score: (-?\d+)",
                section,
            )
            with self.subTest(service=service, trash_id=trash_id):
                self.assertIsNotNone(match, f"Missing score block for {trash_id}")
                assert match is not None
                score = int(match.group(1))
                self.assertEqual(score, expected_score)
                bucket[trash_id] = score

        if len(radarr_scores) == 12:
            self.assertGreater(
                radarr_scores["dc98083864ea246d05a42df0d05f81cc"],
                radarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31"],
            )
            self.assertGreater(
                radarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c31"],
                radarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32"],
            )
            self.assertGreater(
                radarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c32"],
                radarr_scores["c20f169ef63c5f40c2def54abaf4438e"],
            )
            self.assertGreater(
                radarr_scores["c20f169ef63c5f40c2def54abaf4438e"],
                radarr_scores["ed27ebfef2f323e964fb1f61391bcb35"],
            )
            self.assertGreater(radarr_scores["ed27ebfef2f323e964fb1f61391bcb35"], 0)
            self.assertLess(sum(v for v in radarr_scores.values() if v > 0), 10000)

        if len(sonarr_scores) == 8:
            self.assertGreater(
                sonarr_scores["47435ece6b99a0b477caf360e79ba0bb"],
                sonarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33"],
            )
            self.assertGreater(
                sonarr_scores["7e3a9c1b4d2f8a0e6c5b3a1d9f7e5c33"],
                sonarr_scores["e6258996055b9fbab7e9cb2f75819294"],
            )
            self.assertGreater(sonarr_scores["e6258996055b9fbab7e9cb2f75819294"], 0)
            self.assertLess(sum(v for v in sonarr_scores.values() if v > 0), 10000)

        for service, section in (("radarr", radarr_cfg), ("sonarr", sonarr_cfg)):
            with self.subTest(service=service, check="merged_1080p_group"):
                self.assertIn("until_quality: 1080p", section)
                group_match = re.search(
                    r"qualities:\n"
                    r"\s+- name: 1080p\n"
                    r"\s+qualities:\n"
                    r"\s+- Bluray-1080p\n"
                    r"\s+- WEBDL-1080p\n"
                    r"\s+- WEBRip-1080p\n",
                    section,
                )
                self.assertIsNotNone(group_match, f"Missing merged 1080p group in {service}")

        with self.subTest(service="radarr", check="no_bluray_720p"):
            self.assertNotIn("Bluray-720p", radarr_cfg)

        with self.subTest(service="sonarr", check="hdtv_1080p_fallback"):
            sonarr_profiles = sonarr_cfg.split("quality_profiles:", maxsplit=1)[1].split(
                "custom_formats:", maxsplit=1
            )[0]
            hdtv_match = re.search(r"\n\s+- name: HDTV-1080p\b", sonarr_profiles)
            self.assertIsNotNone(hdtv_match, "Missing HDTV-1080p fallback in Sonarr profile")
            assert hdtv_match is not None
            self.assertIn("- name: 1080p", sonarr_profiles)
            self.assertGreater(hdtv_match.start(), sonarr_profiles.index("- name: 1080p"))

        expected_sizes = (
            (
                "radarr",
                radarr_cfg,
                (
                    ("Bluray-1080p", 10, 10, "unlimited"),
                    ("WEBDL-1080p", 10, 10, "unlimited"),
                    ("WEBRip-1080p", 10, 10, "unlimited"),
                ),
            ),
            (
                "sonarr",
                sonarr_cfg,
                (
                    ("Bluray-1080p", 8, 8, "unlimited"),
                    ("WEBDL-1080p", 5, 5, "unlimited"),
                    ("WEBRip-1080p", 5, 5, "unlimited"),
                    ("HDTV-1080p", 5, 5, "unlimited"),
                ),
            ),
        )
        for service, section, entries in expected_sizes:
            qd_section = section.split("quality_definition:", maxsplit=1)[1].split(
                "quality_profiles:", maxsplit=1
            )[0]
            for q_name, exp_min, exp_pref, exp_max in entries:
                with self.subTest(service=service, quality=q_name):
                    qd_match = re.search(
                        rf"- name: {re.escape(q_name)}\n"
                        r"\s+min: (\d+(?:\.\d+)?)\n"
                        r"\s+preferred: (\d+(?:\.\d+)?)\n"
                        r"\s+max: (\d+(?:\.\d+)?|unlimited)\b",
                        qd_section,
                    )
                    self.assertIsNotNone(qd_match, f"Missing size override for {service} {q_name}")
                    assert qd_match is not None
                    min_raw, pref_raw, max_raw = qd_match.groups()
                    min_v, pref_v = float(min_raw), float(pref_raw)
                    self.assertEqual((min_v, pref_v, max_raw), (exp_min, exp_pref, exp_max))
                    self.assertLessEqual(min_v, pref_v)
                    if max_raw != "unlimited":
                        self.assertLessEqual(pref_v, float(max_raw))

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

        outside_cfs = self.root / "outside-cfs"
        outside_cfs.mkdir()
        sym_sub_dir = self.root / "sym-sub-cfg"
        sym_sub_dir.mkdir()
        (sym_sub_dir / "custom-formats").symlink_to(outside_cfs)
        with self.assertRaises(RuntimeError):
            recyclarr.ensure_recyclarr_configs(sym_sub_dir, gid=os.getgid())
        self.assertEqual(list(outside_cfs.rglob("*")), [])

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
