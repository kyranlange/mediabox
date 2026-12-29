"""Unit tests for Immich post-launch readiness, admin sign-up, and API key provisioning."""

from __future__ import annotations

import http.client
import io
import json
import os
import signal
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from lib import immich as immich_lib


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


class TestImmichClient(unittest.TestCase):
    def test_wait_for_immich_ready_polls_until_config_returned_and_handles_timeout(self) -> None:
        attempts = 0

        def handler(
            method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            nonlocal attempts
            attempts += 1
            self.assertEqual((method, path), ("GET", "/api/server/config"))
            if attempts == 1:
                raise OSError("connection refused")
            return _FakeResponse(200, json.dumps({"isInitialized": False}))

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(handler, host, port, timeout),
        ):
            cfg = immich_lib.wait_for_immich_ready(
                "http://192.168.1.50:2283",
                timeout=5.0,
                poll_interval=0.0,
            )

        self.assertEqual(cfg, {"isInitialized": False})
        self.assertEqual(attempts, 2)

        def always_down(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            raise OSError("connection refused")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                always_down, host, port, timeout
            ),
        ):
            self.assertIsNone(
                immich_lib.wait_for_immich_ready(
                    "http://192.168.1.50:2283",
                    timeout=0.0,
                    poll_interval=0.0,
                )
            )

    def test_sign_up_admin_sends_credentials_and_handles_http_error_without_leaking(self) -> None:
        seen: list[tuple[str, str, dict[str, Any]]] = []

        def ok_handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            seen.append((method, path, json.loads((body or b"{}").decode("utf-8"))))
            return _FakeResponse(201, json.dumps({"id": "user-1", "isAdmin": True}))

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                ok_handler, host, port, timeout
            ),
        ):
            immich_lib.sign_up_admin(
                "http://192.168.1.50:2283", "admin@example.com", "super-secret-pw", "Admin"
            )

        self.assertEqual(
            seen,
            [
                (
                    "POST",
                    "/api/auth/admin-sign-up",
                    {
                        "email": "admin@example.com",
                        "password": "super-secret-pw",
                        "name": "Admin",
                    },
                )
            ],
        )

        def fail_handler(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            return _FakeResponse(400, json.dumps({"message": "Admin already exists"}))

        with (
            mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    fail_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            immich_lib.sign_up_admin(
                "http://192.168.1.50:2283", "admin@example.com", "super-secret-pw", "Admin"
            )
        self.assertIn("400", str(ctx.exception))
        self.assertNotIn("super-secret-pw", str(ctx.exception))

    def test_login_and_create_homepage_api_key_scopes_permission_and_logs_out(self) -> None:
        calls: list[tuple[str, str, dict[str, str], dict[str, Any] | None]] = []

        def ok_handler(
            method: str, path: str, body: bytes | None, headers: dict[str, str]
        ) -> _FakeResponse:
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, headers, payload))
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-abc-123"}))
            if path == "/api/api-keys":
                return _FakeResponse(
                    201,
                    json.dumps({"secret": "immich-secret-key-xyz", "apiKey": {"id": "k1"}}),
                )
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected path {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                ok_handler, host, port, timeout
            ),
        ):
            secret = immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "super-secret-pw",
            )

        self.assertEqual(secret, "immich-secret-key-xyz")
        self.assertEqual(
            [c[1] for c in calls], ["/api/auth/login", "/api/api-keys", "/api/auth/logout"]
        )
        # API key request uses Bearer auth and is strictly scoped to server.statistics
        key_headers = calls[1][2]
        key_payload = calls[1][3]
        self.assertEqual(key_headers.get("Authorization"), "Bearer tok-abc-123")
        self.assertEqual(
            key_payload, {"name": "Mediabox Homepage", "permissions": ["server.statistics"]}
        )
        # Logout revokes the temporary session token
        self.assertEqual(calls[2][2].get("Authorization"), "Bearer tok-abc-123")

        # Logout still runs even if createApiKey fails
        logout_called = False

        def fail_key_handler(
            _method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            nonlocal logout_called
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-fail-path"}))
            if path == "/api/api-keys":
                return _FakeResponse(403, json.dumps({"message": "Forbidden"}))
            if path == "/api/auth/logout":
                logout_called = True
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected path {path}")

        with (
            mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    fail_key_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "super-secret-pw",
            )
        self.assertTrue(logout_called)
        self.assertNotIn("tok-fail-path", str(ctx.exception))
        self.assertNotIn("super-secret-pw", str(ctx.exception))

    def test_rejects_invalid_base_url_and_newline_in_secret(self) -> None:
        with self.assertRaises(ValueError):
            immich_lib.wait_for_immich_ready("ftp://192.168.1.50:2283", timeout=0.0)
        with self.assertRaises(ValueError):
            immich_lib.sign_up_admin("http://bad host:2283", "a@b.c", "pw", "Admin")

        def bad_secret_handler(
            _method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-1"}))
            if path == "/api/api-keys":
                return _FakeResponse(201, json.dumps({"secret": "bad\nkey"}))
            return _FakeResponse(200, json.dumps({"successful": True}))

        with (
            mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    bad_secret_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            immich_lib.login_and_create_homepage_api_key("http://192.168.1.50:2283", "a@b.c", "pw")

    def test_wraps_http_exception_as_runtime_error(self) -> None:
        def incomplete_handler(
            _method: str, _path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            raise http.client.IncompleteRead(b"partial")

        with (
            mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    incomplete_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            immich_lib.sign_up_admin("http://192.168.1.50:2283", "a@b.c", "secret-pw", "Admin")

    def test_warns_when_logout_returns_non_2xx_or_errors_without_leaking_token(self) -> None:
        def logout_500_handler(
            _method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-leak-check"}))
            if path == "/api/api-keys":
                return _FakeResponse(201, json.dumps({"secret": "key-ok"}))
            if path == "/api/auth/logout":
                return _FakeResponse(500, json.dumps({"message": "Internal error"}))
            raise AssertionError(f"Unexpected path {path}")

        warn = io.StringIO()
        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                logout_500_handler, host, port, timeout
            ),
        ):
            secret = immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283", "a@b.c", "pw", warning_stream=warn
            )

        self.assertEqual(secret, "key-ok")
        self.assertIn("500", warn.getvalue())
        self.assertNotIn("tok-leak-check", warn.getvalue())

        def logout_err_handler(
            _method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-leak-check-2"}))
            if path == "/api/api-keys":
                return _FakeResponse(201, json.dumps({"secret": "key-ok-2"}))
            if path == "/api/auth/logout":
                raise OSError("connection reset")
            raise AssertionError(f"Unexpected path {path}")

        warn2 = io.StringIO()
        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                logout_err_handler, host, port, timeout
            ),
        ):
            secret2 = immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283", "a@b.c", "pw", warning_stream=warn2
            )

        self.assertEqual(secret2, "key-ok-2")
        self.assertIn("Warning:", warn2.getvalue())
        self.assertNotIn("tok-leak-check-2", warn2.getvalue())

    def test_import_directory_via_cli_runs_readonly_container_and_revokes_key_and_session(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "old-photos"
            source.mkdir()
            photo_dir = root / "immich-data"
            photo_dir.mkdir()

            api_calls: list[tuple[str, str]] = []
            captured_args: list[str] = []
            captured_auth_text = ""
            captured_auth_mode = 0
            captured_cfg_dir: Path | None = None

            def api_handler(
                method: str, path: str, body: bytes | None, headers: dict[str, str]
            ) -> _FakeResponse:
                api_calls.append((method, path))
                if path == "/api/auth/login":
                    return _FakeResponse(201, json.dumps({"accessToken": "tok-import-1"}))
                if path == "/api/api-keys":
                    self.assertEqual(headers.get("Authorization"), "Bearer tok-import-1")
                    payload = json.loads((body or b"{}").decode("utf-8"))
                    self.assertEqual(
                        payload,
                        {"name": "Mediabox One-Time Import", "permissions": ["all"]},
                    )
                    return _FakeResponse(
                        201,
                        json.dumps({"secret": "temp-upload-secret", "apiKey": {"id": "key-42"}}),
                    )
                if path == "/api/api-keys/key-42":
                    self.assertEqual(method, "DELETE")
                    self.assertEqual(headers.get("Authorization"), "Bearer tok-import-1")
                    return _FakeResponse(204, "")
                if path == "/api/auth/logout":
                    self.assertEqual(headers.get("Authorization"), "Bearer tok-import-1")
                    return _FakeResponse(200, json.dumps({"successful": True}))
                raise AssertionError(f"Unexpected request {method} {path}")

            def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                nonlocal captured_args, captured_auth_text, captured_auth_mode, captured_cfg_dir
                captured_args = list(args)
                for idx, arg in enumerate(args):
                    if (
                        arg == "-v"
                        and idx + 1 < len(args)
                        and args[idx + 1].endswith(":/tmp/immich-cfg:ro")
                    ):
                        captured_cfg_dir = Path(args[idx + 1].removesuffix(":/tmp/immich-cfg:ro"))
                assert captured_cfg_dir is not None
                auth_path = captured_cfg_dir / "auth.yml"
                captured_auth_text = auth_path.read_text(encoding="utf-8")
                captured_auth_mode = stat.S_IMODE(auth_path.stat().st_mode)
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    api_handler, host, port, timeout
                ),
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw-secret",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=fake_runner,
                )

            self.assertEqual(
                api_calls,
                [
                    ("POST", "/api/auth/login"),
                    ("POST", "/api/api-keys"),
                    ("DELETE", "/api/api-keys/key-42"),
                    ("POST", "/api/auth/logout"),
                ],
            )
            self.assertIn("--rm", captured_args)
            self.assertIn("--name", captured_args)
            self.assertIn("--user", captured_args)
            self.assertIn("1000:1000", captured_args)
            self.assertIn("no-new-privileges:true", captured_args)
            self.assertIn(f"{source.resolve()}:/import:ro", captured_args)
            self.assertIn("ghcr.io/immich-app/immich-cli:latest", captured_args)
            self.assertEqual(captured_args[-3:], ["upload", "--recursive", "/import"])
            # Credentials are passed via a chmod-600 auth.yml mount, never on argv or in Config.Env.
            self.assertNotIn("--env-file", captured_args)
            self.assertNotIn("temp-upload-secret", " ".join(captured_args))
            self.assertEqual(captured_auth_mode, 0o600)
            self.assertIn("http://192.168.1.50:2283/api", captured_auth_text)
            self.assertIn("temp-upload-secret", captured_auth_text)
            assert captured_cfg_dir is not None
            self.assertFalse(captured_cfg_dir.exists())

            # Failure in docker run still revokes the temporary API key and session.
            api_calls.clear()

            def failing_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="upload failed")

            with (
                mock.patch(
                    "lib.immich.http.client.HTTPConnection",
                    side_effect=lambda host, port, timeout: _FakeConnection(
                        api_handler, host, port, timeout
                    ),
                ),
                self.assertRaises(RuntimeError),
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw-secret",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=failing_runner,
                )

            self.assertEqual(
                api_calls,
                [
                    ("POST", "/api/auth/login"),
                    ("POST", "/api/api-keys"),
                    ("DELETE", "/api/api-keys/key-42"),
                    ("POST", "/api/auth/logout"),
                ],
            )

            # Interruption mid-upload force-removes the named container and revokes key/session.
            api_calls.clear()
            runner_calls: list[list[str]] = []

            def interrupted_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                runner_calls.append(list(args))
                if args[:2] == ["docker", "run"]:
                    raise KeyboardInterrupt
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with (
                mock.patch(
                    "lib.immich.http.client.HTTPConnection",
                    side_effect=lambda host, port, timeout: _FakeConnection(
                        api_handler, host, port, timeout
                    ),
                ),
                self.assertRaises(KeyboardInterrupt),
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw-secret",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=interrupted_runner,
                )

            name_idx = runner_calls[0].index("--name") + 1
            cname = runner_calls[0][name_idx]
            self.assertIn(["docker", "rm", "-f", cname], runner_calls)
            self.assertEqual(
                api_calls,
                [
                    ("POST", "/api/auth/login"),
                    ("POST", "/api/api-keys"),
                    ("DELETE", "/api/api-keys/key-42"),
                    ("POST", "/api/auth/logout"),
                ],
            )

            # Failed DELETE /api/api-keys/{id} emits a warning without leaking the token/secret.
            def delete_fail_handler(
                method: str, path: str, _body: bytes | None, _headers: dict[str, str]
            ) -> _FakeResponse:
                if path == "/api/auth/login":
                    return _FakeResponse(201, json.dumps({"accessToken": "tok-del-fail"}))
                if path == "/api/api-keys":
                    return _FakeResponse(
                        201,
                        json.dumps({"secret": "sec-del-fail", "apiKey": {"id": "key-99"}}),
                    )
                if path == "/api/api-keys/key-99" and method == "DELETE":
                    return _FakeResponse(500, json.dumps({"message": "db error"}))
                if path == "/api/auth/logout":
                    return _FakeResponse(200, json.dumps({"successful": True}))
                raise AssertionError(f"Unexpected request {method} {path}")

            warn = io.StringIO()
            with mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    delete_fail_handler, host, port, timeout
                ),
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw-secret",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=fake_runner,
                    warning_stream=warn,
                )
            self.assertIn("500", warn.getvalue())
            self.assertNotIn("tok-del-fail", warn.getvalue())
            self.assertNotIn("sec-del-fail", warn.getvalue())

    def test_import_directory_via_cli_rejects_missing_dir_and_photodir_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo_dir = root / "immich-data"
            nested = photo_dir / "library"
            nested.mkdir(parents=True)
            repo_dir = root / "mediabox-repo"
            repo_dir.mkdir()
            missing = root / "does-not-exist"
            plain_file = root / "file.jpg"
            plain_file.write_text("x", encoding="utf-8")
            link_to_photo = root / "link-to-photo"
            link_to_photo.symlink_to(photo_dir)
            colon_dir = root / "bad:colon"
            colon_dir.mkdir()

            # Rejects missing, file, photo_dir, nested, parent-of-photo_dir (root),
            # symlink to photo_dir, colon path, and repo_root itself.
            for bad_src in (
                missing,
                plain_file,
                photo_dir,
                nested,
                root,
                link_to_photo,
                colon_dir,
                repo_dir,
            ):
                with self.assertRaises(ValueError):
                    immich_lib.import_directory_via_cli(
                        "http://192.168.1.50:2283",
                        "admin@example.com",
                        "pw",
                        bad_src,
                        uid=os.getuid(),
                        gid=os.getgid(),
                        photo_dir=photo_dir,
                        repo_root=repo_dir,
                    )

    def test_validate_storage_label_accepts_safe_names_and_rejects_traversal(self) -> None:
        self.assertEqual(immich_lib.validate_storage_label("  kyran  "), "kyran")
        self.assertEqual(
            immich_lib.validate_storage_label("family_photos-2026"), "family_photos-2026"
        )
        for bad in (
            "",
            "   ",
            ".",
            "..",
            "-leading",
            "_leading",
            "a/b",
            "a\\b",
            "a.b",
            "has space",
            "a\nb",
        ):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                immich_lib.validate_storage_label(bad)

    def test_login_and_create_homepage_api_key_sets_storage_label_with_put_fallback(self) -> None:
        calls: list[tuple[str, str, dict[str, Any] | None]] = []

        def fallback_handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-lbl-1", "userId": "u-1"}))
            if path == "/api/users/me":
                return _FakeResponse(
                    200,
                    json.dumps({"id": "u-1", "isAdmin": True, "storageLabel": None}),
                )
            if path == "/api/admin/users/u-1" and method == "PATCH":
                return _FakeResponse(404, json.dumps({"message": "Cannot PATCH"}))
            if path == "/api/admin/users/u-1" and method == "PUT":
                return _FakeResponse(200, json.dumps({"id": "u-1", "storageLabel": "kyran"}))
            if path == "/api/api-keys":
                return _FakeResponse(
                    201,
                    json.dumps({"secret": "hp-secret-1", "apiKey": {"id": "k1"}}),
                )
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                fallback_handler, host, port, timeout
            ),
        ):
            secret = immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                storage_label="kyran",
            )

        self.assertEqual(secret, "hp-secret-1")
        self.assertEqual(
            calls,
            [
                ("POST", "/api/auth/login", {"email": "admin@example.com", "password": "pw"}),
                ("GET", "/api/users/me", None),
                ("PATCH", "/api/admin/users/u-1", {"storageLabel": "kyran"}),
                ("PUT", "/api/admin/users/u-1", {"storageLabel": "kyran"}),
                (
                    "POST",
                    "/api/api-keys",
                    {"name": "Mediabox Homepage", "permissions": ["server.statistics"]},
                ),
                ("POST", "/api/auth/logout", None),
            ],
        )

    def test_import_directory_via_cli_sets_storage_label_before_upload_and_preserves_existing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "old-photos"
            source.mkdir()
            photo_dir = root / "immich-data"
            photo_dir.mkdir()

            events: list[str] = []

            def set_label_handler(
                method: str, path: str, body: bytes | None, _headers: dict[str, str]
            ) -> _FakeResponse:
                events.append(f"{method} {path}")
                if path == "/api/auth/login":
                    return _FakeResponse(
                        201, json.dumps({"accessToken": "tok-imp-lbl", "userId": "u-9"})
                    )
                if path == "/api/users/me":
                    return _FakeResponse(
                        200,
                        json.dumps({"id": "u-9", "isAdmin": True, "storageLabel": ""}),
                    )
                if path == "/api/admin/users/u-9" and method == "PATCH":
                    payload = json.loads((body or b"{}").decode("utf-8"))
                    self.assertEqual(payload, {"storageLabel": "kyran"})
                    return _FakeResponse(200, json.dumps({"id": "u-9", "storageLabel": "kyran"}))
                if path == "/api/api-keys":
                    return _FakeResponse(
                        201,
                        json.dumps({"secret": "sec-imp", "apiKey": {"id": "k-9"}}),
                    )
                if path == "/api/api-keys/k-9" and method == "DELETE":
                    return _FakeResponse(204, "")
                if path == "/api/auth/logout":
                    return _FakeResponse(200, json.dumps({"successful": True}))
                raise AssertionError(f"Unexpected {method} {path}")

            def fake_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                events.append("docker run")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    set_label_handler, host, port, timeout
                ),
            ):
                active_label = immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    resolve_storage_label=lambda cur, is_admin: (
                        "kyran" if not cur and is_admin else None
                    ),
                    runner=fake_runner,
                )

            self.assertEqual(active_label, "kyran")
            self.assertEqual(
                events,
                [
                    "POST /api/auth/login",
                    "GET /api/users/me",
                    "PATCH /api/admin/users/u-9",
                    "POST /api/api-keys",
                    "docker run",
                    "DELETE /api/api-keys/k-9",
                    "POST /api/auth/logout",
                ],
            )

            # Existing storageLabel is preserved without calling PATCH/PUT.
            events.clear()

            def existing_label_handler(
                method: str, path: str, _body: bytes | None, _headers: dict[str, str]
            ) -> _FakeResponse:
                events.append(f"{method} {path}")
                if path == "/api/auth/login":
                    return _FakeResponse(
                        201, json.dumps({"accessToken": "tok-keep", "userId": "u-9"})
                    )
                if path == "/api/users/me":
                    return _FakeResponse(
                        200,
                        json.dumps({"id": "u-9", "isAdmin": True, "storageLabel": "existing_lbl"}),
                    )
                if path == "/api/api-keys":
                    return _FakeResponse(
                        201,
                        json.dumps({"secret": "sec-keep", "apiKey": {"id": "k-10"}}),
                    )
                if path == "/api/api-keys/k-10" and method == "DELETE":
                    return _FakeResponse(204, "")
                if path == "/api/auth/logout":
                    return _FakeResponse(200, json.dumps({"successful": True}))
                raise AssertionError(f"Unexpected {method} {path}")

            with mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    existing_label_handler, host, port, timeout
                ),
            ):
                kept_label = immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    resolve_storage_label=lambda _cur, _adm: self.fail("should not prompt"),
                    runner=fake_runner,
                )

            self.assertEqual(kept_label, "existing_lbl")
            self.assertNotIn("PATCH /api/admin/users/u-9", events)
            self.assertNotIn("PUT /api/admin/users/u-9", events)

    def test_validate_import_source_rejects_repo_subdirectories_and_repo_only_ancestors(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo_dir = root / "photos-root" / "immich"
            photo_dir.mkdir(parents=True)
            repo_parent = root / "opt"
            repo_dir = repo_parent / "mediabox"
            repo_secret_subdir = repo_dir / "gluetun"
            repo_secret_subdir.mkdir(parents=True)
            link_to_secret = root / "link-gluetun"
            link_to_secret.symlink_to(repo_secret_subdir)

            for bad_src in (repo_dir, repo_secret_subdir, link_to_secret, repo_parent):
                with self.assertRaises(ValueError) as ctx:
                    immich_lib.validate_import_source(bad_src, photo_dir, repo_root=repo_dir)
                self.assertIn("Mediabox repository", str(ctx.exception))

    def test_import_cli_uses_mounted_auth_yml_shields_signals_and_propagates_sigterm(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "old-photos"
            source.mkdir()
            photo_dir = root / "immich-data"
            photo_dir.mkdir()

            api_calls: list[tuple[str, str]] = []
            captured_args: list[str] = []
            captured_cfg_dir: Path | None = None
            captured_cfg_dir_mode = 0
            captured_auth_mode = 0
            captured_auth_text = ""

            def api_handler(
                method: str, path: str, _body: bytes | None, _headers: dict[str, str]
            ) -> _FakeResponse:
                api_calls.append((method, path))
                if path == "/api/auth/login":
                    return _FakeResponse(201, json.dumps({"accessToken": "tok-c1"}))
                if path == "/api/api-keys":
                    return _FakeResponse(
                        201,
                        json.dumps({"secret": "secret-not-in-env", "apiKey": {"id": "k-c1"}}),
                    )
                if path == "/api/api-keys/k-c1" and method == "DELETE":
                    return _FakeResponse(204, "")
                if path == "/api/auth/logout":
                    return _FakeResponse(200, json.dumps({"successful": True}))
                raise AssertionError(f"Unexpected {method} {path}")

            def inspect_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                nonlocal captured_args, captured_cfg_dir, captured_cfg_dir_mode
                nonlocal captured_auth_mode, captured_auth_text
                captured_args = list(args)
                for idx, arg in enumerate(args):
                    if (
                        arg == "-v"
                        and idx + 1 < len(args)
                        and args[idx + 1].endswith(":/tmp/immich-cfg:ro")
                    ):
                        captured_cfg_dir = Path(args[idx + 1].removesuffix(":/tmp/immich-cfg:ro"))
                if captured_cfg_dir is not None:
                    captured_cfg_dir_mode = stat.S_IMODE(captured_cfg_dir.stat().st_mode)
                    auth_file = captured_cfg_dir / "auth.yml"
                    captured_auth_mode = stat.S_IMODE(auth_file.stat().st_mode)
                    captured_auth_text = auth_file.read_text(encoding="utf-8")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            # Credentials are passed via a chmod-600 auth.yml mount (IMMICH_CONFIG_DIR), never
            # via --env-file, so IMMICH_API_KEY stays out of Docker Config.Env.
            with mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    api_handler, host, port, timeout
                ),
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=inspect_runner,
                )

            self.assertNotIn("--env-file", captured_args)
            self.assertIn("IMMICH_CONFIG_DIR=/tmp/immich-cfg", captured_args)
            self.assertIsNotNone(captured_cfg_dir)
            assert captured_cfg_dir is not None
            self.assertEqual(captured_cfg_dir_mode, 0o700)
            self.assertEqual(captured_auth_mode, 0o600)
            self.assertIn("instanceUrl:", captured_auth_text)
            self.assertIn("http://192.168.1.50:2283/api", captured_auth_text)
            self.assertIn("apiKey:", captured_auth_text)
            self.assertIn("secret-not-in-env", captured_auth_text)
            self.assertFalse(captured_cfg_dir.exists())

            # SIGTERM raises SystemExit(128 + SIGTERM) so callers cannot swallow it as OSError;
            # cleanup shields signals, removes temp auth.yml before docker rm -f, and still
            # revokes the temporary key and session if docker rm -f is interrupted.
            api_calls.clear()
            cfg_removed_before_rm = False
            sigterm_ignored_during_rm = False
            rm_cfg_dir: Path | None = None

            def sigterm_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
                nonlocal cfg_removed_before_rm, sigterm_ignored_during_rm, rm_cfg_dir
                if args[:2] == ["docker", "run"]:
                    for idx, arg in enumerate(args):
                        if (
                            arg == "-v"
                            and idx + 1 < len(args)
                            and args[idx + 1].endswith(":/tmp/immich-cfg:ro")
                        ):
                            rm_cfg_dir = Path(args[idx + 1].removesuffix(":/tmp/immich-cfg:ro"))
                    os.kill(os.getpid(), signal.SIGTERM)
                if args[:3] == ["docker", "rm", "-f"]:
                    sigterm_ignored_during_rm = signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
                    cfg_removed_before_rm = rm_cfg_dir is not None and not rm_cfg_dir.exists()
                    raise KeyboardInterrupt("second Ctrl-C during docker rm -f")
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            prev_sigterm = signal.getsignal(signal.SIGTERM)
            with (
                mock.patch(
                    "lib.immich.http.client.HTTPConnection",
                    side_effect=lambda host, port, timeout: _FakeConnection(
                        api_handler, host, port, timeout
                    ),
                ),
                self.assertRaises(SystemExit) as exit_ctx,
            ):
                immich_lib.import_directory_via_cli(
                    "http://192.168.1.50:2283",
                    "admin@example.com",
                    "pw",
                    source,
                    uid=1000,
                    gid=1000,
                    photo_dir=photo_dir,
                    runner=sigterm_runner,
                )

            self.assertEqual(exit_ctx.exception.code, 128 + signal.SIGTERM)
            self.assertTrue(sigterm_ignored_during_rm)
            self.assertTrue(cfg_removed_before_rm)
            self.assertEqual(signal.getsignal(signal.SIGTERM), prev_sigterm)
            self.assertEqual(
                api_calls,
                [
                    ("POST", "/api/auth/login"),
                    ("POST", "/api/api-keys"),
                    ("DELETE", "/api/api-keys/k-c1"),
                    ("POST", "/api/auth/logout"),
                ],
            )

    def test_login_and_create_homepage_api_key_replaces_default_admin_label_when_enabled(
        self,
    ) -> None:
        calls: list[tuple[str, str, dict[str, Any] | None]] = []

        def admin_label_handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-adm-1", "userId": "u-1"}))
            if path == "/api/users/me":
                return _FakeResponse(
                    200,
                    json.dumps({"id": "u-1", "isAdmin": True, "storageLabel": "admin"}),
                )
            if path == "/api/admin/users/u-1" and method == "PATCH":
                return _FakeResponse(200, json.dumps({"id": "u-1", "storageLabel": "kyran"}))
            if path == "/api/api-keys":
                return _FakeResponse(
                    201,
                    json.dumps({"secret": "hp-secret-adm", "apiKey": {"id": "k1"}}),
                )
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        warn = io.StringIO()
        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                admin_label_handler, host, port, timeout
            ),
        ):
            secret = immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                storage_label="kyran",
                replace_storage_label=True,
                warning_stream=warn,
            )

        self.assertEqual(secret, "hp-secret-adm")
        self.assertEqual(warn.getvalue(), "")
        self.assertIn(("PATCH", "/api/admin/users/u-1", {"storageLabel": "kyran"}), calls)

        # When replace_storage_label is False (default), existing "admin" is preserved with notice.
        calls.clear()
        warn2 = io.StringIO()
        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                admin_label_handler, host, port, timeout
            ),
        ):
            immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                storage_label="kyran",
                warning_stream=warn2,
            )
        self.assertFalse(any(method in ("PATCH", "PUT") for method, _, _ in calls))
        self.assertIn("admin", warn2.getvalue())

        # When replace_storage_label is True and label already matches, skip redundant PATCH.
        calls.clear()
        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                admin_label_handler, host, port, timeout
            ),
        ):
            immich_lib.login_and_create_homepage_api_key(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                storage_label="admin",
                replace_storage_label=True,
            )
        self.assertFalse(any(method in ("PATCH", "PUT") for method, _, _ in calls))

    def test_validate_external_photo_dir_checks_exists_symlinks_colons_and_overlaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo_dir = root / "immich-data"
            photo_dir.mkdir()
            repo_dir = root / "opt" / "mediabox"
            repo_dir.mkdir(parents=True)
            ext_dir = root / "external-photos"
            ext_dir.mkdir()
            ext_child = ext_dir / "2025"
            ext_child.mkdir()
            plain_file = root / "not-a-dir"
            plain_file.write_text("hi", encoding="utf-8")
            link_ext = root / "link-ext"
            link_ext.symlink_to(ext_dir)
            colon_dir = root / "bad:colon"
            colon_dir.mkdir()

            self.assertEqual(
                immich_lib.validate_external_photo_dir(ext_dir, photo_dir, repo_root=repo_dir),
                ext_dir.resolve(),
            )

            for bad in (
                root / "missing-dir",
                plain_file,
                link_ext,
                colon_dir,
                photo_dir,
                root,
                repo_dir,
                repo_dir.parent,
            ):
                with self.assertRaises(ValueError, msg=f"expected rejection for {bad}"):
                    immich_lib.validate_external_photo_dir(bad, photo_dir, repo_root=repo_dir)

            photo_child = photo_dir / "library"
            photo_child.mkdir()
            with self.assertRaises(ValueError):
                immich_lib.validate_external_photo_dir(photo_child, photo_dir, repo_root=repo_dir)

            # validate_import_source also rejects paths overlapping external_photo_dir.
            with self.assertRaises(ValueError):
                immich_lib.validate_import_source(
                    ext_child, photo_dir, repo_root=repo_dir, external_photo_dir=ext_dir
                )

    def test_ensure_external_library_creates_scans_is_idempotent_and_logs_out(self) -> None:
        calls: list[tuple[str, str, dict[str, Any] | None]] = []

        def create_handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-ext-1", "userId": "u-7"}))
            if path == "/api/libraries" and method == "GET":
                return _FakeResponse(200, json.dumps([]))
            if path == "/api/users/me":
                return _FakeResponse(200, json.dumps({"id": "u-7", "isAdmin": True}))
            if path == "/api/libraries" and method == "POST":
                return _FakeResponse(
                    201, json.dumps({"id": "lib-1", "importPaths": ["/external-photos"]})
                )
            if path == "/api/libraries/lib-1/scan" and method == "POST":
                return _FakeResponse(204, "")
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                create_handler, host, port, timeout
            ),
        ):
            lib_id, created = immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
            )

        self.assertEqual((lib_id, created), ("lib-1", True))
        self.assertEqual(
            calls,
            [
                ("POST", "/api/auth/login", {"email": "admin@example.com", "password": "pw"}),
                ("GET", "/api/libraries", None),
                ("GET", "/api/users/me", None),
                (
                    "POST",
                    "/api/libraries",
                    {
                        "ownerId": "u-7",
                        "name": immich_lib.EXTERNAL_LIBRARY_DEFAULT_NAME,
                        "importPaths": [immich_lib.EXTERNAL_LIBRARY_CONTAINER_PATH],
                        "exclusionPatterns": list(immich_lib.DEFAULT_EXTERNAL_EXCLUSION_PATTERNS),
                    },
                ),
                ("POST", "/api/libraries/lib-1/scan", None),
                ("POST", "/api/auth/logout", None),
            ],
        )

        # Idempotent: existing library containing the same import path is not duplicated or rescanned.
        calls.clear()

        def existing_handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            payload = json.loads(body.decode("utf-8")) if body else None
            calls.append((method, path, payload))
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-ext-2", "userId": "u-7"}))
            if path == "/api/libraries" and method == "GET":
                return _FakeResponse(
                    200,
                    json.dumps(
                        [
                            {
                                "id": "lib-existing",
                                "name": "My Archive",
                                "importPaths": ["/external-photos/"],
                            }
                        ]
                    ),
                )
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                existing_handler, host, port, timeout
            ),
        ):
            lib_id2, created2 = immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
            )
        self.assertEqual((lib_id2, created2), ("lib-existing", False))
        self.assertEqual(
            [c[1] for c in calls],
            ["/api/auth/login", "/api/libraries", "/api/auth/logout"],
        )

        # Scan failure warns without leaking token and still returns created=True.
        warn = io.StringIO()

        def scan_fail_handler(
            method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if path == "/api/auth/login":
                return _FakeResponse(
                    201, json.dumps({"accessToken": "tok-secret-scan", "userId": "u-7"})
                )
            if path == "/api/libraries" and method == "GET":
                return _FakeResponse(200, json.dumps([]))
            if path == "/api/users/me":
                return _FakeResponse(200, json.dumps({"id": "u-7", "isAdmin": True}))
            if path == "/api/libraries" and method == "POST":
                return _FakeResponse(201, json.dumps({"id": "lib-2"}))
            if path == "/api/libraries/lib-2/scan" and method == "POST":
                return _FakeResponse(500, json.dumps({"message": "busy"}))
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(
                scan_fail_handler, host, port, timeout
            ),
        ):
            lib_id3, created3 = immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                warning_stream=warn,
            )
        self.assertEqual((lib_id3, created3), ("lib-2", True))
        self.assertIn("500", warn.getvalue())
        self.assertNotIn("tok-secret-scan", warn.getvalue())

        # Non-admin raises RuntimeError and still logs out.
        logged_out = False

        def non_admin_handler(
            method: str, path: str, _body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            nonlocal logged_out
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-non-admin"}))
            if path == "/api/libraries" and method == "GET":
                return _FakeResponse(200, json.dumps([]))
            if path == "/api/users/me":
                return _FakeResponse(200, json.dumps({"id": "u-8", "isAdmin": False}))
            if path == "/api/auth/logout":
                logged_out = True
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with (
            mock.patch(
                "lib.immich.http.client.HTTPConnection",
                side_effect=lambda host, port, timeout: _FakeConnection(
                    non_admin_handler, host, port, timeout
                ),
            ),
            self.assertRaises(RuntimeError),
        ):
            immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "user@example.com",
                "pw",
            )
        self.assertTrue(logged_out)

    def test_parse_external_exclusion_patterns_and_custom_override(self) -> None:
        defaults = immich_lib.parse_external_exclusion_patterns(None)
        self.assertEqual(defaults, immich_lib.DEFAULT_EXTERNAL_EXCLUSION_PATTERNS)
        for required in (
            "**/.private/**",
            "**/.*/**",
            "**/.stfolder/**",
            "**/.stversions/**",
            "**/.dtrash/**",
            "**/@eaDir/**",
            "**/._*",
        ):
            self.assertIn(required, defaults)

        # Explicit empty string disables default exclusions.
        self.assertEqual(immich_lib.parse_external_exclusion_patterns(""), ())
        self.assertEqual(immich_lib.parse_external_exclusion_patterns("   "), ())

        # Comma-separated list trims whitespace, preserves brace-expansion globs, and deduplicates.
        self.assertEqual(
            immich_lib.parse_external_exclusion_patterns(
                " **/.private/** , **/tmp/** , , **/.private/** "
            ),
            ("**/.private/**", "**/tmp/**"),
        )
        self.assertEqual(
            immich_lib.parse_external_exclusion_patterns(
                "**/{.private,.secret}/**, **/*.{arw,dng}"
            ),
            ("**/{.private,.secret}/**", "**/*.{arw,dng}"),
        )
        for unbalanced in ("**/{.private/**", "**/.private}/**"):
            with self.assertRaises(ValueError):
                immich_lib.parse_external_exclusion_patterns(unbalanced)
        with self.assertRaises(ValueError):
            immich_lib.parse_external_exclusion_patterns("**/.private/**\nbad")

        captured_payloads: list[dict[str, Any]] = []

        def handler(
            method: str, path: str, body: bytes | None, _headers: dict[str, str]
        ) -> _FakeResponse:
            if path == "/api/auth/login":
                return _FakeResponse(201, json.dumps({"accessToken": "tok-excl", "userId": "u-1"}))
            if path == "/api/libraries" and method == "GET":
                return _FakeResponse(200, json.dumps([]))
            if path == "/api/users/me":
                return _FakeResponse(200, json.dumps({"id": "u-1", "isAdmin": True}))
            if path == "/api/libraries" and method == "POST":
                assert body is not None
                captured_payloads.append(json.loads(body.decode("utf-8")))
                return _FakeResponse(201, json.dumps({"id": "lib-excl"}))
            if path == "/api/libraries/lib-excl/scan" and method == "POST":
                return _FakeResponse(204, "")
            if path == "/api/auth/logout":
                return _FakeResponse(200, json.dumps({"successful": True}))
            raise AssertionError(f"Unexpected {method} {path}")

        with mock.patch(
            "lib.immich.http.client.HTTPConnection",
            side_effect=lambda host, port, timeout: _FakeConnection(handler, host, port, timeout),
        ):
            immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                exclusion_patterns=("**/.private/**", "**/secret/**"),
            )
            immich_lib.ensure_external_library(
                "http://192.168.1.50:2283",
                "admin@example.com",
                "pw",
                exclusion_patterns=(),
            )

        self.assertEqual(
            captured_payloads[0]["exclusionPatterns"], ["**/.private/**", "**/secret/**"]
        )
        self.assertEqual(captured_payloads[1]["exclusionPatterns"], [])


if __name__ == "__main__":
    unittest.main()
