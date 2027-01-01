"""Unit tests for lib/doctor.py read-only health, security, and permission checks."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from lib import doctor


class _DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


class TestDoctorChecks(unittest.TestCase):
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

    def test_check_secret_permissions_flags_wide_modes_and_symlinks_without_leaking_values(self):
        for rel in (
            ".env",
            "beszel/.env",
            "recyclarr/.env",
            "historical/env_files/old.env",
        ):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("SECRET=value\n", encoding="utf-8")
            os.chmod(path, 0o600)

        secrets_yml = self.root / "recyclarr/config/secrets.yml"
        secrets_yml.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(secrets_yml.parent, 0o770)
        secrets_yml.write_text('radarr_api_key: "abc"\n', encoding="utf-8")
        os.chmod(secrets_yml, 0o640)

        seerr_cfg = self.root / "seerr/config"
        seerr_cfg.mkdir(parents=True, exist_ok=True)
        os.chmod(seerr_cfg, 0o770)

        clean = doctor.check_secret_permissions(self.root)
        self.assertEqual(clean.status, "PASS")

        # Wide .env must FAIL without leaking secret contents.
        env_file = self.root / ".env"
        env_file.write_text("TOKEN=SUPER_SECRET_TOKEN_XYZ\n", encoding="utf-8")
        os.chmod(env_file, 0o644)
        wide_env = doctor.check_secret_permissions(self.root)
        self.assertEqual(wide_env.status, "FAIL")
        self.assertIn(".env", wide_env.summary)
        self.assertIn("chmod 600", wide_env.remediation)
        self.assertNotIn("SUPER_SECRET_TOKEN_XYZ", wide_env.summary + wide_env.remediation)
        os.chmod(env_file, 0o600)

        # Wide recyclarr/config/secrets.yml must FAIL.
        os.chmod(secrets_yml, 0o644)
        self.assertEqual(doctor.check_secret_permissions(self.root).status, "FAIL")
        os.chmod(secrets_yml, 0o640)

        # Wide private directory must FAIL.
        os.chmod(seerr_cfg, 0o755)
        self.assertEqual(doctor.check_secret_permissions(self.root).status, "FAIL")
        os.chmod(seerr_cfg, 0o770)

        # Symlinked wud/.env must FAIL.
        victim = self.root / "victim.env"
        victim.write_text("X=1\n", encoding="utf-8")
        os.chmod(victim, 0o600)
        wud_dir = self.root / "wud"
        wud_dir.mkdir(parents=True, exist_ok=True)
        (wud_dir / ".env").symlink_to(victim)
        sym_res = doctor.check_secret_permissions(self.root)
        self.assertEqual(sym_res.status, "FAIL")
        self.assertIn("symlink", sym_res.summary.lower())

    def test_check_mount_permissions_detects_unwritable_dirs_and_nested_root_owned_files(self):
        abs_dir = self.root / "audiobookshelf"
        abs_dir.mkdir()
        os.chmod(abs_dir, 0o755)
        ok_res = doctor.check_mount_permissions(
            self.root, uid=os.getuid(), gid=os.getgid(), dirs={"DLDIR": str(self.root / "dl")}
        )
        self.assertEqual(ok_res.status, "PASS")

        # Unwritable nested file inside audiobookshelf/ must FAIL.
        nested = abs_dir / "absdatabase.sqlite"
        nested.write_text("db", encoding="utf-8")
        os.chmod(nested, 0o400)
        nested_res = doctor.check_mount_permissions(
            self.root, uid=os.getuid(), gid=os.getgid(), dirs={}
        )
        self.assertEqual(nested_res.status, "FAIL")
        self.assertTrue(nested_res.remediation)
        os.chmod(nested, 0o644)

        # Unwritable directory (0o500) must FAIL.
        os.chmod(abs_dir, 0o500)
        dir_res = doctor.check_mount_permissions(
            self.root, uid=os.getuid(), gid=os.getgid(), dirs={}
        )
        self.assertEqual(dir_res.status, "FAIL")

    def test_check_gluetun_health_reports_healthy_port_unhealthy_and_unavailable_docker(self):
        def healthy_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(args, 0, stdout="running|healthy\n", stderr="")
            if args[:2] == ["docker", "exec"]:
                return subprocess.CompletedProcess(args, 0, stdout='{"port":41234}\n', stderr="")
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="unexpected")

        res_ok = doctor.check_gluetun_health(runner=healthy_runner)
        self.assertEqual(res_ok.status, "PASS")
        self.assertIn("41234", res_ok.summary)

        def zero_port_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(args, 0, stdout="running|healthy\n", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout='{"port":0}\n', stderr="")

        self.assertEqual(doctor.check_gluetun_health(runner=zero_port_runner).status, "WARN")

        def unhealthy_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="running|unhealthy\n", stderr="")

        res_bad = doctor.check_gluetun_health(runner=unhealthy_runner)
        self.assertEqual(res_bad.status, "FAIL")
        self.assertIn("change_vpn.sh --if-unhealthy", res_bad.remediation)

        def missing_docker(_args: list[str]) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("docker")

        self.assertEqual(doctor.check_gluetun_health(runner=missing_docker).status, "SKIP")

    def test_check_wud_overlay_safety_verifies_exclusions_and_compose_file_order(self):
        compose = self.root / "docker-compose.yml"
        compose_body = (
            "services:\n"
            "    backrest:\n"
            "        labels:\n"
            '            - "wud.trigger.exclude=dockercompose.local"\n'
            "    gluetun:\n"
            "        labels:\n"
            '            - "wud.trigger.exclude=dockercompose.local"\n'
            "    immich-server:\n"
            "        labels:\n"
            '            - "wud.trigger.exclude=dockercompose.local"\n'
            "    syncthing:\n"
            "        labels:\n"
            '            - "wud.trigger.exclude=dockercompose.local"\n'
        )
        compose.write_text(compose_body, encoding="utf-8")
        (self.root / "docker-compose.vaapi.yml").write_text("services: {}\n", encoding="utf-8")
        (self.root / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")

        res_ok = doctor.check_wud_overlay_safety(
            self.root,
            compose_file="docker-compose.yml:docker-compose.vaapi.yml:docker-compose.override.yml",
        )
        self.assertEqual(res_ok.status, "PASS")

        # Missing overlay file must FAIL.
        res_missing = doctor.check_wud_overlay_safety(
            self.root, compose_file="docker-compose.yml:missing.yml"
        )
        self.assertEqual(res_missing.status, "FAIL")

        # Override placed before another overlay must FAIL.
        res_order = doctor.check_wud_overlay_safety(
            self.root,
            compose_file="docker-compose.yml:docker-compose.override.yml:docker-compose.vaapi.yml",
        )
        self.assertEqual(res_order.status, "FAIL")

        # Missing wud.trigger.exclude on backrest must FAIL.
        compose.write_text(
            compose_body.replace(
                '            - "wud.trigger.exclude=dockercompose.local"\n', "", 1
            ),
            encoding="utf-8",
        )
        res_unexcluded = doctor.check_wud_overlay_safety(
            self.root, compose_file="docker-compose.yml"
        )
        self.assertEqual(res_unexcluded.status, "FAIL")
        self.assertIn("backrest", res_unexcluded.summary)

    def test_check_disk_space_deduplicates_devices_and_applies_thresholds(self):
        with mock.patch("lib.doctor.shutil.disk_usage", return_value=_DiskUsage(100, 60, 40)):
            self.assertEqual(doctor.check_disk_space([self.root, self.root]).status, "PASS")
        with mock.patch("lib.doctor.shutil.disk_usage", return_value=_DiskUsage(100, 90, 10)):
            self.assertEqual(doctor.check_disk_space([self.root]).status, "WARN")
        with mock.patch("lib.doctor.shutil.disk_usage", return_value=_DiskUsage(100, 97, 3)):
            self.assertEqual(doctor.check_disk_space([self.root]).status, "FAIL")

    def test_check_stale_legacy_detects_ovpn_legacy_containers_completed_and_dot_new(self):
        def empty_ps(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="plex\n", stderr="")

        self.assertEqual(
            doctor.check_stale_legacy(self.root, dl_dir="", runner=empty_ps).status, "PASS"
        )

        ovpn = self.root / "delugevpn/config/openvpn/credentials.conf"
        ovpn.parent.mkdir(parents=True)
        ovpn.write_text("user\npass\n", encoding="utf-8")
        completed = self.root / "downloads/completed"
        completed.mkdir(parents=True)
        dot_new = self.root / "homepage/services.yaml.new"
        dot_new.parent.mkdir(parents=True)
        dot_new.write_text("new\n", encoding="utf-8")

        def legacy_ps(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="plex\nombi\n", stderr="")

        res = doctor.check_stale_legacy(
            self.root, dl_dir=str(self.root / "downloads"), runner=legacy_ps
        )
        self.assertEqual(res.status, "WARN")
        for expected in ("credentials.conf", "ombi", "completed", "services.yaml.new"):
            self.assertIn(expected, res.summary)

    def test_format_doctor_report_and_exit_code(self):
        results = [
            doctor.CheckResult("Secrets", "PASS", "all secret modes ok"),
            doctor.CheckResult("Disk", "WARN", "90% used", "Prune unused images"),
        ]
        self.assertFalse(doctor.has_failures(results))
        rendered = doctor.format_doctor_report(results)
        self.assertIn("[PASS]", rendered)
        self.assertIn("[WARN]", rendered)
        self.assertIn("Prune unused images", rendered)

        failing = [*results, doctor.CheckResult("VPN", "FAIL", "unhealthy", "Refresh tunnel")]
        self.assertTrue(doctor.has_failures(failing))
        self.assertIn("[FAIL]", doctor.format_doctor_report(failing))


if __name__ == "__main__":
    unittest.main()
