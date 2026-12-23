from __future__ import annotations

import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.api import (
    AccountInfo,
    AuthExpiredError,
    DailyTaskInfo,
    EvaluateReceipt,
    NeteasePartnerClient,
    PartnerWork,
    RiskControlError,
    parse_daily_task,
    parse_extra_works,
)
from ncmp_auto.config import AppConfig, AuthConfig, StrategyConfig
from ncmp_auto.runner import EXIT_AUTH_EXPIRED, EXIT_OK, EXIT_RISK_CONTROL, TaskRunner
from ncmp_auto.storage import ProgressStore
from ncmp_auto.strategy import RatingStrategy


def _make_config(data_dir: str, *, enable_extra: bool = True, base_limit: int = 2, extra_limit: int = 2) -> AppConfig:
    cfg = AppConfig(
        auth=AuthConfig(music_u="fake_u", csrf="fake_csrf", auto_refresh=True),
        strategy=StrategyConfig(
            enable_extra=enable_extra,
            base_daily_limit=base_limit,
            extra_daily_limit=extra_limit,
            score_min=3,
            score_max=5,
            delay_min_sec=0.0,
            delay_max_sec=0.0,
        ),
    )
    cfg.storage.data_dir = data_dir
    return cfg


class TestParseDailyTask(unittest.TestCase):
    def test_parses_nested_and_flat_schemas(self) -> None:
        raw = {
            "code": 200,
            "data": {
                "taskId": "task-123",
                "status": "IN_PROGRESS",
                "weeklyScore": 22,
                "works": [
                    {
                        "completed": False,
                        "work": {"id": 111, "name": "Nested Song", "artists": [{"name": "Alice"}]},
                    },
                    {
                        "workId": "222",
                        "songName": "Flat Song",
                        "status": "COMPLETED",
                    },
                ],
                "extraWorks": [
                    {"workId": "333", "name": "Extra Song", "completed": False},
                ],
            },
        }
        parsed = parse_daily_task(raw)
        self.assertEqual(parsed.task_id, "task-123")
        self.assertEqual(parsed.weekly_score, 22.0)
        self.assertFalse(parsed.completed)
        self.assertEqual(len(parsed.works), 2)
        self.assertEqual(parsed.works[0].work_id, "111")
        self.assertEqual(parsed.works[0].song_name, "Nested Song")
        self.assertEqual(parsed.works[0].artist_name, "Alice")
        self.assertTrue(parsed.works[1].completed)
        self.assertEqual(len(parsed.extra_works), 1)
        self.assertEqual(parsed.extra_works[0].work_id, "333")

    def test_parse_daily_task_extracts_platform_extra_limit_and_author_name(self) -> None:
        raw = {
            "code": 200,
            "data": {
                "id": 299874319,
                "count": 5,
                "completedCount": 5,
                "dailyTaskScoreLimit": {
                    "dailyBasicTaskScore": 8,
                    "dailyExtendEvaluateScore": 1,
                    "dailyMaxExtendEvaluateScore": 15,
                },
                "works": [
                    {
                        "completed": True,
                        "work": {
                            "id": 1001,
                            "resourceId": 2001,
                            "name": "Track One",
                            "authorName": "Singer A",
                        },
                    }
                ],
            },
        }
        parsed = parse_daily_task(raw)
        self.assertEqual(parsed.task_id, "299874319")
        self.assertTrue(parsed.completed)
        self.assertEqual(parsed.count, 5)
        self.assertEqual(parsed.completed_count, 5)
        self.assertEqual(parsed.platform_extra_limit, 15)
        self.assertEqual(parsed.works[0].artist_name, "Singer A")
        self.assertEqual(parsed.works[0].resource_id, "2001")

    def test_parse_extra_works_list_shape(self) -> None:
        raw = {
            "code": 200,
            "data": [
                {
                    "completed": False,
                    "work": {
                        "id": 5001,
                        "resourceId": 6001,
                        "name": "Extra Song 1",
                        "authorName": "Artist X",
                    },
                },
                {
                    "completed": True,
                    "work": {
                        "id": 5002,
                        "resourceId": 6002,
                        "name": "Extra Song 2",
                        "authorName": "Artist Y",
                    },
                },
            ],
        }
        works = parse_extra_works(raw, default_task_id="299874319")
        self.assertEqual(len(works), 2)
        self.assertEqual(works[0].task_id, "299874319")
        self.assertEqual(works[0].work_id, "5001")
        self.assertEqual(works[0].resource_id, "6001")
        self.assertEqual(works[0].artist_name, "Artist X")
        self.assertTrue(works[0].is_extra)
        self.assertFalse(works[0].completed)
        self.assertTrue(works[1].completed)


