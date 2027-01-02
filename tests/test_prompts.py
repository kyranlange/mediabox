"""Unit tests for lib.prompts interactive input and validation helpers."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import prompts as prompts_lib


class TestPromptHelpers(unittest.TestCase):
    """Tests for interactive directory, credential, and token prompt helpers."""

    def test_infer_browse_start_dir_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            alpha = base / "alpha"
            beta = base / "beta"
            alpha.mkdir()
            beta.mkdir()
            fallback = base / "fallback"
            fallback.mkdir()

            self.assertEqual(prompts_lib.infer_browse_start_dir(str(alpha)), alpha)
            self.assertEqual(prompts_lib.infer_browse_start_dir(str(alpha / "missing")), alpha)
            self.assertEqual(
                prompts_lib.infer_browse_start_dir(
                    "", existing_dirs={"A": str(alpha / "x"), "B": str(beta / "y")}
                ),
                base,
            )
            self.assertEqual(prompts_lib.infer_browse_start_dir("", fallback=fallback), fallback)
            self.assertEqual(
                prompts_lib.infer_browse_start_dir("", fallback=base / "missing-fallback"),
                Path("/"),
            )

    def test_prompt_media_dir_path_rejects_invalid_and_supports_browse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real_dir = base / "media"
            real_dir.mkdir()
            sym_dir = base / "media-link"
            os.symlink(real_dir, sym_dir)

            answers = iter(["bad:path", "relative/dir", str(sym_dir), "?"])
            with (
                mock.patch("builtins.input", side_effect=lambda _prompt="": next(answers)),
                mock.patch("lib.prompts.sys_lib.browse_directory", return_value=real_dir) as browse,
                mock.patch("sys.stdout", io.StringIO()),
                mock.patch("sys.stderr", io.StringIO()),
            ):
                chosen = prompts_lib.prompt_media_dir_path("Media dir: ", browse_start=base)

            self.assertEqual(chosen, str(real_dir))
            browse.assert_called_once_with(base, allow_new=True)

    def test_prompt_deluge_credentials_reprompts_on_invalid(self) -> None:
        usernames = iter(["", "bad:user", "gooduser"])
        passwords = iter(["", "bad:pass", "goodpass"])  # gitleaks:allow
        with (
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(usernames)),
            mock.patch("lib.prompts.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            user, passwd = prompts_lib.prompt_deluge_credentials()
        self.assertEqual((user, passwd), ("gooduser", "goodpass"))

    def test_prompt_dozzle_credentials_defaults_reprompts_and_confirms(self) -> None:
        usernames = iter(["-bad", ""])
        passwords = iter(
            ["", "bad\npw", "one-pw", "mismatch", "good-dozzle-pw", "good-dozzle-pw"]
        )  # gitleaks:allow
        with (
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(usernames)),
            mock.patch("lib.prompts.getpass.getpass", side_effect=lambda _p="": next(passwords)),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            user, passwd = prompts_lib.prompt_dozzle_credentials()
        self.assertEqual((user, passwd), ("admin", "good-dozzle-pw"))

    def test_prompt_storage_label(self) -> None:
        with mock.patch("builtins.input", return_value=""):
            self.assertIsNone(prompts_lib.prompt_storage_label("Label: "))

        answers = iter(["bad/label", "alice_01"])
        with (
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(answers)),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertEqual(prompts_lib.prompt_storage_label("Label: "), "alice_01")

    def test_prompt_kometa_tokens_decline_and_accept(self) -> None:
        with mock.patch("lib.prompts.sys_lib.prompt_yes_no", return_value=False):
            self.assertEqual(prompts_lib.prompt_kometa_tokens(), {})

        values = iter(["plex-val", "", "tautulli-val", "", "sonarr-val"])
        with (
            mock.patch("lib.prompts.sys_lib.prompt_yes_no", return_value=True),
            mock.patch("lib.prompts.getpass.getpass", side_effect=lambda _p="": next(values)),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            tokens = prompts_lib.prompt_kometa_tokens()
        self.assertEqual(
            tokens,
            {"plex": "plex-val", "tautulli": "tautulli-val", "sonarr": "sonarr-val"},
        )


if __name__ == "__main__":
    unittest.main()
