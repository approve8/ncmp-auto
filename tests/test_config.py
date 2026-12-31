from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.config import (
    AppConfig,
    delete_cookie_account,
    get_active_account,
    load_config,
    mask_secret,
    parse_raw_cookie,
    rename_cookie_account,
    save_app_config,
    save_cookies,
    switch_cookie_account,
    upsert_cookie_account,
)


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

    def test_multi_account_crud_switch_and_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg = AppConfig(config_path=cfg_path)

            a1 = upsert_cookie_account(
                cfg,
                music_u="u_main_111",
                csrf="c_main_111",
                name="主号",
                user_id="1001",
                nickname="MainUser",
            )
            a2 = upsert_cookie_account(
                cfg,
                music_u="u_alt_222",
                csrf="c_alt_222",
                name="小号",
                user_id="1002",
                nickname="AltUser",
                set_active=False,
            )
            self.assertEqual(cfg.active_account_id, a1.id)
            self.assertEqual(cfg.auth.music_u, "u_main_111")

            save_app_config(cfg)
            reloaded = load_config(cfg_path)
            self.assertEqual(len(reloaded.accounts), 2)
            self.assertEqual(reloaded.active_account_id, a1.id)
            self.assertEqual(reloaded.auth.music_u, "u_main_111")

            switched = switch_cookie_account(reloaded, "小号")
            self.assertEqual(switched.id, a2.id)
            self.assertEqual(reloaded.auth.music_u, "u_alt_222")
            self.assertEqual(reloaded.auth.csrf, "c_alt_222")

            renamed = rename_cookie_account(reloaded, "1002", "备用号")
            self.assertEqual(renamed.name, "备用号")

            # Deleting active account falls back to remaining account
            self.assertTrue(delete_cookie_account(reloaded, "备用号"))
            self.assertEqual(len(reloaded.accounts), 1)
            self.assertEqual(reloaded.active_account_id, a1.id)
            self.assertEqual(reloaded.auth.music_u, "u_main_111")

            # save_cookies updates existing accounts list entry in place
            save_app_config(reloaded)
            save_cookies(cfg_path, "u_main_updated", "c_main_updated", user_id="1001", nickname="MainUser2")
            after_save = load_config(cfg_path)
            self.assertEqual(len(after_save.accounts), 1)
            self.assertEqual(after_save.accounts[0].music_u, "u_main_updated")
            self.assertEqual(after_save.accounts[0].nickname, "MainUser2")
            self.assertEqual(get_active_account(after_save).music_u, "u_main_updated")

            # Deleting the last account clears auth cleanly
            self.assertTrue(delete_cookie_account(after_save, "1001"))
            self.assertEqual(after_save.accounts, [])
            self.assertEqual(after_save.active_account_id, "")
            self.assertEqual(after_save.auth.music_u, "")

    def test_atomic_write_text_replaces_without_temp_leftovers(self) -> None:
        from ncmp_auto.config import atomic_write_text

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "cfg.yaml"
            atomic_write_text(target, "first: 1\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "first: 1\n")
            atomic_write_text(target, "second: 2\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "second: 2\n")
            leftovers = [p.name for p in Path(tmp).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_env_auth_secrets_are_not_persisted_on_save_app_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg_path.write_text(
                yaml.safe_dump({"auth": {"music_u": "", "csrf": ""}, "strategy": {"base_daily_limit": 5}}),
                encoding="utf-8",
            )
            env_vars = {
                "NCM_MUSIC_U": "env_secret_music_u_123456",
                "NCM_CSRF": "env_secret_csrf_654321",
            }
            with mock.patch.dict(os.environ, env_vars, clear=False):
                cfg = load_config(cfg_path)
                self.assertEqual(cfg.auth.music_u, "env_secret_music_u_123456")
                cfg.strategy.comment = "updated comment"
                save_app_config(cfg)

            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["auth"]["music_u"], "")
            self.assertEqual(raw["auth"]["csrf"], "")
            self.assertEqual(raw["strategy"]["comment"], "updated comment")

    def test_privacy_redaction_and_resolve_account_scope(self) -> None:
        from ncmp_auto.config import resolve_account_scope
        from ncmp_auto.privacy import redact_sensitive_text, sanitize_payload

        url_msg = (
            "POST https://music.163.com/weapi/x?csrf_token=abcdef1234567890 "
            "MUSIC_U=00112233445566778899 phone=13800138000 userId=129297"
        )
        redacted = redact_sensitive_text(url_msg)
        self.assertNotIn("abcdef1234567890", redacted)
        self.assertNotIn("00112233445566778899", redacted)
        self.assertNotIn("13800138000", redacted)
        self.assertIn("userId=129297", redacted)

        san = sanitize_payload({"msg": "Cookie: MUSIC_U=supersecretvalue", "cellphone": "13900139000", "ok": 1})
        self.assertNotIn("supersecretvalue", san["msg"])
        self.assertNotIn("13900139000", san["cellphone"])
        self.assertEqual(san["ok"], 1)

        cfg = AppConfig()
        upsert_cookie_account(cfg, music_u="u1", name="Main", user_id="1001", nickname="Main")
        single_scope = resolve_account_scope(cfg)
        self.assertFalse(single_scope.is_multi_account)
        self.assertIsNone(single_scope.plan_scope)
        self.assertFalse(single_scope.strict_empty)

        acc_no_uid = upsert_cookie_account(cfg, music_u="u2", name="NewNoUid", set_active=True)
        multi_scope = resolve_account_scope(cfg)
        self.assertTrue(multi_scope.is_multi_account)
        self.assertEqual(multi_scope.plan_scope, acc_no_uid.id)
        self.assertIsNone(multi_scope.record_user_id)
        self.assertTrue(multi_scope.strict_empty)

    def test_snapshot_and_copy_on_validate_do_not_mutate_base_config(self) -> None:
        from ncmp_auto.config import apply_validated_updates, snapshot_config, validate_config

        cfg = AppConfig()
        cfg.strategy.score_min = 3
        cfg.strategy.score_max = 5
        cfg.strategy.delay_min_sec = 20.0
        cfg.strategy.delay_max_sec = 35.0
        cfg.api.timeout_sec = 15

        snap = snapshot_config(cfg)
        snap.strategy.comment = "mutated in background"
        self.assertEqual(cfg.strategy.comment, "")

        # Failing validation leaves base config completely unchanged
        with self.assertRaises(ValueError):
            apply_validated_updates(cfg, strategy_updates={"score_min": 5, "score_max": 3})
        self.assertEqual(cfg.strategy.score_min, 3)
        self.assertEqual(cfg.strategy.score_max, 5)

        with self.assertRaises(ValueError):
            apply_validated_updates(cfg, api_updates={"timeout_sec": 0})
        self.assertEqual(cfg.api.timeout_sec, 15)

        # Valid update returns a new validated copy and preserves base config
        updated = apply_validated_updates(
            cfg,
            strategy_updates={"score_min": 4, "score_max": 5, "comment": "safe"},
            api_updates={"timeout_sec": 20},
        )
        self.assertEqual(cfg.strategy.score_min, 3)
        self.assertEqual(cfg.strategy.comment, "")
        self.assertEqual(updated.strategy.score_min, 4)
        self.assertEqual(updated.strategy.comment, "safe")
        self.assertEqual(validate_config(updated).api.timeout_sec, 20)

    def test_target_period_score_persistence_env_and_validation(self) -> None:
        from ncmp_auto.config import apply_validated_updates

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg = AppConfig(config_path=cfg_path)
            cfg.strategy.target_period_score = 460.0
            save_app_config(cfg)

            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded.strategy.target_period_score, 460.0)

            with mock.patch.dict(os.environ, {"NCM_TARGET_PERIOD_SCORE": "500"}, clear=False):
                env_cfg = load_config(cfg_path)
                self.assertEqual(env_cfg.strategy.target_period_score, 500.0)

            with self.assertRaises(ValueError):
                apply_validated_updates(reloaded, strategy_updates={"target_period_score": 0})
            self.assertEqual(reloaded.strategy.target_period_score, 460.0)

    def test_notify_env_not_persisted_and_account_enabled_target_compat(self) -> None:
        from ncmp_auto.config import resolve_effective_target_score

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            # Legacy account entry without `enabled` or `target_period_score`
            cfg_path.write_text(
                yaml.safe_dump(
                    {
                        "accounts": [
                            {"id": "a1", "name": "Main", "music_u": "tok1", "user_id": "1001"},
                            {
                                "id": "a2",
                                "name": "Alt",
                                "music_u": "tok2",
                                "user_id": "1002",
                                "enabled": False,
                                "target_period_score": 480,
                            },
                        ],
                        "active_account_id": "a1",
                        "strategy": {"target_period_score": 350},
                        "notify": {"enabled": False, "webhook_url": "", "secret": ""},
                    }
                ),
                encoding="utf-8",
            )
            env_vars = {
                "NCM_NOTIFY_ENABLED": "true",
                "NCM_NOTIFY_CHANNEL": "feishu",
                "NCM_NOTIFY_WEBHOOK": "https://secret.example.com/hook",
                "NCM_NOTIFY_SECRET": "topsecret",
            }
            with mock.patch.dict(os.environ, env_vars, clear=False):
                cfg = load_config(cfg_path)
                self.assertTrue(cfg.accounts[0].enabled)
                self.assertIsNone(cfg.accounts[0].target_period_score)
                self.assertEqual(resolve_effective_target_score(cfg, cfg.accounts[0]), 350.0)
                self.assertFalse(cfg.accounts[1].enabled)
                self.assertEqual(resolve_effective_target_score(cfg, cfg.accounts[1]), 480.0)
                self.assertEqual(cfg.notify.channel_type, "feishu")
                save_app_config(cfg)

            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["notify"]["webhook_url"], "")
            self.assertEqual(raw["notify"]["secret"], "")


if __name__ == "__main__":
    unittest.main()
