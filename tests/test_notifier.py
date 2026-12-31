from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.config import AppConfig, NotifyConfig
from ncmp_auto.notifier import (
    build_webhook_payload,
    clear_notification_cooldowns,
    notify_run_summary,
    send_notification,
)
from ncmp_auto.runner import EXIT_AUTH_EXPIRED, OUTCOME_FAILED, RunSummary


class TestNotifier(unittest.TestCase):
    def setUp(self) -> None:
        clear_notification_cooldowns()

    def test_build_webhook_payloads_for_all_channels(self) -> None:
        url, payload, _hdrs = build_webhook_payload(
            "feishu", "Title", "Body", webhook_url="https://example.com/feishu", secret="sec1", now_ts=1700000000
        )
        self.assertEqual(url, "https://example.com/feishu")
        self.assertEqual(payload["msg_type"], "text")
        self.assertIn("sign", payload)
        self.assertIn("timestamp", payload)

        url_dt, payload_dt, _ = build_webhook_payload(
            "dingtalk", "T", "B", webhook_url="https://example.com/dt?access_token=abc", secret="sec2", now_ts=1700000000
        )
        self.assertIn("&timestamp=", url_dt)
        self.assertIn("&sign=", url_dt)
        self.assertEqual(payload_dt["msgtype"], "text")

        _u, p_wc, _ = build_webhook_payload("wecom", "T", "B", webhook_url="https://example.com/wc")
        self.assertEqual(p_wc["msgtype"], "text")

        u_pp, p_pp, _ = build_webhook_payload("pushplus", "T", "B", webhook_url="", secret="tok123")
        self.assertEqual(u_pp, "https://www.pushplus.plus/send")
        self.assertEqual(p_pp["token"], "tok123")

        u_sc, p_sc, _ = build_webhook_payload("serverchan", "T", "B", webhook_url="", secret="SCT123")
        self.assertEqual(u_sc, "https://sctapi.ftqq.com/SCT123.send")
        self.assertEqual(p_sc["desp"], "B")

    def test_redaction_dry_run_cooldown_and_failure_isolation(self) -> None:
        captured: list[dict] = []

        def _fake_post(url: str, json: dict, headers: dict, timeout: int):
            captured.append({"url": url, "json": json, "timeout": timeout})
            return mock.Mock(status_code=200)

        cfg = NotifyConfig(enabled=True, channel_type="generic", webhook_url="https://example.com/hook", cooldown_minutes=30)

        # Dry run must NOT send formal notification
        ok_dry, msg_dry = send_notification(
            cfg, event_kind="auth_expired", title="T", body="B", dry_run=True, http_post=_fake_post
        )
        self.assertFalse(ok_dry)
        self.assertIn("演练", msg_dry)
        self.assertEqual(len(captured), 0)

        # Secrets in body/title must be redacted before POST
        ok1, _ = send_notification(
            cfg,
            event_kind="auth_expired",
            title="MUSIC_U=supersecretvalue123456",
            body="phone=13800138000 __csrf=abcdef1234567890",
            account_key="acc1",
            http_post=_fake_post,
        )
        self.assertTrue(ok1)
        sent_text = captured[0]["json"]["text"]
        self.assertNotIn("supersecretvalue123456", sent_text)
        self.assertNotIn("13800138000", sent_text)
        self.assertNotIn("abcdef1234567890", sent_text)

        # Duplicate alert within cooldown window is suppressed
        ok_dup, msg_dup = send_notification(
            cfg, event_kind="auth_expired", title="T", body="B", account_key="acc1", http_post=_fake_post
        )
        self.assertFalse(ok_dup)
        self.assertIn("冷却", msg_dup)
        self.assertEqual(len(captured), 1)

        # Network errors never raise
        def _boom(*_args, **_kwargs):
            raise RuntimeError("network down MUSIC_U=abcdef1234567890")

        ok_err, msg_err = send_notification(
            cfg, event_kind="risk_control", title="T", body="B", account_key="acc1", http_post=_boom
        )
        self.assertFalse(ok_err)
        self.assertNotIn("abcdef1234567890", msg_err)

        # Windows channel uses injected notifier cleanly
        win_cfg = NotifyConfig(enabled=True, channel_type="windows")
        ok_win, _ = send_notification(
            win_cfg,
            event_kind="success_summary",
            title="T",
            body="B",
            is_test=True,
            windows_notify_fn=lambda t, b: True,
        )
        self.assertTrue(ok_win)

    def test_notify_run_summary_routes_auth_expired(self) -> None:
        app_cfg = AppConfig(notify=NotifyConfig(enabled=True, channel_type="generic", webhook_url="https://example.com/h"))
        summary = RunSummary(exit_code=EXIT_AUTH_EXPIRED, outcome=OUTCOME_FAILED, message="301 expired")
        with mock.patch("ncmp_auto.notifier.requests.post", return_value=mock.Mock(status_code=200)) as post_mock:
            ok, _ = notify_run_summary(app_cfg, summary, account_key="u1")
        self.assertTrue(ok)
        self.assertEqual(post_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
