"""Unit tests for the standalone Linux laptop Syncthing client setup helper."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import setup_syncthing_client


class TestSetupSyncthingClient(unittest.TestCase):
    def test_rejects_root_and_reports_install_instructions_when_syncthing_missing(self) -> None:
        err_root = io.StringIO()
        with (
            mock.patch("setup_syncthing_client.os.geteuid", return_value=0),
            mock.patch("sys.stderr", err_root),
        ):
            self.assertEqual(setup_syncthing_client.main([]), 1)
        self.assertIn("root", err_root.getvalue().lower())

        err_missing = io.StringIO()
        with (
            mock.patch("setup_syncthing_client.os.geteuid", return_value=1000),
            mock.patch("setup_syncthing_client.shutil.which", return_value=None),
            mock.patch("sys.stderr", err_missing),
        ):
            self.assertEqual(setup_syncthing_client.main([]), 1)
        self.assertIn("pacman", err_missing.getvalue())
        self.assertIn("apt", err_missing.getvalue())

    def test_configures_laptop_stignore_systemd_nas_device_and_both_folders(self) -> None:
        nas_id = "CS7GN2D-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"
        laptop_id = "LAPTOP2-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            photos_dir = fake_home / "Pictures" / "Photos"
            photos_dir.mkdir(parents=True)
            immich_dir = fake_home / "Pictures" / "Immich_Mobile"
            cfg_file = fake_home / ".local" / "state" / "syncthing" / "config.xml"
            cfg_file.parent.mkdir(parents=True)
            cfg_file.write_text(
                "<configuration><gui><apikey>laptop-st-secret-key</apikey></gui></configuration>",
                encoding="utf-8",
            )

            events: list[str] = []

            def fake_systemctl(
                args: list[str], **_kwargs: object
            ) -> subprocess.CompletedProcess[str]:
                events.append(" ".join(args))
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            def fake_ensure_device(*args: object, **kwargs: object) -> bool:
                # .stignore MUST already exist on disk before Syncthing folders/devices are added.
                self.assertTrue((photos_dir / ".stignore").is_file())
                events.append("ensure_device")
                return True

            folder_calls: list[dict[str, object]] = []

            def fake_ensure_folder(*args: object, **kwargs: object) -> bool:
                self.assertTrue((photos_dir / ".stignore").is_file())
                folder_calls.append(dict(kwargs))
                return True

            inputs = iter(["192.168.1.50", nas_id, "nibbler", str(photos_dir), str(immich_dir)])
            out = io.StringIO()
            err = io.StringIO()
            with (
                mock.patch("setup_syncthing_client.os.geteuid", return_value=1000),
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict("setup_syncthing_client.os.environ", {}, clear=False),
                mock.patch(
                    "setup_syncthing_client.shutil.which",
                    side_effect=lambda name: f"/usr/bin/{name}",
                ),
                mock.patch("setup_syncthing_client.subprocess.run", side_effect=fake_systemctl),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs)),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.wait_for_gui_config",
                    return_value={"enabled": True},
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.get_system_status",
                    return_value={"myID": laptop_id},
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.ensure_device",
                    side_effect=fake_ensure_device,
                ) as ensure_dev,
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.ensure_folder",
                    side_effect=fake_ensure_folder,
                ),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", err),
            ):
                rc = setup_syncthing_client.main([])

            self.assertEqual(rc, 0)
            self.assertTrue((photos_dir / ".stignore").is_file())
            self.assertTrue(immich_dir.is_dir())
            self.assertIn("systemctl --user enable --now syncthing.service", events)
            ensure_dev.assert_called_once_with(
                "http://127.0.0.1:8384",
                "laptop-st-secret-key",
                nas_id,
                "nibbler",
                addresses=["dynamic", "tcp://192.168.1.50:22000", "quic://192.168.1.50:22000"],
            )
            self.assertEqual(len(folder_calls), 2)
            self.assertEqual(folder_calls[0]["folder_id"], "external-photos")
            self.assertEqual(folder_calls[0]["folder_type"], "sendreceive")
            self.assertEqual(folder_calls[0]["staggered_max_age_days"], 90)
            self.assertEqual(folder_calls[0]["device_ids"], [nas_id])
            self.assertEqual(folder_calls[1]["folder_id"], "immich-library")
            self.assertEqual(folder_calls[1]["folder_type"], "receiveonly")
            self.assertEqual(folder_calls[1]["staggered_max_age_days"], 90)
            self.assertEqual(folder_calls[1]["device_ids"], [nas_id])
            combined = out.getvalue() + err.getvalue()
            self.assertIn(laptop_id, combined)
            self.assertNotIn("laptop-st-secret-key", combined)


if __name__ == "__main__":
    unittest.main()
