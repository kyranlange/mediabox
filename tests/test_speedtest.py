"""Tests for Speedtest Tracker API token provisioning."""

import subprocess
import unittest
from unittest import mock

from lib import speedtest


class TestCreateReadResultsToken(unittest.TestCase):
    def test_creates_token_as_service_user_with_read_results_only(self):
        calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, stdout="homepage_token\n", stderr="")

        with mock.patch("lib.speedtest.subprocess.run", side_effect=fake_run):
            token = speedtest.create_read_results_token("speedtest-tracker", 112, 113)

        self.assertEqual(token, "homepage_token")
        args, kwargs = calls[0]
        self.assertEqual(
            args[:8],
            [
                "docker",
                "exec",
                "--user",
                "112:113",
                "--workdir",
                "/app/www",
                "speedtest-tracker",
                "php",
            ],
        )
        self.assertEqual(args[8], "-r")
        self.assertIn("['results:read']", args[9])
        self.assertNotIn("speedtests:run", args[9])
        self.assertEqual(kwargs["timeout"], speedtest.TOKEN_CREATE_TIMEOUT_SECONDS)

    def test_does_not_include_command_output_in_failure(self):
        def fake_run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args,
                1,
                stdout="private-token-value",
                stderr="",
            )

        with (
            mock.patch("lib.speedtest.subprocess.run", side_effect=fake_run),
            self.assertRaisesRegex(RuntimeError, "exit status 1") as raised,
        ):
            speedtest.create_read_results_token("speedtest-tracker", 112, 113)

        self.assertNotIn("private-token-value", str(raised.exception))

    def test_rejects_multiline_token_output(self):
        def fake_run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, 0, stdout="token\nvalue", stderr="")

        with (
            mock.patch("lib.speedtest.subprocess.run", side_effect=fake_run),
            self.assertRaisesRegex(RuntimeError, "invalid output"),
        ):
            speedtest.create_read_results_token("speedtest-tracker", 112, 113)
