"""Unit tests for lib.lazylibrarian config.ini API setup and readiness polling."""

from __future__ import annotations

import errno
import http.client
import os
import re
import signal
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from lib import lazylibrarian as ll_lib


class _FakeResponse:
    """Minimal HTTP response context manager for mocked LazyLibrarian API calls."""

    def __init__(self, body: bytes | str, status: int = 200) -> None:
        self.status = status
        self._raw = body.encode("utf-8") if isinstance(body, str) else body

    def read(self, size: int = -1) -> bytes:
        return self._raw if size is None or size < 0 else self._raw[:size]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestLazyLibrarian(unittest.TestCase):
    """Tests for LazyLibrarian config.ini API parsing, patching, guards, and readiness."""

    def test_parse_and_read_lazylibrarian_api_state(self) -> None:
        # Fresh [API] section with disabled flag and empty key should be enabled.
        fresh = "[API]\napi_enabled = False\napi_key =\n"
        state = ll_lib.parse_lazylibrarian_api_state(fresh)
        self.assertIsNone(state.api_key)
        self.assertTrue(state.needs_enable)
        self.assertFalse(state.user_disabled)

        # Enabled [API] with valid key is ready for use.
        enabled = "[API]\n# comment\napi_enabled = True\napi_key = deadbeef0123456789\n"
        state = ll_lib.parse_lazylibrarian_api_state(enabled)
        self.assertEqual(state.api_key, "deadbeef0123456789")
        self.assertFalse(state.needs_enable)
        self.assertFalse(state.user_disabled)

        # Disabled [API] with an existing key means the user explicitly disabled it.
        disabled = "[API]\n; comment\napi_enabled = False\napi_key = deadbeef0123456789\n"
        state = ll_lib.parse_lazylibrarian_api_state(disabled)
        self.assertIsNone(state.api_key)
        self.assertFalse(state.needs_enable)
        self.assertTrue(state.user_disabled)

        # Enabled [API] with empty key still needs key generation.
        empty_key = "[API]\napi_enabled = True\napi_key =\n"
        state = ll_lib.parse_lazylibrarian_api_state(empty_key)
        self.assertIsNone(state.api_key)
        self.assertTrue(state.needs_enable)
        self.assertFalse(state.user_disabled)

        # Missing api_enabled with an existing key should be enabled without losing key.
        missing_flag = "[API]\napi_key = deadbeef0123456789\n"
        state = ll_lib.parse_lazylibrarian_api_state(missing_flag)
        self.assertIsNone(state.api_key)
        self.assertTrue(state.needs_enable)
        self.assertFalse(state.user_disabled)

        # Legacy [General] section fallback when [API] is absent.
        legacy = "[General]\napi_enabled = 1\napi_key = legacykey123\n"
        state = ll_lib.parse_lazylibrarian_api_state(legacy)
        self.assertEqual(state.api_key, "legacykey123")
        self.assertFalse(state.needs_enable)
        self.assertFalse(state.user_disabled)

        # Quoted API keys and comments are supported; read helper reads regular files.
        quoted = '[API]\napi_enabled = True\napi_key = "abc123"\n'
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.ini"
            cfg.write_text(quoted, encoding="utf-8")
            file_state = ll_lib.read_lazylibrarian_api_state(cfg)
            self.assertEqual(file_state.api_key, "abc123")
            self.assertFalse(file_state.needs_enable)
            self.assertFalse(file_state.user_disabled)

        # Invalid keys with whitespace or control chars raise ValueError without leaking secret.
        for bad_key in ("secret with space", "secret\x1b[31m"):
            with self.subTest(bad_key=bad_key):
                with self.assertRaises(ValueError) as ctx:
                    ll_lib.parse_lazylibrarian_api_state(
                        f"[API]\napi_enabled = True\napi_key = {bad_key}\n"
                    )
                self.assertNotIn("secret", str(ctx.exception))

    def test_enable_lazylibrarian_api_in_config_patches_in_place_and_preserves_formatting(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Fresh [API] section gets enabled with a 32-char lowercase hex key and is idempotent.
            fresh_cfg = base / "fresh.ini"
            fresh_cfg.write_text(
                "[General]\n"
                "# keep general comment\n"
                "http_port = 5299\n"
                "\n"
                "[API]\n"
                "; keep api comment\n"
                "api_enabled = False\n"
                "api_key =\n"
                "api_ro_key =\n",
                encoding="utf-8",
            )
            key, changed = ll_lib.enable_lazylibrarian_api_in_config(fresh_cfg)
            self.assertTrue(changed)
            assert key is not None
            self.assertRegex(key, re.compile(r"^[0-9a-f]{32}$"))
            patched = fresh_cfg.read_text(encoding="utf-8")
            self.assertIn("# keep general comment", patched)
            self.assertIn("; keep api comment", patched)
            self.assertIn("http_port = 5299", patched)
            self.assertIn("api_enabled = True", patched)
            self.assertIn(f"api_key = {key}", patched)
            self.assertIn("api_ro_key =", patched)

            key2, changed2 = ll_lib.enable_lazylibrarian_api_in_config(fresh_cfg)
            self.assertFalse(changed2)
            self.assertEqual(key2, key)
            self.assertEqual(fresh_cfg.read_text(encoding="utf-8"), patched)

            # 2. Legacy [General] section is updated in place without adding a duplicate [API].
            legacy_cfg = base / "legacy.ini"
            legacy_cfg.write_text(
                "[General]\napi_enabled = 0\napi_key =\nhttp_port = 5299\n",
                encoding="utf-8",
            )
            legacy_key, legacy_changed = ll_lib.enable_lazylibrarian_api_in_config(legacy_cfg)
            self.assertTrue(legacy_changed)
            assert legacy_key is not None
            self.assertRegex(legacy_key, re.compile(r"^[0-9a-f]{32}$"))
            legacy_text = legacy_cfg.read_text(encoding="utf-8")
            self.assertNotIn("[API]", legacy_text)
            self.assertIn("api_enabled = True", legacy_text)
            self.assertIn(f"api_key = {legacy_key}", legacy_text)

            # 3. Config without [API] or [General] API keys appends [API] cleanly at EOF.
            bare_cfg = base / "bare.ini"
            bare_cfg.write_text("[General]\nhttp_port = 5299", encoding="utf-8")
            bare_key, bare_changed = ll_lib.enable_lazylibrarian_api_in_config(bare_cfg)
            self.assertTrue(bare_changed)
            assert bare_key is not None
            self.assertRegex(bare_key, re.compile(r"^[0-9a-f]{32}$"))
            bare_text = bare_cfg.read_text(encoding="utf-8")
            self.assertIn("\n[API]\n", bare_text)
            self.assertIn("api_enabled = True", bare_text)
            self.assertIn(f"api_key = {bare_key}", bare_text)

            # 4. User-disabled API (explicit False + existing key) is left untouched.
            disabled_cfg = base / "disabled.ini"
            disabled_text = "[API]\napi_enabled = False\napi_key = keepthiskey\n"
            disabled_cfg.write_text(disabled_text, encoding="utf-8")
            dis_key, dis_changed = ll_lib.enable_lazylibrarian_api_in_config(disabled_cfg)
            self.assertIsNone(dis_key)
            self.assertFalse(dis_changed)
            self.assertEqual(disabled_cfg.read_text(encoding="utf-8"), disabled_text)

            # 5. Missing api_enabled preserves an existing api_key.
            omitted_cfg = base / "omitted.ini"
            omitted_raw = "[API]\napi_key = existingkey123\n"  # gitleaks:allow
            omitted_cfg.write_text(omitted_raw, encoding="utf-8")
            om_key, om_changed = ll_lib.enable_lazylibrarian_api_in_config(omitted_cfg)
            self.assertTrue(om_changed)
            self.assertEqual(om_key, "existingkey123")  # gitleaks:allow
            om_text = omitted_cfg.read_text(encoding="utf-8")
            self.assertIn("api_enabled = True", om_text)
            self.assertIn("api_key = existingkey123", om_text)  # gitleaks:allow

    def test_read_and_enable_refuse_symlinks_and_oversized_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real_dir = base / "real"
            real_dir.mkdir()
            real_cfg = real_dir / "config.ini"
            real_cfg.write_text("[API]\napi_enabled = False\napi_key =\n", encoding="utf-8")

            link_cfg = base / "config.ini"
            link_cfg.symlink_to(real_cfg)
            with self.assertRaises(RuntimeError):
                ll_lib.read_lazylibrarian_api_state(link_cfg)
            with self.assertRaises(RuntimeError):
                ll_lib.enable_lazylibrarian_api_in_config(link_cfg)

            link_dir = base / "linkdir"
            link_dir.symlink_to(real_dir, target_is_directory=True)
            with self.assertRaises(RuntimeError):
                ll_lib.read_lazylibrarian_api_state(link_dir / "config.ini")
            with self.assertRaises(RuntimeError):
                ll_lib.enable_lazylibrarian_api_in_config(link_dir / "config.ini")

            big_cfg = base / "big.ini"
            with big_cfg.open("wb") as handle:
                handle.write(b"a" * (ll_lib.MAX_CONFIG_BYTES + 1))
            os.chmod(big_cfg, 0o600)
            with self.assertRaises(RuntimeError):
                ll_lib.read_lazylibrarian_api_state(big_cfg)
            with self.assertRaises(RuntimeError):
                ll_lib.enable_lazylibrarian_api_in_config(big_cfg)

    def test_wait_for_lazylibrarian_ready(self) -> None:
        seen_urls: list[str] = []
        calls = 0

        def fake_flaky(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal calls
            _ = timeout
            seen_urls.append(req.full_url)
            calls += 1
            if calls == 1:
                raise OSError("starting")
            return _FakeResponse('{"version": "abc123"}', status=200)

        with (
            mock.patch("lib.lazylibrarian._open_lazylibrarian_request", side_effect=fake_flaky),
            mock.patch("lib.lazylibrarian.time.sleep") as sleep_mock,
        ):
            self.assertTrue(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=5.0, interval=0.1
                )
            )
        self.assertEqual(calls, 2)
        sleep_mock.assert_called_once()
        parsed = urllib.parse.urlsplit(seen_urls[-1])
        self.assertEqual(parsed.path, "/api")
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(params.get("apikey"), ["ll-key"])
        self.assertEqual(params.get("cmd"), ["getVersion"])

        # HTTP 401/403 and auth/disabled plain-text 200 responses fail fast on the first call.
        for code in (401, 403):
            with self.subTest(http_code=code):
                http_err = urllib.error.HTTPError(
                    "http://192.0.2.10:5299/api",
                    code,
                    "err",
                    http.client.HTTPMessage(),
                    None,
                )
                with (
                    mock.patch(
                        "lib.lazylibrarian._open_lazylibrarian_request",
                        side_effect=http_err,
                    ) as open_mock,
                    mock.patch("lib.lazylibrarian.time.sleep") as sleep_fast,
                ):
                    self.assertFalse(
                        ll_lib.wait_for_lazylibrarian_ready(
                            "http://192.0.2.10:5299", "ll-key", timeout=5.0, interval=0.1
                        )
                    )
                self.assertEqual(open_mock.call_count, 1)
                sleep_fast.assert_not_called()

        for msg in ("Incorrect API key", "Missing api key", "API not enabled"):
            with self.subTest(body=msg):
                with (
                    mock.patch(
                        "lib.lazylibrarian._open_lazylibrarian_request",
                        return_value=_FakeResponse(msg, status=200),
                    ) as open_mock,
                    mock.patch("lib.lazylibrarian.time.sleep") as sleep_fast,
                ):
                    self.assertFalse(
                        ll_lib.wait_for_lazylibrarian_ready(
                            "http://192.0.2.10:5299", "ll-key", timeout=5.0, interval=0.1
                        )
                    )
                self.assertEqual(open_mock.call_count, 1)
                sleep_fast.assert_not_called()

        # Invalid URL or API key returns False immediately with zero network calls.
        with mock.patch("lib.lazylibrarian._open_lazylibrarian_request") as open_invalid:
            self.assertFalse(ll_lib.wait_for_lazylibrarian_ready("ftp://bad:5299", "ll-key"))
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready("http://192.0.2.10:5299", "bad key")
            )
            open_invalid.assert_not_called()

        # Redirects must be refused so the apikey query parameter is never forwarded.
        handler = ll_lib._NoRedirectHandler()
        req = urllib.request.Request("http://192.0.2.10:5299/api?cmd=getVersion")
        self.assertIsNone(
            handler.redirect_request(
                req, None, 302, "Found", http.client.HTTPMessage(), "http://evil.invalid/"
            )
        )

    def test_review_fixes_fifo_bom_duplicate_section_crlf_bounded_read_rollback_and_timeout(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # FIFO must fail immediately with RuntimeError instead of blocking os.open.
            fifo = base / "fifo.ini"
            os.mkfifo(fifo)

            def _alarm(_signum: int, _frame: object) -> None:
                raise TimeoutError("FIFO operation hung")

            prev_handler = signal.signal(signal.SIGALRM, _alarm)
            try:
                signal.alarm(1)
                with self.assertRaises(RuntimeError):
                    ll_lib.read_lazylibrarian_api_state(fifo)
                signal.alarm(1)
                with self.assertRaises(RuntimeError):
                    ll_lib.enable_lazylibrarian_api_in_config(fifo)
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, prev_handler)

            # UTF-8 BOM is preserved when patching in place without duplicating [API].
            bom_cfg = base / "bom.ini"
            bom_cfg.write_bytes(b"\xef\xbb\xbf[API]\napi_enabled = False\napi_key =\n")
            bom_key, bom_changed = ll_lib.enable_lazylibrarian_api_in_config(bom_cfg)
            self.assertTrue(bom_changed)
            assert bom_key is not None
            self.assertTrue(bom_cfg.read_bytes().startswith(b"\xef\xbb\xbf"))
            bom_text = bom_cfg.read_text(encoding="utf-8-sig")
            self.assertEqual(bom_text.count("[API]"), 1)
            self.assertIn(f"api_key = {bom_key}", bom_text)

            # Duplicate [API] sections raise ValueError without modifying the file.
            dup_cfg = base / "dup.ini"
            dup_raw = (
                "[API]\napi_enabled = False\napi_key = realkey\n\n"
                "[API]\napi_enabled = True\napi_key =\n"
            )
            dup_cfg.write_text(dup_raw, encoding="utf-8")
            with self.assertRaises(ValueError):
                ll_lib.read_lazylibrarian_api_state(dup_cfg)
            with self.assertRaises(ValueError):
                ll_lib.enable_lazylibrarian_api_in_config(dup_cfg)
            self.assertEqual(dup_cfg.read_text(encoding="utf-8"), dup_raw)

            # Duplicate legacy [General] sections also raise ValueError without modifying the file.
            dup_gen = base / "dup_gen.ini"
            dup_gen_raw = (
                "[General]\napi_enabled = False\napi_key = userkey\n\n"
                "[General]\napi_enabled = True\napi_key =\n"
            )
            dup_gen.write_text(dup_gen_raw, encoding="utf-8")
            with self.assertRaises(ValueError):
                ll_lib.read_lazylibrarian_api_state(dup_gen)
            with self.assertRaises(ValueError):
                ll_lib.enable_lazylibrarian_api_in_config(dup_gen)
            self.assertEqual(dup_gen.read_text(encoding="utf-8"), dup_gen_raw)

            # Inline-commented subsections exit [API] so their keys stay isolated.
            sub_cfg = base / "sub.ini"
            sub_raw = (
                "[API]\napi_enabled = False\napi_key =\n"
                "[[sub]] # comment\napi_enabled = True\napi_key = subsecret\n"
            )
            sub_cfg.write_text(sub_raw, encoding="utf-8")
            sub_state = ll_lib.read_lazylibrarian_api_state(sub_cfg)
            self.assertTrue(sub_state.needs_enable)
            self.assertIsNone(sub_state.api_key)
            sub_key, sub_changed = ll_lib.enable_lazylibrarian_api_in_config(sub_cfg)
            self.assertTrue(sub_changed)
            assert sub_key is not None
            sub_out = sub_cfg.read_text(encoding="utf-8")
            self.assertIn(f"api_key = {sub_key}\n", sub_out)
            self.assertIn("[[sub]] # comment\napi_enabled = True\napi_key = subsecret\n", sub_out)

            # CRLF line endings are preserved on both existing [API] and appended [API].
            crlf_cfg = base / "crlf.ini"
            crlf_cfg.write_bytes(
                b"[General]\r\nhttp_port = 5299\r\n[API]\r\napi_enabled = False\r\napi_key =\r\n"
            )
            ll_lib.enable_lazylibrarian_api_in_config(crlf_cfg)
            crlf_out = crlf_cfg.read_bytes()
            self.assertNotIn(b"\n", crlf_out.replace(b"\r\n", b""))

            crlf_bare = base / "crlf_bare.ini"
            crlf_bare.write_bytes(b"[General]\r\nhttp_port = 5299\r\n")
            ll_lib.enable_lazylibrarian_api_in_config(crlf_bare)
            crlf_bare_out = crlf_bare.read_bytes()
            self.assertNotIn(b"\n", crlf_bare_out.replace(b"\r\n", b""))
            self.assertIn(b"[API]\r\n", crlf_bare_out)

            # Standalone CR line endings are preserved without concatenating lines.
            cr_cfg = base / "cr.ini"
            cr_cfg.write_bytes(b"[API]\rapi_enabled = False\rapi_key =\r")
            cr_key, _cr_changed = ll_lib.enable_lazylibrarian_api_in_config(cr_cfg)
            assert cr_key is not None
            cr_out = cr_cfg.read_bytes()
            self.assertNotIn(b"\n", cr_out)
            self.assertIn(f"api_enabled = True\rapi_key = {cr_key}\r".encode(), cr_out)

            cr_bare = base / "cr_bare.ini"
            cr_bare.write_bytes(b"[General]\rhttp_port = 5299\r")
            cr_bare_key, _cr_bare_changed = ll_lib.enable_lazylibrarian_api_in_config(cr_bare)
            assert cr_bare_key is not None
            cr_bare_out = cr_bare.read_bytes()
            self.assertNotIn(b"\n", cr_bare_out)
            self.assertIn(
                f"[API]\rapi_enabled = True\rapi_key = {cr_bare_key}\r".encode(),
                cr_bare_out,
            )

            # Inline comment on [API] header is handled consistently.
            cmt_cfg = base / "cmt.ini"
            cmt_cfg.write_text(
                "[API] # api settings\napi_enabled = False\napi_key =\n",
                encoding="utf-8",
            )
            cmt_key, cmt_changed = ll_lib.enable_lazylibrarian_api_in_config(cmt_cfg)
            self.assertTrue(cmt_changed)
            assert cmt_key is not None
            cmt_text = cmt_cfg.read_text(encoding="utf-8")
            self.assertEqual(cmt_text.count("[API]"), 1)
            self.assertIn(f"api_key = {cmt_key}", cmt_text)

            # Mid-write ENOSPC restores original config.ini contents instead of truncating.
            rb_cfg = base / "rollback.ini"
            rb_raw = "[API]\napi_enabled = False\napi_key =\n"
            rb_cfg.write_text(rb_raw, encoding="utf-8")
            real_write = os.write
            write_calls = 0

            def failing_write(fd: int, data: bytes) -> int:
                nonlocal write_calls
                write_calls += 1
                if write_calls == 1:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return real_write(fd, data)

            with (
                mock.patch("lib.lazylibrarian.os.write", side_effect=failing_write),
                self.assertRaises(OSError),
            ):
                ll_lib.enable_lazylibrarian_api_in_config(rb_cfg)
            self.assertEqual(rb_cfg.read_text(encoding="utf-8"), rb_raw)

            # Persistent ENOSPC failing rollback surfaces rollback failure and truncation warning.
            rb_fail_cfg = base / "rollback_fail.ini"
            rb_fail_cfg.write_text(rb_raw, encoding="utf-8")
            with (
                mock.patch(
                    "lib.lazylibrarian.os.write",
                    side_effect=OSError(errno.ENOSPC, "No space left on device"),
                ),
                self.assertRaises(OSError) as rb_fail_ctx,
            ):
                ll_lib.enable_lazylibrarian_api_in_config(rb_fail_cfg)
            self.assertIn("rollback failed", str(rb_fail_ctx.exception).lower())
            self.assertIn("truncated", str(rb_fail_ctx.exception).lower())

        # wait_for_lazylibrarian_ready bounds resp.read(size) and rejects oversized responses.
        read_sizes: list[int] = []

        class _RecordingResponse(_FakeResponse):
            def read(self, size: int = -1) -> bytes:
                read_sizes.append(size)
                return super().read(size)

        oversized = '{"version": "' + ("x" * (ll_lib.MAX_READY_RESPONSE_BYTES + 100)) + '"}'
        with (
            mock.patch(
                "lib.lazylibrarian._open_lazylibrarian_request",
                return_value=_RecordingResponse(oversized, status=200),
            ),
            mock.patch("lib.lazylibrarian.time.sleep"),
        ):
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=0.05, interval=0.01
                )
            )
        self.assertTrue(read_sizes)
        self.assertGreater(read_sizes[0], 0)
        self.assertLessEqual(read_sizes[0], ll_lib.MAX_READY_RESPONSE_BYTES + 1)

        # Oversized 2xx responses carrying an auth-failure marker still fail fast on call 1.
        oversized_auth = "incorrect api key " + ("x" * (ll_lib.MAX_READY_RESPONSE_BYTES + 100))
        with (
            mock.patch(
                "lib.lazylibrarian._open_lazylibrarian_request",
                return_value=_FakeResponse(oversized_auth, status=200),
            ) as open_auth,
            mock.patch("lib.lazylibrarian.time.sleep") as sleep_auth,
        ):
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=5.0, interval=0.1
                )
            )
        self.assertEqual(open_auth.call_count, 1)
        sleep_auth.assert_not_called()

        # wait_for_lazylibrarian_ready clamps per-attempt timeout and rejects non-positive/NaN.
        seen_timeouts: list[float] = []

        def fake_wait(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            _ = req
            seen_timeouts.append(timeout)
            return _FakeResponse('{"version": "1.0"}', status=200)

        with mock.patch("lib.lazylibrarian._open_lazylibrarian_request", side_effect=fake_wait):
            self.assertTrue(
                ll_lib.wait_for_lazylibrarian_ready("http://192.0.2.10:5299", "ll-key", timeout=0.3)
            )
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready("http://192.0.2.10:5299", "ll-key", timeout=0.0)
            )
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=-1.0
                )
            )
        self.assertEqual(len(seen_timeouts), 1)
        self.assertLessEqual(seen_timeouts[0], 0.3)

        nan_calls = 0

        def guard_nan(req: urllib.request.Request, *, timeout: float) -> _FakeResponse:
            nonlocal nan_calls
            _ = (req, timeout)
            nan_calls += 1
            if nan_calls >= 2:
                raise AssertionError("wait_for_lazylibrarian_ready looped on NaN timeout")
            raise OSError("retry")

        with (
            mock.patch("lib.lazylibrarian._open_lazylibrarian_request", side_effect=guard_nan),
            mock.patch("lib.lazylibrarian.time.sleep"),
        ):
            self.assertFalse(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=float("nan"), interval=0.0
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
            return _FakeResponse('{"version": "1.0"}', status=200)

        with (
            mock.patch("lib.lazylibrarian._open_lazylibrarian_request", side_effect=fake_retry),
            mock.patch("lib.lazylibrarian.time.monotonic", side_effect=lambda: next(clock)),
            mock.patch("lib.lazylibrarian.time.sleep"),
        ):
            self.assertTrue(
                ll_lib.wait_for_lazylibrarian_ready(
                    "http://192.0.2.10:5299", "ll-key", timeout=0.3, interval=0.01
                )
            )
        self.assertEqual(len(retry_timeouts), 2)
        self.assertAlmostEqual(retry_timeouts[0], 0.3, places=5)
        self.assertLessEqual(retry_timeouts[1], 0.1 + 1e-6)


if __name__ == "__main__":
    unittest.main()
