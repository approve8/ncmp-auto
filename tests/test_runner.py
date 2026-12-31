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

    def test_parse_daily_task_detects_server_three_dimensions(self) -> None:
        raw = {
            "code": 200,
            "data": {
                "id": 999,
                "works": [
                    {
                        "completed": False,
                        "work": {
                            "id": 777,
                            "name": "3D Track",
                            "authorName": "Singer",
                            "dimensions": [
                                {"dimensionId": "d1", "name": "词曲"},
                                {"dimensionId": "d2", "name": "编曲"},
                                {"dimensionId": "d3", "name": "演唱"},
                            ],
                        },
                    }
                ],
            },
        }
        parsed = parse_daily_task(raw)
        self.assertTrue(parsed.works[0].is_multi_dimension)
        self.assertEqual([d["name"] for d in parsed.works[0].dimensions], ["词曲", "编曲", "演唱"])
        self.assertEqual(parsed.works[0].dimensions[0]["id"], "d1")
        self.assertEqual(parsed.works[0].dimensions[0]["from_server"], "true")

    def test_runner_skips_rest_day_and_force_run_overrides(self) -> None:
        from ncmp_auto.storage import now_cst

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=2)
            store = ProgressStore(tmp)
            today_str = now_cst().strftime("%Y-%m-%d")
            store.set_day_plan(today_str, "manual_skip")

            client = mock.Mock()
            client.music_u = "fake_u"
            client.csrf = "fake_csrf"
            runner = TaskRunner(cfg, client, RatingStrategy(cfg.strategy, rng=random.Random(0)), store, sleep_fn=lambda _: None)

            skipped = runner.run()
            self.assertEqual(skipped.exit_code, EXIT_OK)
            self.assertTrue(skipped.skipped_by_plan)
            self.assertEqual(client.get_account_info.call_count, 0)

            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("fake_u", "fake_csrf")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[PartnerWork(task_id="t1", work_id="w1", song_name="S1")],
            )
            client.evaluate_work.return_value = EvaluateReceipt(code=200, message="ok", success=True)
            forced = runner.run(force_run=True)
            self.assertFalse(forced.skipped_by_plan)
            self.assertEqual(forced.base_submitted, 1)

    def test_runner_random_skip_hits_and_persists_3d_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_skip = _make_config(tmp, enable_extra=False)
            cfg_skip.strategy.random_skip_enabled = True
            cfg_skip.strategy.random_skip_prob = 1.0
            cfg_skip.strategy.max_skip_days_per_week = 2
            store_skip = ProgressStore(tmp)
            client_skip = mock.Mock(music_u="u", csrf="c")
            s_skip = TaskRunner(cfg_skip, client_skip, RatingStrategy(cfg_skip.strategy, rng=random.Random(1)), store_skip, sleep_fn=lambda _: None).run()
            self.assertTrue(s_skip.skipped_by_plan)
            self.assertEqual(client_skip.get_account_info.call_count, 0)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_3d = _make_config(tmp, enable_extra=False, base_limit=2)
            cfg_3d.strategy.enable_multi_dimension = True
            cfg_3d.strategy.multi_dim_prob = 1.0
            store_3d = ProgressStore(tmp)
            client_3d = mock.Mock(music_u="u", csrf="c")
            client_3d.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client_3d.refresh_token.return_value = ("u", "c")
            client_3d.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[PartnerWork(task_id="t1", work_id="w3d", song_name="3D Song")],
            )
            client_3d.evaluate_work.return_value = EvaluateReceipt(code=200, message="ok", success=True)
            s_3d = TaskRunner(cfg_3d, client_3d, RatingStrategy(cfg_3d.strategy, rng=random.Random(5)), store_3d, sleep_fn=lambda _: None).run()
            self.assertEqual(s_3d.multi_dim_submitted, 1)
            recs = store_3d.load_records()
            self.assertIsNotNone(recs[0].dimension_scores)
            self.assertEqual(list((recs[0].dimension_scores or {}).keys()), ["词曲", "编曲", "演唱"])

    def test_per_account_risk_cooldown_isolation(self) -> None:
        from ncmp_auto.config import upsert_cookie_account

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            cfg_a = _make_config(tmp, enable_extra=False)
            upsert_cookie_account(cfg_a, music_u="ua", csrf="ca", name="A", user_id="42", nickname="UserA")
            store.set_risk_cooldown("42", "UserA", 12.0, "captcha")

            client_a = mock.Mock(music_u="ua", csrf="ca")
            s_a = TaskRunner(cfg_a, client_a, RatingStrategy(cfg_a.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s_a.exit_code, EXIT_RISK_CONTROL)
            self.assertTrue(s_a.cooldown_blocked)
            self.assertEqual(client_a.get_account_info.call_count, 0)

            cfg_b = _make_config(tmp, enable_extra=False)
            upsert_cookie_account(cfg_b, music_u="ub", csrf="cb", name="B", user_id="99", nickname="UserB")
            client_b = mock.Mock(music_u="ub", csrf="cb")
            client_b.get_account_info.return_value = AccountInfo(user_id="99", nickname="UserB")
            client_b.refresh_token.return_value = ("ub", "cb")
            client_b.get_daily_task.return_value = DailyTaskInfo(task_id="t2", completed=True)
            s_b = TaskRunner(cfg_b, client_b, RatingStrategy(cfg_b.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s_b.exit_code, EXIT_OK)
            self.assertFalse(s_b.cooldown_blocked)

    def test_fetch_status_snapshot_and_sanitize_payload(self) -> None:
        from ncmp_auto.api import PartnerHomeInfo, fetch_status_snapshot, sanitize_inspect_payload

        client = mock.Mock()
        client.get_account_info.return_value = AccountInfo(user_id="1", nickname="Tester")
        client.get_daily_task.return_value = DailyTaskInfo(task_id="t1", completed=True, weekly_score=10.0)
        client.get_partner_home_info.return_value = PartnerHomeInfo(
            period=45, week=3, weekly_score=69.0, period_score=280.0
        )
        client.get_extra_works.return_value = [
            PartnerWork(task_id="t1", work_id="e1", completed=False),
            PartnerWork(task_id="t1", work_id="e2", completed=True),
        ]
        snap = fetch_status_snapshot(client)
        self.assertEqual(snap.account.nickname, "Tester")
        self.assertEqual(snap.weekly_score, 69.0)
        self.assertEqual(snap.period_score, 280.0)
        self.assertEqual(snap.period_anchor, (45, 3))
        self.assertEqual(snap.extra_count, 1)

        sanitized = sanitize_inspect_payload(
            {
                "code": 200,
                "MUSIC_U": "abcdef1234567890",
                "nested": {"cellphone": "13800138000", "safe": "ok"},
            }
        )
        self.assertEqual(sanitized["code"], 200)
        self.assertNotIn("1234567890", sanitized["MUSIC_U"])
        self.assertNotIn("13800138000", sanitized["nested"]["cellphone"])
        self.assertEqual(sanitized["nested"]["safe"], "ok")

    def test_run_all_accounts_skips_expired_and_finishes_healthy(self) -> None:
        from ncmp_auto.config import upsert_cookie_account
        from ncmp_auto.runner import run_all_accounts

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=2)
            upsert_cookie_account(cfg, music_u="u_bad", csrf="c1", name="Bad", user_id="1", nickname="Bad")
            upsert_cookie_account(cfg, music_u="u_ok", csrf="c2", name="Good", user_id="2", nickname="Good", set_active=False)
            store = ProgressStore(tmp)

            def _factory(_c, acc):
                cli = mock.Mock(music_u=acc.music_u, csrf=acc.csrf)
                if acc.user_id == "1":
                    cli.get_account_info.side_effect = AuthExpiredError("301", code=301)
                else:
                    cli.get_account_info.return_value = AccountInfo(user_id="2", nickname="Good")
                    cli.refresh_token.return_value = ("u_ok", "c2")
                    cli.get_daily_task.return_value = DailyTaskInfo(
                        task_id="t2",
                        completed=False,
                        works=[PartnerWork(task_id="t2", work_id="w2", song_name="Good Song")],
                    )
                    cli.evaluate_work.return_value = EvaluateReceipt(code=200, message="ok", success=True)
                return cli

            sleeps: list[float] = []
            batch = run_all_accounts(
                cfg,
                store,
                client_factory=_factory,
                sleep_fn=sleeps.append,
                inter_account_delay_min_sec=10.0,
                inter_account_delay_max_sec=10.0,
            )
            self.assertEqual(batch.exit_code, EXIT_OK)
            self.assertEqual(batch.error_accounts, 1)
            self.assertEqual(batch.total_base, 1)
            self.assertEqual(len(batch.summaries), 2)
            self.assertEqual(sleeps, [10.0])

    def test_cross_process_run_lock_blocks_duplicate_execution(self) -> None:
        from ncmp_auto.locks import TaskRunLock
        from ncmp_auto.runner import EXIT_LOCKED, OUTCOME_PROTECTED_STOP, run_all_accounts

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False)
            store = ProgressStore(tmp)
            client = mock.Mock(music_u="fake_u", csrf="fake_csrf")
            with TaskRunLock(tmp, entry="other-cli", account_label="Other"):
                summary = TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
                self.assertEqual(summary.exit_code, EXIT_LOCKED)
                self.assertEqual(summary.outcome, OUTCOME_PROTECTED_STOP)
                self.assertTrue(summary.lock_blocked)
                self.assertEqual(client.get_account_info.call_count, 0)

                batch = run_all_accounts(cfg, store, client_factory=lambda _c, _a: client, sleep_fn=lambda _: None)
                self.assertEqual(batch.exit_code, EXIT_LOCKED)
                self.assertEqual(batch.outcome, OUTCOME_PROTECTED_STOP)

    def test_write_operation_never_retries_and_halts_as_needs_verify(self) -> None:
        import requests
        from ncmp_auto.api import NeteasePartnerClient, WriteOutcomeUncertainError
        from ncmp_auto.runner import EXIT_NEEDS_VERIFY, OUTCOME_NEEDS_VERIFY

        # 1. Read request retries; write request MUST NOT retry and raises WriteOutcomeUncertainError
        cli = NeteasePartnerClient(api_config=AppConfig().api, music_u="u", csrf="c")
        cli.api_config.retries = 2
        with mock.patch.object(cli.session, "post", side_effect=requests.Timeout("timed out")) as post_mock:
            with self.assertRaises(WriteOutcomeUncertainError):
                cli.evaluate_work(task_id="t1", work_id="w1", score=4)
            self.assertEqual(post_mock.call_count, 1)

        with mock.patch.object(cli.session, "post", side_effect=requests.ConnectionError("dropped")) as post_mock:
            with self.assertRaises(Exception):
                cli.get_daily_task_raw()
            self.assertEqual(post_mock.call_count, 3)

        # 2. TaskRunner immediately stops subsequent submissions on WriteOutcomeUncertainError
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=5)
            store = ProgressStore(tmp)
            client = mock.Mock(music_u="fake_u", csrf="fake_csrf")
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
            client.evaluate_work.side_effect = WriteOutcomeUncertainError("write timeout", task_id="t1", work_id="w1")
            summary = TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(summary.exit_code, EXIT_NEEDS_VERIFY)
            self.assertEqual(summary.outcome, OUTCOME_NEEDS_VERIFY)
            self.assertTrue(summary.needs_manual_verify)
            self.assertEqual(client.evaluate_work.call_count, 1)
            recs = store.load_records()
            self.assertEqual(recs[0].receipt_code, -2)

    def test_dry_run_strictly_isolated_from_formal_state_and_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=2)
            cfg.auth.auto_refresh = True
            store = ProgressStore(tmp)
            store.update_account_state(
                "42",
                "Tester",
                last_run_cst="2026-12-20 09:00:00",
                last_refresh_cst="2026-12-20 09:00:00",
                last_weekly_score=50.0,
                score_week_id="2026-W51",
            )
            client = mock.Mock(music_u="fake_u", csrf="fake_csrf")
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                weekly_score=99.0,
                works=[PartnerWork(task_id="t1", work_id="w1", song_name="Dry Song")],
            )
            summary = TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run(dry_run=True)
            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertEqual(client.refresh_token.call_count, 0)
            self.assertEqual(client.evaluate_work.call_count, 0)
            acc = store.load_state()["accounts"]["42"]
            self.assertEqual(acc["last_run_cst"], "2026-12-20 09:00:00")
            self.assertEqual(acc["last_refresh_cst"], "2026-12-20 09:00:00")
            self.assertEqual(acc["last_weekly_score"], 50.0)
            self.assertEqual(acc["daily_counts"], {})
            recs = store.load_records()
            self.assertEqual(len(recs), 1)
            self.assertTrue(recs[0].dry_run)

    def test_offline_mock_client_and_partial_success_outcome(self) -> None:
        from ncmp_auto.api import OfflineMockPartnerClient
        from ncmp_auto.runner import OUTCOME_PARTIAL_SUCCESS, OUTCOME_PROTECTED_STOP

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=True, base_limit=5, extra_limit=5)
            cfg.auth.music_u = ""
            cfg.auth.csrf = ""
            store = ProgressStore(tmp)
            offline = OfflineMockPartnerClient()
            s_off = TaskRunner(cfg, offline, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run(dry_run=True)
            self.assertEqual(s_off.exit_code, EXIT_OK)
            self.assertGreater(s_off.base_submitted, 0)
            self.assertTrue(all(r.dry_run for r in store.load_records()))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=3)
            cfg.strategy.max_consecutive_failures = 5
            store = ProgressStore(tmp)
            client = mock.Mock(music_u="u", csrf="c")
            client.get_account_info.return_value = AccountInfo(user_id="42", nickname="Tester")
            client.refresh_token.return_value = ("u", "c")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[
                    PartnerWork(task_id="t1", work_id="w1", song_name="S1"),
                    PartnerWork(task_id="t1", work_id="w2", song_name="S2"),
                ],
            )
            client.evaluate_work.side_effect = [
                EvaluateReceipt(code=200, message="ok", success=True),
                EvaluateReceipt(code=400, message="bad", success=False),
            ]
            s_part = TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None).run()
            self.assertEqual(s_part.outcome, OUTCOME_PARTIAL_SUCCESS)
            self.assertIn("部分成功", s_part.message)

            cfg_cb = _make_config(tmp, enable_extra=False, base_limit=3)
            cfg_cb.strategy.max_consecutive_failures = 1
            client.evaluate_work.side_effect = [EvaluateReceipt(code=400, message="bad", success=False)]
            s_cb = TaskRunner(cfg_cb, client, RatingStrategy(cfg_cb.strategy), ProgressStore(tmp + "_cb"), sleep_fn=lambda _: None).run()
            self.assertEqual(s_cb.outcome, OUTCOME_PROTECTED_STOP)

    def test_runner_config_snapshot_and_decomposed_helpers(self) -> None:
        from ncmp_auto.execution import (
            EXIT_NEEDS_VERIFY,
            OUTCOME_NEEDS_VERIFY,
            OUTCOME_SKIPPED,
            RunSummary,
            evaluate_preflight_guards,
            finalize_single_run_summary,
            handle_run_exception,
        )
        from ncmp_auto.api import WriteOutcomeUncertainError
        from ncmp_auto.storage import now_cst

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp, enable_extra=False, base_limit=2)
            store = ProgressStore(tmp)
            client = mock.Mock(music_u="fake_u", csrf="fake_csrf")
            runner = TaskRunner(cfg, client, RatingStrategy(cfg.strategy), store, sleep_fn=lambda _: None)
            # Mutating external cfg after constructing TaskRunner MUST NOT affect runner.config
            cfg.strategy.base_daily_limit = 99
            self.assertEqual(runner.config.strategy.base_daily_limit, 2)

            # Direct unit test of evaluate_preflight_guards for manual_skip
            today = now_cst().strftime("%Y-%m-%d")
            store.set_day_plan(today, "manual_skip")
            blocked = evaluate_preflight_guards(
                config=runner.config,
                store=store,
                strategy=runner.strategy,
                summary=RunSummary(dry_run=False),
                effective_dry_run=False,
                ignore_cooldown=False,
                force_run=False,
                active_uid=None,
                eff_scope=None,
                legacy_scopes=(),
                strict_empty=False,
            )
            self.assertIsNotNone(blocked)
            assert blocked is not None
            self.assertEqual(blocked.outcome, OUTCOME_SKIPPED)

            # Direct unit test of handle_run_exception
            err_sum = handle_run_exception(
                WriteOutcomeUncertainError("timeout", work_id="wx"),
                RunSummary(dry_run=False),
                runner.config,
                store,
                multi_dim_count=1,
            )
            self.assertEqual(err_sum.exit_code, EXIT_NEEDS_VERIFY)
            self.assertEqual(err_sum.outcome, OUTCOME_NEEDS_VERIFY)
            self.assertEqual(err_sum.multi_dim_submitted, 1)

            # Direct unit test of finalize_single_run_summary
            fin = finalize_single_run_summary(
                RunSummary(base_submitted=2, extra_submitted=1, base_completed=True),
                effective_dry_run=False,
                multi_dim_count=1,
            )
            self.assertEqual(fin.exit_code, EXIT_OK)
            self.assertIn("执行完成", fin.message)
            self.assertIn("三维度 1 次", fin.message)

    def test_preflight_guard_uses_configured_target_period_score(self) -> None:
        from ncmp_auto.execution.guards import evaluate_preflight_guards
        from ncmp_auto.runner import RunSummary
        from ncmp_auto.storage import now_cst
        from ncmp_auto.strategy import RatingStrategy

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            today = now_cst().strftime("%Y-%m-%d")
            window = store.get_period_window(offset=0, ref_date=today)
            # Mark all future days after today as skipped so remaining_rate_days = 0
            future_skips = {
                d: "auto_skip"
                for wk in window.weeks
                for d in wk
                if d >= today
            }
            store.set_bulk_day_plans(future_skips)
            # Official score is 400 (>= 330 default qualification, but < custom 450 target)
            store.update_account_state(
                "1001",
                "Tester",
                last_period_score=400.0,
                last_period_index=window.period_index,
            )

            cfg = AppConfig()
            cfg.strategy.target_period_score = 450.0
            blocked = evaluate_preflight_guards(
                config=cfg,
                store=store,
                strategy=RatingStrategy(cfg.strategy),
                summary=RunSummary(dry_run=False),
                effective_dry_run=False,
                ignore_cooldown=False,
                force_run=False,
                active_uid="1001",
                eff_scope=None,
                legacy_scopes=(),
                strict_empty=False,
            )
            # Guard must exempt today's auto_skip and flip it to auto_rate to reach 450
            self.assertIsNone(blocked)
            self.assertEqual(store.get_day_plan(today), "auto_rate")

    def test_run_all_accounts_skips_paused_and_applies_account_target(self) -> None:
        from ncmp_auto.config import CookieAccount
        from ncmp_auto.runner import EXIT_OK, OUTCOME_SKIPPED, run_all_accounts

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            cfg = AppConfig()
            cfg.strategy.target_period_score = 340.0
            cfg.accounts = [
                CookieAccount(id="a1", name="Active", music_u="u1", user_id="1001", enabled=True, target_period_score=500.0),
                CookieAccount(id="a2", name="Paused", music_u="u2", user_id="1002", enabled=False),
            ]
            seen: list[tuple[str, float]] = []

            def _fake_factory(acc_cfg: AppConfig, acc: CookieAccount):
                from ncmp_auto.api import OfflineMockPartnerClient

                seen.append((acc.id, acc_cfg.strategy.target_period_score))
                return OfflineMockPartnerClient()

            batch = run_all_accounts(
                cfg,
                store,
                dry_run=True,
                client_factory=_fake_factory,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(seen, [("a1", 500.0)])
            self.assertEqual(batch.skipped_accounts, 1)

            # When all accounts are paused, return clean OUTCOME_SKIPPED without hitting network
            cfg.accounts[0].enabled = False
            all_paused = run_all_accounts(
                cfg,
                store,
                dry_run=True,
                client_factory=_fake_factory,
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(all_paused.outcome, OUTCOME_SKIPPED)
            self.assertEqual(all_paused.exit_code, EXIT_OK)
            self.assertEqual(len(seen), 1)

    def test_client_thread_local_sessions_and_close(self) -> None:
        import threading
        from unittest import mock
        from ncmp_auto.api import NeteasePartnerClient, fetch_status_snapshot
        from ncmp_auto.config import ApiConfig

        seen_sessions: list[tuple[int, int]] = []
        seen_lock = threading.Lock()
        closed_count = 0
        barrier = threading.Barrier(2, timeout=2.0)

        class _FakeResponse:
            status_code = 200
            headers: dict[str, str] = {}

            def __init__(self, payload: dict[str, object]) -> None:
                self._payload = payload

            def json(self) -> dict[str, object]:
                return self._payload

        class _FakeSession:
            def __init__(self) -> None:
                self.headers: dict[str, str] = {}
                self.cookies = mock.Mock()
                self._cookie_store: dict[str, str] = {}
                self.cookies.set.side_effect = lambda k, v, domain=None: self._cookie_store.__setitem__(k, v)
                self.cookies.get.side_effect = lambda k, default="": self._cookie_store.get(k, default)
                self.closed = False

            def mount(self, _prefix: str, _adapter: object) -> None:
                pass

            def post(self, url: str, data=None, headers=None, timeout=None):
                with seen_lock:
                    seen_sessions.append((threading.get_ident(), id(self)))
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                if "account" in url:
                    return _FakeResponse({"code": 200, "profile": {"userId": 1001, "nickname": "Demo"}})
                return _FakeResponse({"code": 200, "data": {}})

            def get(self, url: str, headers=None, timeout=None):
                with seen_lock:
                    seen_sessions.append((threading.get_ident(), id(self)))
                return _FakeResponse({"code": 200, "data": []})

            def close(self) -> None:
                nonlocal closed_count
                self.closed = True
                closed_count += 1

        with mock.patch("ncmp_auto.api.requests.Session", side_effect=_FakeSession):
            client = NeteasePartnerClient(ApiConfig(), music_u="u1", csrf="c1")
            snap = fetch_status_snapshot(client)
            self.assertEqual(snap.account.user_id, "1001")
            worker_sessions = {sid for _tid, sid in seen_sessions}
            self.assertGreaterEqual(len(worker_sessions), 2)
            client.set_cookies("u2", "c2")
            for sess in client._owned_sessions:
                self.assertEqual(sess._cookie_store.get("MUSIC_U"), "u2")
                self.assertEqual(sess._cookie_store.get("__csrf"), "c2")
            total_owned = len(client._owned_sessions)
            client.close()
            self.assertEqual(closed_count, total_owned)
            self.assertEqual(client._owned_sessions, [])

        # Explicit injected session keeps backward compatibility and is not closed by client.close()
        injected = _FakeSession()
        ext_client = NeteasePartnerClient(ApiConfig(), music_u="u3", csrf="c3", session=injected)  # type: ignore[arg-type]
        self.assertIs(ext_client._get_session(), injected)
        ext_client.close()
        self.assertFalse(injected.closed)

    def test_inspect_task_lock_active_and_stale_cleanup(self) -> None:
        import json
        from ncmp_auto.locks import TaskRunLock, inspect_task_lock

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(inspect_task_lock(base))

            lock = TaskRunLock(base, entry="unit-test", account_label="Demo")
            with lock:
                info = inspect_task_lock(base)
                self.assertIsNotNone(info)
                assert info is not None
                self.assertEqual(info.get("entry"), "unit-test")

            self.assertIsNone(inspect_task_lock(base))

            # Simulate stale crash metadata left after OS lock was released
            stale_info = base / "ncmp_run.lock.info"
            stale_info.write_text(json.dumps({"pid": 999999, "entry": "crashed"}), encoding="utf-8")
            self.assertIsNone(inspect_task_lock(base))
            self.assertFalse(stale_info.exists())


if __name__ == "__main__":
    unittest.main()
