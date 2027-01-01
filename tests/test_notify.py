"""Unit tests for ntfy credential setup, WUD trigger sync, and alert delivery."""

import http.server
import json
import os
import socket
import stat
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from lib import env as env_lib
from lib import notify as notify_lib


class TestNtfyEnvAndWudSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_ensure_ntfy_env_creates_dirs_and_chmod_600_secret_file(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)

        self.assertTrue((ntfy_dir / "cache").is_dir())
        self.assertTrue((ntfy_dir / "data").is_dir())
        env_file = ntfy_dir / ".env"
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_ADMIN_USER"), "admin")
        password = env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD") or ""
        self.assertGreaterEqual(len(password), 32)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_TOPIC"), "mediabox")
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_TOKEN"), "")

        # Preserves existing credentials and restores mode 0600 on re-run.
        os.chmod(env_file, 0o644)
        env_lib.ensure_ntfy_env(ntfy_dir)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD"), password)
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

    def test_ensure_ntfy_env_rejects_symlink(self):
        ntfy_dir = self.root / "ntfy"
        ntfy_dir.mkdir()
        victim = self.root / "victim.env"
        victim.write_text("KEEP=1\n", encoding="utf-8")
        (ntfy_dir / ".env").symlink_to(victim)

        with self.assertRaises(RuntimeError):
            env_lib.ensure_ntfy_env(ntfy_dir)

    def test_sync_wud_ntfy_trigger_writes_once_and_respects_user_override(self):
        wud_dir = self.root / "wud"
        env_lib.ensure_wud_env(wud_dir)
        wud_env = wud_dir / ".env"

        changed = env_lib.sync_wud_ntfy_trigger(wud_dir, "mediabox", "tk_abc123456789")
        self.assertTrue(changed)
        self.assertEqual(stat.S_IMODE(wud_env.stat().st_mode), 0o600)
        self.assertEqual(
            env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_URL"), "http://ntfy:8080"
        )
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_TOPIC"), "mediabox")
        self.assertEqual(
            env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_AUTH_TOKEN"), "tk_abc123456789"
        )
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_AUTO"), "true")
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_MODE"), "batch")
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_ONCE"), "true")

        # Second call does not overwrite existing WUD ntfy config.
        self.assertFalse(env_lib.sync_wud_ntfy_trigger(wud_dir, "other", "tk_new999"))
        self.assertEqual(env_lib.read_env_var(wud_env, "WUD_TRIGGER_NTFY_LOCAL_TOPIC"), "mediabox")

        # Explicit user opt-out (WUD_TRIGGER_NTFY_LOCAL_AUTO=false) is also preserved.
        wud_dir2 = self.root / "wud-disabled"
        env_lib.ensure_wud_env(wud_dir2)
        env_lib.set_env_var(wud_dir2 / ".env", "WUD_TRIGGER_NTFY_LOCAL_AUTO", "false")
        self.assertFalse(env_lib.sync_wud_ntfy_trigger(wud_dir2, "mediabox", "tk_abc123456789"))
        self.assertIsNone(env_lib.read_env_var(wud_dir2 / ".env", "WUD_TRIGGER_NTFY_LOCAL_TOPIC"))

    def test_sync_wud_ntfy_trigger_rejects_invalid_inputs(self):
        wud_dir = self.root / "wud"
        env_lib.ensure_wud_env(wud_dir)
        with self.assertRaises(ValueError):
            env_lib.sync_wud_ntfy_trigger(wud_dir, "bad\ntopic", "tk_abc123")
        with self.assertRaises(ValueError):
            env_lib.sync_wud_ntfy_trigger(wud_dir, "mediabox", "tk_abc", ntfy_url="ftp://ntfy:8080")


