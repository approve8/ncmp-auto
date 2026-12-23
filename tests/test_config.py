from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.config import load_config, mask_secret, parse_raw_cookie, save_cookies


class TestConfig(unittest.TestCase):
    def test_parse_raw_cookie(self) -> None:
        raw = "foo=bar; MUSIC_U=abc123; __csrf=csrf999; path=/"
        music_u, csrf = parse_raw_cookie(raw)
        self.assertEqual(music_u, "abc123")
        self.assertEqual(csrf, "csrf999")

    def test_mask_secret(self) -> None:
        self.assertEqual(mask_secret(""), "(empty)")
        self.assertEqual(mask_secret("abcd"), "****")
        self.assertEqual(mask_secret("1234567890abcdef"), "1234...cdef")

    def test_yaml_and_env_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg_path.write_text(
                yaml.safe_dump(
                    {
                        "auth": {"music_u": "yaml_u", "csrf": "yaml_csrf", "auto_refresh": True},
                        "strategy": {"enable_extra": True, "score_min": 3, "score_max": 5, "extra_daily_limit": 4},
                    }
                ),
                encoding="utf-8",
            )

            with mock.patch.dict(
                os.environ,
                {
                    "NCM_MUSIC_U": "env_u",
                    "NCM_ENABLE_EXTRA": "false",
                    "NCM_EXTRA_LIMIT": "9",
                    "NCM_DRY_RUN": "true",
                },
                clear=False,
            ):
                cfg = load_config(cfg_path)

            self.assertTrue(cfg.loaded_from_file)
            self.assertEqual(cfg.auth.music_u, "env_u")
            self.assertEqual(cfg.auth.csrf, "yaml_csrf")
            self.assertFalse(cfg.strategy.enable_extra)
            self.assertEqual(cfg.strategy.extra_daily_limit, 9)
            self.assertTrue(cfg.strategy.dry_run)

    def test_save_cookies_preserves_other_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg_path.write_text(
                yaml.safe_dump(
                    {
                        "auth": {"music_u": "old_u", "csrf": "old_c", "raw_cookie": "MUSIC_U=stale", "auto_refresh": False},
                        "strategy": {"score_min": 4, "score_max": 5, "comment": "keep me"},
                    }
                ),
                encoding="utf-8",
            )

            save_cookies(cfg_path, "new_u", "new_c")
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(data["auth"]["music_u"], "new_u")
            self.assertEqual(data["auth"]["csrf"], "new_c")
            self.assertEqual(data["auth"]["raw_cookie"], "")
            self.assertFalse(data["auth"]["auto_refresh"])
            self.assertEqual(data["strategy"]["score_min"], 4)
            self.assertEqual(data["strategy"]["comment"], "keep me")


if __name__ == "__main__":
    unittest.main()
