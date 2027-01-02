"""Unit tests for lib/doctor.py read-only health, security, and permission checks."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple
from unittest import mock

from lib import doctor, storage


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

    def test_check_secret_permissions_audits_dozzle_users_file_and_dir(self):
        self.assertIn("dozzle/users.yml", doctor.GROUP_SECRET_FILES)
        self.assertIn("dozzle/users.yaml", doctor.GROUP_SECRET_FILES)
        self.assertIn("dozzle", doctor.PRIVATE_DIRS)

        dozzle_dir = self.root / "dozzle"
        dozzle_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(dozzle_dir, 0o770)
        users_yml = dozzle_dir / "users.yml"
        users_yml.write_text("users:\n  admin:\n    password: x\n", encoding="utf-8")
        os.chmod(users_yml, 0o640)

        clean = doctor.check_secret_permissions(self.root, gid=os.getgid())
        self.assertEqual(clean.status, "PASS")

        os.chmod(users_yml, 0o644)
        wide_file = doctor.check_secret_permissions(self.root, gid=os.getgid())
        self.assertEqual(wide_file.status, "FAIL")
        self.assertIn("dozzle/users.yml", wide_file.summary)
        os.chmod(users_yml, 0o640)

        os.chmod(dozzle_dir, 0o755)
        wide_dir = doctor.check_secret_permissions(self.root, gid=os.getgid())
        self.assertEqual(wide_dir.status, "FAIL")
        self.assertIn("dozzle", wide_dir.summary)
        os.chmod(dozzle_dir, 0o770)

        victim = self.root / "victim.yml"
        victim.write_text("x: 1\n", encoding="utf-8")
        os.chmod(victim, 0o600)
        users_yml.unlink()
        users_yml.symlink_to(victim)
        sym_res = doctor.check_secret_permissions(self.root, gid=os.getgid())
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

    def test_check_mount_permissions_checks_symlinked_repo_mount_targets(self):
        target = self.root / "external-metube"
        target.mkdir()
        os.chmod(target, 0o500)
        (self.root / "metube").symlink_to(target, target_is_directory=True)

        result = doctor.check_mount_permissions(self.root, uid=1000, gid=1000, dirs={})

        self.assertEqual(result.status, "FAIL")
        self.assertIn("metube", result.summary)

        abs_root = self.root / "audiobookshelf-symlink"
        abs_root.mkdir()
        abs_target = abs_root / "external-audiobookshelf"
        abs_target.mkdir()
        os.chmod(abs_target, 0o777)
        database = abs_target / "absdatabase.sqlite"
        database.write_text("db", encoding="utf-8")
        os.chmod(database, 0o400)
        (abs_root / "audiobookshelf").symlink_to(abs_target, target_is_directory=True)

        abs_result = doctor.check_mount_permissions(abs_root, uid=1000, gid=1000, dirs={})

        self.assertEqual(abs_result.status, "FAIL")
        self.assertIn("audiobookshelf", abs_result.summary)
        self.assertIn(str(abs_target), abs_result.remediation)

    def test_check_gluetun_health_reports_healthy_port_unhealthy_and_unavailable_docker(self):
        def healthy_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(args, 0, stdout="running|healthy\n", stderr="")
            if args == ["docker", "exec", "gluetun", "cat", "/tmp/gluetun/forwarded_port"]:
                return subprocess.CompletedProcess(args, 0, stdout="41234\n", stderr="")
            if "wget" in args or any("v1/portforward" in a for a in args):
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="401 Unauthorized")
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="unexpected")

        res_ok = doctor.check_gluetun_health(runner=healthy_runner)
        self.assertEqual(res_ok.status, "PASS")
        self.assertIn("41234", res_ok.summary)

        for port_stdout, label in (("0\n", "zero"), ("\n", "empty"), ("invalid\n", "non-numeric")):
            with self.subTest(port_case=label):

                def bad_port_runner(
                    args: list[str], _out: str = port_stdout
                ) -> subprocess.CompletedProcess[str]:
                    if args[:2] == ["docker", "inspect"]:
                        return subprocess.CompletedProcess(
                            args, 0, stdout="running|healthy\n", stderr=""
                        )
                    if args == ["docker", "exec", "gluetun", "cat", "/tmp/gluetun/forwarded_port"]:
                        return subprocess.CompletedProcess(args, 0, stdout=_out, stderr="")
                    return subprocess.CompletedProcess(args, 1, stdout="", stderr="401")

                self.assertEqual(doctor.check_gluetun_health(runner=bad_port_runner).status, "WARN")

        def unreadable_port_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(args, 0, stdout="running|healthy\n", stderr="")
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="No such file")

        self.assertEqual(doctor.check_gluetun_health(runner=unreadable_port_runner).status, "WARN")

        def unhealthy_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="running|unhealthy\n", stderr="")

        res_bad = doctor.check_gluetun_health(runner=unhealthy_runner)
        self.assertEqual(res_bad.status, "FAIL")
        self.assertIn("change_vpn.sh --if-unhealthy", res_bad.remediation)

        def missing_docker(_args: list[str]) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("docker")

        self.assertEqual(doctor.check_gluetun_health(runner=missing_docker).status, "SKIP")

    def test_check_gluetun_health_advises_if_unhealthy_only_when_running_unhealthy(self):
        for raw_state in ("paused|healthy", "exited|"):
            with self.subTest(state=raw_state):

                def runner(
                    args: list[str], _state: str = raw_state
                ) -> subprocess.CompletedProcess[str]:
                    return subprocess.CompletedProcess(args, 0, stdout=f"{_state}\n", stderr="")

                res = doctor.check_gluetun_health(runner=runner)
                self.assertEqual(res.status, "FAIL")
                self.assertNotIn("change_vpn.sh --if-unhealthy", res.remediation)
                self.assertIn("docker compose logs gluetun", res.remediation)
                for svc in ("gluetun", "deluge", "sabnzbd", "speedtest-vpn"):
                    self.assertIn(svc, res.remediation)

        def unhealthy_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="running|unhealthy\n", stderr="")

        res_unhealthy = doctor.check_gluetun_health(runner=unhealthy_runner)
        self.assertEqual(res_unhealthy.status, "FAIL")
        self.assertIn("./change_vpn.sh --if-unhealthy", res_unhealthy.remediation)

    def test_check_secret_permissions_enforces_group_mode_gid_gluetun_auth_and_ancestors(self):
        with self.subTest("symlinked historical/env_files"):
            sub = self.root / "sym_hist_env"
            sub.mkdir()
            target = self.root / "outside_hist"
            target.mkdir()
            (sub / "historical").mkdir()
            (sub / "historical/env_files").symlink_to(target)
            res = doctor.check_secret_permissions(sub)
            self.assertEqual(res.status, "FAIL")
            self.assertIn("symlink", res.summary.lower())

        with self.subTest("unreadable historical/env_files"):
            sub = self.root / "unreadable_hist"
            hist = sub / "historical/env_files"
            hist.mkdir(parents=True)
            os.chmod(hist, 0o000)
            try:
                res = doctor.check_secret_permissions(sub)
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(hist, 0o700)

        for rel in ("plex-meta-manager/config.yml", "recyclarr/config/secrets.yml"):
            with self.subTest(group_writable=rel):
                sub = self.root / f"gw_{Path(rel).stem}"
                cfg = sub / rel
                cfg.parent.mkdir(parents=True)
                os.chmod(cfg.parent, 0o770)
                cfg.write_text("token: x\n", encoding="utf-8")
                os.chmod(cfg, 0o660)
                res = doctor.check_secret_permissions(sub)
                self.assertEqual(res.status, "FAIL")

        with self.subTest("group secret gid check"):
            sub = self.root / "gid_check"
            cfg = sub / "plex-meta-manager/config.yml"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("token: x\n", encoding="utf-8")
            os.chmod(cfg, 0o640)
            wrong = doctor.check_secret_permissions(sub, gid=os.getgid() + 1)
            self.assertEqual(wrong.status, "FAIL")
            right = doctor.check_secret_permissions(sub, gid=os.getgid())
            self.assertEqual(right.status, "PASS")

        with self.subTest("gluetun/auth mode and symlink"):
            sub = self.root / "gluetun_auth"
            auth_dir = sub / "gluetun/auth"
            auth_dir.mkdir(parents=True)
            for bad_mode in (0o750, 0o770):
                os.chmod(auth_dir, bad_mode)
                res = doctor.check_secret_permissions(sub)
                self.assertEqual(res.status, "FAIL")
                self.assertIn("0700", res.summary)
            os.chmod(auth_dir, 0o700)
            self.assertEqual(doctor.check_secret_permissions(sub).status, "PASS")

            sym_sub = self.root / "gluetun_auth_sym"
            target = self.root / "auth_target"
            target.mkdir()
            (sym_sub / "gluetun").mkdir(parents=True)
            (sym_sub / "gluetun/auth").symlink_to(target)
            res = doctor.check_secret_permissions(sym_sub)
            self.assertEqual(res.status, "FAIL")
            self.assertIn("symlink", res.summary.lower())

        for ancestor in ("historical", "gluetun"):
            with self.subTest(symlinked_ancestor=ancestor):
                sub = self.root / f"sym_anc_{ancestor}"
                sub.mkdir()
                real_dir = self.root / f"real_{ancestor}"
                if ancestor == "historical":
                    (real_dir / "env_files").mkdir(parents=True)
                    f = real_dir / "env_files/old.env"
                else:
                    (real_dir / "auth").mkdir(parents=True)
                    os.chmod(real_dir / "auth", 0o700)
                    f = real_dir / ".env"
                f.write_text("X=1\n", encoding="utf-8")
                os.chmod(f, 0o600)
                (sub / ancestor).symlink_to(real_dir)
                res = doctor.check_secret_permissions(sub)
                self.assertEqual(res.status, "FAIL")
                self.assertIn("symlink", res.summary.lower())

    def test_doctor_checks_handle_permission_errors_and_invalid_utf8_without_crashing(self):
        with self.subTest("0o000 beszel dir"):
            sub = self.root / "perm_beszel"
            beszel = sub / "beszel"
            beszel.mkdir(parents=True)
            os.chmod(beszel, 0o000)
            try:
                res = doctor.check_secret_permissions(sub)
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(beszel, 0o700)

        with self.subTest("0o000 parent of PHOTODIR"):
            sub = self.root / "perm_photo"
            sub.mkdir()
            photo_parent = self.root / "photo_parent"
            photo_parent.mkdir()
            os.chmod(photo_parent, 0o000)
            try:
                res = doctor.check_mount_permissions(
                    sub,
                    uid=os.getuid(),
                    gid=os.getgid(),
                    dirs={"PHOTODIR": str(photo_parent / "photos")},
                )
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(photo_parent, 0o700)

        with self.subTest("0o000 DLDIR"):
            sub = self.root / "perm_dl"
            sub.mkdir()
            dl_dir = self.root / "locked_dl"
            dl_dir.mkdir()
            os.chmod(dl_dir, 0o000)
            try:
                res = doctor.check_stale_legacy(
                    sub,
                    dl_dir=str(dl_dir),
                    runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
                )
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(dl_dir, 0o700)

        with self.subTest("0o000 openvpn dir"):
            sub = self.root / "perm_ovpn"
            ovpn = sub / "delugevpn/config/openvpn"
            ovpn.mkdir(parents=True)
            os.chmod(ovpn, 0o000)
            try:
                res = doctor.check_stale_legacy(
                    sub,
                    dl_dir="",
                    runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
                )
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(ovpn, 0o700)

        with self.subTest("0o000 parent of disk path"):
            disk_parent = self.root / "locked_disk_parent"
            disk_parent.mkdir()
            os.chmod(disk_parent, 0o000)
            try:
                res = doctor.check_disk_space([disk_parent / "sub"])
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(disk_parent, 0o700)

        with self.subTest("invalid utf8 docker-compose.yml"):
            sub = self.root / "bad_compose_utf8"
            sub.mkdir()
            (sub / "docker-compose.yml").write_bytes(b"\xff\xfe")
            res = doctor.check_wud_overlay_safety(sub)
            self.assertEqual(res.status, "FAIL")

        with self.subTest("invalid utf8 .env"):
            sub = self.root / "bad_env_utf8"
            sub.mkdir()
            (sub / ".env").write_bytes(b"\xff\xfe")
            os.chmod(sub / ".env", 0o600)
            results = doctor.run_doctor(
                sub,
                uid=os.getuid(),
                gid=os.getgid(),
                runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
            )
            self.assertTrue(doctor.has_failures(results))

    def test_check_wud_overlay_safety_verifies_exclusions_and_compose_file_order(self):
        compose = self.root / "docker-compose.yml"
        compose_body = "services:\n" + "".join(
            f"    {svc}:\n"
            "        labels:\n"
            '            - "wud.trigger.exclude=dockercompose.local"\n'
            for svc in doctor.WUD_EXCLUDED_SERVICES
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

    def test_check_wud_overlay_safety_rejects_commented_suffixed_indented_missing_and_override_issues(
        self,
    ):
        def build_compose(
            services: tuple[str, ...] = doctor.WUD_EXCLUDED_SERVICES,
            *,
            indent: str = "    ",
            header: str = "services:",
            trailing: str = "",
            override_block: dict[str, str] | None = None,
        ) -> str:
            overrides = override_block or {}
            parts = [f"{header}\n"]
            for svc in services:
                if svc in overrides:
                    parts.append(f"{indent}{svc}:\n{overrides[svc]}")
                else:
                    parts.append(
                        f"{indent}{svc}:\n"
                        f"{indent}{indent}labels:\n"
                        f'{indent}{indent}{indent}- "wud.trigger.exclude=dockercompose.local"\n'
                    )
            if trailing:
                parts.append(trailing)
            return "".join(parts)

        with self.subTest("missing excluded service"):
            sub = self.root / "wud_missing_svc"
            sub.mkdir()
            subset = tuple(s for s in doctor.WUD_EXCLUDED_SERVICES if s != "immich-redis")
            (sub / "docker-compose.yml").write_text(build_compose(subset), encoding="utf-8")
            res = doctor.check_wud_overlay_safety(sub)
            self.assertEqual(res.status, "FAIL")
            self.assertIn("immich-redis", res.summary)

        for label, bad_block in (
            (
                "commented out",
                '        labels:\n            # - "wud.trigger.exclude=dockercompose.local"\n',
            ),
            (
                "suffixed value",
                '        labels:\n            - "wud.trigger.exclude=dockercompose.local2"\n',
            ),
            (
                "under environment",
                '        environment:\n            - "wud.trigger.exclude=dockercompose.local"\n',
            ),
        ):
            with self.subTest(label=label):
                sub = self.root / f"wud_{label.replace(' ', '_')}"
                sub.mkdir()
                (sub / "docker-compose.yml").write_text(
                    build_compose(override_block={"gluetun": bad_block}),
                    encoding="utf-8",
                )
                res = doctor.check_wud_overlay_safety(sub)
                self.assertEqual(res.status, "FAIL")
                self.assertIn("gluetun", res.summary)

        with self.subTest("2-space indent with comment and volumes before networks"):
            sub = self.root / "wud_2space"
            sub.mkdir()
            ok_text = build_compose(
                indent="  ",
                header="services: # main services",
                trailing="volumes:\n  data:\nnetworks:\n  mediabox:\n",
            )
            (sub / "docker-compose.yml").write_text(ok_text, encoding="utf-8")
            self.assertEqual(doctor.check_wud_overlay_safety(sub).status, "PASS")

            bad_text = build_compose(
                indent="  ",
                header="services: # main services",
                trailing="volumes:\n  data:\nnetworks:\n  mediabox:\n",
                override_block={"syncthing": "    labels:\n      - foo=bar\n"},
            )
            (sub / "docker-compose.yml").write_text(bad_text, encoding="utf-8")
            bad_res = doctor.check_wud_overlay_safety(sub)
            self.assertEqual(bad_res.status, "FAIL")
            self.assertIn("syncthing", bad_res.summary)

        with self.subTest("COMPOSE_FILE override and base checks"):
            sub = self.root / "wud_compose_file"
            sub.mkdir()
            (sub / "docker-compose.yml").write_text(build_compose(), encoding="utf-8")
            (sub / "docker-compose.vaapi.yml").write_text("services: {}\n", encoding="utf-8")
            (sub / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")

            dup = doctor.check_wud_overlay_safety(
                sub,
                compose_file=(
                    "docker-compose.yml:docker-compose.override.yml:"
                    "docker-compose.vaapi.yml:docker-compose.override.yml"
                ),
            )
            self.assertEqual(dup.status, "FAIL")

            no_base = doctor.check_wud_overlay_safety(
                sub, compose_file="docker-compose.vaapi.yml:docker-compose.override.yml"
            )
            self.assertEqual(no_base.status, "FAIL")

            omitted_override = doctor.check_wud_overlay_safety(
                sub, compose_file="docker-compose.yml:docker-compose.vaapi.yml"
            )
            self.assertEqual(omitted_override.status, "FAIL")

    def test_check_mount_permissions_warns_on_truncation_checks_metube_and_mediaroot_and_quotes_paths(
        self,
    ):
        with self.subTest("audiobookshelf truncation warns"):
            sub = self.root / "mount_trunc"
            abs_dir = sub / "audiobookshelf"
            abs_dir.mkdir(parents=True)
            with mock.patch(
                "lib.doctor.migrate.check_tree_writable_by_ids",
                return_value=(True, True),
            ):
                res = doctor.check_mount_permissions(sub, uid=os.getuid(), gid=os.getgid(), dirs={})
            self.assertEqual(res.status, "WARN")
            self.assertTrue("1000" in res.summary or "truncat" in res.summary.lower())

        with self.subTest("unwritable metube fails with quoted remediation"):
            sub = self.root / "mount_metube"
            metube = sub / "metube"
            metube.mkdir(parents=True)
            os.chmod(metube, 0o500)
            try:
                res = doctor.check_mount_permissions(sub, uid=os.getuid(), gid=os.getgid(), dirs={})
                self.assertEqual(res.status, "FAIL")
                self.assertIn("metube", res.summary)
                self.assertIn(shlex.quote(str(metube)), res.remediation)
                self.assertNotIn("<path>", res.remediation)
            finally:
                os.chmod(metube, 0o700)

        for rel_sub in ("usenet", "media/movies", "torrents"):
            with self.subTest(mediaroot_sub=rel_sub):
                sub = self.root / f"mount_mr_{rel_sub.replace('/', '_')}"
                sub.mkdir()
                media_root = sub / "mediaroot"
                target = media_root / rel_sub
                target.mkdir(parents=True)
                os.chmod(target, 0o500)
                try:
                    res = doctor.check_mount_permissions(
                        sub,
                        uid=os.getuid(),
                        gid=os.getgid(),
                        dirs={"MEDIAROOT": str(media_root)},
                    )
                    self.assertEqual(res.status, "FAIL")
                    self.assertIn(str(target), res.summary)
                finally:
                    os.chmod(target, 0o700)

    def test_check_secret_permissions_uses_shlex_quote_and_separates_prose_from_commands(self):
        quoted_root = self.root / "media'box"
        env_file = quoted_root / ".env"
        env_file.parent.mkdir(parents=True)
        env_file.write_text("KEY=val\n", encoding="utf-8")
        os.chmod(env_file, 0o644)

        wud_dir = quoted_root / "wud"
        wud_dir.mkdir(parents=True)
        target = self.root / "target.env"
        target.write_text("X=1\n", encoding="utf-8")
        os.chmod(target, 0o600)
        (wud_dir / ".env").symlink_to(target)

        res = doctor.check_secret_permissions(quoted_root)
        self.assertEqual(res.status, "FAIL")
        self.assertIn(shlex.quote(str(env_file)), res.remediation)
        for part in res.remediation.split(" && "):
            if "replace symlink" in part.lower():
                self.assertNotIn(" && ", res.remediation.replace(part, ""))

    def test_check_stale_legacy_warns_on_docker_ps_failure_and_bad_homepage_dir(self):
        with self.subTest("docker ps rc=1"):
            res = doctor.check_stale_legacy(
                self.root,
                runner=lambda args: subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="docker daemon down"
                ),
            )
            self.assertEqual(res.status, "WARN")

        for exc in (subprocess.TimeoutExpired(["docker", "ps"], 15), OSError("missing")):
            with self.subTest(docker_exc=type(exc).__name__):

                def raise_runner(
                    _args: list[str], _exc: Exception = exc
                ) -> subprocess.CompletedProcess[str]:
                    raise _exc

                res = doctor.check_stale_legacy(self.root, runner=raise_runner)
                self.assertEqual(res.status, "WARN")

        with self.subTest("symlinked homepage dir"):
            sub = self.root / "legacy_sym_hp"
            sub.mkdir()
            target = self.root / "hp_target"
            target.mkdir()
            (sub / "homepage").symlink_to(target)
            res = doctor.check_stale_legacy(
                sub,
                runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
            )
            self.assertEqual(res.status, "WARN")

        with self.subTest("unreadable homepage dir"):
            sub = self.root / "legacy_perm_hp"
            hp = sub / "homepage"
            hp.mkdir(parents=True)
            os.chmod(hp, 0o000)
            try:
                res = doctor.check_stale_legacy(
                    sub,
                    runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
                )
                self.assertEqual(res.status, "WARN")
            finally:
                os.chmod(hp, 0o700)

    def test_run_doctor_includes_all_media_and_external_photo_dirs_in_disk_space(self):
        keys = (
            "DLDIR",
            "TVDIR",
            "MISCDIR",
            "MOVIEDIR",
            "MUSICDIR",
            "BOOKDIR",
            "PODCASTDIR",
            "PHOTODIR",
            "IMMICH_EXTERNAL_PHOTODIR",
            "MEDIAROOT",
            "BACKREST_REPOS_DIR",
        )
        expected = {key: str(self.root / key.lower()) for key in keys}
        env_file = self.root / ".env"
        env_file.write_text(
            "".join(f"{k}={v}\n" for k, v in expected.items()),
            encoding="utf-8",
        )
        os.chmod(env_file, 0o600)

        captured: list[Path] = []

        def fake_disk(paths):
            captured.extend(paths)
            return doctor.CheckResult("Disk", "PASS", "ok")

        with mock.patch("lib.doctor.check_disk_space", side_effect=fake_disk):
            doctor.run_doctor(
                self.root,
                uid=os.getuid(),
                gid=os.getgid(),
                runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
            )

        captured_strs = {str(p) for p in captured}
        for key, path_str in expected.items():
            with self.subTest(env_key=key):
                self.assertIn(path_str, captured_strs)

    def test_run_doctor_fails_account_and_skips_mounts_when_mediabox_user_missing(self):
        results = doctor.run_doctor(
            self.root,
            uid=None,
            gid=None,
            runner=lambda args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
        )
        self.assertTrue(doctor.has_failures(results))
        by_name = {item.name: item for item in results}
        self.assertIn("Account", by_name)
        self.assertEqual(by_name["Account"].status, "FAIL")
        self.assertIn("adduser", by_name["Account"].remediation)
        self.assertIn("Mounts", by_name)
        self.assertEqual(by_name["Mounts"].status, "SKIP")

    def test_doctor_sanitizes_terminal_escape_sequences_in_paths_and_docker_output(self):
        with self.subTest("secret filename"):
            sub = self.root / "esc_secret"
            evil = sub / "historical/env_files/x\x1b[31mred.env"
            evil.parent.mkdir(parents=True)
            evil.write_text("SECRET=1\n", encoding="utf-8")
            os.chmod(evil, 0o644)
            res = doctor.check_secret_permissions(sub)
            self.assertNotIn("\x1b", res.summary)
            self.assertNotIn("\x1b", res.remediation)

        with self.subTest("gluetun state and stderr"):
            res_state = doctor.check_gluetun_health(
                runner=lambda args: subprocess.CompletedProcess(
                    args, 0, stdout="bad\x1b[31m|unhealthy\n", stderr=""
                )
            )
            self.assertNotIn("\x1b", res_state.summary)
            self.assertNotIn("\x1b", res_state.remediation)

            res_err = doctor.check_gluetun_health(
                runner=lambda args: subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="err\x1b[31mboom"
                )
            )
            self.assertNotIn("\x1b", res_err.summary)
            self.assertNotIn("\x1b", res_err.remediation)

        with self.subTest("COMPOSE_FILE entry"):
            sub = self.root / "esc_compose"
            sub.mkdir()
            (sub / "docker-compose.yml").write_text("services:\n", encoding="utf-8")
            res = doctor.check_wud_overlay_safety(sub, compose_file="evil\x1b[31m.yml")
            self.assertNotIn("\x1b", res.summary)

        with self.subTest("format_doctor_report"):
            rendered = doctor.format_doctor_report(
                [doctor.CheckResult("X", "WARN", "bad\x1b[31m", "fix\x1b[0m")]
            )
            self.assertNotIn("\x1b", rendered)

    def test_doctor_shares_private_and_mount_dir_constants_with_storage(self):
        self.assertEqual(doctor.PRIVATE_DIRS, storage.PRIVATE_SERVICE_DIRS)
        self.assertEqual(
            set(doctor.REPO_MOUNT_DIRS),
            {rel for rel, _svc in storage.REPO_CONTAINER_MOUNT_DIRS},
        )
        self.assertIn("metube", doctor.REPO_MOUNT_DIRS)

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