class TestTaskRunner(unittest.TestCase):
    def test_full_base_and_extra_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=True, base_limit=2, extra_limit=2)
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.evaluate_work.return_value = EvaluateReceipt(code=200, message="ok", success=True)

            base_task = DailyTaskInfo(
                task_id="t1",
                status="TODO",
                completed=False,
                weekly_score=10.0,
                works=[
                    PartnerWork(task_id="t1", work_id="w1", song_name="S1"),
                    PartnerWork(task_id="t1", work_id="w2", song_name="S2"),
                ],
            )
            extra_task_1 = DailyTaskInfo(
                task_id="t1",
                status="COMPLETED",
                completed=True,
                weekly_score=12.0,
                extra_works=[
                    PartnerWork(task_id="t1", work_id="e1", song_name="E1", is_extra=True),
                    PartnerWork(task_id="t1", work_id="e2", song_name="E2", is_extra=True),
                ],
            )
            final_task = DailyTaskInfo(
                task_id="t1",
                status="COMPLETED",
                completed=True,
                weekly_score=14.0,
            )
            client.get_daily_task.side_effect = [base_task, extra_task_1, final_task]

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                sleep_fn=lambda _: None,
            )
            summary = runner.run()

            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertEqual(summary.base_submitted, 2)
            self.assertEqual(summary.extra_submitted, 2)
            self.assertTrue(summary.base_completed)
            self.assertEqual(summary.weekly_score, 14.0)
            self.assertEqual(client.evaluate_work.call_count, 4)

    def test_already_completed_and_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=True, base_limit=5, extra_limit=5)
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.evaluate_work.return_value = EvaluateReceipt(code=200, message="ok", success=True)

            # Sticky API keeps returning the same workId "sticky_1" forever
            sticky_task = DailyTaskInfo(
                task_id="t1",
                completed=True,
                weekly_score=20.0,
                extra_works=[PartnerWork(task_id="t1", work_id="sticky_1", song_name="Sticky", is_extra=True)],
            )
            client.get_daily_task.return_value = sticky_task

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                sleep_fn=lambda _: None,
            )
            summary = runner.run()

            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertEqual(summary.base_submitted, 0)
            self.assertEqual(summary.extra_submitted, 1)
            self.assertEqual(client.evaluate_work.call_count, 1)

    def test_dry_run_makes_zero_evaluate_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=True, base_limit=2, extra_limit=2)
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[PartnerWork(task_id="t1", work_id="w1", song_name="S1")],
                extra_works=[PartnerWork(task_id="t1", work_id="e1", song_name="E1", is_extra=True)],
            )

            store = ProgressStore(tmp)
            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=store,
                sleep_fn=lambda _: None,
            )
            summary = runner.run(dry_run=True)

            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertTrue(summary.dry_run)
            self.assertEqual(client.evaluate_work.call_count, 0)
            records = store.load_records()
            self.assertEqual(len(records), 2)
            self.assertTrue(all(r.dry_run for r in records))

    def test_aborts_immediately_on_risk_control_8821(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[
                    PartnerWork(task_id="t1", work_id="w1", song_name="S1"),
                    PartnerWork(task_id="t1", work_id="w2", song_name="S2"),
                ],
            )
            client.evaluate_work.side_effect = RiskControlError("need captcha", code=8821)

            store = ProgressStore(tmp)
            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=store,
                sleep_fn=lambda _: None,
            )
            summary = runner.run()

            self.assertEqual(summary.exit_code, EXIT_RISK_CONTROL)
            self.assertEqual(client.evaluate_work.call_count, 1)
            records = store.load_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].receipt_code, 8821)

    def test_aborts_on_auth_expired_301(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.side_effect = AuthExpiredError("expired", code=301)

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                sleep_fn=lambda _: None,
            )
            summary = runner.run()
            self.assertEqual(summary.exit_code, EXIT_AUTH_EXPIRED)
            self.assertEqual(client.evaluate_work.call_count, 0)

    def test_risk_cooldown_blocks_subsequent_run_until_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            cfg.strategy.risk_cooldown_hours = 12.0
            store = ProgressStore(tmp)

            # First run triggers 8821 and persists cooldown
            client1 = mock.Mock()
            client1.music_u = "fake_u"
            client1.csrf = "fake_csrf"
            client1.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client1.refresh_token.return_value = ("fake_u", "fake_csrf")
            client1.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[PartnerWork(task_id="t1", work_id="w1", song_name="S1")],
            )
            client1.evaluate_work.side_effect = RiskControlError("captcha", code=8821)
            s1 = TaskRunner(cfg, client1, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s1.exit_code, EXIT_RISK_CONTROL)

            # Second run must be blocked before calling any API
            client2 = mock.Mock()
            client2.music_u = "fake_u"
            client2.csrf = "fake_csrf"
            s2 = TaskRunner(cfg, client2, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s2.exit_code, EXIT_RISK_CONTROL)
            self.assertTrue(s2.cooldown_blocked)
            self.assertEqual(client2.get_account_info.call_count, 0)

            # Explicit ignore_cooldown bypasses cooldown
            client2.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client2.refresh_token.return_value = ("fake_u", "fake_csrf")
            client2.get_daily_task.return_value = DailyTaskInfo(task_id="t1", completed=True)
            s3 = TaskRunner(cfg, client2, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run(
                ignore_cooldown=True
            )
            self.assertEqual(s3.exit_code, EXIT_OK)
            self.assertFalse(s3.cooldown_blocked)

            # Clearing cooldown also resumes normal runs
            store.clear_risk_cooldown()
            s4 = TaskRunner(cfg, client2, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s4.exit_code, EXIT_OK)

    def test_consecutive_failures_circuit_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=5)
            cfg.strategy.max_consecutive_failures = 2
            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[
                    PartnerWork(task_id="t1", work_id="w1", song_name="S1"),
                    PartnerWork(task_id="t1", work_id="w2", song_name="S2"),
                    PartnerWork(task_id="t1", work_id="w3", song_name="S3"),
                    PartnerWork(task_id="t1", work_id="w4", song_name="S4"),
                ],
            )
            client.evaluate_work.return_value = EvaluateReceipt(code=400, message="rejected", success=False)

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                sleep_fn=lambda _: None,
            )
            summary = runner.run()
            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertTrue(summary.circuit_broken)
            self.assertEqual(summary.failed_count, 2)
            self.assertEqual(client.evaluate_work.call_count, 2)

    def test_refresh_throttled_within_interval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False)
            cfg.auth.auto_refresh = True
            cfg.auth.refresh_interval_hours = 72.0
            store = ProgressStore(tmp)

            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(task_id="t1", completed=True)

            TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(client.refresh_token.call_count, 1)

    def test_extra_tasks_call_extra_endpoint_play_end_and_extra_resource(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=True, base_limit=5, extra_limit=15)
            store = ProgressStore(tmp)

            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="299874319",
                completed=True,
                count=5,
                completed_count=5,
                platform_extra_limit=2,
            )
            client.get_extra_works.return_value = [
                PartnerWork(task_id="299874319", work_id="e1", resource_id="r1", song_name="E1", is_extra=True),
                PartnerWork(task_id="299874319", work_id="e2", resource_id="r2", song_name="E2", is_extra=True),
                PartnerWork(task_id="299874319", work_id="e3", resource_id="r3", song_name="E3", is_extra=True),
            ]
            client.report_play_end.return_value = True
            client.get_partner_weekly_score.return_value = 56.0
            client.evaluate_work.side_effect = [
                EvaluateReceipt(code=200, message="ok", success=True, cur_score=55, today_extend_eva_num=1),
                EvaluateReceipt(code=200, message="ok", success=True, cur_score=56, today_extend_eva_num=2),
            ]

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=store,
                sleep_fn=lambda _: None,
            )
            summary = runner.run()

            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertEqual(summary.base_submitted, 0)
            self.assertEqual(summary.extra_submitted, 2)
            self.assertEqual(summary.weekly_score, 56.0)
            self.assertEqual(client.report_play_end.call_count, 2)
            for call in client.evaluate_work.call_args_list:
                self.assertTrue(call.kwargs.get("is_extra"))

            records = store.load_records()
            self.assertEqual(len(records), 2)
            self.assertIsNotNone(records[0].wait_sec)
            self.assertFalse(records[0].is_long_pause)

    def test_abnormal_resource_405_skipped_without_risk_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=5)
            cfg.strategy.max_consecutive_failures = 1
            store = ProgressStore(tmp)

            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[
                    PartnerWork(task_id="t1", work_id="bad1", song_name="Bad"),
                    PartnerWork(task_id="t1", work_id="ok1", song_name="Good"),
                ],
            )
            client.evaluate_work.side_effect = [
                EvaluateReceipt(code=405, message="资源状态异常", success=False, skipped_abnormal=True),
                EvaluateReceipt(code=200, message="ok", success=True),
            ]

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=store,
                sleep_fn=lambda _: None,
            )
            summary = runner.run()
            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertFalse(summary.circuit_broken)
            self.assertIsNone(store.get_any_active_risk_cooldown())
            self.assertEqual(summary.base_submitted, 1)
            self.assertEqual(summary.failed_count, 0)

    def test_client_evaluate_payload_and_405_abnormal_handling(self) -> None:
        client = NeteasePartnerClient(api_config=AppConfig().api, music_u="u", csrf="c")
        fake_ok = mock.Mock(status_code=200)
        fake_ok.json.return_value = {
            "code": 200,
            "data": {"evaluateRes": True, "curScore": 42, "todayExtendEvaNum": 3},
        }
        with mock.patch.object(client, "_weapi_post", return_value=(fake_ok.json(), fake_ok)) as post_mock:
            receipt = client.evaluate_work("299", "900", 4, is_extra=True)
            self.assertTrue(receipt.success)
            self.assertEqual(receipt.cur_score, 42)
            self.assertEqual(receipt.today_extend_eva_num, 3)
            sent = post_mock.call_args.args[1]
            self.assertEqual(sent["score"], "4")
            self.assertEqual(sent["tags"], "4-A-1")
            self.assertEqual(sent["customTags"], "%5B%5D")
            self.assertEqual(sent["extraResource"], "true")

        fake_405 = mock.Mock(status_code=200)
        fake_405.json.return_value = {"code": 405, "message": "资源状态异常"}
        with mock.patch.object(client.session, "post", return_value=fake_405):
            r405 = client.evaluate_work("299", "901", 4)
            self.assertFalse(r405.success)
            self.assertTrue(r405.skipped_abnormal)


if __name__ == "__main__":
    unittest.main()
