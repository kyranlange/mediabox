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


if __name__ == "__main__":
    unittest.main()
