"""Unit tests for lib/vpn.py (Gluetun credentials, PIA region selection, file waits)."""

import base64
import hashlib
import http.client
import io
import json
import os
import ssl
import stat
import subprocess
import tempfile
import tomllib
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from lib import vpn


class TestGluetunEnv(unittest.TestCase):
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

    def _mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_creates_matching_scoped_secrets(self):
        gdir = self.root / "gluetun"
        vpn.ensure_gluetun_env(gdir)

        env_file = gdir / ".env"
        deluge_env = gdir / "deluge.env"
        auth_dir = gdir / "auth"
        auth_toml = auth_dir / "config.toml"

        self.assertTrue(env_file.is_file())
        self.assertTrue(deluge_env.is_file())
        self.assertTrue(auth_toml.is_file())
        self.assertEqual(self._mode(env_file), 0o600)
        self.assertEqual(self._mode(deluge_env), 0o600)
        self.assertEqual(self._mode(auth_dir), 0o700)
        self.assertEqual(self._mode(auth_toml), 0o600)

        env_text = env_file.read_text(encoding="utf-8")
        deluge_text = deluge_env.read_text(encoding="utf-8")
        self.assertNotIn("HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE=", env_text)

        env_map = dict(line.split("=", 1) for line in env_text.splitlines() if "=" in line)
        deluge_map = dict(line.split("=", 1) for line in deluge_text.splitlines() if "=" in line)

        self.assertEqual(env_map["HTTPPROXY_USER"], "mediabox")
        self.assertEqual(len(env_map["HTTPPROXY_PASSWORD"]), 64)
        self.assertEqual(deluge_map["GLUETUN_CONTROL_SERVER_USERNAME"], "gluetun")
        self.assertEqual(len(deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"]), 64)
        self.assertNotEqual(
            env_map["HTTPPROXY_PASSWORD"],
            deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"],
        )

        parsed = tomllib.loads(auth_toml.read_text(encoding="utf-8"))
        roles = parsed.get("roles", [])
        self.assertEqual(len(roles), 1)
        role = roles[0]
        routes = role.get("routes", [])
        self.assertTrue(all(r.startswith("GET ") for r in routes))
        self.assertIn("GET /v1/portforward", routes)
        self.assertNotIn("GET /v1/openvpn/portforwarded", routes)
        self.assertEqual(role.get("auth"), "basic")
        self.assertEqual(role.get("username"), "gluetun")
        self.assertEqual(role.get("password"), deluge_map["GLUETUN_CONTROL_SERVER_PASSWORD"])

    def test_preserves_existing_and_restores_permissions(self):
        gdir = self.root / "gluetun"
        vpn.ensure_gluetun_env(gdir)

        env_file = gdir / ".env"
        deluge_env = gdir / "deluge.env"
        auth_dir = gdir / "auth"
        auth_toml = auth_dir / "config.toml"

        before = (
            env_file.read_text(encoding="utf-8"),
            deluge_env.read_text(encoding="utf-8"),
            auth_toml.read_text(encoding="utf-8"),
        )
        os.chmod(env_file, 0o644)
        os.chmod(deluge_env, 0o644)
        os.chmod(auth_toml, 0o644)
        os.chmod(auth_dir, 0o755)

        vpn.ensure_gluetun_env(gdir)

        after = (
            env_file.read_text(encoding="utf-8"),
            deluge_env.read_text(encoding="utf-8"),
            auth_toml.read_text(encoding="utf-8"),
        )
        self.assertEqual(before, after)
        self.assertEqual(self._mode(env_file), 0o600)
        self.assertEqual(self._mode(deluge_env), 0o600)
        self.assertEqual(self._mode(auth_dir), 0o700)
        self.assertEqual(self._mode(auth_toml), 0o600)

    def test_fails_on_all_partial_states(self):
        cases = [
            [".env"],
            ["deluge.env"],
            ["auth/config.toml"],
            [".env", "deluge.env"],
        ]
        for idx, files in enumerate(cases):
            gdir = self.root / f"partial_{idx}"
            for rel in files:
                target = gdir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("placeholder\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                vpn.ensure_gluetun_env(gdir)

    def test_cleans_up_on_non_regular_target(self):
        # Directory blocking .env
        gdir_a = self.root / "blocked_a"
        (gdir_a / ".env").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_a)
        self.assertFalse((gdir_a / "deluge.env").exists())
        self.assertFalse((gdir_a / "auth" / "config.toml").exists())

        # Directory blocking auth/config.toml
        gdir_b = self.root / "blocked_b"
        (gdir_b / "auth" / "config.toml").mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_b)
        self.assertFalse((gdir_b / ".env").exists())
        self.assertFalse((gdir_b / "deluge.env").exists())

        # Symlink blocking .env
        gdir_c = self.root / "blocked_c"
        gdir_c.mkdir(parents=True)
        target = self.root / "external.txt"
        target.write_text("keep\n", encoding="utf-8")
        (gdir_c / ".env").symlink_to(target)
        with self.assertRaises(RuntimeError):
            vpn.ensure_gluetun_env(gdir_c)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")


class TestConfigurePiaWireguard(unittest.TestCase):
    def test_is_valid_wireguard_region(self):
        self.assertTrue(vpn.is_valid_wireguard_region("AU Sydney"))
        self.assertTrue(vpn.is_valid_wireguard_region("Switzerland"))
        for bad in (
            "",
            "Switzerland,Netherlands",
            "AU #bad",
            "AU $HOME",
            "AU 'q'",
            'AU "q"',
            "`x`",
        ):
            self.assertFalse(vpn.is_valid_wireguard_region(bad), f"Expected {bad!r} to be invalid")

    def test_load_pia_ca_certificate_reads_bundled_cert_and_verifies_pin(self):
        self.assertTrue(vpn.PIA_CA_PATH.is_file())
        with mock.patch(
            "lib.vpn.urllib.request.urlopen",
            side_effect=AssertionError("must not download CA over network"),
        ):
            pem = vpn._load_pia_ca_certificate()
        der = ssl.PEM_cert_to_DER_cert(pem)
        self.assertEqual(hashlib.sha256(der).hexdigest(), vpn.PIA_CA_SHA256)

        with (
            mock.patch.object(vpn, "PIA_CA_SHA256", "0" * 64),
            self.assertRaisesRegex(RuntimeError, "fingerprint"),
        ):
            vpn._load_pia_ca_certificate()

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.crt"
            with self.assertRaises(RuntimeError):
                vpn._load_pia_ca_certificate(missing)

            invalid = Path(tmp) / "invalid.crt"
            invalid.write_text("not a pem certificate\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                vpn._load_pia_ca_certificate(invalid)

    def test_fetch_pia_server_list_parses_first_line_and_handles_errors(self):
        payload = json.dumps({"regions": [{"name": "AU Sydney"}]}) + "\nbase64-signature==\n"
        fake_response = mock.MagicMock()
        fake_response.__enter__.return_value = fake_response
        fake_response.read.return_value = payload.encode("utf-8")

        with mock.patch("lib.vpn.urllib.request.urlopen", return_value=fake_response) as urlopen:
            result = vpn._fetch_pia_server_list()
        self.assertEqual(result, {"regions": [{"name": "AU Sydney"}]})
        urlopen.assert_called_once_with(vpn.PIA_SERVER_LIST_URL, timeout=20)

        with (
            mock.patch("lib.vpn.urllib.request.urlopen", side_effect=OSError("network down")),
            self.assertRaises(RuntimeError),
        ):
            vpn._fetch_pia_server_list()

        for bad_body in (b"", b"not-json\n", b"[]\n"):
            bad_response = mock.MagicMock()
            bad_response.__enter__.return_value = bad_response
            bad_response.read.return_value = bad_body
            with (
                mock.patch("lib.vpn.urllib.request.urlopen", return_value=bad_response),
                self.assertRaises(RuntimeError),
            ):
                vpn._fetch_pia_server_list()

    def test_select_pia_wireguard_server_validates_region_and_endpoints(self):
        server_list: dict[str, object] = {
            "regions": [
                {
                    "name": "AU Sydney",
                    "port_forward": True,
                    "servers": {
                        "wg": [
                            "not-a-dict",
                            {"ip": "203.0.113.1", "cn": "wg-only"},
                            {"ip": "not-an-ip", "cn": "shared-bad-ip"},
                            {"ip": "2001:db8::1", "cn": "shared-ipv6"},
                            {"ip": "203.0.113.10", "cn": "shared-good"},
                        ],
                        "ovpnudp": [
                            {"ip": "203.0.113.2", "cn": "shared-bad-ip"},
                            {"ip": "203.0.113.3", "cn": "shared-ipv6"},
                            {"ip": "203.0.113.11", "cn": "shared-good"},
                        ],
                    },
                }
            ]
        }
        self.assertEqual(
            vpn._select_pia_wireguard_server(server_list, "AU Sydney"),
            {"ip": "203.0.113.10", "cn": "shared-good"},
        )

        invalid_lists: list[tuple[dict[str, object], str]] = [
            ({"regions": "bad"}, "AU Sydney"),
            ({"regions": []}, "AU Sydney"),
            (
                {
                    "regions": [
                        {"name": "AU Sydney", "port_forward": True, "servers": {}},
                        {"name": "AU Sydney", "port_forward": True, "servers": {}},
                    ]
                },
                "AU Sydney",
            ),
            (
                {"regions": [{"name": "US East", "port_forward": False, "servers": {}}]},
                "US East",
            ),
            (
                {"regions": [{"name": "AU Sydney", "port_forward": True, "servers": "bad"}]},
                "AU Sydney",
            ),
            (
                {"regions": [{"name": "AU Sydney", "port_forward": True, "servers": {"wg": []}}]},
                "AU Sydney",
            ),
            (
                {
                    "regions": [
                        {
                            "name": "AU Sydney",
                            "port_forward": True,
                            "servers": {
                                "wg": [{"ip": "203.0.113.1", "cn": "a"}],
                                "ovpnudp": [{"ip": "203.0.113.2", "cn": "b"}],
                            },
                        }
                    ]
                },
                "AU Sydney",
            ),
        ]
        for bad_list, region in invalid_lists:
            with self.assertRaises(RuntimeError):
                vpn._select_pia_wireguard_server(bad_list, region)

    def test_generate_wireguard_keypair_extracts_raw_keys_and_handles_errors(self):
        raw_priv = bytes(range(32))
        raw_pub = bytes(range(32, 64))
        fake_pem = b"-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n"
        priv_der = b"\x30\x2e" + b"\x00" * 14 + raw_priv
        pub_der = b"\x30\x2a" + b"\x00" * 10 + raw_pub

        run_calls: list[tuple[list[str], bytes | None]] = []

        def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[bytes]:
            run_calls.append((cmd, kwargs.get("input")))
            if "genpkey" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=fake_pem, stderr=b"")
            if "-pubout" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=pub_der, stderr=b"")
            return subprocess.CompletedProcess(cmd, 0, stdout=priv_der, stderr=b"")

        with mock.patch("lib.vpn.subprocess.run", side_effect=fake_run):
            priv_b64, pub_b64 = vpn._generate_wireguard_keypair()

        self.assertEqual(base64.b64decode(priv_b64), raw_priv)
        self.assertEqual(base64.b64decode(pub_b64), raw_pub)
        # Private PEM is piped via stdin rather than passed on the command line or disk.
        self.assertEqual(run_calls[1][1], fake_pem)
        self.assertEqual(run_calls[2][1], fake_pem)

        with (
            mock.patch("lib.vpn.subprocess.run", side_effect=FileNotFoundError),
            self.assertRaisesRegex(RuntimeError, "OpenSSL"),
        ):
            vpn._generate_wireguard_keypair()

        with (
            mock.patch(
                "lib.vpn.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["openssl"]),
            ),
            self.assertRaisesRegex(RuntimeError, "keypair"),
        ):
            vpn._generate_wireguard_keypair()

        short_result = subprocess.CompletedProcess(["openssl"], 0, stdout=b"short", stderr=b"")
        with (
            mock.patch("lib.vpn.subprocess.run", return_value=short_result),
            self.assertRaisesRegex(RuntimeError, "invalid"),
        ):
            vpn._generate_wireguard_keypair()

    def test_get_pia_token_authenticates_retries_and_handles_errors(self):
        captured_requests: list[object] = []
        ok_response = mock.MagicMock()
        ok_response.__enter__.return_value = ok_response
        ok_response.read.return_value = json.dumps({"token": "tok-123"}).encode("utf-8")

        def fake_urlopen(req, timeout=0):
            captured_requests.append(req)
            if len(captured_requests) == 1:
                raise urllib.error.HTTPError(vpn.PIA_TOKEN_URL, 429, "Too Many", {}, None)
            return ok_response

        with (
            mock.patch("lib.vpn.urllib.request.urlopen", side_effect=fake_urlopen),
            mock.patch("lib.vpn.time.sleep") as sleep_mock,
        ):
            token = vpn._get_pia_token("p1234567", "s3cr3t")

        self.assertEqual(token, "tok-123")
        sleep_mock.assert_called_once_with(1)
        self.assertEqual(len(captured_requests), 2)
        req_body = captured_requests[0].data.decode("utf-8")
        self.assertIn('name="username"\r\n\r\np1234567\r\n', req_body)
        self.assertIn('name="password"\r\n\r\ns3cr3t\r\n', req_body)

        # Non-retryable HTTP error fails immediately without sleeping.
        with (
            mock.patch(
                "lib.vpn.urllib.request.urlopen",
                side_effect=urllib.error.HTTPError(
                    vpn.PIA_TOKEN_URL, 401, "Unauthorized", {}, None
                ),
            ),
            mock.patch("lib.vpn.time.sleep") as sleep_401,
            self.assertRaisesRegex(RuntimeError, "HTTP 401"),
        ):
            vpn._get_pia_token("p1234567", "wrong")
        sleep_401.assert_not_called()

        # Retryable error on both attempts fails after one retry.
        with (
            mock.patch(
                "lib.vpn.urllib.request.urlopen",
                side_effect=urllib.error.HTTPError(vpn.PIA_TOKEN_URL, 503, "Busy", {}, None),
            ),
            mock.patch("lib.vpn.time.sleep") as sleep_503,
            self.assertRaisesRegex(RuntimeError, "HTTP 503"),
        ):
            vpn._get_pia_token("p1234567", "s3cr3t")
        sleep_503.assert_called_once_with(1)

        with (
            mock.patch("lib.vpn.urllib.request.urlopen", side_effect=OSError("reset")),
            self.assertRaises(RuntimeError),
        ):
            vpn._get_pia_token("p1234567", "s3cr3t")

        empty_tok_resp = mock.MagicMock()
        empty_tok_resp.__enter__.return_value = empty_tok_resp
        empty_tok_resp.read.return_value = json.dumps({"status": "ok"}).encode("utf-8")
        with (
            mock.patch("lib.vpn.urllib.request.urlopen", return_value=empty_tok_resp),
            self.assertRaisesRegex(RuntimeError, "token"),
        ):
            vpn._get_pia_token("p1234567", "s3cr3t")

    def test_pinned_pia_https_connection_binds_ip_and_verifies_hostname(self):
        raw_sock = mock.MagicMock()
        tls_sock = mock.MagicMock()
        context = mock.MagicMock()
        context.wrap_socket.return_value = tls_sock

        conn = vpn._PinnedPiaHTTPSConnection("Server-11118-11a", "220.158.199.151", context)
        with mock.patch("lib.vpn.socket.create_connection", return_value=raw_sock) as create_conn:
            conn.connect()

        create_conn.assert_called_once_with(("220.158.199.151", 1337), timeout=20.0)
        context.wrap_socket.assert_called_once_with(raw_sock, server_hostname="Server-11118-11a")
        self.assertIs(conn.sock, tls_sock)

        # Closes raw socket if TLS handshake fails.
        failing_sock = mock.MagicMock()
        context.wrap_socket.side_effect = ssl.SSLError("bad cert")
        conn_fail = vpn._PinnedPiaHTTPSConnection("Server-11118-11a", "220.158.199.151", context)
        with (
            mock.patch("lib.vpn.socket.create_connection", return_value=failing_sock),
            self.assertRaises(ssl.SSLError),
        ):
            conn_fail.connect()
        failing_sock.close.assert_called_once_with()

    def test_register_pia_wireguard_key_sends_query_and_handles_errors(self):
        server = {"ip": "220.158.199.151", "cn": "Server-11118-11a"}
        fake_conn = mock.MagicMock()
        fake_resp = mock.MagicMock(status=200)
        fake_resp.read.return_value = json.dumps(
            {"status": "OK", "peer_ip": "10.6.112.145", "server_port": 1337}
        ).encode("utf-8")
        fake_conn.getresponse.return_value = fake_resp

        with (
            mock.patch.object(vpn, "_load_pia_ca_certificate", return_value="PEM-DATA"),
            mock.patch("lib.vpn.ssl.create_default_context", return_value="CTX") as create_ctx,
            mock.patch.object(vpn, "_PinnedPiaHTTPSConnection", return_value=fake_conn) as conn_cls,
        ):
            result = vpn._register_pia_wireguard_key(server, "tok+1", "pub/key=")

        self.assertEqual(result["status"], "OK")
        create_ctx.assert_called_once_with(cadata="PEM-DATA")
        conn_cls.assert_called_once_with("Server-11118-11a", "220.158.199.151", "CTX")
        fake_conn.request.assert_called_once_with("GET", "/addKey?pt=tok%2B1&pubkey=pub%2Fkey%3D")
        fake_conn.close.assert_called_once_with()

        # Non-200 HTTP status
        bad_status_conn = mock.MagicMock()
        bad_status_conn.getresponse.return_value = mock.MagicMock(status=401)
        with (
            mock.patch.object(vpn, "_load_pia_ca_certificate", return_value="PEM-DATA"),
            mock.patch("lib.vpn.ssl.create_default_context", return_value="CTX"),
            mock.patch.object(vpn, "_PinnedPiaHTTPSConnection", return_value=bad_status_conn),
            self.assertRaisesRegex(RuntimeError, "HTTP 401"),
        ):
            vpn._register_pia_wireguard_key(server, "tok", "pub")
        bad_status_conn.close.assert_called_once_with()

        # HTTPException / OSError
        err_conn = mock.MagicMock()
        err_conn.request.side_effect = http.client.HTTPException("boom")
        with (
            mock.patch.object(vpn, "_load_pia_ca_certificate", return_value="PEM-DATA"),
            mock.patch("lib.vpn.ssl.create_default_context", return_value="CTX"),
            mock.patch.object(vpn, "_PinnedPiaHTTPSConnection", return_value=err_conn),
            self.assertRaises(RuntimeError),
        ):
            vpn._register_pia_wireguard_key(server, "tok", "pub")
        err_conn.close.assert_called_once_with()

        # Non-OK status in JSON response
        rejected_conn = mock.MagicMock()
        rejected_resp = mock.MagicMock(status=200)
        rejected_resp.read.return_value = json.dumps({"status": "ERROR"}).encode("utf-8")
        rejected_conn.getresponse.return_value = rejected_resp
        with (
            mock.patch.object(vpn, "_load_pia_ca_certificate", return_value="PEM-DATA"),
            mock.patch("lib.vpn.ssl.create_default_context", return_value="CTX"),
            mock.patch.object(vpn, "_PinnedPiaHTTPSConnection", return_value=rejected_conn),
            self.assertRaisesRegex(RuntimeError, "rejected"),
        ):
            vpn._register_pia_wireguard_key(server, "tok", "pub")
        rejected_conn.close.assert_called_once_with()

    def test_write_pia_wireguard_env_replaces_existing_region_and_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            env_file.write_text(
                "# PIA_WG_REGION=AU Sydney\n"
                "# PIA_WG_REGION=Duplicate Old\n"
                "# Custom note\n"
                "HTTPPROXY_USER=mediabox\n"
                "HTTPPROXY_PASSWORD=proxy-secret\n"
                "SERVER_NAMES=Old-Server\n"
                "SERVER_NAMES=Duplicate-Server\n"
                "WIREGUARD_ENDPOINT_IP=198.51.100.1\n"
                "WIREGUARD_PRIVATE_KEY=old-priv\n",
                encoding="utf-8",
            )
            os.chmod(env_file, 0o644)

            vpn._write_pia_wireguard_env(
                env_file,
                "Switzerland",
                {
                    "SERVER_NAMES": "New-Server",
                    "WIREGUARD_ENDPOINT_IP": "203.0.113.5",
                    "WIREGUARD_PRIVATE_KEY": "new-priv",
                    "WIREGUARD_ADDRESSES": "10.6.1.2/32",
                },
            )

            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
            lines = env_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                [ln for ln in lines if ln.startswith("# PIA_WG_REGION=")],
                ["# PIA_WG_REGION=Switzerland"],
            )
            self.assertIn("# Custom note", lines)
            self.assertIn("HTTPPROXY_USER=mediabox", lines)
            self.assertIn("HTTPPROXY_PASSWORD=proxy-secret", lines)
            self.assertEqual(
                [ln for ln in lines if ln.startswith("SERVER_NAMES=")], ["SERVER_NAMES=New-Server"]
            )
            self.assertIn("WIREGUARD_ENDPOINT_IP=203.0.113.5", lines)
            self.assertIn("WIREGUARD_PRIVATE_KEY=new-priv", lines)
            self.assertIn("WIREGUARD_ADDRESSES=10.6.1.2/32", lines)

            # Rejects missing file and symlinks.
            with self.assertRaises(RuntimeError):
                vpn._write_pia_wireguard_env(root / "missing.env", "Switzerland", {})

            external = root / "external.txt"
            external.write_text("keep\n", encoding="utf-8")
            link = root / "link.env"
            link.symlink_to(external)
            with self.assertRaises(RuntimeError):
                vpn._write_pia_wireguard_env(link, "Switzerland", {})
            self.assertEqual(external.read_text(encoding="utf-8"), "keep\n")

    def test_pia_wireguard_config_matches_handles_missing_and_non_regular_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp) / "gluetun"
            gdir.mkdir()
            self.assertFalse(vpn.pia_wireguard_config_matches(gdir, "AU Sydney"))

            target = Path(tmp) / "other.env"
            target.write_text("# PIA_WG_REGION=AU Sydney\n", encoding="utf-8")
            (gdir / ".env").symlink_to(target)
            with self.assertRaises(RuntimeError):
                vpn.pia_wireguard_config_matches(gdir, "AU Sydney")

    def test_configure_pia_wireguard_validates_inputs_and_api_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp) / "gluetun"
            gdir.mkdir()

            with self.assertRaises(RuntimeError):
                vpn.configure_pia_wireguard(gdir, "", "pass", "AU Sydney")
            with self.assertRaises(ValueError):
                vpn.configure_pia_wireguard(gdir, "user", "pass", "Switzerland,Netherlands")
            with self.assertRaises(ValueError):
                vpn.configure_pia_wireguard(gdir, "user", "pass", "AU $HOME")
            with self.assertRaises(RuntimeError):
                vpn.configure_pia_wireguard(gdir, "user", "pass", "AU Sydney")

            env_file = gdir / ".env"
            env_file.write_text("HTTPPROXY_USER=mediabox\n", encoding="utf-8")

            server_list = {
                "regions": [
                    {
                        "name": "AU Sydney",
                        "port_forward": True,
                        "servers": {
                            "wg": [{"ip": "220.158.199.151", "cn": "Server-1"}],
                            "ovpnudp": [{"ip": "220.158.199.213", "cn": "Server-1"}],
                        },
                    }
                ]
            }
            valid_key = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # gitleaks:allow
            bad_results: list[dict[str, object]] = [
                {"status": "OK", "server_key": valid_key, "server_port": 1337},
                {
                    "status": "OK",
                    "peer_ip": "10.6.1.2",
                    "server_key": valid_key,
                    "server_port": True,
                },
                {
                    "status": "OK",
                    "peer_ip": "not-an-ip",
                    "server_key": valid_key,
                    "server_port": 1337,
                },
                {
                    "status": "OK",
                    "peer_ip": "2001:db8::1",
                    "server_key": valid_key,
                    "server_port": 1337,
                },
                {
                    "status": "OK",
                    "peer_ip": "10.6.1.2",
                    "server_key": "not-base64!",
                    "server_port": 1337,
                },
                {"status": "OK", "peer_ip": "10.6.1.2", "server_key": "AAAA", "server_port": 1337},
                {
                    "status": "OK",
                    "peer_ip": "10.6.1.2",
                    "server_key": valid_key,
                    "server_port": 70000,
                },
            ]
            for bad_result in bad_results:
                with (
                    mock.patch.object(vpn, "_fetch_pia_server_list", return_value=server_list),
                    mock.patch.object(vpn, "_get_pia_token", return_value="tok"),
                    mock.patch.object(
                        vpn, "_generate_wireguard_keypair", return_value=("priv", "pub")
                    ),
                    mock.patch.object(vpn, "_register_pia_wireguard_key", return_value=bad_result),
                    self.assertRaises(RuntimeError),
                ):
                    vpn.configure_pia_wireguard(gdir, "user", "pass", "AU Sydney")

            # Unwritable gluetun directory rejected before calling PIA API.
            os.chmod(gdir, 0o500)
            try:
                with self.assertRaises(RuntimeError):
                    vpn.configure_pia_wireguard(gdir, "user", "pass", "AU Sydney")
            finally:
                os.chmod(gdir, 0o700)

    def test_configure_pia_wireguard_falls_back_across_endpoints_and_rotates_current_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp) / "gluetun"
            gdir.mkdir()
            env_file = gdir / ".env"
            initial_env = (
                "# PIA_WG_REGION=AU Sydney\n"
                "HTTPPROXY_USER=mediabox\n"
                "HTTPPROXY_PASSWORD=proxy-secret\n"
                "SERVER_NAMES=Server-A\n"
                "WIREGUARD_ENDPOINT_IP=203.0.113.1\n"
            )
            env_file.write_text(initial_env, encoding="utf-8")

            server_a = {"ip": "203.0.113.1", "cn": "Server-A"}
            server_b = {"ip": "203.0.113.2", "cn": "Server-B"}
            server_c = {"ip": "203.0.113.3", "cn": "Server-C"}
            server_list = {
                "regions": [
                    {
                        "name": "AU Sydney",
                        "port_forward": True,
                        "servers": {
                            "wg": [server_a, server_b, server_c],
                            "ovpnudp": [
                                {"ip": "198.51.100.1", "cn": "Server-A"},
                                {"ip": "198.51.100.2", "cn": "Server-B"},
                                {"ip": "198.51.100.3", "cn": "Server-C"},
                            ],
                        },
                    }
                ]
            }
            ok_result = {
                "status": "OK",
                "peer_ip": "10.6.112.145",
                "server_key": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",  # gitleaks:allow
                "server_port": 1337,
            }

            attempted: list[str] = []

            def register_side_effect(server: dict[str, str], _tok: str, _pub: str):
                attempted.append(server["cn"])
                if server["cn"] == "Server-B":
                    raise RuntimeError("Server-B timeout")
                return ok_result

            with (
                mock.patch.object(vpn, "_fetch_pia_server_list", return_value=server_list),
                mock.patch.object(vpn, "_get_pia_token", return_value="tok"),
                mock.patch.object(
                    vpn, "_generate_wireguard_keypair", return_value=("priv-key", "pub-key")
                ),
                mock.patch.object(
                    vpn, "_register_pia_wireguard_key", side_effect=register_side_effect
                ),
            ):
                vpn.configure_pia_wireguard(gdir, "p1234567", "pia-secret", "AU Sydney")

            # Rotates the previously active Server-A to the end, tries Server-B, falls back to C.
            self.assertEqual(attempted, ["Server-B", "Server-C"])
            text = env_file.read_text(encoding="utf-8")
            self.assertIn("SERVER_NAMES=Server-C\n", text)
            self.assertIn("WIREGUARD_ENDPOINT_IP=203.0.113.3\n", text)

            # When all endpoints fail, leaves existing gluetun/.env untouched and raises.
            before_fail = env_file.read_text(encoding="utf-8")
            failed_attempts: list[str] = []

            def always_fail(server: dict[str, str], _tok: str, _pub: str):
                failed_attempts.append(server["cn"])
                raise RuntimeError(f"{server['cn']} unreachable")

            with (
                mock.patch.object(vpn, "_fetch_pia_server_list", return_value=server_list),
                mock.patch.object(vpn, "_get_pia_token", return_value="tok"),
                mock.patch.object(
                    vpn, "_generate_wireguard_keypair", return_value=("priv-key", "pub-key")
                ),
                mock.patch.object(vpn, "_register_pia_wireguard_key", side_effect=always_fail),
                self.assertRaisesRegex(RuntimeError, "Server-C unreachable"),
            ):
                vpn.configure_pia_wireguard(gdir, "p1234567", "pia-secret", "AU Sydney")

            self.assertEqual(failed_attempts, ["Server-A", "Server-B", "Server-C"])
            self.assertEqual(env_file.read_text(encoding="utf-8"), before_fail)

    def test_writes_selected_pia_wireguard_config_and_preserves_proxy_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = Path(tmp) / "gluetun"
            gdir.mkdir()
            env_file = gdir / ".env"
            env_file.write_text(
                "HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=proxy-secret\n",
                encoding="utf-8",
            )
            os.chmod(env_file, 0o644)
            server = {"ip": "220.158.199.151", "cn": "Server-11118-11a"}
            server_list = {
                "regions": [
                    {
                        "name": "AU Sydney",
                        "port_forward": True,
                        "servers": {
                            "wg": [server],
                            "ovpnudp": [{"ip": "220.158.199.213", "cn": "Server-11118-11a"}],
                        },
                    }
                ]
            }
            api_result = {
                "status": "OK",
                "peer_ip": "10.6.112.145",
                "server_key": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",  # gitleaks:allow
                "server_port": 1337,
            }

            with (
                mock.patch.object(vpn, "_fetch_pia_server_list", return_value=server_list),
                mock.patch.object(vpn, "_get_pia_token", return_value="temporary-token"),
                mock.patch.object(
                    vpn,
                    "_generate_wireguard_keypair",
                    return_value=("private-key", "public-key"),
                ),
                mock.patch.object(
                    vpn,
                    "_register_pia_wireguard_key",
                    return_value=api_result,
                ) as register,
            ):
                vpn.configure_pia_wireguard(gdir, "p1234567", "pia-secret", "AU Sydney")

            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
            env = dict(
                line.split("=", 1)
                for line in env_file.read_text(encoding="utf-8").splitlines()
                if "=" in line and not line.startswith("#")
            )
            self.assertEqual(env["HTTPPROXY_USER"], "mediabox")
            self.assertEqual(env["HTTPPROXY_PASSWORD"], "proxy-secret")
            self.assertEqual(env["WIREGUARD_ENDPOINT_IP"], server["ip"])
            self.assertEqual(env["WIREGUARD_ENDPOINT_PORT"], "1337")
            self.assertEqual(env["WIREGUARD_PUBLIC_KEY"], api_result["server_key"])
            self.assertEqual(env["WIREGUARD_PRIVATE_KEY"], "private-key")
            self.assertEqual(env["WIREGUARD_ADDRESSES"], "10.6.112.145/32")
            self.assertEqual(env["SERVER_NAMES"], server["cn"])
            self.assertIn("# PIA_WG_REGION=AU Sydney", env_file.read_text(encoding="utf-8"))
            register.assert_called_once_with(server, "temporary-token", "public-key")
            self.assertTrue(vpn.pia_wireguard_config_matches(gdir, "AU Sydney"))
            self.assertFalse(vpn.pia_wireguard_config_matches(gdir, "Switzerland"))

            env_file.write_text(
                env_file.read_text(encoding="utf-8").replace(
                    "WIREGUARD_PRIVATE_KEY=private-key\n", "WIREGUARD_PRIVATE_KEY=\n"
                ),
                encoding="utf-8",
            )
            self.assertFalse(vpn.pia_wireguard_config_matches(gdir, "AU Sydney"))


