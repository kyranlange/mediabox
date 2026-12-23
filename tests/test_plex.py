"""Unit tests for lib/plex.py (plex.direct TLS discovery and Tautulli SSL patching)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import plex


class TestPlexDirectDiscovery(unittest.TestCase):
    def test_format_plex_direct_url_validates_ip_and_hash(self):
        cert_hash = "0123456789abcdef0123456789abcdef"
        self.assertEqual(
            plex.format_plex_direct_url("192.168.1.50", cert_hash),
            f"https://192-168-1-50.{cert_hash}.plex.direct:32400",
        )
        # Uppercase hex is normalized to lowercase
        self.assertEqual(
            plex.format_plex_direct_url("10.0.0.5", "ABCDEF0123456789ABCDEF0123456789"),
            "https://10-0-0-5.abcdef0123456789abcdef0123456789.plex.direct:32400",
        )

        with self.assertRaises(ValueError):
            plex.format_plex_direct_url("not-an-ip", cert_hash)
        with self.assertRaises(ValueError):
            plex.format_plex_direct_url("192.168.1.50", "bad-hash.evil.com")
        with self.assertRaises(ValueError):
            plex.format_plex_direct_url("192.168.1.50", "short")

    def test_extract_plex_cert_hash_from_der(self):
        # X.509 DER embeds SAN DNSName as raw ASCII bytes (*.<hex>.plex.direct).
        der = b"\x30\x82\x01\x00\x82\x2e*.a1b2c3d4e5f60718293a4b5c6d7e8f90.plex.direct\x00"
        self.assertEqual(
            plex.extract_plex_cert_hash_from_der(der),
            "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        )
        self.assertIsNone(plex.extract_plex_cert_hash_from_der(b"\x30\x82*.example.com"))

    def test_read_plex_certificate_uuid_from_preferences_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = Path(tmp) / "Preferences.xml"
            prefs.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<Preferences ProcessedMachineIdentifier="aaaa" '
                'CertificateUUID="0123456789abcdef0123456789abcdef" />\n',
                encoding="utf-8",
            )
            self.assertEqual(
                plex.read_plex_certificate_uuid(prefs),
                "0123456789abcdef0123456789abcdef",
            )

            # Corrupt XML or missing file returns None safely
            prefs.write_text("<not-xml", encoding="utf-8")
            self.assertIsNone(plex.read_plex_certificate_uuid(prefs))
            self.assertIsNone(plex.read_plex_certificate_uuid(Path(tmp) / "missing.xml"))

    def test_discover_plex_url_prefers_live_tls_then_prefs_then_http_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = Path(tmp) / "Preferences.xml"
            prefs.write_text(
                '<Preferences CertificateUUID="11111111111111111111111111111111" />\n',
                encoding="utf-8",
            )

            with mock.patch(
                "lib.plex.probe_plex_cert_hash",
                return_value="22222222222222222222222222222222",
            ):
                self.assertEqual(
                    plex.discover_plex_url("192.168.1.50", prefs_path=prefs),
                    (
                        "https://192-168-1-50.22222222222222222222222222222222.plex.direct:32400",
                        True,
                    ),
                )

            with mock.patch("lib.plex.probe_plex_cert_hash", return_value=None):
                self.assertEqual(
                    plex.discover_plex_url("192.168.1.50", prefs_path=prefs),
                    (
                        "https://192-168-1-50.11111111111111111111111111111111.plex.direct:32400",
                        True,
                    ),
                )

            with mock.patch("lib.plex.probe_plex_cert_hash", return_value=None):
                self.assertEqual(
                    plex.discover_plex_url("192.168.1.50", prefs_path=Path(tmp) / "missing.xml"),
                    ("http://192.168.1.50:32400", False),
                )


class TestPatchTautulliPlexSsl(unittest.TestCase):
    def test_patches_pms_section_preserving_other_sections_and_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.ini"
            cfg.write_text(
                "# Tautulli config\n"
                "[General]\n"
                'http_host = "0.0.0.0"\n'
                "\n"
                "[PMS]\n"
                'pms_ip = "192.168.1.50"\n'
                "pms_port = 32400\n"
                "pms_ssl = 0\n"
                'pms_url = "http://192.168.1.50:32400"\n'
                "pms_url_manual = 0\n"
                "\n"
                "[Advanced]\n"
                "verify_ssl_cert = 1\n",
                encoding="utf-8",
            )
            plex_url = "https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400"

            changed = plex.patch_tautulli_plex_ssl(cfg, plex_url)
            self.assertTrue(changed)
            text = cfg.read_text(encoding="utf-8")
            self.assertIn("# Tautulli config", text)
            self.assertIn('http_host = "0.0.0.0"', text)
            self.assertIn("pms_ssl = 1", text)
            self.assertIn(f'pms_url = "{plex_url}"', text)
            self.assertIn("pms_url_manual = 0", text)
            self.assertIn("verify_ssl_cert = 1", text)

            # Second run with same URL is a no-op
            self.assertFalse(plex.patch_tautulli_plex_ssl(cfg, plex_url))

    def test_skips_http_url_and_rejects_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.ini"
            cfg.write_text("[PMS]\npms_ssl = 0\n", encoding="utf-8")
            self.assertFalse(plex.patch_tautulli_plex_ssl(cfg, "http://192.168.1.50:32400"))

            victim = Path(tmp) / "victim.ini"
            victim.write_text("keep\n", encoding="utf-8")
            link = Path(tmp) / "link.ini"
            link.symlink_to(victim)
            with self.assertRaises(RuntimeError):
                plex.patch_tautulli_plex_ssl(
                    link,
                    "https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400",
                )
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep\n")


if __name__ == "__main__":
    unittest.main()
