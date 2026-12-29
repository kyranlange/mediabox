"""Unit tests for the Linux laptop Syncthing client setup helper."""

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
                mock.patch.dict("setup_syncthing_client.os.environ", {}, clear=True),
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
                    return_value={"myID": laptop_id, "tilde": str(fake_home)},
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
                ssl_context=None,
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

    def test_security_and_validation_guards_for_gui_url_host_config_paths_and_self_pairing(
        self,
    ) -> None:
        # f1: rejects non-loopback --gui-url before reading or sending local API key.
        err = io.StringIO()
        with (
            mock.patch("setup_syncthing_client.os.geteuid", return_value=1000),
            mock.patch(
                "builtins.input",
                side_effect=AssertionError("should reject non-loopback --gui-url before prompting"),
            ),
            mock.patch("sys.stderr", err),
        ):
            self.assertEqual(
                setup_syncthing_client.main(["--gui-url", "http://192.168.1.50:8384"]), 1
            )
        self.assertIn("loopback", err.getvalue().lower())

        # f10: rejects URL-breaking characters in NAS host.
        for bad_host in ("192.168.1.50?x", "192.168.1.50#frag", "a,b", "-bad.host", "bad..host"):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad_host!r}"):
                setup_syncthing_client._validate_nas_host(bad_host)
        self.assertEqual(setup_syncthing_client._validate_nas_host("192.168.1.50"), "192.168.1.50")
        self.assertEqual(
            setup_syncthing_client._validate_nas_host("nibbler.tailc299b1.ts.net"),
            "nibbler.tailc299b1.ts.net",
        )

        # f4: Syncthing config precedence (STHOMEDIR, STCONFDIR+STDATADIR, XDG replacement,
        # legacy config dir before state dir).
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            custom_state = Path(tmp) / "custom-state"
            custom_conf = Path(tmp) / "custom-conf"
            custom_data = Path(tmp) / "custom-data"
            with (
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict("setup_syncthing_client.os.environ", {}, clear=True),
            ):
                self.assertEqual(
                    setup_syncthing_client._candidate_config_paths(),
                    [
                        fake_home / ".config" / "syncthing" / "config.xml",
                        fake_home / ".local" / "state" / "syncthing" / "config.xml",
                    ],
                )
            with (
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict(
                    "setup_syncthing_client.os.environ",
                    {"XDG_STATE_HOME": str(custom_state)},
                    clear=True,
                ),
            ):
                paths = setup_syncthing_client._candidate_config_paths()
                self.assertEqual(
                    paths,
                    [
                        fake_home / ".config" / "syncthing" / "config.xml",
                        custom_state / "syncthing" / "config.xml",
                    ],
                )
                self.assertNotIn(fake_home / ".local" / "state" / "syncthing" / "config.xml", paths)
            with (
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict(
                    "setup_syncthing_client.os.environ",
                    {"STHOMEDIR": str(custom_conf)},
                    clear=True,
                ),
            ):
                self.assertEqual(
                    setup_syncthing_client._candidate_config_paths(),
                    [custom_conf / "config.xml"],
                )
            with (
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict(
                    "setup_syncthing_client.os.environ",
                    {"STCONFDIR": str(custom_conf), "STDATADIR": str(custom_data)},
                    clear=True,
                ),
            ):
                self.assertEqual(
                    setup_syncthing_client._candidate_config_paths(),
                    [custom_conf / "config.xml"],
                )

    def test_rejects_self_pairing_supports_custom_folder_ids_and_reports_drift_warnings(
        self,
    ) -> None:
        same_id = "LAPTOP2-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"
        nas_id = "CS7GN2D-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            photos_dir = fake_home / "Pictures" / "Photos"
            photos_dir.mkdir(parents=True)
            immich_dir = fake_home / "Pictures" / "Immich_Mobile"
            cfg_file = fake_home / ".config" / "syncthing" / "config.xml"
            cfg_file.parent.mkdir(parents=True)
            cfg_file.write_text(
                "<configuration><gui><apikey>laptop-key</apikey></gui></configuration>",
                encoding="utf-8",
            )

            # f5: self-pairing rejected before calling ensure_device/ensure_folder.
            inputs_self = iter(["192.168.1.50", same_id, "nibbler", str(photos_dir), "none"])
            err_self = io.StringIO()
            with (
                mock.patch("setup_syncthing_client.os.geteuid", return_value=1000),
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict("setup_syncthing_client.os.environ", {}, clear=True),
                mock.patch(
                    "setup_syncthing_client.shutil.which",
                    side_effect=lambda name: f"/usr/bin/{name}",
                ),
                mock.patch(
                    "setup_syncthing_client.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                ),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs_self)),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.wait_for_gui_config",
                    return_value={"enabled": True},
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.get_system_status",
                    return_value={"myID": same_id, "tilde": str(fake_home)},
                ),
                mock.patch("setup_syncthing_client.syncthing_lib.ensure_device") as ensure_dev,
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", err_self),
            ):
                self.assertEqual(setup_syncthing_client.main([]), 1)
            ensure_dev.assert_not_called()
            self.assertIn("own", err_self.getvalue().lower())

            # c1 + f11: custom folder IDs passed through; kept-existing output warns to verify.
            inputs_custom = iter(
                ["192.168.1.50", nas_id, "nibbler", str(photos_dir), str(immich_dir)]
            )
            folder_calls: list[dict[str, object]] = []
            out = io.StringIO()
            with (
                mock.patch("setup_syncthing_client.os.geteuid", return_value=1000),
                mock.patch("setup_syncthing_client.Path.home", return_value=fake_home),
                mock.patch.dict("setup_syncthing_client.os.environ", {}, clear=True),
                mock.patch(
                    "setup_syncthing_client.shutil.which",
                    side_effect=lambda name: f"/usr/bin/{name}",
                ),
                mock.patch(
                    "setup_syncthing_client.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                ),
                mock.patch("builtins.input", side_effect=lambda _p="": next(inputs_custom)),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.wait_for_gui_config",
                    return_value={"enabled": True},
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.get_system_status",
                    return_value={"myID": same_id, "tilde": str(fake_home)},
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.ensure_device",
                    return_value=False,
                ),
                mock.patch(
                    "setup_syncthing_client.syncthing_lib.ensure_folder",
                    side_effect=lambda *a, **kw: folder_calls.append(dict(kw)) or False,
                ),
                mock.patch("sys.stdout", out),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                rc = setup_syncthing_client.main(
                    ["--photos-folder-id", "hn5j3-ekomw", "--immich-folder-id", "abcde-12345"]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(folder_calls[0]["folder_id"], "hn5j3-ekomw")
            self.assertEqual(folder_calls[1]["folder_id"], "abcde-12345")
            text = out.getvalue()
            self.assertIn("verify Addresses include", text)
            self.assertIn("verify folder ID", text)
            self.assertIn("hn5j3-ekomw", text)
            self.assertIn("abcde-12345", text)


if __name__ == "__main__":
    unittest.main()
