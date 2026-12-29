"""Unit tests for stdlib-only Syncthing REST API GUI credential provisioning."""

from __future__ import annotations

import http.client
import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