class TestSelectVpnRegion(unittest.TestCase):
    def test_pia_pf_regions_match_gluetun_names(self):
        for expected in ("JP Tokyo", "DE Berlin", "DE Frankfurt", "SE Stockholm"):
            self.assertIn(expected, vpn.PIA_PF_REGIONS)
        for invalid in ("Japan", "Germany", "Sweden"):
            self.assertNotIn(invalid, vpn.PIA_PF_REGIONS)

    def test_numbered_and_leading_zero_choices(self):
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("1\n"), io.StringIO()),
            "AU Adelaide",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("08\n"), io.StringIO()),
            "JP Tokyo",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("09\n"), io.StringIO()),
            "CA Toronto",
        )
        self.assertEqual(
            vpn.select_vpn_region(io.StringIO("010\n"), io.StringIO()),
            "CA Montreal",
        )

    def test_custom_region_rejects_lists_and_unsafe_chars(self):
        output = io.StringIO()
        self.assertEqual(
            vpn.select_vpn_region(
                io.StringIO("custom\n  Switzerland  \n"),
                output,
            ),
            "Switzerland",
        )
        for bad in ("AU Sydney #comment", "AU $HOME", "'AU Sydney'", '"AU Sydney"', "AU `id`"):
            result = vpn.select_vpn_region(
                io.StringIO(f"custom\n{bad}\nc\n"),
                io.StringIO(),
            )
            self.assertIsNone(result, f"Expected unsafe input {bad!r} to be rejected")

    def test_custom_region_rejects_multiple_regions_for_wireguard(self):
        out = io.StringIO()
        self.assertIsNone(
            vpn.select_vpn_region(
                io.StringIO("custom\nSwitzerland,Netherlands\nc\n"),
                out,
            )
        )
        self.assertIn("one PIA region", out.getvalue())

    def test_cancel_and_eof_return_none(self):
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("c\n"), io.StringIO()))
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("C\n"), io.StringIO()))
        self.assertIsNone(vpn.select_vpn_region(io.StringIO(""), io.StringIO()))

    def test_non_ascii_digits_do_not_raise(self):
        # Unicode superscript '²' passes str.isdigit() but fails decimal int(..., 10).
        out = io.StringIO()
        self.assertIsNone(vpn.select_vpn_region(io.StringIO("²\nc\n"), out))
        self.assertIn("'²' is not a valid option.", out.getvalue())


class TestWaitForFile(unittest.TestCase):
    def test_wait_for_file_present_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "present.conf"
            existing.write_text("ok", encoding="utf-8")
            self.assertTrue(vpn.wait_for_file(existing, timeout=1.0, poll_interval=0.05))
            self.assertFalse(
                vpn.wait_for_file(Path(tmp) / "missing.conf", timeout=0.1, poll_interval=0.02)
            )


if __name__ == "__main__":
    unittest.main()
