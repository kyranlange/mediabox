"""Unit tests for lib.prowlarr proxies, apps, Gluetun credentials, and opt-in indexers."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from lib import prowlarr as prowlarr_lib


class _FakeResponse:
    """Minimal HTTP response context manager for mocked Prowlarr API calls."""

    def __init__(self, payload: Any = None, status: int = 200) -> None:
        self.status = status
        self._raw = b"" if payload is None else json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestProwlarrIntegrations(unittest.TestCase):
    """Tests for Prowlarr tags, FlareSolverr/VPN proxies, *arr apps, and opt-in indexers."""

    def test_ensure_prowlarr_tag_reuses_existing_and_creates_when_missing(self) -> None:
        posted: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/tag":
                return _FakeResponse([{"id": 3, "label": "flaresolverr"}])
            if method == "POST" and path == "/api/v1/tag":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append(body)
                return _FakeResponse({"id": 7, "label": body["label"]}, status=201)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            self.assertEqual(
                prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", "FlareSolverr"),
                3,
            )
            self.assertEqual(posted, [])
            self.assertEqual(
                prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", "VPN"),
                7,
            )
            self.assertEqual(posted, [{"label": "vpn"}])

        for bad in ("", "bad tag", "bad\n", "-flag"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", bad)

    def test_ensure_prowlarr_flaresolverr_proxy_registers_and_is_idempotent(self) -> None:
        posted: list[dict[str, Any]] = []
        existing: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/indexerproxy":
                return _FakeResponse(existing)
            if method == "GET" and path == "/api/v1/tag":
                return _FakeResponse([{"id": 3, "label": "flaresolverr"}])
            if method == "GET" and path == "/api/v1/indexerproxy/schema":
                return _FakeResponse(
                    [
                        {
                            "name": "FlareSolverr",
                            "implementation": "FlareSolverr",
                            "configContract": "FlareSolverrSettings",
                            "tags": [],
                            "fields": [
                                {"name": "host", "value": "http://localhost:8191/"},
                                {"name": "requestTimeout", "value": 60},
                            ],
                        }
                    ]
                )
            if method == "POST" and path == "/api/v1/indexerproxy":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append(body)
                return _FakeResponse(body, status=201)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            self.assertTrue(
                prowlarr_lib.ensure_prowlarr_flaresolverr_proxy("http://prowlarr:9696", "pr-key")
            )
            self.assertEqual(len(posted), 1)
            payload = posted[0]
            self.assertEqual(payload["name"], "FlareSolverr")
            self.assertEqual(payload["tags"], [3])
            fields = {f["name"]: f["value"] for f in payload["fields"]}
            self.assertEqual(fields["host"], "http://flaresolverr:8191/")
            self.assertEqual(fields["requestTimeout"], 60)

            existing.append(payload)
            self.assertFalse(
                prowlarr_lib.ensure_prowlarr_flaresolverr_proxy("http://prowlarr:9696", "pr-key")
            )
            self.assertEqual(len(posted), 1)

    def test_ensure_prowlarr_vpn_http_proxy_registers_gluetun_and_redacts_secrets(self) -> None:
        posted: list[dict[str, Any]] = []
        existing: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/indexerproxy":
                return _FakeResponse(existing)
            if method == "GET" and path == "/api/v1/tag":
                return _FakeResponse([{"id": 5, "label": "vpn"}])
            if method == "GET" and path == "/api/v1/indexerproxy/schema":
                return _FakeResponse(
                    [
                        {
                            "name": "Http",
                            "implementation": "Http",
                            "configContract": "HttpProxySettings",
                            "tags": [],
                            "fields": [
                                {"name": "host", "value": ""},
                                {"name": "port", "value": 8080},
                                {"name": "username", "value": ""},
                                {"name": "password", "value": ""},
                            ],
                        }
                    ]
                )
            if method == "POST" and path == "/api/v1/indexerproxy":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append(body)
                return _FakeResponse(body, status=201)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            self.assertTrue(
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696",
                    "prowlarr-secret-key",
                    username="mediabox",
                    password="proxy-secret-pw",  # gitleaks:allow
                )
            )
            self.assertEqual(len(posted), 1)
            payload = posted[0]
            self.assertEqual(payload["name"], "Mediabox VPN (Gluetun)")
            self.assertEqual(payload["tags"], [5])
            fields = {f["name"]: f["value"] for f in payload["fields"]}
            self.assertEqual(fields["host"], "gluetun")
            self.assertEqual(fields["port"], 8118)
            self.assertEqual(fields["username"], "mediabox")
            self.assertEqual(fields["password"], "proxy-secret-pw")

            existing.append(payload)
            self.assertFalse(
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696",
                    "prowlarr-secret-key",
                    username="mediabox",
                    password="proxy-secret-pw",  # gitleaks:allow
                )
            )
            self.assertEqual(len(posted), 1)

        with mock.patch(
            "lib.prowlarr._open_prowlarr_request",
            side_effect=OSError("fail proxy-secret-pw prowlarr-secret-key"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696",
                    "prowlarr-secret-key",
                    username="mediabox",
                    password="proxy-secret-pw",  # gitleaks:allow
                )
        self.assertNotIn("proxy-secret-pw", str(ctx.exception))
        self.assertNotIn("prowlarr-secret-key", str(ctx.exception))

        for bad_port in (0, 70000):
            with self.subTest(bad_port=bad_port), self.assertRaises(ValueError):
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696",
                    "pr-key",
                    username="mediabox",
                    password="pw",
                    proxy_port=bad_port,
                )
        for bad_host in ("", "bad host"):
            with self.subTest(bad_host=bad_host), self.assertRaises(ValueError):
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696",
                    "pr-key",
                    username="mediabox",
                    password="pw",
                    proxy_host=bad_host,
                )

    def test_read_gluetun_http_proxy_credentials_reads_regular_env_and_refuses_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            gluetun_dir = base / "gluetun"
            self.assertIsNone(prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir))

            gluetun_dir.mkdir()
            env_file = gluetun_dir / ".env"
            env_file.write_text("HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=\n", encoding="utf-8")
            self.assertIsNone(prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir))

            env_file.write_text(
                "HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=proxy-pw\n", encoding="utf-8"
            )
            os.chmod(env_file, 0o600)
            self.assertEqual(
                prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir),
                ("mediabox", "proxy-pw"),
            )

            env_file.unlink()
            outside = base / "outside.env"
            outside.write_text("HTTPPROXY_USER=a\nHTTPPROXY_PASSWORD=b\n", encoding="utf-8")
            env_file.symlink_to(outside)
            with self.assertRaises(RuntimeError):
                prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir)
            env_file.unlink()

            sym_dir = base / "gluetun-link"
            sym_dir.symlink_to(gluetun_dir, target_is_directory=True)
            with self.assertRaises(RuntimeError):
                prowlarr_lib.read_gluetun_http_proxy_credentials(sym_dir)

    def test_ensure_prowlarr_application_wires_sonarr_radarr_lidarr_idempotently(self) -> None:
        posted: list[dict[str, Any]] = []
        existing: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/applications":
                return _FakeResponse(existing)
            if method == "GET" and path == "/api/v1/applications/schema":
                return _FakeResponse(
                    [
                        {
                            "name": "Sonarr",
                            "implementation": "Sonarr",
                            "configContract": "SonarrSettings",
                            "syncLevel": "addOnly",
                            "fields": [
                                {"name": "prowlarrUrl", "value": "http://localhost:9696"},
                                {"name": "baseUrl", "value": "http://localhost:8989"},
                                {"name": "apiKey", "value": ""},
                                {"name": "syncCategories", "value": [5000, 5030]},
                            ],
                        }
                    ]
                )
            if method == "POST" and path == "/api/v1/applications":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append(body)
                return _FakeResponse(body, status=201)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            self.assertTrue(
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "Sonarr",
                    app_url="http://sonarr:8989",
                    app_api_key="sonarr-secret",
                )
            )
            self.assertEqual(len(posted), 1)
            payload = posted[0]
            self.assertEqual(payload["syncLevel"], "fullSync")
            fields = {f["name"]: f["value"] for f in payload["fields"]}
            self.assertEqual(fields["prowlarrUrl"], "http://prowlarr:9696")
            self.assertEqual(fields["baseUrl"], "http://sonarr:8989")
            self.assertEqual(fields["apiKey"], "sonarr-secret")
            self.assertEqual(fields["syncCategories"], [5000, 5030])

            existing.append(payload)
            self.assertFalse(
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "Sonarr",
                    app_url="http://sonarr:8989",
                    app_api_key="sonarr-secret",
                )
            )
            self.assertEqual(len(posted), 1)

        with self.assertRaises(ValueError):
            prowlarr_lib.ensure_prowlarr_application(
                "http://prowlarr:9696",
                "prowlarr-secret",
                "UnknownApp",
                app_url="http://unknown:1234",
                app_api_key="app-secret",
            )

        with mock.patch(
            "lib.prowlarr._open_prowlarr_request",
            side_effect=OSError("bad prowlarr-secret sonarr-secret"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "Sonarr",
                    app_url="http://sonarr:8989",
                    app_api_key="sonarr-secret",
                )
        self.assertNotIn("prowlarr-secret", str(ctx.exception))
        self.assertNotIn("sonarr-secret", str(ctx.exception))

    def test_parse_prowlarr_indexers_env_and_ensure_prowlarr_indexers_generic(self) -> None:
        self.assertEqual(prowlarr_lib.parse_prowlarr_indexers_env(None), ())
        self.assertEqual(prowlarr_lib.parse_prowlarr_indexers_env("   "), ())
        self.assertEqual(
            prowlarr_lib.parse_prowlarr_indexers_env(" Alpha, beta , alpha "),
            ("alpha", "beta"),
        )
        for bad in ("bad/name", "foo;bar"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prowlarr_lib.parse_prowlarr_indexers_env(bad)

        posted: list[tuple[str, dict[str, Any]]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            split = urllib.parse.urlsplit(req.full_url)
            path_with_query = f"{split.path}?{split.query}" if split.query else split.path
            if method == "GET" and split.path == "/api/v1/indexer":
                return _FakeResponse([{"definitionName": "alpha", "name": "Alpha"}])
            if method == "GET" and split.path == "/api/v1/indexer/schema":
                return _FakeResponse(
                    [
                        {
                            "definitionName": "beta",
                            "name": "Beta",
                            "enable": False,
                            "appProfileId": 0,
                            "tags": [],
                            "fields": [],
                        }
                    ]
                )
            if method == "POST" and split.path == "/api/v1/indexer":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append((path_with_query, body))
                return _FakeResponse(body, status=201)
            raise AssertionError(f"Unexpected request: {method} {path_with_query}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            added, warnings = prowlarr_lib.ensure_prowlarr_indexers(
                "http://prowlarr:9696",
                "pr-key",
                ("alpha", "beta", "missing_def"),
                tag_ids=(5,),
            )

        self.assertEqual(added, ["beta"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("missing_def", warnings[0])
        self.assertEqual(len(posted), 1)
        post_path, payload = posted[0]
        self.assertEqual(post_path, "/api/v1/indexer?forceSave=true")
        self.assertTrue(payload["enable"])
        self.assertEqual(payload["appProfileId"], 1)
        self.assertEqual(payload["tags"], [5])

    def test_non_list_get_responses_and_bool_tag_ids_raise_errors(self) -> None:
        # Non-list responses on list endpoints must raise RuntimeError rather than POSTing.
        def fake_non_list(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            if req.get_method() == "POST":
                raise AssertionError(f"Unexpected POST to {req.full_url}")
            path = urllib.parse.urlsplit(req.full_url).path
            if path == "/api/v1/indexer":
                return _FakeResponse({"error": "unexpected"})
            return _FakeResponse({"error": "unexpected"})

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_non_list):
            with self.assertRaises(RuntimeError):
                prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", "vpn")
            with self.assertRaises(RuntimeError):
                prowlarr_lib.ensure_prowlarr_flaresolverr_proxy("http://prowlarr:9696", "pr-key")
            with self.assertRaises(RuntimeError):
                prowlarr_lib.ensure_prowlarr_vpn_http_proxy(
                    "http://prowlarr:9696", "pr-key", username="u", password="p"
                )
            with self.assertRaises(RuntimeError):
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "pr-key",
                    "Sonarr",
                    app_url="http://sonarr:8989",
                    app_api_key="sn",
                )
            with self.assertRaises(RuntimeError):
                prowlarr_lib.ensure_prowlarr_indexers("http://prowlarr:9696", "pr-key", ("alpha",))

        # Non-list /api/v1/indexer/schema must raise RuntimeError instead of per-item warnings.
        def fake_non_list_schema(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            path = urllib.parse.urlsplit(req.full_url).path
            if path == "/api/v1/indexer":
                return _FakeResponse([])
            return _FakeResponse({"error": "bad schema"})

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_non_list_schema),
            self.assertRaises(RuntimeError),
        ):
            prowlarr_lib.ensure_prowlarr_indexers("http://prowlarr:9696", "pr-key", ("alpha",))

        # bool tag IDs must be rejected (isinstance(True, int) is True in Python).
        def fake_bool_tag(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = (req, timeout)
            return _FakeResponse([{"id": True, "label": "vpn"}])

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_bool_tag),
            self.assertRaises(RuntimeError),
        ):
            prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", "vpn")

        with self.assertRaises(ValueError):
            prowlarr_lib.ensure_prowlarr_indexers(
                "http://prowlarr:9696", "pr-key", ("alpha",), tag_ids=(True,)
            )

    def test_has_prowlarr_proxy_for_tag_checks_backing_proxy_tags(self) -> None:
        with mock.patch(
            "lib.prowlarr._open_prowlarr_request",
            return_value=_FakeResponse([{"implementation": "Http", "tags": [True, 9]}]),
        ):
            self.assertFalse(
                prowlarr_lib.has_prowlarr_proxy_for_tag("http://prowlarr:9696", "pr-key", 1)
            )
            self.assertTrue(
                prowlarr_lib.has_prowlarr_proxy_for_tag("http://prowlarr:9696", "pr-key", 9)
            )

        with (
            mock.patch(
                "lib.prowlarr._open_prowlarr_request",
                return_value=_FakeResponse({"error": "bad"}),
            ),
            self.assertRaises(RuntimeError),
        ):
            prowlarr_lib.has_prowlarr_proxy_for_tag("http://prowlarr:9696", "pr-key", 9)

    def test_read_gluetun_http_proxy_credentials_uses_last_line_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gluetun_dir = Path(tmp) / "gluetun"
            gluetun_dir.mkdir()
            env_file = gluetun_dir / ".env"
            env_file.write_text(
                "HTTPPROXY_USER=mediabox\n"
                "HTTPPROXY_PASSWORD=\n"
                "HTTPPROXY_PASSWORD=realpw\n",
                encoding="utf-8",
            )
            os.chmod(env_file, 0o600)
            self.assertEqual(
                prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir),
                ("mediabox", "realpw"),
            )

            env_file.write_text(
                "HTTPPROXY_USER=mediabox\n"
                "HTTPPROXY_PASSWORD=oldpw\n"
                "HTTPPROXY_PASSWORD=\n",
                encoding="utf-8",
            )
            self.assertIsNone(prowlarr_lib.read_gluetun_http_proxy_credentials(gluetun_dir))

    def test_wait_for_prowlarr_ready_and_transport_error_type(self) -> None:
        calls = 0

        def fake_flaky(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal calls
            _ = (req, timeout)
            calls += 1
            if calls == 1:
                raise TimeoutError("timed out")
            return _FakeResponse({"version": "1.0"}, status=200)

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_flaky),
            mock.patch("lib.prowlarr.time.sleep") as sleep_mock,
        ):
            self.assertTrue(
                prowlarr_lib.wait_for_prowlarr_ready(
                    "http://prowlarr:9696", "pr-key", timeout=5.0, interval=0.1
                )
            )
        self.assertEqual(calls, 2)
        sleep_mock.assert_called_once()

        with (
            mock.patch(
                "lib.prowlarr._open_prowlarr_request",
                return_value=_FakeResponse(None, status=401),
            ),
            mock.patch("lib.prowlarr.time.sleep") as sleep_unauth,
        ):
            self.assertFalse(
                prowlarr_lib.wait_for_prowlarr_ready(
                    "http://prowlarr:9696", "pr-key", timeout=5.0, interval=0.1
                )
            )
        sleep_unauth.assert_not_called()

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=OSError("down")),
            self.assertRaises(prowlarr_lib.ProwlarrTransportError),
        ):
            prowlarr_lib.ensure_prowlarr_tag("http://prowlarr:9696", "pr-key", "vpn")

    def test_ensure_prowlarr_application_supports_lazylibrarian_and_has_prowlarr_application(
        self,
    ) -> None:
        posted: list[dict[str, Any]] = []
        existing: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/applications":
                return _FakeResponse(existing)
            if method == "GET" and path == "/api/v1/applications/schema":
                return _FakeResponse(
                    [
                        {
                            "name": "LazyLibrarian",
                            "implementation": "LazyLibrarian",
                            "configContract": "LazyLibrarianSettings",
                            "syncLevel": "addOnly",
                            "fields": [
                                {"name": "prowlarrUrl", "value": "http://localhost:9696"},
                                {"name": "baseUrl", "value": "http://localhost:5299"},
                                {"name": "apiKey", "value": ""},
                                {"name": "syncCategories", "value": [7000, 7020, 8000]},
                            ],
                        }
                    ]
                )
            if method == "POST" and path == "/api/v1/applications":
                body = json.loads((req.data or b"{}").decode("utf-8"))
                posted.append(body)
                return _FakeResponse(body, status=201)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_open):
            self.assertFalse(
                prowlarr_lib.has_prowlarr_application(
                    "http://prowlarr:9696", "prowlarr-secret", "LazyLibrarian"
                )
            )
            self.assertTrue(
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "LazyLibrarian",
                    app_url="http://lazylibrarian:5299",
                    app_api_key="ll-secret",
                )
            )
            self.assertEqual(len(posted), 1)
            payload = posted[0]
            self.assertEqual(payload["syncLevel"], "fullSync")
            fields = {f["name"]: f["value"] for f in payload["fields"]}
            self.assertEqual(fields["prowlarrUrl"], "http://prowlarr:9696")
            self.assertEqual(fields["baseUrl"], "http://lazylibrarian:5299")
            self.assertEqual(fields["apiKey"], "ll-secret")
            self.assertEqual(fields["syncCategories"], [7000, 7020, 8000])

            existing.append({**payload, "implementation": "lazylibrarian"})
            self.assertTrue(
                prowlarr_lib.has_prowlarr_application(
                    "http://prowlarr:9696", "prowlarr-secret", "LazyLibrarian"
                )
            )
            self.assertFalse(
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "LazyLibrarian",
                    app_url="http://lazylibrarian:5299",
                    app_api_key="ll-secret",
                )
            )
            self.assertEqual(len(posted), 1)

        with self.assertRaises(ValueError):
            prowlarr_lib.has_prowlarr_application(
                "http://prowlarr:9696", "prowlarr-secret", "UnknownApp"
            )

        with (
            mock.patch(
                "lib.prowlarr._open_prowlarr_request",
                return_value=_FakeResponse({"error": "bad"}),
            ),
            self.assertRaises(RuntimeError),
        ):
            prowlarr_lib.has_prowlarr_application(
                "http://prowlarr:9696", "prowlarr-secret", "LazyLibrarian"
            )

        with mock.patch(
            "lib.prowlarr._open_prowlarr_request",
            side_effect=OSError("fail prowlarr-secret ll-secret"),
        ):
            with self.assertRaises(prowlarr_lib.ProwlarrTransportError) as ctx_has:
                prowlarr_lib.has_prowlarr_application(
                    "http://prowlarr:9696", "prowlarr-secret", "LazyLibrarian"
                )
            self.assertNotIn("prowlarr-secret", str(ctx_has.exception))

            with self.assertRaises(RuntimeError) as ctx_app:
                prowlarr_lib.ensure_prowlarr_application(
                    "http://prowlarr:9696",
                    "prowlarr-secret",
                    "LazyLibrarian",
                    app_url="http://lazylibrarian:5299",
                    app_api_key="ll-secret",
                )
            self.assertNotIn("prowlarr-secret", str(ctx_app.exception))
            self.assertNotIn("ll-secret", str(ctx_app.exception))

    def test_review_fixes_transport_short_circuit_readonly_tag_lookup_and_timeout_clamping(
        self,
    ) -> None:
        # ensure_prowlarr_indexers must re-raise ProwlarrTransportError after the first POST.
        post_count = 0

        def fake_idx_transport(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal post_count
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/indexer":
                return _FakeResponse([])
            if method == "GET" and path == "/api/v1/indexer/schema":
                return _FakeResponse(
                    [
                        {"definitionName": name, "name": name, "fields": []}
                        for name in ("alpha", "beta", "gamma")
                    ]
                )
            if method == "POST" and path == "/api/v1/indexer":
                post_count += 1
                raise OSError("network down")
            raise AssertionError(f"Unexpected request: {method} {path}")

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_idx_transport),
            self.assertRaises(prowlarr_lib.ProwlarrTransportError),
        ):
            prowlarr_lib.ensure_prowlarr_indexers(
                "http://prowlarr:9696", "pr-key", ("alpha", "beta", "gamma")
            )
        self.assertEqual(post_count, 1)

        # Partial added indexers and warnings are attached when a later POST fails.
        partial_posts = 0

        def fake_partial_transport(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal partial_posts
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if method == "GET" and path == "/api/v1/indexer":
                return _FakeResponse([])
            if method == "GET" and path == "/api/v1/indexer/schema":
                return _FakeResponse(
                    [
                        {"definitionName": name, "name": name, "fields": []}
                        for name in ("alpha", "beta", "gamma")
                    ]
                )
            if method == "POST" and path == "/api/v1/indexer":
                partial_posts += 1
                if partial_posts == 1:
                    return _FakeResponse({"id": 1}, status=201)
                raise OSError("network down")
            raise AssertionError(f"Unexpected request: {method} {path}")

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_partial_transport),
            self.assertRaises(prowlarr_lib.ProwlarrTransportError) as partial_ctx,
        ):
            prowlarr_lib.ensure_prowlarr_indexers(
                "http://prowlarr:9696", "pr-key", ("alpha", "beta", "gamma")
            )
        self.assertEqual(partial_posts, 2)
        self.assertEqual(partial_ctx.exception.added, ["alpha"])
        self.assertEqual(partial_ctx.exception.warnings, [])

        # get_prowlarr_tag_id is read-only, case-insensitive, and ignores bool IDs or null labels.
        def fake_tags(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(urllib.parse.urlsplit(req.full_url).path, "/api/v1/tag")
            return _FakeResponse(
                [
                    {"id": 5, "label": "VPN"},
                    {"id": True, "label": "booltag"},
                    {"id": 9, "label": None},
                ]
            )

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_tags):
            self.assertEqual(
                prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "vpn"), 5
            )
            self.assertIsNone(
                prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "missing")
            )
            self.assertIsNone(
                prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "booltag")
            )
            self.assertIsNone(
                prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "none")
            )
        with self.assertRaises(ValueError):
            prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "bad tag")
        with (
            mock.patch(
                "lib.prowlarr._open_prowlarr_request",
                return_value=_FakeResponse({"not": "a list"}),
            ),
            self.assertRaises(RuntimeError),
        ):
            prowlarr_lib.get_prowlarr_tag_id("http://prowlarr:9696", "pr-key", "vpn")

        # wait_for_prowlarr_ready clamps per-attempt timeout and rejects non-positive/NaN values.
        seen_timeouts: list[float] = []

        def fake_wait(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = req
            seen_timeouts.append(timeout)
            return _FakeResponse({"version": "1.0"}, status=200)

        with mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_wait):
            self.assertTrue(
                prowlarr_lib.wait_for_prowlarr_ready("http://prowlarr:9696", "pr-key", timeout=0.3)
            )
            self.assertFalse(
                prowlarr_lib.wait_for_prowlarr_ready("http://prowlarr:9696", "pr-key", timeout=0.0)
            )
            self.assertFalse(
                prowlarr_lib.wait_for_prowlarr_ready("http://prowlarr:9696", "pr-key", timeout=-1.0)
            )
        self.assertEqual(len(seen_timeouts), 1)
        self.assertLessEqual(seen_timeouts[0], 0.3)

        nan_calls = 0

        def guard_nan(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal nan_calls
            _ = (req, timeout)
            nan_calls += 1
            if nan_calls >= 2:
                raise AssertionError("wait_for_prowlarr_ready looped on NaN timeout")
            raise OSError("retry")

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=guard_nan),
            mock.patch("lib.prowlarr.time.sleep"),
        ):
            self.assertFalse(
                prowlarr_lib.wait_for_prowlarr_ready(
                    "http://prowlarr:9696", "pr-key", timeout=float("nan"), interval=0.0
                )
            )
        self.assertEqual(nan_calls, 0)

        retry_timeouts: list[float] = []
        clock = iter([10.0, 10.0, 10.2, 10.2, 10.2])

        def fake_retry(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = req
            retry_timeouts.append(timeout)
            if len(retry_timeouts) == 1:
                raise OSError("transient")
            return _FakeResponse({"version": "1.0"}, status=200)

        with (
            mock.patch("lib.prowlarr._open_prowlarr_request", side_effect=fake_retry),
            mock.patch("lib.prowlarr.time.monotonic", side_effect=lambda: next(clock)),
            mock.patch("lib.prowlarr.time.sleep"),
        ):
            self.assertTrue(
                prowlarr_lib.wait_for_prowlarr_ready(
                    "http://prowlarr:9696", "pr-key", timeout=0.3, interval=0.01
                )
            )
        self.assertEqual(len(retry_timeouts), 2)
        self.assertAlmostEqual(retry_timeouts[0], 0.3, places=5)
        self.assertLessEqual(retry_timeouts[1], 0.1 + 1e-6)


if __name__ == "__main__":
    unittest.main()
