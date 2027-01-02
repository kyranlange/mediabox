"""Unit tests for lib.storage filesystem, Compose overlay, and env helpers."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import migrate
from lib import storage as storage_lib


class TestStorageConstants(unittest.TestCase):
    """Tests for SERVICE_DIRS and PRIVATE_SERVICE_DIRS declarations."""

    def test_private_service_dirs_expected_and_subset_of_service_dirs(self) -> None:
        expected_private = {
            "syncthing/config",
            "backrest/cache",
            "backrest/config",
            "backrest/data",
            "beszel/data",
            "beszel/socket",
            "cleanuparr",
            "ntfy/cache",
            "ntfy/data",
            "recyclarr/config",
            "seerr/config",
            "uptime-kuma",
        }
        self.assertTrue(expected_private.issubset(set(storage_lib.PRIVATE_SERVICE_DIRS)))
        self.assertTrue(
            set(storage_lib.PRIVATE_SERVICE_DIRS).issubset(set(storage_lib.SERVICE_DIRS))
        )


class TestStorageHelpers(unittest.TestCase):
    """Tests for VAAPI probing, Compose resolution, paths, and permissions."""

    def test_has_vaapi_render_node(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dri = Path(tmp) / "dri"
            self.assertFalse(storage_lib.has_vaapi_render_node(dri))
            dri.mkdir()
            (dri / "card0").write_text("", encoding="utf-8")
            self.assertFalse(storage_lib.has_vaapi_render_node(dri))
            (dri / "renderD128").write_text("", encoding="utf-8")
            self.assertTrue(storage_lib.has_vaapi_render_node(dri))

    def test_resolve_compose_file_none_when_no_overlays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dri = Path(tmp) / "dri"
            override = Path(tmp) / "docker-compose.override.yml"
            self.assertIsNone(
                storage_lib.resolve_compose_file(None, None, dri_path=dri, override_path=override)
            )

    def test_resolve_compose_file_enables_all_overlays_with_override_last(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dri = Path(tmp) / "dri"
            dri.mkdir()
            (dri / "renderD128").write_text("", encoding="utf-8")
            override = Path(tmp) / "docker-compose.override.yml"
            override.write_text("services: {}\n", encoding="utf-8")
            result = storage_lib.resolve_compose_file(
                105,
                44,
                external_photo_dir="/ext/photos",
                media_root="/srv/data",
                backrest_repos_dir="/srv/repos",
                dri_path=dri,
                override_path=override,
            )
            self.assertEqual(
                result,
                "docker-compose.yml:"
                "docker-compose.vaapi.yml:"
                "docker-compose.immich-external.yml:"
                "docker-compose.unified-media.yml:"
                "docker-compose.backrest-repos.yml:"
                "docker-compose.override.yml",
            )

    def test_resolve_compose_file_preserves_custom_entries_and_vaapi_opt_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dri = Path(tmp) / "dri"
            dri.mkdir()
            (dri / "renderD128").write_text("", encoding="utf-8")
            override = Path(tmp) / "docker-compose.override.yml"
            override.write_text("services: {}\n", encoding="utf-8")
            result = storage_lib.resolve_compose_file(
                105,
                44,
                existing_compose_file=(
                    "docker-compose.yml:docker-compose.custom.yml:"
                    "docker-compose.immich-external.yml:docker-compose.override.yml"
                ),
                external_photo_dir="",
                media_root="/srv/data",
                dri_path=dri,
                override_path=override,
            )
            self.assertEqual(
                result,
                "docker-compose.yml:"
                "docker-compose.custom.yml:"
                "docker-compose.unified-media.yml:"
                "docker-compose.override.yml",
            )

    def test_resolve_media_directories_creates_defaults_and_skips_backrest_mkdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            media_root = Path(tmp) / "data"
            repos_dir = Path(tmp) / "repos"
            raw = {
                "DLDIR": "",
                "TVDIR": "",
                "MISCDIR": "",
                "MOVIEDIR": "",
                "MUSICDIR": "",
                "BOOKDIR": "",
                "PODCASTDIR": "",
                "PHOTODIR": "",
                "MEDIAROOT": str(media_root),
                "BACKREST_REPOS_DIR": str(repos_dir),
            }
            resolved = storage_lib.resolve_media_directories(
                raw, repo_root=root, skip_backrest_mkdir=True
            )
            self.assertEqual(resolved["DLDIR"], str(root / "content"))
            self.assertTrue((root / "content" / "complete").is_dir())
            self.assertTrue((root / "content" / "complete" / "books").is_dir())
            self.assertTrue((root / "content" / "incomplete").is_dir())
            self.assertTrue((root / "content" / "books" / "Audio Books").is_dir())
            self.assertTrue((root / "content" / "photos" / "backups").is_dir())
            self.assertTrue((root / "content" / "photos" / "library").is_dir())
            for sub in migrate.UNIFIED_MEDIA_SUBDIRS:
                self.assertTrue((media_root / sub).is_dir())
            self.assertFalse(repos_dir.exists())

    def test_find_unwritable_paths_walks_up_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "locked"
            parent.mkdir()
            child_a = parent / "a" / "b"
            child_b = parent / "c"
            with mock.patch("lib.storage.os.access", return_value=False):
                found = storage_lib.find_unwritable_paths((child_a, child_b))
            self.assertEqual(found, [parent])

    def test_normalize_optional_path(self) -> None:
        self.assertEqual(storage_lib.normalize_optional_path("   "), "")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "photos"
            target.mkdir()
            self.assertEqual(
                storage_lib.normalize_optional_path(f"  {target}  "),
                str(target.resolve()),
            )

    def test_is_immich_db_initialized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pg_dir = Path(tmp) / "postgres"
            self.assertFalse(storage_lib.is_immich_db_initialized(pg_dir))
            pg_dir.mkdir()
            self.assertFalse(storage_lib.is_immich_db_initialized(pg_dir))
            pg_version = pg_dir / "PG_VERSION"
            pg_version.write_text("16\n", encoding="utf-8")
            self.assertTrue(storage_lib.is_immich_db_initialized(pg_dir))

            orig_stat = Path.stat

            def deny_pg_version(self_path: Path, *args: object, **kwargs: object) -> os.stat_result:
                if self_path == pg_version:
                    raise PermissionError("simulated 0700 postgres dir")
                return orig_stat(self_path, *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(Path, "stat", autospec=True, side_effect=deny_pg_version):
                self.assertTrue(storage_lib.is_immich_db_initialized(pg_dir))

    def test_write_mediabox_env_writes_header_managed_extra_and_mode_600(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            storage_lib.write_mediabox_env(
                env_path,
                [("IP_ADDRESS", "192.0.2.10"), ("TZ", "UTC")],
                ["CUSTOM_FLAG=true"],
            )
            content = env_path.read_text(encoding="utf-8")
            self.assertTrue(content.startswith(storage_lib.ENV_HEADER))
            self.assertIn("IP_ADDRESS=192.0.2.10", content)
            self.assertIn("TZ=UTC", content)
            self.assertIn("CUSTOM_FLAG=true", content)
            self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)

    def test_prepare_container_permissions_strips_world_bits_on_private_dirs(self) -> None:
        self.assertIn("dozzle", storage_lib.PRIVATE_SERVICE_DIRS)
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                photo_dir = Path(tmp) / "photos"
                photo_dir.mkdir()
                for rel in storage_lib.PRIVATE_SERVICE_DIRS:
                    target = Path(rel)
                    target.mkdir(parents=True, exist_ok=True)
                    os.chmod(target, 0o777)
                storage_lib.prepare_container_permissions(os.getuid(), os.getgid(), str(photo_dir))
                for rel in storage_lib.PRIVATE_SERVICE_DIRS:
                    mode = stat.S_IMODE(Path(rel).stat().st_mode)
                    self.assertEqual(mode & 0o007, 0, f"{rel} kept world bits: {oct(mode)}")
            finally:
                os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
