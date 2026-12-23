from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.storage import (
    EvaluationRecord,
    ProgressStore,
    format_interval_label,
    format_weekly_report,
    week_date_range,
)


class TestStorage(unittest.TestCase):
    def test_week_date_range(self) -> None:
        start, end = week_date_range("2026-W52")
        self.assertEqual(start, "2026-12-21")
        self.assertEqual(end, "2026-12-27")

    def test_append_state_and_weekly_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:15:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w1",
                    song_name="Song A",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:16:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w2",
                    song_name="Song B",
                    task_kind="extra",
                    score=5,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:17:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w3",
                    song_name="Song C",
                    task_kind="extra",
                    score=3,
                    success=False,
                    receipt_code=8821,
                    receipt_message="captcha",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:18:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w4",
                    song_name="Song D",
                    task_kind="extra",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="dry-run",
                    dry_run=True,
                )
            )
            store.update_account_state("1001", "测试用户", last_weekly_score=38.5)

            base_cnt, extra_cnt = store.get_today_counts("1001", "2026-12-22")
            self.assertEqual((base_cnt, extra_cnt), (1, 1))

            report = store.build_weekly_report("2026-W52")
            self.assertEqual(report.active_days, 1)
            self.assertEqual(report.base_count, 1)
            self.assertEqual(report.extra_count, 2)
            self.assertEqual(report.total_count, 3)
            self.assertEqual(report.success_count, 2)
            self.assertEqual(report.failed_count, 1)
            self.assertEqual(report.dry_run_count, 1)
            self.assertEqual(report.risk_events, 1)
            self.assertEqual(report.score_histogram, {4: 1, 5: 1})
            self.assertEqual(report.api_weekly_scores["测试用户"], 38.5)

            plain = format_weekly_report(report, markdown=False)
            md = format_weekly_report(report, markdown=True)
            self.assertIn("2026-W52", plain)
            self.assertIn("66.7%", plain)
            self.assertIn("### 音乐合伙人周报（2026-W52）", md)
            self.assertIn("测试用户: 38.5", md)

    def test_format_interval_label_and_avg_wait(self) -> None:
        r_first = EvaluationRecord(
            timestamp_cst="2026-12-23 09:32:29",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w1",
            song_name="A",
            task_kind="base",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
        )
        r_legacy = EvaluationRecord(
            timestamp_cst="2026-12-23 09:32:49",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w2",
            song_name="B",
            task_kind="base",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
        )
        r_exact = EvaluationRecord(
            timestamp_cst="2026-12-23 09:33:11",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w3",
            song_name="C",
            task_kind="extra",
            score=5,
            success=True,
            receipt_code=200,
            receipt_message="ok",
            wait_sec=22.4,
            is_long_pause=False,
        )
        r_long = EvaluationRecord(
            timestamp_cst="2026-12-23 09:34:00",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w4",
            song_name="D",
            task_kind="extra",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
            wait_sec=49.6,
            is_long_pause=True,
        )
        self.assertEqual(format_interval_label(r_first, None), "-")
        self.assertEqual(format_interval_label(r_legacy, r_first), "~20s")
        self.assertEqual(format_interval_label(r_exact, r_legacy), "22.4s")
        self.assertEqual(format_interval_label(r_long, r_exact), "49.6s (长停顿)")

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            for rec in (r_first, r_legacy, r_exact, r_long):
                store.append_record(rec)
            report = store.build_weekly_report("2026-W52")
            self.assertAlmostEqual(report.avg_wait_sec or 0.0, 36.0, places=2)
            self.assertIn("36.0s", format_weekly_report(report, markdown=False))


if __name__ == "__main__":
    unittest.main()
