"""Unit tests for stdlib-only Syncthing REST API GUI credential provisioning."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from lib import syncthing as syncthing_lib


class _FakeResponse:
    def __init__(self, status: int, body: bytes | str) -> None:
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def read(self, limit: int | None = None) -> bytes:
        return self._body if limit is None else self._body[:limit]


class _FakeConnection:
    def __init__(self, handler: Any, host: str, port: int, timeout: float) -> None:
        self._handler = handler
        self.host = host
        self.port = port
        self.timeout = timeout
        self._resp: _FakeResponse | None = None

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._resp = self._handler(method, path, body, headers or {})

    def getresponse(self) -> _FakeResponse:
        assert self._resp is not None
        return self._resp

    def close(self) -> None:
        return None


class TestSyncthingClient(unittest.TestCase):
    def test_wait_for_gui_config_polls_with_api_key_and_handles_timeout(self) -> None:
        attempts = 0
        seen_headers: list[dict[str, str]] = []

        def handler(
            method: str, path: str, _body: bytes | None, headers: dict[str, str]
        ) -> _FakeResponse:
            nonlocal attempts
            attempts += 1
            seen_headers.append(headers)
            self.assertEqual((method, path), ("GET", "/rest/config/gui"))
            if attempts == 1:
                raise OSError("connection refused")
            return _FakeResponse(200, json.dumps({"enabled": True, "user": "", "password": ""}))

        with mock.patch(
            "lib.syncthing.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(handler, host, port, timeout),
        ):
            cfg = syncthing_lib.wait_for_gui_config(
                "http://192.168.1.50:8384",
                "st-api-key-1",
                timeout=5.0,
                poll_interval=0.0,
            )

        self.assertEqual(cfg, {"enabled": True, "user": "", "password": ""})
        self.assertEqual(attempts, 2)
        self.assertEqual(seen_headers[-1].get("X-API-Key"), "st-api-key-1")

        def always_down(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            raise OSError("connection refused")

        with mock.patch(
            "lib.syncthing.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                always_down, host, port, timeout
            ),
        ):
            self.assertIsNone(
                syncthing_lib.wait_for_gui_config(
                    "http://192.168.1.50:8384",
                    "st-api-key-1",
                    timeout=0.0,
                    poll_interval=0.0,
                )
            )

    def test_is_gui_auth_configured(self) -> None:
        self.assertFalse(syncthing_lib.is_gui_auth_configured({}))
        self.assertFalse(syncthing_lib.is_gui_auth_configured({"user": "admin", "password": ""}))
        self.assertFalse(syncthing_lib.is_gui_auth_configured({"user": "", "password": "$2a$10$x"}))
        self.assertTrue(
            syncthing_lib.is_gui_auth_configured({"user": "admin", "password": "$2a$10$hash"})
        )

    def test_set_gui_credentials_patches_config_and_never_leaks_secrets_on_error(self) -> None:
        calls: list[tuple[str, str, dict[str, str], dict[str, Any]]] = []

        def ok_handler(
            method: str, path: str, body: bytes | None, headers: dict[str, str]
        ) -> _FakeResponse:
            calls.append((method, path, headers, json.loads((body or b"{}").decode("utf-8"))))
            return _FakeResponse(200, "")

        with mock.patch(
            "lib.syncthing.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                ok_handler, host, port, timeout
            ),
        ):
            syncthing_lib.set_gui_credentials(
                "http://192.168.1.50:8384",
                "st-secret-api-key",
                "kyran",
                "super-secret-st-pw",
            )

        self.assertEqual(len(calls), 1)
        method, path, headers, payload = calls[0]
        self.assertEqual((method, path), ("PATCH", "/rest/config/gui"))
        self.assertEqual(headers.get("X-API-Key"), "st-secret-api-key")
        self.assertEqual(payload, {"user": "kyran", "password": "super-secret-st-pw"})

        def fail_handler(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            return _FakeResponse(403, "CSRF Error")

        with (
            mock.patch(
                "lib.syncthing.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    fail_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            syncthing_lib.set_gui_credentials(
                "http://192.168.1.50:8384",
                "st-secret-api-key",
                "kyran",
                "super-secret-st-pw",
            )
        self.assertIn("403", str(ctx.exception))
        self.assertNotIn("super-secret-st-pw", str(ctx.exception))
        self.assertNotIn("st-secret-api-key", str(ctx.exception))

    def test_validates_inputs_and_wraps_http_exception(self) -> None:
        with self.assertRaises(ValueError):
            syncthing_lib.wait_for_gui_config("ftp://192.168.1.50:8384", "key", timeout=0.0)
        with self.assertRaises(ValueError):
            syncthing_lib.set_gui_credentials("http://192.168.1.50:8384", "", "kyran", "pw")
        with self.assertRaises(ValueError):
            syncthing_lib.set_gui_credentials("http://192.168.1.50:8384", "k\nbad", "kyran", "pw")
        with self.assertRaises(ValueError):
            syncthing_lib.set_gui_credentials("http://192.168.1.50:8384", "key", "", "pw")
        with self.assertRaises(ValueError):
            syncthing_lib.set_gui_credentials("http://192.168.1.50:8384", "key", "kyran", "")

        def incomplete_handler(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            raise http.client.IncompleteRead(b"partial")

        with (
            mock.patch(
                "lib.syncthing.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    incomplete_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            syncthing_lib.set_gui_credentials("http://192.168.1.50:8384", "key", "kyran", "pw")

    def test_wait_for_gui_config_fails_fast_on_permanent_4xx(self) -> None:
        for status_code in (400, 401, 403):
            attempts = 0

            def client_err_handler(
                _method: str,
                _path: str,
                _body: bytes | None,
                _headers: dict[str, str],
                code: int = status_code,
            ) -> _FakeResponse:
                nonlocal attempts
                attempts += 1
                return _FakeResponse(code, "Client error")

            with (
                mock.patch(
                    "lib.syncthing.http.client.HTTPConnection",
                    side_effect=lambda host, port, timeout, h=client_err_handler: _FakeConnection(
                        h, host, port, timeout
                    ),
                ),
                self.assertRaises(RuntimeError) as ctx,
            ):
                syncthing_lib.wait_for_gui_config(
                    "http://192.168.1.50:8384",
                    "st-secret-key",
                    timeout=0.05,
                    poll_interval=0.01,
                )

            self.assertEqual(attempts, 1)
            self.assertIn(str(status_code), str(ctx.exception))
            self.assertNotIn("st-secret-key", str(ctx.exception))

    def test_validate_device_id(self) -> None:
        valid = "cs7gn2d-aaaaaaa-bbbbbbb-ccccccc-ddddddd-eeeeeee-fffffff-ggggggg"
        self.assertEqual(syncthing_lib.validate_device_id(f"  {valid}  "), valid.upper())
        for bad in (
            "",
            "CS7GN2D",
            "CS7GN2D-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-1111111",
            "bad id with spaces",
            f"{valid}\n",
        ):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                syncthing_lib.validate_device_id(bad)

    def test_ensure_device_and_ensure_folder_are_idempotent_and_use_defaults(self) -> None:
        nas_id = "CS7GN2D-AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG"
        calls: list[tuple[str, str, dict[str, Any] | None]] = []
        existing_devices: list[dict[str, Any]] = []
        existing_folders: list[dict[str, Any]] = []

        def handler(
            method: str, path: str, body: bytes | None, headers: dict[str, str]
        ) -> _FakeResponse:
            self.assertEqual(headers.get("X-API-Key"), "st-key-1")
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if path == "/rest/system/status" and method == "GET":
                return _FakeResponse(200, json.dumps({"myID": nas_id}))
            if path == "/rest/config/devices" and method == "GET":
                return _FakeResponse(200, json.dumps(existing_devices))
            if path == "/rest/config/defaults/device" and method == "GET":
                return _FakeResponse(
                    200, json.dumps({"deviceID": "", "name": "", "addresses": ["dynamic"]})
                )
            if path == "/rest/config/devices" and method == "POST":
                assert isinstance(payload, dict)
                existing_devices.append(payload)
                return _FakeResponse(200, "")
            if path == "/rest/config/folders" and method == "GET":
                return _FakeResponse(200, json.dumps(existing_folders))
            if path == "/rest/config/defaults/folder" and method == "GET":
                return _FakeResponse(
                    200,
                    json.dumps(
                        {
                            "id": "",
                            "label": "",
                            "path": "",
                            "type": "sendreceive",
                            "markerName": ".stfolder",
                            "devices": [],
                            "versioning": {"type": "", "params": {}},
                        }
                    ),
                )
            if path == "/rest/config/folders" and method == "POST":
                assert isinstance(payload, dict)
                existing_folders.append(payload)
                return _FakeResponse(200, "")
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.syncthing.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(handler, host, port, timeout),
        ):
            status = syncthing_lib.get_system_status("http://127.0.0.1:8384", "st-key-1")
            self.assertEqual(status["myID"], nas_id)

            # First ensure_device creates; second call is an idempotent no-op.
            self.assertTrue(
                syncthing_lib.ensure_device(
                    "http://127.0.0.1:8384",
                    "st-key-1",
                    nas_id,
                    "nibbler",
                    addresses=["dynamic", "tcp://192.168.1.50:22000", "quic://192.168.1.50:22000"],
                )
            )
            self.assertFalse(
                syncthing_lib.ensure_device("http://127.0.0.1:8384", "st-key-1", nas_id, "nibbler")
            )
            self.assertEqual(len(existing_devices), 1)
            self.assertEqual(
                existing_devices[0]["addresses"],
                ["dynamic", "tcp://192.168.1.50:22000", "quic://192.168.1.50:22000"],
            )

            # Create Send-Only Immich Library folder with markerName=".immich".
            self.assertTrue(
                syncthing_lib.ensure_folder(
                    "http://127.0.0.1:8384",
                    "st-key-1",
                    folder_id=syncthing_lib.IMMICH_LIBRARY_FOLDER_ID,
                    label=syncthing_lib.IMMICH_LIBRARY_FOLDER_LABEL,
                    path="/data/immich-library",
                    folder_type="sendonly",
                    marker_name=".immich",
                )
            )
            # Duplicate by path with a different ID is skipped idempotently.
            self.assertFalse(
                syncthing_lib.ensure_folder(
                    "http://127.0.0.1:8384",
                    "st-key-1",
                    folder_id="other-id",
                    label="Dup",
                    path="/data/immich-library/",
                    folder_type="sendonly",
                )
            )
            # Create Photos folder with staggered 90-day versioning and blank encryptionPassword.
            self.assertTrue(
                syncthing_lib.ensure_folder(
                    "http://127.0.0.1:8384",
                    "st-key-1",
                    folder_id=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_ID,
                    label=syncthing_lib.EXTERNAL_PHOTOS_FOLDER_LABEL,
                    path="/home/kyran/Pictures/Photos",
                    folder_type="sendreceive",
                    staggered_max_age_days=90,
                    device_ids=[nas_id],
                )
            )

        self.assertEqual(existing_folders[0]["type"], "sendonly")
        self.assertEqual(existing_folders[0]["markerName"], ".immich")
        self.assertEqual(existing_folders[1]["versioning"]["type"], "staggered")
        self.assertEqual(existing_folders[1]["versioning"]["params"]["maxAge"], str(90 * 86400))
        self.assertEqual(
            existing_folders[1]["devices"],
            [{"deviceID": nas_id, "introducedBy": "", "encryptionPassword": ""}],
        )

    def test_ensure_stignore_creates_default_preserves_existing_and_rejects_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photos = root / "Photos"
            photos.mkdir()

            self.assertTrue(syncthing_lib.ensure_stignore(photos))
            stignore = photos / ".stignore"
            content = stignore.read_text(encoding="utf-8")
            self.assertIn("thumbnails-digikam.db*", content)
            self.assertIn(".dtrash", content)
            self.assertIn("**/.immich", content)
            self.assertNotIn(".private", content)

            # Preserves existing user edits.
            stignore.write_text("custom-ignore\n", encoding="utf-8")
            self.assertFalse(syncthing_lib.ensure_stignore(photos))
            self.assertEqual(stignore.read_text(encoding="utf-8"), "custom-ignore\n")

            # Rejects symlink at .stignore.
            link_dir = root / "LinkPhotos"
            link_dir.mkdir()
            target = root / "outside.txt"
            target.write_text("keep\n", encoding="utf-8")
            (link_dir / ".stignore").symlink_to(target)
            with self.assertRaises(RuntimeError):
                syncthing_lib.ensure_stignore(link_dir)
            self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

            # f9: header comment uses Syncthing '//' syntax, never '#'.
            first_line = syncthing_lib.DEFAULT_PHOTOS_STIGNORE.splitlines()[0]
            self.assertTrue(first_line.startswith("// "), f"unexpected header: {first_line!r}")

            # f6: rejects non-regular existing .stignore (e.g. directory) and ensures
            # readability under restrictive umask when world_readable_fallback=True.
            dir_stignore = root / "DirStignore"
            dir_stignore.mkdir()
            (dir_stignore / ".stignore").mkdir()
            with self.assertRaises(RuntimeError):
                syncthing_lib.ensure_stignore(dir_stignore)

            umask_dir = root / "UmaskPhotos"
            umask_dir.mkdir()
            old_umask = os.umask(0o077)
            try:
                self.assertTrue(
                    syncthing_lib.ensure_stignore(
                        umask_dir, gid=os.getgid(), world_readable_fallback=True
                    )
                )
            finally:
                os.umask(old_umask)
            mode = stat.S_IMODE((umask_dir / ".stignore").stat().st_mode)
            self.assertTrue(
                mode & stat.S_IRGRP, f"expected group-readable .stignore, got {oct(mode)}"
            )

    def test_ensure_folder_deduplicates_tilde_and_noncanonical_paths_and_fails_fast_on_ssl(
        self,
    ) -> None:
        # f3: existing '~/Pictures/Photos' matches '/home/kyran/Pictures/Photos' via tilde_home.
        existing_folders: list[dict[str, Any]] = [
            {"id": "a1b2c-d3e4f", "label": "Photos", "path": "~/Pictures/Photos/"}
        ]

        def handler(
            method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if method == "GET" and path == "/rest/config/folders":
                return _FakeResponse(200, json.dumps(existing_folders))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.syncthing.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(handler, host, port, timeout),
        ):
            self.assertFalse(
                syncthing_lib.ensure_folder(
                    "http://127.0.0.1:8384",
                    "st-key-1",
                    folder_id="external-photos",
                    label="Photos",
                    path="/home/kyran/Pictures/./Photos",
                    folder_type="sendreceive",
                    tilde_home="/home/kyran",
                )
            )
            matched = syncthing_lib.find_folder_by_path(
                "http://127.0.0.1:8384",
                "st-key-1",
                "/home/kyran/Pictures/Photos",
                tilde_home="/home/kyran",
            )
            self.assertIsNotNone(matched)
            assert matched is not None
            self.assertEqual(matched["id"], "a1b2c-d3e4f")

        # f7: wait_for_gui_config fails fast on ssl.SSLError instead of polling until timeout.
        ssl_attempts = 0

        def ssl_fail_handler(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            nonlocal ssl_attempts
            ssl_attempts += 1
            raise ssl.SSLCertVerificationError(1, "self-signed certificate")

        with (
            mock.patch(
                "lib.syncthing.http.client.HTTPSConnection",
                side_effect=lambda host, port, timeout, context=None: _FakeConnection(
                    ssl_fail_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            syncthing_lib.wait_for_gui_config(
                "https://127.0.0.1:8384",
                "st-key-1",
                timeout=0.05,
                poll_interval=0.01,
            )
        self.assertEqual(ssl_attempts, 1)


if __name__ == "__main__":
    unittest.main()
