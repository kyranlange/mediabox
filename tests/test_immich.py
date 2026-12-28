"""Unit tests for Immich post-launch readiness, admin sign-up, and API key provisioning."""

from __future__ import annotations

import http.client
import io
import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
