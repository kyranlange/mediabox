"""Unit tests for lib.bazarr default Sonarr, Radarr, and English profile provisioning."""

from __future__ import annotations

import json
import unittest
import urllib.parse
import urllib.request
from typing import Any
from unittest import mock

from lib import bazarr as bazarr_lib


class _FakeResponse:
    """Minimal HTTP response context manager for mocked Bazarr API calls."""

    def __init__(self, payload: Any = None, status: int = 200) -> None:
        self.status = status
        self._raw = b"" if payload is None else json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestBazarrProvisioning(unittest.TestCase):
    """Tests for idempotent Bazarr settings and English subtitle profile setup."""

    def test_ensure_bazarr_defaults_wires_sonarr_radarr_and_english_profile_with_hi_and_forced(
        self,
    ) -> None:
        requests_seen: list[tuple[str, str, str, bytes | None]] = []
        task_payloads: list[dict[str, Any]] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            method = req.get_method()
            path = urllib.parse.urlsplit(req.full_url).path
            if urllib.parse.urlsplit(req.full_url).query:
                path = f"{path}?{urllib.parse.urlsplit(req.full_url).query}"
            self.assertEqual(req.get_header("X-api-key"), "bazarr-key")
            content_type = req.get_header("Content-type") or ""
            requests_seen.append((method, path, content_type, req.data))
            if method == "GET" and path == "/api/system/settings":
                return _FakeResponse(
                    {
                        "general": {
                            "use_sonarr": False,
                            "use_radarr": False,
                            "enabled_providers": [],
                        },
                        "sonarr": {"apikey": ""},
                        "radarr": {"apikey": ""},
                    }
                )
            if method == "GET" and path == "/api/system/languages?history=false":
                return _FakeResponse(
                    [
                        {"code2": "en", "enabled": False},
                        {"code2": "fr", "enabled": True},
                    ]
                )
            if method == "GET" and path == "/api/system/languages/profiles":
                return _FakeResponse([])
            if method == "POST" and path == "/api/system/settings":
                return _FakeResponse(None, status=204)
            if method == "POST" and path == "/api/system/tasks":
                self.assertIn("application/json", content_type)
                task_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
                return _FakeResponse(None, status=204)
            raise AssertionError(f"Unexpected request: {method} {path}")

        with mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open):
            configured = bazarr_lib.ensure_bazarr_defaults(
                "http://192.168.1.50:6767",
                "bazarr-key",
                sonarr_api_key="sonarr-key",
                radarr_api_key="radarr-key",
            )

        self.assertEqual(
            configured,
            ["Sonarr", "Radarr", "English subtitle profile", "default subtitle providers"],
        )
        settings_posts = [
            item
            for item in requests_seen
            if item[0] == "POST" and item[1] == "/api/system/settings"
        ]
        self.assertEqual(len(settings_posts), 1)
        _method, _path, content_type, body = settings_posts[0]
        self.assertIn("application/x-www-form-urlencoded", content_type)
        assert body is not None
        form = urllib.parse.parse_qs(body.decode("utf-8"))

        self.assertEqual(form["settings-general-use_sonarr"], ["true"])
        self.assertEqual(form["settings-sonarr-ip"], ["sonarr"])
        self.assertEqual(form["settings-sonarr-port"], ["8989"])
        self.assertEqual(form["settings-sonarr-ssl"], ["false"])
        self.assertEqual(form["settings-sonarr-apikey"], ["sonarr-key"])

        self.assertEqual(form["settings-general-use_radarr"], ["true"])
        self.assertEqual(form["settings-radarr-ip"], ["radarr"])
        self.assertEqual(form["settings-radarr-port"], ["7878"])
        self.assertEqual(form["settings-radarr-ssl"], ["false"])
        self.assertEqual(form["settings-radarr-apikey"], ["radarr-key"])

        self.assertEqual(
            form["settings-general-enabled_providers"],
            ["embeddedsubtitles", "podnapisi", "yifysubtitles", "tvsubtitles"],
        )
        self.assertEqual(set(form["languages-enabled"]), {"fr", "en"})
        profiles = json.loads(form["languages-profiles"][0])
        self.assertEqual(len(profiles), 1)
        profile = profiles[0]
        self.assertEqual(profile["profileId"], 1)
        self.assertEqual(profile["name"], "English")
        self.assertIsNone(profile["cutoff"])
        self.assertEqual(
            profile["items"],
            [
                {
                    "id": 1,
                    "language": "en",
                    "audio_exclude": "False",
                    "audio_only_include": "False",
                    "hi": "False",
                    "forced": "False",
                },
                {
                    "id": 2,
                    "language": "en",
                    "audio_exclude": "False",
                    "audio_only_include": "False",
                    "hi": "False",
                    "forced": "True",
                },
            ],
        )
        self.assertEqual(form["settings-general-serie_default_enabled"], ["true"])
        self.assertEqual(form["settings-general-serie_default_profile"], ["1"])
        self.assertEqual(form["settings-general-movie_default_enabled"], ["true"])
        self.assertEqual(form["settings-general-movie_default_profile"], ["1"])
        self.assertEqual(
            task_payloads,
            [{"taskid": "update_series"}, {"taskid": "update_movies"}],
        )

    def test_ensure_bazarr_defaults_is_idempotent_and_preserves_existing_config(self) -> None:
        methods: list[str] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = timeout
            methods.append(req.get_method())
            path = urllib.parse.urlsplit(req.full_url).path
            if path == "/api/system/settings":
                return _FakeResponse(
                    {
                        "general": {
                            "use_sonarr": True,
                            "use_radarr": True,
                            "enabled_providers": ["opensubtitlescom"],
                        },
                        "sonarr": {"apikey": "existing-sn"},
                        "radarr": {"apikey": "existing-rd"},
                    }
                )
            if path == "/api/system/languages/profiles":
                return _FakeResponse([{"profileId": 1, "name": "Custom"}])
            raise AssertionError(f"Unexpected path: {path}")

        with mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open):
            configured = bazarr_lib.ensure_bazarr_defaults(
                "http://192.168.1.50:6767",
                "bazarr-key",
                sonarr_api_key="new-sn",
                radarr_api_key="new-rd",
            )
        self.assertEqual(configured, [])
        self.assertNotIn("POST", methods)

        # Disabled Sonarr with an existing API key and existing providers must NOT be overwritten;
        # only the newly wired Radarr connection triggers its initial sync task.
        posted_bodies: list[bytes] = []
        task_payloads: list[dict[str, Any]] = []

        def fake_open_disabled_sonarr(
            req: urllib.request.Request, *, timeout: float
        ) -> _FakeResponse:
            _ = timeout
            path = urllib.parse.urlsplit(req.full_url).path
            if req.get_method() == "POST" and path == "/api/system/settings":
                posted_bodies.append(req.data or b"")
                return _FakeResponse(None, status=204)
            if req.get_method() == "POST" and path == "/api/system/tasks":
                task_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
                return _FakeResponse(None, status=204)
            if path == "/api/system/settings":
                return _FakeResponse(
                    {
                        "general": {
                            "use_sonarr": False,
                            "use_radarr": False,
                            "enabled_providers": ["opensubtitlescom"],
                        },
                        "sonarr": {"apikey": "user-disabled-sn"},
                        "radarr": {"apikey": ""},
                    }
                )
            if path == "/api/system/languages/profiles":
                return _FakeResponse([{"profileId": 1, "name": "Custom"}])
            raise AssertionError(f"Unexpected path: {path}")

        with mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open_disabled_sonarr):
            configured = bazarr_lib.ensure_bazarr_defaults(
                "http://192.168.1.50:6767",
                "bazarr-key",
                sonarr_api_key="new-sn",
                radarr_api_key="new-rd",
            )
        self.assertEqual(configured, ["Radarr"])
        self.assertEqual(len(posted_bodies), 1)
        form = urllib.parse.parse_qs(posted_bodies[0].decode("utf-8"))
        self.assertNotIn("settings-sonarr-apikey", form)
        self.assertNotIn("settings-general-enabled_providers", form)
        self.assertEqual(form["settings-radarr-apikey"], ["new-rd"])
        self.assertEqual(task_payloads, [{"taskid": "update_movies"}])

    def test_ensure_bazarr_defaults_validates_inputs_and_redacts_keys_on_error(self) -> None:
        with self.assertRaises(ValueError):
            bazarr_lib.ensure_bazarr_defaults("ftp://bazarr:6767", "bz-key")
        with self.assertRaises(ValueError):
            bazarr_lib.ensure_bazarr_defaults("http://bazarr:6767", "bz\nkey")
        with self.assertRaises(ValueError):
            bazarr_lib.ensure_bazarr_defaults(
                "http://bazarr:6767",
                "bz-key",
                sonarr_api_key="sn\rkey",  # gitleaks:allow
            )

        with (
            mock.patch(
                "lib.bazarr._open_bazarr_request",
                side_effect=OSError("boom bazarr-secret sonarr-secret radarr-secret"),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            bazarr_lib.ensure_bazarr_defaults(
                "http://bazarr:6767",
                "bazarr-secret",
                sonarr_api_key="sonarr-secret",
                radarr_api_key="radarr-secret",
            )
        message = str(ctx.exception)
        for secret in ("bazarr-secret", "sonarr-secret", "radarr-secret"):
            self.assertNotIn(secret, message)

    def test_ensure_bazarr_defaults_rejects_malformed_sections_and_non_list_payloads(
        self,
    ) -> None:
        # Missing/non-dict general, sonarr, or radarr sections must raise without POSTing.
        for bad_settings in (
            {"sonarr": {}, "radarr": {}},
            {"general": [], "sonarr": {}, "radarr": {}},
            {"general": {}, "sonarr": "bad", "radarr": {}},
            {"general": {}, "sonarr": {}, "radarr": None},
        ):
            with self.subTest(bad_settings=bad_settings):
                posts: list[str] = []

                def fake_open_bad_section(
                    req: urllib.request.Request,
                    *,
                    timeout: float,
                    _payload: dict[str, Any] = bad_settings,
                    _posts: list[str] = posts,
                ) -> _FakeResponse:
                    _ = timeout
                    if req.get_method() == "POST":
                        _posts.append(req.full_url)
                        return _FakeResponse(None, status=204)
                    path = urllib.parse.urlsplit(req.full_url).path
                    if path == "/api/system/settings":
                        return _FakeResponse(_payload)
                    return _FakeResponse([])

                with (
                    mock.patch(
                        "lib.bazarr._open_bazarr_request", side_effect=fake_open_bad_section
                    ),
                    self.assertRaises(RuntimeError),
                ):
                    bazarr_lib.ensure_bazarr_defaults(
                        "http://192.168.1.50:6767",
                        "bazarr-key",
                        sonarr_api_key="sn-key",
                        radarr_api_key="rd-key",
                    )
                self.assertEqual(posts, [])

        # Non-list /api/system/languages/profiles or /api/system/languages must raise.
        for bad_path in ("/api/system/languages/profiles", "/api/system/languages"):
            with self.subTest(bad_path=bad_path):
                posts = []

                def fake_open_non_list(
                    req: urllib.request.Request,
                    *,
                    timeout: float,
                    _bad_path: str = bad_path,
                    _posts: list[str] = posts,
                ) -> _FakeResponse:
                    _ = timeout
                    if req.get_method() == "POST":
                        _posts.append(req.full_url)
                        return _FakeResponse(None, status=204)
                    path = urllib.parse.urlsplit(req.full_url).path
                    if path == "/api/system/settings":
                        return _FakeResponse(
                            {
                                "general": {
                                    "use_sonarr": True,
                                    "use_radarr": True,
                                    "enabled_providers": ["custom"],
                                },
                                "sonarr": {"apikey": "sn"},
                                "radarr": {"apikey": "rd"},
                            }
                        )
                    if path == _bad_path:
                        return _FakeResponse({"data": [{"profileId": 2}]})
                    return _FakeResponse([])

                with (
                    mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open_non_list),
                    self.assertRaises(RuntimeError),
                ):
                    bazarr_lib.ensure_bazarr_defaults("http://192.168.1.50:6767", "bazarr-key")
                self.assertEqual(posts, [])

        # Non-list enabled_providers must NOT be overwritten with default providers.
        posted_forms: list[dict[str, list[str]]] = []

        def fake_open_str_providers(
            req: urllib.request.Request, *, timeout: float
        ) -> _FakeResponse:
            _ = timeout
            path = urllib.parse.urlsplit(req.full_url).path
            if req.get_method() == "POST":
                posted_forms.append(urllib.parse.parse_qs((req.data or b"").decode("utf-8")))
                return _FakeResponse(None, status=204)
            if path == "/api/system/settings":
                return _FakeResponse(
                    {
                        "general": {
                            "use_sonarr": True,
                            "use_radarr": True,
                            "enabled_providers": "custom_str",
                        },
                        "sonarr": {"apikey": "sn"},
                        "radarr": {"apikey": "rd"},
                    }
                )
            if path == "/api/system/languages/profiles":
                return _FakeResponse([{"profileId": 1, "name": "Existing"}])
            raise AssertionError(f"Unexpected path: {path}")

        with mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open_str_providers):
            configured = bazarr_lib.ensure_bazarr_defaults("http://192.168.1.50:6767", "bazarr-key")
        self.assertEqual(configured, [])
        self.assertEqual(posted_forms, [])

    def test_wait_for_bazarr_ready_polls_and_fails_fast_on_auth_error(self) -> None:
        calls = 0

        def fake_flaky(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal calls
            _ = (req, timeout)
            calls += 1
            if calls == 1:
                raise OSError("connection refused")
            return _FakeResponse({"data": {}}, status=200)

        with (
            mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_flaky),
            mock.patch("lib.bazarr.time.sleep") as sleep_mock,
        ):
            self.assertTrue(
                bazarr_lib.wait_for_bazarr_ready(
                    "http://192.168.1.50:6767", "bazarr-key", timeout=5.0, interval=0.1
                )
            )
        self.assertEqual(calls, 2)
        sleep_mock.assert_called_once()

        def fake_unauth(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = (req, timeout)
            return _FakeResponse(None, status=401)

        with (
            mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_unauth),
            mock.patch("lib.bazarr.time.sleep") as sleep_unauth,
        ):
            self.assertFalse(
                bazarr_lib.wait_for_bazarr_ready(
                    "http://192.168.1.50:6767", "bazarr-key", timeout=5.0, interval=0.1
                )
            )
        sleep_unauth.assert_not_called()

    def test_wait_for_bazarr_ready_clamps_per_attempt_timeout(self) -> None:
        seen_timeouts: list[float] = []

        def fake_open(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = req
            seen_timeouts.append(timeout)
            return _FakeResponse({"data": {}}, status=200)

        with mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_open):
            self.assertTrue(
                bazarr_lib.wait_for_bazarr_ready("http://192.168.1.50:6767", "bz-key", timeout=0.3)
            )
            self.assertFalse(
                bazarr_lib.wait_for_bazarr_ready("http://192.168.1.50:6767", "bz-key", timeout=0.0)
            )
            self.assertFalse(
                bazarr_lib.wait_for_bazarr_ready("http://192.168.1.50:6767", "bz-key", timeout=-1.0)
            )
        self.assertEqual(len(seen_timeouts), 1)
        self.assertLessEqual(seen_timeouts[0], 0.3)

        # Reject NaN immediately without looping or issuing HTTP requests.
        nan_calls = 0

        def guard_nan(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal nan_calls
            _ = (req, timeout)
            nan_calls += 1
            if nan_calls >= 2:
                raise AssertionError("wait_for_bazarr_ready looped on NaN timeout")
            raise OSError("retry")

        with (
            mock.patch("lib.bazarr._open_bazarr_request", side_effect=guard_nan),
            mock.patch("lib.bazarr.time.sleep"),
        ):
            self.assertFalse(
                bazarr_lib.wait_for_bazarr_ready(
                    "http://192.168.1.50:6767", "bz-key", timeout=float("nan"), interval=0.0
                )
            )
        self.assertEqual(nan_calls, 0)

        # Clamp shrinking remaining budget across retries.
        retry_timeouts: list[float] = []
        clock = iter([10.0, 10.0, 10.2, 10.2, 10.2])

        def fake_retry(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = req
            retry_timeouts.append(timeout)
            if len(retry_timeouts) == 1:
                raise OSError("transient")
            return _FakeResponse({"data": {}}, status=200)

        with (
            mock.patch("lib.bazarr._open_bazarr_request", side_effect=fake_retry),
            mock.patch("lib.bazarr.time.monotonic", side_effect=lambda: next(clock)),
            mock.patch("lib.bazarr.time.sleep"),
        ):
            self.assertTrue(
                bazarr_lib.wait_for_bazarr_ready(
                    "http://192.168.1.50:6767", "bz-key", timeout=0.3, interval=0.01
                )
            )
        self.assertEqual(len(retry_timeouts), 2)
        self.assertAlmostEqual(retry_timeouts[0], 0.3, places=5)
        self.assertLessEqual(retry_timeouts[1], 0.1 + 1e-6)


if __name__ == "__main__":
    unittest.main()