class TestNtfyProvisionAndAlert(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dirpath, _dirnames, filenames in os.walk(self.root):
            os.chmod(dirpath, 0o700)
            for name in filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    os.chmod(p, 0o600)
        self.tmp.cleanup()

    def test_provision_ntfy_auth_uses_env_file_not_argv_and_persists_token(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_file = ntfy_dir / ".env"
        password = env_lib.read_env_var(env_file, "NTFY_ADMIN_PASSWORD") or ""

        seen_calls: list[list[str]] = []
        captured_env_file_content: list[str] = []
        captured_env_file_mode: list[int] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            seen_calls.append(args)
            if "user" in args:
                # Password must never appear in CLI arguments (visible in ps).
                self.assertNotIn(password, " ".join(args))
                idx = args.index("--env-file")
                tmp_env = Path(args[idx + 1])
                captured_env_file_content.append(tmp_env.read_text(encoding="utf-8"))
                captured_env_file_mode.append(stat.S_IMODE(tmp_env.stat().st_mode))
                return subprocess.CompletedProcess(args, 0, stdout="user added\n", stderr="")
            if "access" in args:
                return subprocess.CompletedProcess(args, 0, stdout="access granted\n", stderr="")
            if "token" in args:
                return subprocess.CompletedProcess(
                    args,
                    0,
                    stdout="token tk_0123456789abcdef0123456789abcdef created for user publisher, never expires.\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch("lib.notify.subprocess.run", side_effect=fake_run):
            result = notify_lib.provision_ntfy_auth(ntfy_dir)

        self.assertEqual(result, ("mediabox", "tk_0123456789abcdef0123456789abcdef"))
        self.assertEqual(len(seen_calls), 4)
        self.assertEqual(captured_env_file_content[0], f"NTFY_PASSWORD={password}\n")
        self.assertEqual(captured_env_file_mode, [0o600, 0o600])
        self.assertEqual(seen_calls[2][-4:], ["access", "publisher", "mediabox", "wo"])
        self.assertEqual(seen_calls[3][-1], "publisher")
        self.assertEqual(
            env_lib.read_env_var(env_file, "NTFY_TOKEN"), "tk_0123456789abcdef0123456789abcdef"
        )
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

        # Subsequent call returns existing token without executing docker.
        with mock.patch("lib.notify.subprocess.run") as no_docker:
            again = notify_lib.provision_ntfy_auth(ntfy_dir)
        self.assertEqual(again, ("mediabox", "tk_0123456789abcdef0123456789abcdef"))
        no_docker.assert_not_called()

    def test_provision_ntfy_auth_tolerates_existing_user(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            if "user" in args:
                return subprocess.CompletedProcess(
                    args, 1, stdout="", stderr="user already exists\n"
                )
            if "access" in args:
                return subprocess.CompletedProcess(args, 0, stdout="access granted\n", stderr="")
            return subprocess.CompletedProcess(
                args, 0, stdout="token tk_reuseduser123456 created for user publisher\n", stderr=""
            )

        with mock.patch("lib.notify.subprocess.run", side_effect=fake_run):
            result = notify_lib.provision_ntfy_auth(ntfy_dir)
        self.assertEqual(result, ("mediabox", "tk_reuseduser123456"))

    def test_send_ntfy_alert_posts_bearer_auth_and_skips_when_unconfigured(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")

        # Missing ntfy/.env returns False without touching network.
        with mock.patch("lib.notify._open_ntfy_request") as open_req:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            open_req.assert_not_called()

        # Blank NTFY_TOKEN returns False without touching network.
        env_lib.ensure_ntfy_env(ntfy_dir)
        with mock.patch("lib.notify._open_ntfy_request") as open_req:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            open_req.assert_not_called()

        # Configured token posts to http://<IP_ADDRESS>:2586/<topic> with Bearer auth.
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_validtoken12345")
        captured: dict[str, object] = {}

        class _FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_open(req, timeout=10.0):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["headers"] = dict(req.header_items())
            captured["data"] = req.data
            captured["timeout"] = timeout
            return _FakeResp()

        with mock.patch("lib.notify._open_ntfy_request", side_effect=fake_open):
            ok = notify_lib.send_ntfy_alert(
                "Gluetun refresh failed",
                "WireGuard refresh failed for AU Sydney",
                ntfy_dir=ntfy_dir,
                env_path=env_path,
                priority="high",
                tags="warning,lock",
            )

        self.assertTrue(ok)
        self.assertEqual(captured["url"], "http://192.168.1.50:2586/mediabox")
        self.assertEqual(captured["method"], "POST")
        headers = {k.lower(): v for k, v in captured["headers"].items()}  # type: ignore[union-attr]
        self.assertEqual(headers["authorization"], "Bearer tk_validtoken12345")
        self.assertEqual(headers["title"], "Gluetun refresh failed")
        self.assertEqual(headers["priority"], "high")
        self.assertEqual(headers["tags"], "warning,lock")
        self.assertEqual(captured["data"], b"WireGuard refresh failed for AU Sydney")

    def test_send_ntfy_alert_returns_false_on_network_error_or_invalid_scheme(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_validtoken12345")

        with mock.patch("lib.notify._open_ntfy_request", side_effect=OSError("connection refused")):
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )

        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_URL", "file:///etc/passwd")
        with mock.patch("lib.notify._open_ntfy_request") as open_req:
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
            open_req.assert_not_called()

    def test_provision_ntfy_auth_mints_write_only_publisher_token(self):
        ntfy_dir = self.root / "ntfy"
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_file = ntfy_dir / ".env"

        seen_calls: list[list[str]] = []
        env_files_seen: list[tuple[str, int, str]] = []

        def fake_run(args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
            seen_calls.append(args)
            if "user" in args and "add" in args:
                idx = args.index("--env-file")
                tmp_env = Path(args[idx + 1])
                env_files_seen.append(
                    (
                        args[-1],
                        stat.S_IMODE(tmp_env.stat().st_mode),
                        tmp_env.read_text(encoding="utf-8"),
                    )
                )
                return subprocess.CompletedProcess(args, 0, stdout="user added\n", stderr="")
            if "access" in args:
                return subprocess.CompletedProcess(args, 0, stdout="granted\n", stderr="")
            if "token" in args and "add" in args:
                return subprocess.CompletedProcess(
                    args,
                    0,
                    stdout="token tk_pubonly123456 created for user publisher, never expires.\n",
                    stderr="",
                )
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch("lib.notify.subprocess.run", side_effect=fake_run):
            result = notify_lib.provision_ntfy_auth(ntfy_dir)

        self.assertEqual(result, ("mediabox", "tk_pubonly123456"))
        self.assertEqual(len(seen_calls), 4)
        self.assertEqual(seen_calls[0][-4:], ["user", "add", "--role=admin", "admin"])
        self.assertEqual(seen_calls[1][-3:], ["user", "add", "publisher"])
        self.assertNotIn("--role=admin", seen_calls[1])
        self.assertEqual(seen_calls[2][-4:], ["access", "publisher", "mediabox", "wo"])
        self.assertEqual(seen_calls[3][-4:], ["token", "add", "--label=mediabox", "publisher"])
        self.assertEqual([item[0] for item in env_files_seen], ["admin", "publisher"])
        for _user, mode, content in env_files_seen:
            self.assertEqual(mode, 0o600)
            self.assertTrue(content.startswith("NTFY_PASSWORD=") and len(content.strip()) > 14)
        self.assertEqual(env_lib.read_env_var(env_file, "NTFY_TOKEN"), "tk_pubonly123456")

    def test_send_ntfy_alert_catches_http_exceptions_and_rejects_bad_urls(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=192.168.1.50\n", encoding="utf-8")
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_validtoken12345")

        for bad_url in ("http://bad host:2586", "http://192.168.1.50:notaport"):
            with self.subTest(bad_url=bad_url):
                env_lib.set_env_var(ntfy_dir / ".env", "NTFY_URL", bad_url)
                self.assertFalse(
                    notify_lib.send_ntfy_alert(
                        "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                    )
                )

        # Real loopback socket returning malformed status line triggers http.client.BadStatusLine.
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def _serve_bad_status() -> None:
            conn, _addr = srv.accept()
            with conn:
                conn.recv(1024)
                conn.sendall(b"NOT_HTTP\r\n\r\n")

        thread = threading.Thread(target=_serve_bad_status, daemon=True)
        thread.start()
        try:
            env_lib.set_env_var(ntfy_dir / ".env", "NTFY_URL", f"http://127.0.0.1:{port}")
            self.assertFalse(
                notify_lib.send_ntfy_alert(
                    "VPN failed", "details", ntfy_dir=ntfy_dir, env_path=env_path
                )
            )
        finally:
            thread.join(timeout=2.0)
            srv.close()

    def test_send_ntfy_alert_does_not_follow_redirects_or_forward_bearer_token(self):
        ntfy_dir = self.root / "ntfy"
        env_path = self.root / ".env"
        env_path.write_text("IP_ADDRESS=127.0.0.1\n", encoding="utf-8")
        env_lib.ensure_ntfy_env(ntfy_dir)
        env_lib.set_env_var(ntfy_dir / ".env", "NTFY_TOKEN", "tk_secret123")

        sink_requests: list[tuple[str, str, str | None]] = []

        class _SinkHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                sink_requests.append(("GET", self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()

            def do_POST(self) -> None:
                sink_requests.append(("POST", self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        sink_srv = http.server.HTTPServer(("127.0.0.1", 0), _SinkHandler)
        sink_port = sink_srv.server_address[1]

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{sink_port}/sink")
                self.end_headers()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        redir_srv = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_srv.server_address[1]

        sink_thread = threading.Thread(target=sink_srv.serve_forever, daemon=True)
        redir_thread = threading.Thread(target=redir_srv.serve_forever, daemon=True)
        sink_thread.start()
        redir_thread.start()
        try:
            env_lib.set_env_var(ntfy_dir / ".env", "NTFY_URL", f"http://127.0.0.1:{redir_port}")
            ok = notify_lib.send_ntfy_alert("Alert", "body", ntfy_dir=ntfy_dir, env_path=env_path)
            self.assertFalse(ok)
            self.assertEqual(sink_requests, [])
        finally:
            redir_srv.shutdown()
            sink_srv.shutdown()
            redir_srv.server_close()
            sink_srv.server_close()
            redir_thread.join(timeout=2.0)
            sink_thread.join(timeout=2.0)

    def test_wait_for_ntfy_ready_polls_health_endpoint_until_healthy(self):
        class _HealthResp:
            def __init__(self, body: bytes) -> None:
                self._body = body
                self.status = 200

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        responses = iter(
            [
                OSError("starting"),
                _HealthResp(b'{"healthy":false}'),
                _HealthResp(b'{"healthy":true}'),
            ]
        )
        seen_urls: list[str] = []

        def fake_open(req, timeout=5.0):
            seen_urls.append(req.full_url)
            item = next(responses)
            if isinstance(item, Exception):
                raise item
            return item

        with (
            mock.patch("lib.notify._open_ntfy_request", side_effect=fake_open),
            mock.patch("lib.notify.time.sleep"),
        ):
            self.assertTrue(
                notify_lib.wait_for_ntfy_ready(
                    "http://192.168.1.50:2586", timeout=5.0, interval=0.01
                )
            )
        self.assertEqual(seen_urls, ["http://192.168.1.50:2586/v1/health"] * 3)

        # Returns False on timeout and skips network for invalid schemes.
        with (
            mock.patch("lib.notify._open_ntfy_request", side_effect=OSError("down")),
            mock.patch("lib.notify.time.sleep"),
        ):
            self.assertFalse(
                notify_lib.wait_for_ntfy_ready(
                    "http://192.168.1.50:2586", timeout=0.01, interval=0.001
                )
            )

        with mock.patch("lib.notify._open_ntfy_request") as open_req:
            self.assertFalse(notify_lib.wait_for_ntfy_ready("file:///tmp", timeout=1.0))
            open_req.assert_not_called()

    def test_ensure_servarr_ntfy_notification_registers_high_signal_and_is_idempotent(self):
        class _JsonResp:
            def __init__(self, payload: object, status: int = 200) -> None:
                self._body = json.dumps(payload).encode("utf-8")
                self.status = status

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        # Already configured -> returns False without calling /schema or POST.
        existing_calls: list[tuple[str, str]] = []

        def fake_existing(req, timeout=10.0):
            existing_calls.append((req.get_method(), req.full_url))
            return _JsonResp([{"id": 1, "implementation": "Ntfy", "name": "Existing"}])

        with mock.patch("lib.notify._open_ntfy_request", side_effect=fake_existing):
            self.assertFalse(
                notify_lib.ensure_servarr_ntfy_notification(
                    "http://192.168.1.50:8989",
                    "sonarr-key",
                    topic="mediabox",
                    token="tk_pub123",
                )
            )
        self.assertEqual(existing_calls, [("GET", "http://192.168.1.50:8989/api/v3/notification")])

        # Not configured -> fetches schema, posts high-signal settings, disables noisy events.
        posted: dict[str, object] = {}
        schema_template = [
            {
                "name": "",
                "implementation": "Ntfy",
                "configContract": "NtfySettings",
                "onGrab": True,
                "onDownload": True,
                "onUpgrade": True,
                "onHealthIssue": False,
                "onManualInteractionRequired": False,
                "fields": [
                    {"name": "serverUrl", "type": "textbox", "value": ""},
                    {"name": "topics", "type": "tag", "value": []},
                    {"name": "accessToken", "type": "password", "value": ""},
                ],
            }
        ]

        def fake_create(req, timeout=10.0):
            if req.get_method() == "GET" and req.full_url.endswith("/api/v3/notification"):
                return _JsonResp([])
            if req.get_method() == "GET" and req.full_url.endswith("/api/v3/notification/schema"):
                return _JsonResp(schema_template)
            if req.get_method() == "POST" and req.full_url.endswith("/api/v3/notification"):
                posted["headers"] = {k.lower(): v for k, v in req.header_items()}
                posted["body"] = json.loads(req.data.decode("utf-8"))
                return _JsonResp({"id": 7}, status=201)
            raise AssertionError(f"Unexpected request: {req.get_method()} {req.full_url}")

        with mock.patch("lib.notify._open_ntfy_request", side_effect=fake_create):
            self.assertTrue(
                notify_lib.ensure_servarr_ntfy_notification(
                    "http://192.168.1.50:8989",
                    "sonarr-key",
                    topic="mediabox",
                    token="tk_pub123",
                )
            )

        self.assertEqual(posted["headers"]["x-api-key"], "sonarr-key")  # type: ignore[index]
        body = posted["body"]
        assert isinstance(body, dict)
        self.assertEqual(body["name"], "Mediabox ntfy")
        self.assertTrue(body["onHealthIssue"])
        self.assertTrue(body["onManualInteractionRequired"])
        self.assertFalse(body["onGrab"])
        self.assertFalse(body["onDownload"])
        fields = {f["name"]: f["value"] for f in body["fields"]}
        self.assertEqual(fields["serverUrl"], "http://ntfy:8080")
        self.assertEqual(fields["topics"], ["mediabox"])
        self.assertEqual(fields["accessToken"], "tk_pub123")

    def test_ensure_servarr_ntfy_notification_supports_prowlarr_v1_api(self):
        class _JsonResp:
            def __init__(self, payload: object, status: int = 200) -> None:
                self._body = json.dumps(payload).encode("utf-8")
                self.status = status

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        posted: dict[str, object] = {}
        schema_template = [
            {
                "name": "",
                "implementation": "Ntfy",
                "configContract": "NtfySettings",
                "onGrab": True,
                "onHealthIssue": False,
                "fields": [
                    {"name": "serverUrl", "type": "textbox", "value": ""},
                    {"name": "topics", "type": "tag", "value": []},
                    {"name": "accessToken", "type": "password", "value": ""},
                ],
            }
        ]

        def fake_create(req, timeout=10.0):
            if req.get_method() == "GET" and req.full_url.endswith("/api/v1/notification"):
                return _JsonResp([])
            if req.get_method() == "GET" and req.full_url.endswith("/api/v1/notification/schema"):
                return _JsonResp(schema_template)
            if req.get_method() == "POST" and req.full_url.endswith("/api/v1/notification"):
                posted["headers"] = {k.lower(): v for k, v in req.header_items()}
                posted["body"] = json.loads(req.data.decode("utf-8"))
                return _JsonResp({"id": 9}, status=201)
            raise AssertionError(f"Unexpected request: {req.get_method()} {req.full_url}")

        with mock.patch("lib.notify._open_ntfy_request", side_effect=fake_create):
            self.assertTrue(
                notify_lib.ensure_servarr_ntfy_notification(
                    "http://192.168.1.50:9696",
                    "prowlarr-key",
                    api_version="v1",
                    topic="mediabox",
                    token="tk_pub123",
                )
            )

        self.assertEqual(posted["headers"]["x-api-key"], "prowlarr-key")  # type: ignore[index]
        body = posted["body"]
        assert isinstance(body, dict)
        self.assertEqual(body["name"], "Mediabox ntfy")
        self.assertTrue(body["onHealthIssue"])
        self.assertFalse(body["onGrab"])
        fields = {f["name"]: f["value"] for f in body["fields"]}
        self.assertEqual(fields["serverUrl"], "http://ntfy:8080")
        self.assertEqual(fields["topics"], ["mediabox"])
        self.assertEqual(fields["accessToken"], "tk_pub123")

        with mock.patch("lib.notify._open_ntfy_request") as open_req:
            with self.assertRaises(ValueError):
                notify_lib.ensure_servarr_ntfy_notification(
                    "http://192.168.1.50:9696",
                    "prowlarr-key",
                    api_version="v99",
                    topic="mediabox",
                    token="tk_pub123",
                )
            open_req.assert_not_called()


if __name__ == "__main__":
    unittest.main()
